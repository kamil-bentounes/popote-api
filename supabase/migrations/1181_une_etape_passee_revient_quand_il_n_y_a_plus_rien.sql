-- ═══════════════════════════════════════════════════════════════════════════
-- 1181 · UNE ÉTAPE PASSÉE REVIENT QUAND IL N'Y A PLUS RIEN D'AUTRE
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
--  - `private.cuisiner_cuisine` la lit pour la carte en cours du cuisinier et celles des autres ; le reste du corps
--    est celui de 1120.
--  - `private.cuisiner_fait` la lit : « Fait » finit l'étape revenue comme toute carte. Le reste du corps est
--    celui de 0922 (le geste hors ligne passe par lui).
--  - `private.cuisiner_passe` : « Passer » sur l'étape revenue rend `ok` sans rien écrire ; elle reste la carte.
--    Une étape passée qui n'est pas revenue rend toujours `plan_perime`. Le reste du corps est celui de 0922.
-- L'étape revenue reste `skipped` : les autres lectures des cartes en cours (arrêt, retrait d'une recette,
-- recalcul, aide, appareils pris, annuler un « Fait ») la voient toujours comme une étape passée, pas
-- commencée, et « Terminer quand même » reste offert (spec § 11.6 : « des étapes passées comprises »).
--
-- NUMÉRO : tranche 1180-1189 (corr-final-8). 1120 et 0922 ont changé en dernier `private.cuisiner_cuisine` et
--   `private.cuisiner_fait` ; aucune PR ouverte ne les redéfinit.
-- DROITS : `private.cuisiner_cartes_montrees`, sans droit pour personne (`revoke` ci-dessous) ; les
--   autres sont inchangés (`create or replace` les garde).
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes formes de réponse ; une carte de plus quand un
--   cuisinier n'a plus que des étapes passées.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_cuisine` de 1120 et `private.cuisiner_fait`, `private.cuisiner_passe`
--   de 0922, puis `drop function private.cuisiner_cartes_montrees(uuid, timestamptz)`.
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

create or replace function private.cuisiner_cuisine(p_session uuid, p_cook int, p_reader uuid, p_now timestamptz)
returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_session public.cook_session;
  v_current_step text;
  v_current jsonb;
  v_waiting_for jsonb := '[]';
  v_finish_at timestamptz;
  v_on_the_way text[];
  v_started_alone text[];
  v_next text;
  v_ahead text[] := '{}';
begin
  select * into v_session from public.cook_session s where s.id = p_session;

  select c.step_id, private.cuisiner_carte(st) || jsonb_build_object('given_at', c.given_at)
    into v_current_step, v_current
    from private.cuisiner_cartes_montrees(p_session, p_now) c
    join public.cook_step_state st on st.session_id = p_session and st.step_id = c.step_id
   where c.cook_index = p_cook;

  if v_current is null then
    select coalesce(jsonb_agg(jsonb_build_object(
             'step_id', dep.step_id,
             'ready_in_min', case when t.id is not null
                                  then ceil(extract(epoch from greatest(t.ends_at - p_now, interval '0')) / 60)::int
                             end)
           order by dep.rank), '[]')
      into v_waiting_for
      from (select st.depends_on from public.cook_step_state st
             where st.session_id = p_session and st.cook_index = p_cook and st.state = 'todo'
             order by st.rank limit 1) upcoming
      join public.cook_step_state dep on dep.session_id = p_session and dep.step_id = any (upcoming.depends_on)
      left join public.cook_timer t
        on t.session_id = p_session and t.step_id = dep.step_id and t.state = 'running'
     where dep.step_id not in (select f.step_id from private.cuisiner_etapes_finies(p_session, p_now) f);
  end if;

  -- Les cartes d'avance, dans l'ordre où elles viendront si le cuisinier enchaîne ses « Fait » : à chaque tour,
  -- la première de ses étapes dont tout ce qu'elle attend est sur le chemin. Le chemin part de ce qui est fini, au
  -- minuteur ou en cours chez lui ; une étape qui se fait seule y entre dès que ce qu'elle attend y est, son
  -- minuteur partira avec le « Fait » qui la libère (sauf sur un appareil en panne, 0740). L'étape d'un autre
  -- cuisinier pas encore faite n'y entre jamais : ce qui l'attend ne vient pas sans lui.
  if p_cook is not null then
    select coalesce(array_agg(ready.step_id), '{}')
      into v_on_the_way
      from (select f.step_id from private.cuisiner_etapes_finies(p_session, p_now) f
            union
            select t.step_id from public.cook_timer t
             where t.session_id = p_session and t.state = 'running' and t.step_id is not null) ready;
    if v_current_step is not null then
      v_on_the_way := v_on_the_way || v_current_step;
    end if;
    while cardinality(v_ahead) < 6 loop
      loop
        select array_agg(st.step_id)
          into v_started_alone
          from public.cook_step_state st
         where st.session_id = p_session and st.state = 'todo' and st.cook_index is null
           and st.step_id <> all (v_on_the_way) and st.depends_on <@ v_on_the_way
           and not exists (select 1 from public.cook_session_appliance a
                            where a.session_id = p_session and a.appliance_code = st.appliance and not a.available);
        exit when v_started_alone is null;
        v_on_the_way := v_on_the_way || v_started_alone;
      end loop;
      v_next := null;
      select st.step_id into v_next
        from public.cook_step_state st
       where st.session_id = p_session and st.cook_index = p_cook and st.state = 'todo'
         and st.step_id <> all (v_on_the_way) and st.depends_on <@ v_on_the_way
         and not private.cuisiner_attend_un_appareil(st)
       order by st.rank
       limit 1;
      exit when v_next is null;
      v_ahead := v_ahead || v_next;
      v_on_the_way := v_on_the_way || v_next;
    end loop;
  end if;

  select p.origin_at + make_interval(mins => p.finish_min) + coalesce((
           select sum(greatest(least(coalesce(pause.to_at, p_now), p_now) - greatest(pause.from_at, p.origin_at),
                               interval '0'))
             from public.cook_pause pause
            where pause.session_id = p_session), interval '0')
    into v_finish_at
    from public.cook_plan p
   where p.id = v_session.current_plan_id;

  return jsonb_build_object(
    'session_state', v_session.state,
    'current', v_current,
    'waiting_for', v_waiting_for,
    'ahead', (
      select coalesce(jsonb_agg(private.cuisiner_carte(todo) || jsonb_build_object('not_before', (
                        select max(t.ends_at)
                          from public.cook_timer t
                         where t.session_id = p_session and t.step_id = any (todo.depends_on)
                           and t.state = 'running'))
                      order by way.position), '[]')
        from unnest(v_ahead) with ordinality way (step_id, position)
        join public.cook_step_state todo on todo.session_id = p_session and todo.step_id = way.step_id),
    'progress', (
      select jsonb_build_object('done', count(*) filter (where st.state = 'done'),
                                'total', count(*) filter (where st.state <> 'dropped'))
        from public.cook_step_state st
       where st.session_id = p_session),
    'finish_at', v_finish_at,
    'others', (
      select coalesce(jsonb_agg(jsonb_build_object(
               'cook_id', c.id,
               'person_id', c.person_id,
               'display_name', case when c.person_id is null and c.added_by = p_reader then c.display_name end,
               'name', case when c.person_id is null then c.display_name end,
               'current', case when st.step_id is not null then jsonb_build_object(
                 'step_id', st.step_id, 'label_code', st.label_code, 'text', st.text) end)
             order by c.rank), '[]')
        from public.cook_session_cook c
        left join private.cuisiner_cartes_montrees(p_session, p_now) card on card.cook_index = c.rank
        left join public.cook_step_state st on st.session_id = p_session and st.step_id = card.step_id
       where c.session_id = p_session and c.present and c.rank is distinct from p_cook),
    'others_todo', (
      select coalesce(jsonb_agg(jsonb_build_object(
               'cook_id', c.id, 'step_id', st.step_id, 'label_code', st.label_code, 'text', st.text)
             order by st.rank), '[]')
        from public.cook_step_state st
        join public.cook_session_cook c on c.session_id = p_session and c.rank = st.cook_index
       where st.session_id = p_session and st.state = 'todo' and c.present and c.rank is distinct from p_cook
         and st.step_id not in (select card.step_id from private.cuisiner_cartes_en_cours(p_session, p_now) card)
         and not private.cuisiner_attend_un_appareil(st)
         and cardinality(st.depends_on) = (
           select count(*) from private.cuisiner_etapes_finies(p_session, p_now) f
            where f.step_id = any (st.depends_on))),
    'timers', (
      select coalesce(jsonb_agg(jsonb_build_object(
               'id', t.id,
               'step_id', t.step_id,
               'ends_at', t.ends_at,
               'label_code', t.label_code,
               'appliance', t.appliance,
               'recipe_ids', to_jsonb(t.recipe_ids),
               'state', case when t.ends_at <= p_now then 'ringing' else 'running' end)
             order by t.ends_at, t.id), '[]')
        from public.cook_timer t
       where t.session_id = p_session and t.state = 'running'));
end $$;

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
