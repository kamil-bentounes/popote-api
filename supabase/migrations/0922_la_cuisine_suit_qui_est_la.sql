-- ═══════════════════════════════════════════════════════════════════════════
-- 0922 · LA CUISINE SUIT QUI EST LÀ, LES CARTES D'AVANCE SUIVENT LE PLAN, UN SEUL « + 5 MIN » À DEUX (défauts du
-- test du monde Cuisiner, popote-api #1410 ; spec § 11.2, § 11.3, § 11.4, § 11.6, § 19)
--
--  - `public.cuisiner_reprend` : une session que tous les cuisiniers ont quittée (« Plus personne en cuisine : je
--    mets en pause. ») ne repart plus vide. Le cuisinier de la personne qui reprend revient en cuisine avec elle ;
--    une personne hors de l'équipage reçoit `personne_en_cuisine`, rien ne change. Une pause avec quelqu'un en
--    cuisine reprend comme avant, sans ramener personne.
--  - `public.cuisiner_cuisine` : un cuisinier parti ou décoché ne reçoit plus de carte (`current`, `ahead`,
--    `waiting_for` vides) ; il ne garde que `my_absent_cook_id`, pour « Je suis là ! ».
--  - `private.cuisiner_fait` et `private.cuisiner_passe` : le geste d'un cuisinier qui n'était pas en cuisine à
--    l'heure de l'appui rend `cuisinier_absent`, sans rien écrire. Un « Fait » appuyé sans réseau avant son départ
--    reste accepté : la présence se lit à l'heure de l'appui (`private.cuisiner_est_en_cuisine`).
--  - `private.cuisiner_cuisine` : `ahead` suit l'ordre où les cartes viendront, plus seulement le rang. Une étape
--    n'y entre que si ce qu'elle attend sera fini sans un autre cuisinier : fini, au minuteur, déjà sur le chemin
--    (la carte en cours, une carte d'avance), ou une étape qui se fait seule et qui partira d'elle-même. L'écran
--    sans réseau prend la première carte d'avance : elle était celle qui attendait l'étape de Léa, que la cuisine
--    en ligne n'aurait pas donnée. Le reste du corps est celui de 0740.
--  - `private.cuisiner_geste_de_minuteur` : « + 5 min » d'une autre personne sur le même minuteur, à moins de
--    10 secondes d'un « + 5 min » appliqué, rend `already_done` avec la fin du minuteur : les deux téléphones qui
--    sonnent ensemble ne rallongent qu'une fois. La même personne qui appuie deux fois rallonge deux fois. Le reste
--    du corps est celui de 0404.
--
-- VERROUS : `public.cuisiner_reprend` prend d'abord le foyer (`public.verrou_du_foyer`, que la garde de
-- `cook_session_cook` prend aussi), puis la session, puis ses étapes, dans l'ordre de
-- `public.cuisiner_change_de_presence` (0396). Les autres suivent les verrous de leur appelant : deux « + 5 min »
-- de la même session s'écrivent l'un après l'autre sous le verrou de la session, le second voit le premier.
--
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; deux statuts neufs (`personne_en_cuisine`,
-- `cuisinier_absent`) que l'API d'avant rend en erreur 500, sur des gestes qu'elle acceptait à tort.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_reprend` et `private.cuisiner_passe` de 0393, `private.cuisiner_fait`
--   de 0398, `public.cuisiner_cuisine` de 0520, `private.cuisiner_cuisine` de 0740 et
--   `private.cuisiner_geste_de_minuteur` de 0404, puis
--   `drop function private.cuisiner_est_en_cuisine(uuid, int, timestamptz);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── La présence ─────────────────────────────────────────────────────────────
create function private.cuisiner_est_en_cuisine(p_session uuid, p_cook int, p_at timestamptz)
returns boolean
language sql stable set search_path = '' as $$
  select exists (select 1 from public.cook_session_cook c
                  where c.session_id = p_session and c.rank = p_cook
                    and (c.present and c.departed_at is null or c.departed_at > p_at));
$$;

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
  select c.given_at into v_given_at from private.cuisiner_cartes_en_cours(p_session, p_at) c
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

-- ── « Reprendre » ───────────────────────────────────────────────────────────
create or replace function public.cuisiner_reprend(p_session uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_ended jsonb;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_household);
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state = 'cooking' then
    return jsonb_build_object('status', 'ok', 'state', 'cooking', 'finished', null);
  end if;
  if v_state <> 'paused' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  if not exists (select 1 from public.cook_session_cook c
                  where c.session_id = p_session and c.present and c.departed_at is null) then
    update public.cook_session_cook c
       set present = true, departed_at = null
     where c.session_id = p_session and c.person_id = v_person;
    if not found then
      return jsonb_build_object('status', 'personne_en_cuisine');
    end if;
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  update public.cook_pause pause
     set to_at = greatest(pause.from_at, v_now)
   where pause.session_id = p_session and pause.to_at is null;
  update public.cook_session s
     set state = 'cooking',
         inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = v_now,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  v_ended := private.cuisiner_finit_la_cuisson(p_session, v_now);
  return jsonb_build_object('status', 'ok', 'state', case when v_ended is null then 'cooking' else 'to_store' end,
                            'finished', v_ended);
end $$;

-- ── La cuisine lue ──────────────────────────────────────────────────────────
create or replace function public.cuisiner_cuisine(p_session uuid, p_cook uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_reader constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_rank int;
  v_cook uuid;
  v_in_the_kitchen boolean;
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
  select c.id, c.present and c.departed_at is null into v_cook, v_in_the_kitchen
    from public.cook_session_cook c
   where c.session_id = p_session and c.rank = v_rank;
  return jsonb_build_object('status', 'ok',
                            'kitchen', private.cuisiner_cuisine(p_session,
                                                                case when v_in_the_kitchen then v_rank end,
                                                                v_reader, v_now)
                                       || jsonb_build_object('finished', private.cuisiner_bilan(p_session),
                                                             'forced_finish',
                                                             private.cuisiner_reste_a_finir(p_session, v_now),
                                                             'my_cook_id',
                                                             case when v_in_the_kitchen then v_cook end,
                                                             'my_absent_cook_id',
                                                             case when not v_in_the_kitchen then v_cook end),
                            'server_now', v_now);
end $$;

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
    from private.cuisiner_cartes_en_cours(p_session, p_now) c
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
               'current', case when st.step_id is not null then jsonb_build_object(
                 'step_id', st.step_id, 'label_code', st.label_code, 'text', st.text) end)
             order by c.rank), '[]')
        from public.cook_session_cook c
        left join private.cuisiner_cartes_en_cours(p_session, p_now) card on card.cook_index = c.rank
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

-- ── « + 5 min » ─────────────────────────────────────────────────────────────
create or replace function private.cuisiner_geste_de_minuteur(p_session uuid, p_kind text, p_timer uuid, p_by uuid,
                                                              p_at timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_timer public.cook_timer;
  v_state text;
  v_finished_at timestamptz;
  v_ended jsonb;
begin
  select * into v_timer from public.cook_timer t where t.id = p_timer and t.session_id = p_session for update;
  if not found then
    return jsonb_build_object('status', 'minuteur_introuvable');
  end if;
  select f.finished_at into v_finished_at
    from private.cuisiner_etapes_finies(p_session, p_at) f
   where f.step_id = v_timer.step_id;
  if v_timer.state <> 'running' or (p_kind = 'plus5' and v_finished_at is not null) then
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'timer_id', p_timer);
  end if;
  select s.state into v_state from public.cook_session s where s.id = p_session;
  if v_timer.kind = 'step' and v_state not in ('cooking', 'paused') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  -- Le minuteur sonne sur chaque téléphone : un « + 5 min » d'une autre personne dans les 10 secondes d'un
  -- rallongement est le même, pas un second.
  if p_kind = 'plus5' and exists (select 1 from public.cook_gesture g
                                   where g.session_id = p_session and g.kind = 'plus5'
                                     and g.target_id = p_timer::text and g.person_id is distinct from p_by
                                     and g.result ->> 'outcome' = 'applied'
                                     and g.at > p_at - interval '10 seconds'
                                     and g.at < p_at + interval '10 seconds') then
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'timer_id', p_timer,
                              'ends_at', v_timer.ends_at);
  end if;

  if p_kind = 'plus5' then
    update public.cook_timer t
       set generation = t.generation + 1, ends_at = greatest(t.ends_at, p_at) + interval '5 minutes'
     where t.id = p_timer
    returning t.ends_at into v_timer.ends_at;
    if v_timer.kind = 'step' then
      perform private.cuisiner_rallonge(p_session, v_timer.step_id);
    end if;
  else
    v_finished_at := coalesce(v_finished_at, p_at);
    update public.cook_timer t set state = 'done', done_at = v_finished_at where t.id = p_timer;
    if v_timer.kind = 'step' then
      update public.cook_step_state st
         set state = 'done', done_at = v_finished_at, done_by = p_by
       where st.session_id = p_session and st.step_id = v_timer.step_id and st.state = 'todo';
      -- Le geste de sortie n'est fait avec elle que si rien d'autre ne le retient.
      update public.cook_step_state x
         set state = 'done', done_at = v_finished_at, done_by = p_by
       where x.session_id = p_session
         and x.state = 'todo'
         and x.label_code in ('exit_take_out', 'exit_turn_off')
         and v_timer.step_id = any (x.depends_on)
         and not exists (
           select 1 from unnest(x.depends_on) d (step_id)
            where d.step_id not in (select f.step_id from private.cuisiner_etapes_finies(p_session, p_at) f));
      perform private.cuisiner_demarre_les_minuteurs(p_session, p_at, p_by);
    end if;
  end if;

  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + case when v_timer.kind = 'step' then 1 else 0 end,
         last_gesture_at = p_at,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  if p_kind = 'plus5' then
    return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'timer_id', p_timer, 'ends_at', v_timer.ends_at);
  end if;
  if v_timer.kind = 'step' then
    v_ended := private.cuisiner_finit_la_cuisson(p_session, p_at);
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'timer_id', p_timer, 'step_id', v_timer.step_id,
                            'done_at', v_finished_at)
         || case when v_ended is not null then jsonb_build_object('finished', v_ended) else '{}' end;
end $$;

revoke all on function private.cuisiner_est_en_cuisine(uuid, int, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
