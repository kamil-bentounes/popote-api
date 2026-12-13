-- ═══════════════════════════════════════════════════════════════════════════
-- 0398 · CE QUE LES SESSIONS APPRENNENT DES DURÉES (plan Cuisiner, voie session, S12b ; spec § 4.5 ; A25)
--
--  - `public.cook_duration_sample` : une mesure par « Fait » d'une étape de recette à tes gestes ou à surveiller,
--    du moment où la carte est donnée au « Fait », sans les pauses, avec le facteur de la session et la règle de
--    l'étape. Une mesure prise hors ligne est gardée (`offline`) mais n'entre pas dans la médiane.
--  - `public.household_step_duration` : la durée du foyer pour une étape de recette (`recipe_step.id`), apprise ou
--    dite, sans toucher à la recette écrite. Le plan la lit à la place de la durée écrite.
--  - `private.cuisiner_duree_apprise(p_household, p_step)` : la médiane des mesures retenues (sous le quart ou
--    au-delà du quadruple du prévu, écartée), chacune ramenée aux parts écrites par son propre facteur ; rien sous
--    trois mesures retenues. Le calcul de `domain/recipes/durations.learned_duration`, en `numeric`.
--  - `private.cuisiner_apprend(p_household, p_step)` : pose ou retire la durée apprise ; une durée dite reste.
--  - `private.cuisiner_fait` prend `p_offline` ; le geste hors ligne le passe. Revenir sur un « Fait » (annuler,
--    « Raté » refaire) oublie sa mesure, par un déclencheur sur `cook_step_state`.
--  - `public.cuisiner_entrees_de_la_session` rend, pour chaque étape, `household_minutes`.
--  - L'export emporte les mesures et les durées du foyer.
--
-- Choix pris seuls, écrits :
--  - Une étape fusionnée (plusieurs étapes d'origine) ou ajoutée par le plan n'est pas mesurée : son temps n'est
--    celui d'aucune étape écrite.
--  - Une étape dont la règle est « fixe », écrite ou par sa nature (« sans toi »), ne s'apprend jamais.
--  - La remise à zéro des mesures d'une étape éditée revient à R9 ; une étape supprimée emporte les siennes.
--
-- VERROUS (A4) : les mesures et la durée apprise d'un foyer ne s'écrivent que sous la ligne de sa session active
-- (une seule par foyer, `cook_session_une_active`), prise par « Fait », « Annuler » et « Raté » : aucun autre verrou.
--
-- COMPATIBLE avec l'appli en ligne : des tables neuves, une clé de plus dans les entrées du plan, que le calcul en
-- ligne ignore, et `cuisiner_fait` qui garde ses appels à cinq arguments.
-- RETOUR ARRIÈRE : `drop trigger cook_step_state_oublie_la_mesure on public.cook_step_state;`
--   `drop function private.cuisiner_oublie_la_mesure(), private.cuisiner_mesure(uuid, text, timestamptz,
--   timestamptz, boolean), private.cuisiner_apprend(uuid, uuid), private.cuisiner_duree_apprise(uuid, uuid),
--   private.cuisiner_multiplicateur(text, numeric);` ; recréer `private.cuisiner_fait` (0390) après
--   `drop function private.cuisiner_fait(uuid, int, text, uuid, timestamptz, boolean)`, puis
--   `public.cuisiner_geste_hors_ligne` (0394), `public.cuisiner_entrees_de_la_session` (0341) et
--   `public.export_my_data()` d'avant cette migration ; enfin
--   `drop table public.household_step_duration, public.cook_duration_sample;` (ce qui a été appris part avec).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.cook_duration_sample (
  session_id     uuid not null references public.cook_session (id) on delete cascade,
  step_id        text not null,
  household_id   uuid not null references public.household (id) on delete cascade,
  recipe_step_id uuid not null references public.recipe_step (id) on delete cascade,
  factor         numeric not null check (factor > 0),
  scale_rule     text not null check (scale_rule in ('linear', 'sqrt')),
  minutes        numeric not null check (minutes >= 0),
  offline        boolean not null,
  created_at     timestamptz not null default now(),
  primary key (session_id, step_id)
);
create index cook_duration_sample_par_etape on public.cook_duration_sample (household_id, recipe_step_id);
create index cook_duration_sample_par_etape_ecrite on public.cook_duration_sample (recipe_step_id);

create table public.household_step_duration (
  household_id   uuid not null references public.household (id) on delete cascade,
  recipe_step_id uuid not null references public.recipe_step (id) on delete cascade,
  minutes        int not null check (minutes > 0),
  origin         text not null check (origin in ('learned', 'said')),
  learned_from   int check (learned_from >= 3),
  updated_at     timestamptz not null,
  primary key (household_id, recipe_step_id),
  check ((origin = 'learned') = (learned_from is not null))
);
create index household_step_duration_par_etape on public.household_step_duration (recipe_step_id);

-- ── Les droits ──────────────────────────────────────────────────────────────
alter table public.cook_duration_sample enable row level security;
alter table public.cook_duration_sample force row level security;
alter table public.household_step_duration enable row level security;
alter table public.household_step_duration force row level security;

create policy cook_duration_sample_lecture on public.cook_duration_sample for select to authenticated
  using (household_id = (select public.current_household()));
create policy household_step_duration_lecture on public.household_step_duration for select to authenticated
  using (household_id = (select public.current_household()));

revoke all on table public.cook_duration_sample, public.household_step_duration
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.cook_duration_sample, public.household_step_duration to authenticated;

-- ── La médiane ──────────────────────────────────────────────────────────────
create function private.cuisiner_multiplicateur(p_rule text, p_factor numeric) returns numeric
language sql immutable set search_path = '' as $$
  select case p_rule
           when 'linear' then least(greatest(p_factor, 0.5), 3)
           when 'sqrt' then least(greatest(pg_catalog.sqrt(p_factor), 0.75), 2)
           else 1
         end
$$;

-- La médiane en `numeric`, arrondie au plus proche, demi vers le haut : `percentile_cont` passe par le flottant.
create function private.cuisiner_duree_apprise(p_household uuid, p_step uuid)
returns table (minutes int, learned_from int)
language sql stable set search_path = '' as $$
  with kept as (
    select brought_back,
           row_number() over (order by brought_back) as position,
           count(*) over () as total
      from (select m.minutes / private.cuisiner_multiplicateur(m.scale_rule, m.factor) as brought_back
              from public.cook_duration_sample m
             where m.household_id = p_household and m.recipe_step_id = p_step and not m.offline) sample
      join public.recipe_step rs on rs.id = p_step
     where brought_back between rs.duration_min / 4 and rs.duration_min * 4
  )
  select greatest(1, round(avg(brought_back)))::int, max(total)::int
    from kept
   where position in ((total + 1) / 2, (total + 2) / 2)
  having max(total) >= 3
$$;

create function private.cuisiner_apprend(p_household uuid, p_step uuid) returns void
language plpgsql set search_path = '' as $$
declare
  v_minutes int;
  v_learned_from int;
begin
  select a.minutes, a.learned_from into v_minutes, v_learned_from
    from private.cuisiner_duree_apprise(p_household, p_step) a;
  if v_minutes is null then
    delete from public.household_step_duration d
     where d.household_id = p_household and d.recipe_step_id = p_step and d.origin = 'learned';
    return;
  end if;
  insert into public.household_step_duration as d
    (household_id, recipe_step_id, minutes, origin, learned_from, updated_at)
  values (p_household, p_step, v_minutes, 'learned', v_learned_from, public.maintenant())
  on conflict (household_id, recipe_step_id) do update
     set minutes = excluded.minutes, learned_from = excluded.learned_from, updated_at = excluded.updated_at
   where d.origin = 'learned';
end $$;

-- ── La mesure ───────────────────────────────────────────────────────────────
create function private.cuisiner_mesure(p_session uuid, p_step text, p_given_at timestamptz, p_at timestamptz,
                                        p_offline boolean)
returns void
language plpgsql set search_path = '' as $$
declare
  v_household uuid;
  v_recipe_step uuid;
begin
  insert into public.cook_duration_sample
    (session_id, step_id, household_id, recipe_step_id, factor, scale_rule, minutes, offline)
  select st.session_id, st.step_id, s.household_id, rs.id, m.servings::numeric / r.yield_servings, rule.name,
         greatest(0, extract(epoch from p_at - p_given_at) - coalesce((
           select sum(extract(epoch from least(coalesce(pause.to_at, p_at), p_at) - greatest(pause.from_at, p_given_at)))
             from public.cook_pause pause
            where pause.session_id = st.session_id and pause.from_at < p_at
              and coalesce(pause.to_at, p_at) > p_given_at), 0)) / 60,
         p_offline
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
     and rule.name in ('linear', 'sqrt')
     and r.yield_servings is not null
  returning household_id, recipe_step_id into v_household, v_recipe_step;
  if v_recipe_step is not null then
    perform private.cuisiner_apprend(v_household, v_recipe_step);
  end if;
end $$;

create function private.cuisiner_oublie_la_mesure() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_household uuid;
  v_recipe_step uuid;
begin
  delete from public.cook_duration_sample m
   where m.session_id = new.session_id and m.step_id = new.step_id
  returning m.household_id, m.recipe_step_id into v_household, v_recipe_step;
  if v_recipe_step is not null then
    perform private.cuisiner_apprend(v_household, v_recipe_step);
  end if;
  return null;
end $$;

create trigger cook_step_state_oublie_la_mesure
  after update of state on public.cook_step_state
  for each row when (old.state = 'done' and new.state <> 'done')
  execute function private.cuisiner_oublie_la_mesure();

revoke all on function private.cuisiner_multiplicateur(text, numeric),
                       private.cuisiner_duree_apprise(uuid, uuid),
                       private.cuisiner_apprend(uuid, uuid),
                       private.cuisiner_mesure(uuid, text, timestamptz, timestamptz, boolean),
                       private.cuisiner_oublie_la_mesure()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── « Fait » mesure ─────────────────────────────────────────────────────────
drop function private.cuisiner_fait(uuid, int, text, uuid, timestamptz);

create function private.cuisiner_fait(p_session uuid, p_cook int, p_step text, p_by uuid, p_at timestamptz,
                                      p_offline boolean default false)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_owner int;
  v_given_at timestamptz;
  v_finished jsonb;
begin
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

revoke all on function private.cuisiner_fait(uuid, int, text, uuid, timestamptz, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.cuisiner_geste_hors_ligne(p_person uuid, p_session uuid, p_key uuid, p_kind text,
                                                             p_target text, p_cook uuid, p_at timestamptz)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_now constant timestamptz := public.maintenant();
  v_household uuid;
  v_session public.cook_session;
  v_rank int;
  v_floor timestamptz;
  v_result jsonb;
begin
  if p_person is null or p_session is null or p_key is null or p_at is null
     or p_kind is null or p_kind not in ('done', 'skip', 'out', 'plus5', 'pause')
     or (p_kind = 'pause') <> (p_target is null)
     or (p_cook is not null and p_kind not in ('done', 'skip'))
     or (p_kind in ('out', 'plus5')
         and p_target !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select p.household_id into v_household from public.user_profile p where p.id = p_person;
  if v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select * into v_session from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  v_result := private.cuisiner_geste_rejoue(p_session, p_key, p_person, p_kind, p_target);
  if v_result is not null then
    return v_result;
  end if;
  if p_kind in ('done', 'skip') and v_session.state <> 'cooking' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  if p_kind in ('done', 'skip') then
    v_rank := private.cuisiner_rang_du_cuisinier(p_session, p_cook, p_person);
    if v_rank is null then
      return jsonb_build_object('status', 'geste_d_un_autre_compte');
    end if;
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  -- `greatest` ignore les nuls : une borne inconnue (pas de départ, pas d'étape faite) ne borne rien.
  v_floor := v_session.started_at;
  if p_kind in ('done', 'skip') then
    v_floor := greatest(v_floor,
                        (select max(st.done_at) from public.cook_step_state st
                          where st.session_id = p_session and st.cook_index = v_rank and st.state = 'done'));
  end if;
  if p_kind = 'done' then
    v_floor := greatest(v_floor, (select c.given_at from private.cuisiner_cartes_en_cours(p_session, p_at) c
                                   where c.cook_index = v_rank and c.step_id = p_target));
  elsif p_kind in ('out', 'plus5') then
    v_floor := greatest(v_floor, (select t.started_at from public.cook_timer t
                                   where t.id = p_target::uuid and t.session_id = p_session));
  elsif p_kind = 'pause' then
    v_floor := greatest(v_floor, (select max(pause.to_at) from public.cook_pause pause
                                   where pause.session_id = p_session));
  end if;
  if p_at > v_now + interval '2 seconds' or p_at < v_now - interval '12 hours' or p_at < v_floor then
    return jsonb_build_object('status', 'geste_hors_bornes');
  end if;

  v_result := case p_kind
    when 'done' then private.cuisiner_fait(p_session, v_rank, p_target, p_person, p_at, p_offline => true)
    when 'skip' then private.cuisiner_passe(p_session, v_rank, p_target, p_at)
    when 'pause' then private.cuisiner_met_en_pause(p_session, p_at)
    else private.cuisiner_geste_de_minuteur(p_session, p_kind, p_target::uuid, p_person, p_at)
  end;
  if v_result ->> 'status' = 'ok' then
    insert into public.cook_gesture (session_id, key, person_id, kind, target_id, at, offline, result)
    values (p_session, p_key, p_person, p_kind, p_target, p_at, true, v_result);
    update public.cook_session s
       set last_gesture_at = greatest(v_session.last_gesture_at, p_at)
     where s.id = p_session;
  end if;
  return v_result;
end $$;

-- ── Le plan lit la durée du foyer ───────────────────────────────────────────
create or replace function public.cuisiner_entrees_de_la_session(p_session uuid) returns jsonb
language sql stable security invoker set search_path = '' as $$
  select jsonb_build_object(
           'session_id', s.id,
           'epoch', s.inputs_epoch,
           'menu', coalesce((
             select jsonb_agg(jsonb_build_object(
                      'recipe_id', m.recipe_id,
                      'servings', m.servings,
                      'recipe', (
                        select jsonb_build_object(
                                 'yield_servings', r.yield_servings,
                                 'steps', coalesce((
                                   select jsonb_agg(jsonb_build_object(
                                            'rank', st.ordinal,
                                            'load_type', st.load_type,
                                            'minutes', st.duration_min,
                                            'scale_rule', st.scale_rule,
                                            'appliance', st.appliance_type,
                                            'temperature', st.temperature_c,
                                            'chained', st.chained,
                                            'depends_on', coalesce((
                                              select jsonb_agg(b.ordinal order by b.ordinal)
                                                from public.recipe_step_dependency d
                                                join public.recipe_step b on b.id = d.before_id
                                                                         and b.recipe_id = st.recipe_id
                                               where d.after_id = st.id), '[]'::jsonb),
                                            'food', st.food_id,
                                            'gesture', st.verb,
                                            'cut', st.cut,
                                            'household_minutes', (
                                              select hd.minutes from public.household_step_duration hd
                                               where hd.household_id = s.household_id
                                                 and hd.recipe_step_id = st.id)) order by st.ordinal)
                                     from public.recipe_step st
                                    where st.recipe_id = r.id), '[]'::jsonb))
                          from public.recipe r
                         where r.id = m.recipe_id)) order by m.position, m.recipe_id)
               from public.cook_session_recipe m
              where m.session_id = s.id and m.dropped_at is null), '[]'::jsonb),
           'cooks', coalesce((
             select jsonb_agg(c.rank order by c.rank)
               from public.cook_session_cook c
              where c.session_id = s.id and c.present and c.departed_at is null), '[]'::jsonb),
           'appliances', coalesce((
             select jsonb_object_agg(a.appliance_code, a.places)
               from public.cook_session_appliance a
              where a.session_id = s.id and a.available), '{}'::jsonb))
    from public.cook_session s
   where s.id = p_session
$$;

-- ── L'export ────────────────────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'  ) || jsonb_build_object(\n'
    || E'    \'cook_duration_samples\', (select coalesce(jsonb_agg(to_jsonb(m)), \'[]\'::jsonb)\n'
    || E'      from public.cook_duration_sample m, hh where m.household_id = hh.id),\n'
    || E'    \'household_step_durations\', (select coalesce(jsonb_agg(to_jsonb(d)), \'[]\'::jsonb)\n'
    || E'      from public.household_step_duration d, hh where d.household_id = hh.id)\n';
begin
  if v_corps not like '%household_step_durations%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%household_step_durations%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
