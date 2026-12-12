-- ═══════════════════════════════════════════════════════════════════════════
-- 0390 · LA FIN DE LA CUISINE (plan Cuisiner, voie session, S12a1 ; spec § 11.6)
--
-- La dernière étape finie passe la session à ranger (`to_store`) : « C'est cuit ! ».
--  - `cook_session_recipe.cooked` : nul pendant la cuisine ; à la fin, vrai pour chaque recette restée au menu, faux
--    pour une recette laissée tomber (`dropped_at`). Le rangement ne dresse que les recettes cuites.
--  - `private.cuisiner_prepare_le_dressage(p_session)` : appelée à la fin ; le corps vient avec le rangement.
--  - `private.cuisiner_bilan(p_session)` : `{real_min, planned_min, delta_min}` d'une session finie, nul avant. La
--    durée réelle va du départ à la fin, sans les pauses ; la prévue est celle du plan courant.
--  - `private.cuisiner_finit_la_cuisson(p_session, p_at)` : si la session est en cuisine et que chaque étape gardée
--    est finie à `p_at`, fait les repos que leur minuteur a finis (à la fin du minuteur, sans auteur), ferme ces
--    minuteurs, pose `ended_at` à la dernière fin d'étape, `cooked` sur les recettes, et rend le bilan ; nul sinon.
--    Une étape passée (`skipped`) reste à faire : finir sans elle, c'est « Terminer quand même ». Un minuteur à la
--    demande sonne encore après la fin. Sous les verrous de l'appelant.
--  - `private.cuisiner_fait` l'appelle après son écriture : l'accusé du dernier « Fait » porte `finished`, gardé
--    avec le geste. `public.cuisiner_cuisine` rend `finished`, nul tant que la session n'est pas finie.
--  - `private.cuisiner_finit_les_cuissons(p_now)` : une dernière étape « sans toi » se finit sans geste, à la fin de
--    son minuteur ; `pg_cron` passe chaque minute sur les sessions dont un tel minuteur a fini.
--
-- VERROUS (A4) : la ligne de la session, puis toutes ses étapes par `step_id`, puis les minuteurs. La passe prend
-- chaque session `for update skip locked` : celle qu'un geste tient est reprise la minute suivante.
--
-- COMPATIBLE avec l'appli en ligne : une colonne nulle ; « Fait » et la cuisine gardent leurs réponses, avec une clé
-- de plus à la fin.
-- RETOUR ARRIÈRE : `select cron.unschedule('cuisiner-fin-des-cuissons');`, rejouer les définitions de
--   `private.cuisiner_fait` et `public.cuisiner_cuisine` de 0347, puis
--   `drop function private.cuisiner_finit_les_cuissons(timestamptz),
--   private.cuisiner_finit_la_cuisson(uuid, timestamptz), private.cuisiner_bilan(uuid),
--   private.cuisiner_prepare_le_dressage(uuid);` et `alter table public.cook_session_recipe drop column cooked;`
--   (une session déjà à ranger le reste).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.cook_session_recipe add column cooked boolean;
comment on column public.cook_session_recipe.cooked is
  'Nul pendant la cuisine ; à la fin, vrai si la recette a été cuite, faux si elle a été laissée tomber.';

create function private.cuisiner_prepare_le_dressage(p_session uuid) returns void
language plpgsql set search_path = '' as $$
begin
  -- Le rangement écrit ce corps : tant qu'il n'existe pas, une session finie n'a rien à dresser.
  null;
end $$;

create function private.cuisiner_bilan(p_session uuid) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('real_min', cooking.real_min, 'planned_min', p.finish_min,
                            'delta_min', cooking.real_min - p.finish_min)
    from public.cook_session s
    join public.cook_plan p on p.id = s.current_plan_id
   cross join lateral (
     select round(extract(epoch from s.ended_at - s.started_at - coalesce(sum(
              greatest(least(coalesce(pause.to_at, s.ended_at), s.ended_at) - greatest(pause.from_at, s.started_at),
                       interval '0')), interval '0')) / 60)::int as real_min
       from public.cook_pause pause
      where pause.session_id = s.id
   ) cooking
   where s.id = p_session and s.ended_at is not null;
$$;

create function private.cuisiner_finit_la_cuisson(p_session uuid, p_at timestamptz) returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_left int;
  v_ended_at timestamptz;
begin
  perform 1 from public.cook_session s where s.id = p_session and s.state = 'cooking';
  if not found then
    return null;
  end if;
  select count(*) filter (where f.step_id is null), max(f.finished_at) into v_left, v_ended_at
    from public.cook_step_state st
    left join private.cuisiner_etapes_finies(p_session, p_at) f on f.step_id = st.step_id
   where st.session_id = p_session and st.state <> 'dropped';
  -- Une session sans étape gardée n'a pas de dernière étape : elle ne finit pas d'elle-même.
  if v_left > 0 or v_ended_at is null then
    return null;
  end if;

  with rested as (
    update public.cook_step_state st
       set state = 'done', done_at = f.finished_at, done_by = null
      from private.cuisiner_etapes_finies(p_session, p_at) f
     where st.session_id = p_session and st.step_id = f.step_id and st.state = 'todo'
    returning st.step_id
  )
  update public.cook_timer t
     set state = 'done', done_at = t.ends_at
    from rested
   where t.session_id = p_session and t.step_id = rested.step_id and t.state = 'running';
  update public.cook_session s
     set state = 'to_store', ended_at = v_ended_at,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  update public.cook_session_recipe r set cooked = r.dropped_at is null where r.session_id = p_session;
  perform private.cuisiner_prepare_le_dressage(p_session);
  return private.cuisiner_bilan(p_session);
end $$;

create or replace function private.cuisiner_fait(p_session uuid, p_cook int, p_step text, p_by uuid, p_at timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_owner int;
  v_finished jsonb;
begin
  perform 1 from private.cuisiner_cartes_en_cours(p_session, p_at) c
   where c.cook_index = p_cook and c.step_id = p_step;
  if not found then
    select st.cook_index into v_owner from public.cook_step_state st
     where st.session_id = p_session and st.step_id = p_step;
    -- L'étape d'un autre cuisinier lui reste ; toute autre étape veut dire que l'écran lisait un autre plan.
    if v_owner is distinct from p_cook and v_owner is not null then
      return jsonb_build_object('status', 'etape_deja_prise');
    end if;
    return jsonb_build_object('status', 'plan_perime');
  end if;

  update public.cook_step_state st
     set state = 'done', done_at = p_at, done_by = p_by
   where st.session_id = p_session and st.step_id = p_step;
  perform private.cuisiner_demarre_les_minuteurs(p_session, p_at, p_by);
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1, last_gesture_at = p_at,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  v_finished := private.cuisiner_finit_la_cuisson(p_session, p_at);
  return jsonb_build_object('status', 'ok', 'step_id', p_step, 'done_at', p_at)
         || case when v_finished is not null then jsonb_build_object('finished', v_finished) else '{}' end;
end $$;

create or replace function public.cuisiner_cuisine(p_session uuid, p_cook uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_reader constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_rank int;
begin
  if v_reader is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform 1 from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  v_rank := private.cuisiner_rang_du_cuisinier(p_session, p_cook, v_reader);
  -- Un cuisinier inconnu reçoit le même refus qu'un cuisinier d'un autre : rien ne dit lequel existe.
  if p_cook is not null and v_rank is null then
    return jsonb_build_object('status', 'geste_d_un_autre_compte');
  end if;
  return jsonb_build_object('status', 'ok',
                            'kitchen', private.cuisiner_cuisine(p_session, v_rank, v_reader, v_now)
                                       || jsonb_build_object('finished', private.cuisiner_bilan(p_session)),
                            'server_now', v_now);
end $$;

/* Seules les sessions dont un minuteur d'étape a fini sont regardées : une session finie par un geste l'a été par
   ce geste. Les étapes sont prises après la session, dans l'ordre des gestes. */
create function private.cuisiner_finit_les_cuissons(p_now timestamptz) returns integer
language plpgsql set search_path = '' as $$
declare
  v_session uuid;
  v_ended integer := 0;
begin
  for v_session in
    select s.id
      from public.cook_session s
     where s.state = 'cooking'
       and exists (select 1 from public.cook_timer t
                    where t.session_id = s.id and t.kind = 'step' and t.state = 'running' and t.ends_at <= p_now)
     order by s.id
       for update skip locked
  loop
    perform 1 from public.cook_step_state st where st.session_id = v_session order by st.step_id for update;
    if private.cuisiner_finit_la_cuisson(v_session, p_now) is not null then
      v_ended := v_ended + 1;
    end if;
  end loop;
  return v_ended;
end $$;
comment on function private.cuisiner_finit_les_cuissons(timestamptz) is
  'Finit chaque session en cuisine dont la dernière étape s''est finie à son minuteur ; rend leur nombre. Pour pg_cron ; exécutable par personne d''autre.';

revoke all on function private.cuisiner_prepare_le_dressage(uuid), private.cuisiner_bilan(uuid),
                       private.cuisiner_finit_la_cuisson(uuid, timestamptz),
                       private.cuisiner_finit_les_cuissons(timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Planification gardée comme 0339 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('cuisiner-fin-des-cuissons', '* * * * *',
        'select private.cuisiner_finit_les_cuissons(public.maintenant())')$q$;
    exception when others then
      raise warning 'LA FIN DES CUISSONS N''EST PAS PLANIFIÉE : % (job « cuisiner-fin-des-cuissons »).', sqlerrm;
    end;
  else
    raise warning 'LA FIN DES CUISSONS N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > Extensions), '
      'puis : select cron.schedule(''cuisiner-fin-des-cuissons'', ''* * * * *'', '
      '''select private.cuisiner_finit_les_cuissons(public.maintenant())''). '
      'Sans lui, une session dont la dernière étape est un repos reste en cuisine.';
  end if;
end $$;
