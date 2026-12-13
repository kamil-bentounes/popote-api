-- ═══════════════════════════════════════════════════════════════════════════
-- 0404 · ALLONGER UNE CUISSON, LE POUCE DE LA FIN (plan Cuisiner, voie session, S12c ; spec § 11.6, § 4.5 ;
--        critère 30)
--
--  - `public.cook_extension` : ce qu'une session a rallongé une étape de recette, en minutes ramenées aux parts
--    écrites (la règle de l'étape, comme une mesure de 0398). Chaque « + 5 min » sur le minuteur d'une étape y
--    ajoute ses 5 minutes, dans `private.cuisiner_geste_de_minuteur`, en ligne comme hors ligne.
--  - `public.cook_extension_decision` : le dernier « Oui » ou « Non » du foyer à une proposition, par étape.
--  - `private.cuisiner_propositions_de_duree(p_session)` : les étapes rallongées par la session dont les trois
--    dernières sessions finies du foyer qui les ont faites, jusqu'à elle et depuis la dernière décision, ont
--    toutes été rallongées ; la nouvelle durée est celle du foyer (ou l'écrite) plus la plus petite de ces
--    rallonges, arrondie, d'une minute au moins. `private.cuisiner_bilan` les rend (`proposals`), donc chaque
--    `finished`.
--  - `public.cuisiner_decide_d_une_duree(p_session, p_recipe, p_rank, p_accept)` : « Oui » écrit la durée du
--    foyer (`said`), « Non » ne l'écrit pas ; les deux mémorisent la décision, et seules les sessions finies
--    après elle comptent pour la proposition suivante : un « Non » attend trois nouvelles sessions.
--  - `public.cuisiner_donne_un_pouce(p_session, p_recipe, p_kind, p_reason)` : levé, « On aime » ; baissé
--    `never`, « Plus jamais » ; baissé `not_now` n'écrit rien. La préférence de `cuisiner_prefere_une_recette`
--    (0261), versionnée de même.
--  - L'export emporte les rallonges et les décisions.
--
-- Choix pris seuls, écrits :
--  - « + 5 min » compte 5 minutes, même appuyé quand le minuteur a déjà sonné ou suivi d'un « Sorti » rapide :
--    l'écart réel n'est pas connu (le minuteur ne garde que sa dernière fin). La proposition prend la plus petite
--    rallonge des trois sessions : elle n'allonge jamais plus que ce que le foyer a demandé à chaque fois.
--  - Une étape fusionnée (plusieurs étapes d'origine) ou d'une recette sans parts écrites n'est pas rallongée,
--    comme elle n'est pas mesurée (0398).
--  - Une session compte si l'étape y a été faite (`done`) et que la session a fini (`ended_at`) ; une session
--    arrêtée qui l'a faite compte aussi. La proposition non répondue revient au bilan suivant.
--  - Le pouce et la décision se donnent sur une session finie (`to_store` ou `stored`), pour une recette ou une
--    étape de son menu ; une décision déjà prise après la fin de la session rend `already_done` avec elle.
--
-- VERROUS (A4) : la décision et le pouce prennent le foyer (`public.verrou_du_foyer`), puis la ligne de la
-- session (la décision), puis leurs lignes. La rallonge s'écrit sous les verrous du geste (0392 : la session, ses
-- étapes, le minuteur) ; la proposition se lit sans verrou.
--
-- COMPATIBLE avec l'appli en ligne : des tables et des fonctions neuves ; le geste garde sa réponse ; le bilan
-- gagne une clé (`proposals`) que l'API en ligne ignore (`Sortie` ignore les clés inconnues de la base).
-- RETOUR ARRIÈRE : recréer `private.cuisiner_geste_de_minuteur` (0392), `private.cuisiner_bilan` (0399) et
--   `public.export_my_data()` d'avant cette migration ; puis `drop function public.cuisiner_donne_un_pouce(uuid, uuid,
--   text, text), public.cuisiner_decide_d_une_duree(uuid, uuid, int, boolean),
--   private.cuisiner_propositions_de_duree(uuid), private.cuisiner_duree_du_foyer(uuid, uuid),
--   private.cuisiner_rallonge(uuid, text);` ;
--   `drop table public.cook_extension_decision, public.cook_extension;` (les rallonges et les décisions partent ;
--   les durées dites restent dans `household_step_duration`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.cook_extension (
  session_id     uuid not null references public.cook_session (id) on delete cascade,
  household_id   uuid not null references public.household (id) on delete cascade,
  recipe_step_id uuid not null references public.recipe_step (id) on delete cascade,
  minutes        numeric not null check (minutes > 0),
  primary key (session_id, recipe_step_id)
);
create index cook_extension_par_etape on public.cook_extension (recipe_step_id);
create index cook_extension_par_foyer on public.cook_extension (household_id);

create table public.cook_extension_decision (
  household_id   uuid not null references public.household (id) on delete cascade,
  recipe_step_id uuid not null references public.recipe_step (id) on delete cascade,
  accepted       boolean not null,
  decided_by     uuid references public.user_profile (id) on delete set null,
  decided_at     timestamptz not null,
  primary key (household_id, recipe_step_id)
);
create index cook_extension_decision_par_etape on public.cook_extension_decision (recipe_step_id);

-- ── Les droits ──────────────────────────────────────────────────────────────
alter table public.cook_extension enable row level security;
alter table public.cook_extension force row level security;
alter table public.cook_extension_decision enable row level security;
alter table public.cook_extension_decision force row level security;

create policy cook_extension_lecture on public.cook_extension for select to authenticated
  using (household_id = (select public.current_household()));
create policy cook_extension_decision_lecture on public.cook_extension_decision for select to authenticated
  using (household_id = (select public.current_household()));

revoke all on table public.cook_extension, public.cook_extension_decision
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.cook_extension, public.cook_extension_decision to authenticated;

-- ── La rallonge ─────────────────────────────────────────────────────────────
create function private.cuisiner_rallonge(p_session uuid, p_step text) returns void
language sql set search_path = '' as $$
  insert into public.cook_extension as e (session_id, household_id, recipe_step_id, minutes)
  select st.session_id, s.household_id, rs.id,
         5 / private.cuisiner_multiplicateur(rule.name, m.servings::numeric / r.yield_servings)
    from public.cook_step_state st
    join public.cook_session s on s.id = st.session_id
    join public.recipe_step rs on rs.recipe_id = any (st.recipe_ids)
                              and rs.recipe_id::text || ':' || rs.ordinal = st.origin_step_ids[1]
    join public.recipe r on r.id = rs.recipe_id
    join public.cook_session_recipe m on m.session_id = st.session_id and m.recipe_id = rs.recipe_id
   cross join lateral (
     select coalesce(rs.scale_rule, case st.nature when 'hands' then 'linear' when 'watch' then 'sqrt' end) as name
   ) rule
   where st.session_id = p_session and st.step_id = p_step
     and cardinality(st.origin_step_ids) = 1
     and r.yield_servings is not null
  on conflict (session_id, recipe_step_id) do update set minutes = e.minutes + excluded.minutes
$$;

-- Le corps de 0392, plus la rallonge d'un « + 5 min » sur le minuteur d'une étape.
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

-- ── La proposition ──────────────────────────────────────────────────────────
create function private.cuisiner_propositions_de_duree(p_session uuid) returns jsonb
language sql stable set search_path = '' as $$
  select coalesce(jsonb_agg(jsonb_build_object('recipe_id', rs.recipe_id, 'step_rank', rs.ordinal,
                                               'new_minutes', proposal.new_minutes)
                            order by menu.position, rs.ordinal), '[]'::jsonb)
    from public.cook_session s
    join public.cook_extension e on e.session_id = s.id
    join public.recipe_step rs on rs.id = e.recipe_step_id
    join public.cook_session_recipe menu on menu.session_id = s.id and menu.recipe_id = rs.recipe_id
    left join public.cook_extension_decision decision
      on decision.household_id = s.household_id and decision.recipe_step_id = rs.id
    left join public.household_step_duration said
      on said.household_id = s.household_id and said.recipe_step_id = rs.id
   cross join lateral (
     select count(*) as sessions, count(extension.session_id) as extended, min(extension.minutes) as least_minutes
       from (
         select past.id
           from public.cook_session past
          where past.household_id = s.household_id
            and past.ended_at <= s.ended_at
            and past.ended_at > coalesce(decision.decided_at, '-infinity')
            and exists (
              select 1 from public.cook_step_state st
               where st.session_id = past.id and st.state = 'done'
                 and cardinality(st.origin_step_ids) = 1
                 and rs.recipe_id = any (st.recipe_ids)
                 and st.origin_step_ids[1] = rs.recipe_id::text || ':' || rs.ordinal)
          order by past.ended_at desc, past.id
          limit 3
       ) recent
       left join public.cook_extension extension
         on extension.session_id = recent.id and extension.recipe_step_id = rs.id
   ) run
   cross join lateral (
     select (coalesce(said.minutes, rs.duration_min) + greatest(1, round(run.least_minutes)))::int as new_minutes
   ) proposal
   where s.id = p_session
     and s.ended_at is not null
     and run.sessions = 3 and run.extended = 3
     and proposal.new_minutes is not null
$$;

create or replace function private.cuisiner_bilan(p_session uuid) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('real_min', cooking.real_min, 'planned_min', launched.finish_min,
                            'delta_min', cooking.real_min - launched.finish_min,
                            'proposals', private.cuisiner_propositions_de_duree(s.id))
    from public.cook_session s
   cross join lateral (
     select p.finish_min from public.cook_plan p
      where p.session_id = s.id and p.origin_at is not null
      order by p.origin_at
      limit 1
   ) launched
   cross join lateral (
     select round(extract(epoch from s.ended_at - s.started_at - coalesce(sum(
              greatest(least(coalesce(pause.to_at, s.ended_at), s.ended_at) - greatest(pause.from_at, s.started_at),
                       interval '0')), interval '0')) / 60)::int as real_min
       from public.cook_pause pause
      where pause.session_id = s.id
   ) cooking
   where s.id = p_session and s.state in ('to_store', 'stored');
$$;

-- ── « Oui », « Non » ────────────────────────────────────────────────────────
-- La durée que le prochain plan lira pour l'étape : celle du foyer, ou l'écrite.
create function private.cuisiner_duree_du_foyer(p_household uuid, p_step uuid) returns int
language sql stable set search_path = '' as $$
  select coalesce(d.minutes, round(rs.duration_min)::int)
    from public.recipe_step rs
    left join public.household_step_duration d on d.household_id = p_household and d.recipe_step_id = rs.id
   where rs.id = p_step
$$;

create function public.cuisiner_decide_d_une_duree(p_session uuid, p_recipe uuid, p_rank int, p_accept boolean)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_session public.cook_session;
  v_step public.recipe_step;
  v_decision public.cook_extension_decision;
  v_new_minutes int;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_recipe is null or p_rank is null or p_accept is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_household);
  select * into v_session from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.state not in ('to_store', 'stored') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  select * into v_step from public.recipe_step rs where rs.recipe_id = p_recipe and rs.ordinal = p_rank;

  select * into v_decision from public.cook_extension_decision d
   where d.household_id = v_household and d.recipe_step_id = v_step.id;
  if v_decision.decided_at >= v_session.ended_at then
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'recipe_id', p_recipe, 'step_rank', p_rank,
                              'accepted', v_decision.accepted,
                              'minutes', private.cuisiner_duree_du_foyer(v_household, v_step.id));
  end if;
  select (proposal ->> 'new_minutes')::int into v_new_minutes
    from jsonb_array_elements(private.cuisiner_propositions_de_duree(p_session)) proposal
   where proposal ->> 'recipe_id' = p_recipe::text and (proposal ->> 'step_rank')::int = p_rank;
  if v_new_minutes is null then
    return jsonb_build_object('status', 'proposition_introuvable');
  end if;

  insert into public.cook_extension_decision as d (household_id, recipe_step_id, accepted, decided_by, decided_at)
  values (v_household, v_step.id, p_accept, v_person, greatest(public.maintenant(), v_session.ended_at))
  on conflict (household_id, recipe_step_id) do update
     set accepted = excluded.accepted, decided_by = excluded.decided_by, decided_at = excluded.decided_at;
  if p_accept then
    insert into public.household_step_duration as d
      (household_id, recipe_step_id, minutes, origin, learned_from, updated_at)
    values (v_household, v_step.id, v_new_minutes, 'said', null, public.maintenant())
    on conflict (household_id, recipe_step_id) do update
       set minutes = excluded.minutes, origin = excluded.origin, learned_from = excluded.learned_from,
           updated_at = excluded.updated_at;
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'recipe_id', p_recipe, 'step_rank', p_rank,
                            'accepted', p_accept, 'minutes', private.cuisiner_duree_du_foyer(v_household, v_step.id));
end $$;

-- ── Le pouce ────────────────────────────────────────────────────────────────
create function public.cuisiner_donne_un_pouce(p_session uuid, p_recipe uuid, p_kind text, p_reason text)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_state text;
  v_preference text;
  v_wanted text;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_recipe is null
     or not coalesce(p_kind = 'up' and p_reason is null or p_kind = 'down' and p_reason in ('never', 'not_now'),
                     false) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_household);
  select s.state into v_state from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state not in ('to_store', 'stored') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  perform 1 from public.cook_session_recipe m where m.session_id = p_session and m.recipe_id = p_recipe;
  if not found then
    return jsonb_build_object('status', 'recette_introuvable');
  end if;

  select p.kind into v_preference from public.recipe_preference p
   where p.household_id = v_household and p.recipe_id = p_recipe
     for update;
  v_wanted := case when p_kind = 'up' then 'like' when p_reason = 'never' then 'never' end;
  if v_wanted is not null and v_wanted is distinct from v_preference then
    insert into public.recipe_preference as p (household_id, recipe_id, kind, version, set_by, set_at)
    values (v_household, p_recipe, v_wanted, 1, v_person, public.maintenant())
    on conflict (household_id, recipe_id) do update
      set kind = excluded.kind, version = p.version + 1, set_by = excluded.set_by, set_at = excluded.set_at;
    v_preference := v_wanted;
  end if;
  return jsonb_build_object('status', 'ok', 'recipe_id', p_recipe, 'preference', v_preference);
end $$;

revoke all on function private.cuisiner_rallonge(uuid, text),
                       private.cuisiner_geste_de_minuteur(uuid, text, uuid, uuid, timestamptz),
                       private.cuisiner_propositions_de_duree(uuid),
                       private.cuisiner_bilan(uuid),
                       private.cuisiner_duree_du_foyer(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.cuisiner_decide_d_une_duree(uuid, uuid, int, boolean),
                       public.cuisiner_donne_un_pouce(uuid, uuid, text, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_decide_d_une_duree(uuid, uuid, int, boolean),
                          public.cuisiner_donne_un_pouce(uuid, uuid, text, text)
  to authenticated;

-- ── L'export ────────────────────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'  ) || jsonb_build_object(\n'
    || E'    \'cook_extensions\', (select coalesce(jsonb_agg(to_jsonb(x)), \'[]\'::jsonb)\n'
    || E'      from public.cook_extension x, hh where x.household_id = hh.id),\n'
    || E'    \'cook_extension_decisions\', (select coalesce(jsonb_agg(to_jsonb(d)), \'[]\'::jsonb)\n'
    || E'      from public.cook_extension_decision d, hh where d.household_id = hh.id)\n';
begin
  if v_corps not like '%cook_extension_decisions%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%cook_extension_decisions%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
