-- ═══════════════════════════════════════════════════════════════════════════
-- 1260 · UNE ÉTAPE PASSÉE REVIENT QUAND IL N'Y A PLUS RIEN D'AUTRE
--        (vérification des parcours, tour 7 : Léa touche « Passer » sur sa dernière carte, l'assemblage de la
--        salade ; l'écran dit « Remise à plus tard. », mais la carte ne revient jamais, et seul « Terminer quand
--        même » reste)
--
-- Spec Cuisiner § 11.2 : « Passer », c'est remettre l'étape à plus tard. 0393 avait choisi seule qu'une étape
-- passée ne revienne plus comme carte. Elle revient maintenant, à l'écran et sous « Fait », et nulle part ailleurs :
--  - `private.cuisiner_cartes_montrees` (nouvelle) : les cartes en cours (`private.cuisiner_cartes_en_cours`,
--    inchangée), plus, pour un cuisinier qui n'a plus aucune étape `todo`, sa première étape `skipped` dont tout
--    ce qu'elle attend est fini et dont l'appareil n'est pas pris. Tant qu'il lui reste une étape à faire, même
--    pas prête, rien ne revient : la carte passée ne se glisse pas sous sa main avant ce qui reste du plan.
--  - `private.cuisiner_cuisine` la lit pour la carte en cours du cuisinier et celles des autres. Seules ces deux
--    lectures sont réécrites, en place : le reste du corps est celui que laissent les migrations d'avant (1194),
--    et une autre réécriture de la fonction (1250) passe avant ou après celle-ci sans rien perdre.
--  - `private.cuisiner_fait` la lit : « Fait » finit l'étape revenue comme toute carte. Le reste du corps est
--    celui de 0922 (le geste hors ligne passe par lui).
--  - `private.cuisiner_passe` : « Passer » sur l'étape revenue rend `ok` sans rien écrire ; elle reste la carte.
--    Une étape passée qui n'est pas revenue rend toujours `plan_perime`. Le reste du corps est celui de 0922.
-- L'étape revenue reste `skipped` : les autres lectures des cartes en cours (arrêt, retrait d'une recette,
-- recalcul, aide, appareils pris, annuler un « Fait ») la voient toujours comme une étape passée, pas
-- commencée, et « Terminer quand même » reste offert (spec § 11.6 : « des étapes passées comprises »).
--
-- NUMÉRO : tranche 1260-1269 (corr-final-8), au-dessus de 1194 et de 1250, qui retouchent `private.cuisiner_cuisine`
--   (règle du superviseur : une migration qui remplace une fonction retouchée par un numéro plus haut prend un
--   numéro au-dessus du plus haut). Sous 1194, elle passait après elle en production et effaçait sa réécriture.
--   0922 a changé en dernier `private.cuisiner_fait` et `private.cuisiner_passe` ; aucune PR ouverte ne les
--   redéfinit.
-- DROITS : `private.cuisiner_cartes_montrees`, sans droit pour personne (`revoke` ci-dessous) ; les
--   autres sont inchangés (`create or replace` les garde).
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes formes de réponse ; une carte de plus quand un
--   cuisinier n'a plus que des étapes passées.
-- RETOUR ARRIÈRE : réécrire dans `private.cuisiner_cuisine` les deux lectures en sens inverse, rejouer
--   `private.cuisiner_fait` et `private.cuisiner_passe` de 0922, puis
--   `drop function private.cuisiner_cartes_montrees(uuid, timestamptz)`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_cartes_montrees(p_session uuid, p_now timestamptz)
returns table (cook_index int, step_id text, given_at timestamptz)
language sql stable set search_path = '' as $$
  select c.cook_index, c.step_id, c.given_at from private.cuisiner_cartes_en_cours(p_session, p_now) c
  union all
  (select distinct on (st.cook_index) st.cook_index, st.step_id, greatest(s.started_at, deps.at, own.at)
     from public.cook_step_state st
     join public.cook_session s on s.id = st.session_id
    cross join lateral (
      select count(*) as finished, max(f.finished_at) as at
        from private.cuisiner_etapes_finies(p_session, p_now) f
       where f.step_id = any (st.depends_on)
    ) deps
    cross join lateral (
      select max(d.done_at) as at
        from public.cook_step_state d
       where d.session_id = st.session_id and d.cook_index = st.cook_index and d.state = 'done'
    ) own
    where st.session_id = p_session
      and st.state = 'skipped'
      and st.cook_index is not null
      and not exists (select 1 from public.cook_step_state other
                       where other.session_id = st.session_id and other.cook_index = st.cook_index
                         and other.state = 'todo')
      and deps.finished = cardinality(st.depends_on)
      and not private.cuisiner_attend_un_appareil(st)
    order by st.cook_index, st.rank);
$$;

revoke all on function private.cuisiner_cartes_montrees(uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1194).
create or replace function pg_temp.reecrit(p_function regprocedure, p_replacements text[][]) returns void
language plpgsql as $$
declare
  v_body text := pg_get_functiondef(p_function);
  v_pair text[];
begin
  foreach v_pair slice 1 in array p_replacements loop
    if (length(v_body) - length(replace(v_body, v_pair[1], ''))) / length(v_pair[1]) <> 1 then
      raise exception '% : le passage « % » n''a pas été reconnu', p_function, v_pair[1];
    end if;
    v_body := replace(v_body, v_pair[1], v_pair[2]);
  end loop;
  execute v_body;
end $$;

select pg_temp.reecrit('private.cuisiner_cuisine(uuid, int, uuid, timestamptz)', array[
  [$p$    from private.cuisiner_cartes_en_cours(p_session, p_now) c
$p$,
   $p$    from private.cuisiner_cartes_montrees(p_session, p_now) c
$p$],
  [$p$        left join private.cuisiner_cartes_en_cours(p_session, p_now) card on card.cook_index = c.rank
$p$,
   $p$        left join private.cuisiner_cartes_montrees(p_session, p_now) card on card.cook_index = c.rank
$p$]]);

create or replace function private.cuisiner_fait(p_session uuid, p_cook int, p_step text, p_by uuid, p_at timestamptz,
                                                 p_offline boolean default false)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_owner int;
  v_given_at timestamptz;
  v_finished jsonb;
begin
  if not private.cuisiner_est_en_cuisine(p_session, p_cook, p_at) then
    return jsonb_build_object('status', 'cuisinier_absent');
  end if;
  select c.given_at into v_given_at from private.cuisiner_cartes_montrees(p_session, p_at) c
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
  perform private.cuisiner_mesure(p_session, p_step, v_given_at, p_at, p_offline);
  perform private.cuisiner_demarre_les_minuteurs(p_session, p_at, p_by);
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1, last_gesture_at = p_at,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  v_finished := private.cuisiner_finit_la_cuisson(p_session, p_at);
  return jsonb_build_object('status', 'ok', 'step_id', p_step, 'done_at', p_at)
         || case when v_finished is not null then jsonb_build_object('finished', v_finished) else '{}' end;
end $$;

create or replace function private.cuisiner_passe(p_session uuid, p_cook int, p_step text, p_at timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_step public.cook_step_state;
  v_needed_by jsonb;
begin
  if not private.cuisiner_est_en_cuisine(p_session, p_cook, p_at) then
    return jsonb_build_object('status', 'cuisinier_absent');
  end if;
  select * into v_step from public.cook_step_state st where st.session_id = p_session and st.step_id = p_step;
  if found and v_step.state = 'skipped' and exists (
       select 1 from private.cuisiner_cartes_montrees(p_session, p_at) c
        where c.cook_index = p_cook and c.step_id = p_step) then
    return jsonb_build_object('status', 'ok', 'step_id', p_step);
  end if;
  if not found or v_step.state <> 'todo' or v_step.cook_index is distinct from p_cook then
    -- L'étape d'un autre cuisinier lui reste ; toute autre étape veut dire que l'écran lisait un autre plan.
    if v_step.cook_index is distinct from p_cook and v_step.cook_index is not null then
      return jsonb_build_object('status', 'etape_deja_prise');
    end if;
    return jsonb_build_object('status', 'plan_perime');
  end if;

  select jsonb_agg(jsonb_build_object('step_id', o.step_id, 'label_code', o.label_code, 'text', o.text,
                                      'recipe_ids', to_jsonb(o.recipe_ids))
                   order by o.rank)
    into v_needed_by
    from public.cook_step_state o
   where o.session_id = p_session and o.state = 'todo' and p_step = any (o.depends_on);
  if v_needed_by is not null then
    return jsonb_build_object('status', 'etape_non_passable', 'needed_by', v_needed_by);
  end if;

  update public.cook_step_state st set state = 'skipped' where st.session_id = p_session and st.step_id = p_step;
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = p_at,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'step_id', p_step);
end $$;
