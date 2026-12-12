-- ═══════════════════════════════════════════════════════════════════════════
-- 0336 · LA CUISINE EN COURS : LES TABLES (plan Cuisiner, voie session, S8a ; M-S3a de l'amendement T1 ; spec § 11)
--
-- Quatre tables, créées avant les fonctions de S7 à S12 qui les écriront :
--  - `cook_step_state` : les étapes du plan, COPIÉES à « C'est parti » (texte, durée) : corriger une recette ensuite ne
--    change pas une cuisine commencée. Une étape fusionnée porte ses recettes et ses étapes d'origine (A11). La carte
--    en cours d'un cuisinier se dérive de ces lignes, elle n'est pas stockée. `cook_index` est le rang du cuisinier,
--    nul pour une étape « sans toi », qui ne retient personne ; `done_by` est la personne qui a dit « Fait ».
--  - `cook_pause` : les intervalles de pause, une seule ouverte par session ; les mesures de durée les retirent.
--  - `cook_timer` : un minuteur d'étape, ou à la demande (sans étape). Un seul minuteur qui tourne par étape : un
--    minuteur annulé ou fini laisse l'étape en lancer un autre (« Annuler », « Raté, refaire »).
--  - `cook_gesture` : les gestes rejouables, une clé par session ; la personne d'origine seule peut les rejouer.
-- Le foyer lit sa cuisine ; aucun rôle de l'appli n'y écrit : les fonctions `security definer` écriront.
-- Les personnes (`done_by`, `created_by`, `person_id`) passent à nul quand leur compte est effacé : les lignes sont au
-- foyer et l'effacement n'est jamais bloqué (A26).
--
-- Écarts au plan, repris des amendements qui priment ou du modèle du plan :
--  - `cook_step_state.recipe_id` devient `recipe_ids uuid[]` (A11 : une étape fusionnée a plusieurs recettes).
--  - `cook_step_state.timer_started_by_gesture` est la clé du geste (`uuid`, comme `cook_gesture.key`), pas un texte.
--  - `cook_timer.label_code` s'ajoute : la cuisine et le minuteur à la demande le rendent.
--  - `public.export_my_data()` gagne les quatre tables : la cuisine est une donnée du foyer.
--
-- COMPATIBLE avec l'appli en ligne : des tables neuves que rien n'appelle encore, quatre clés de plus dans l'export ;
-- aucune table existante ne change.
-- RETOUR ARRIÈRE : `drop table public.cook_gesture, public.cook_timer, public.cook_pause, public.cook_step_state;`
-- (la cuisine en cours part avec), puis `create or replace public.export_my_data()` avec sa définition d'avant cette
-- migration, sans le dernier objet.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.cook_step_state (
  session_id               uuid not null references public.cook_session (id) on delete cascade,
  step_id                  text not null,
  recipe_ids               uuid[] not null check (cardinality(recipe_ids) >= 1),
  origin_step_ids          text[] not null check (cardinality(origin_step_ids) >= 1),
  rank                     int not null,
  label_code               text,
  text                     text,
  nature                   text not null check (nature in ('hands', 'watch', 'alone')),
  duration_min             int not null check (duration_min > 0),
  appliance                text,
  temperature              int,
  depends_on               text[] not null default '{}',
  cook_index               int,
  state                    text not null default 'todo' check (state in ('todo', 'done', 'skipped', 'dropped')),
  done_at                  timestamptz,
  done_by                  uuid references public.user_profile (id) on delete set null,
  timer_started_by_gesture uuid,
  primary key (session_id, step_id),
  check (label_code is not null or text is not null),
  check ((state = 'done') = (done_at is not null))
);

create table public.cook_pause (
  session_id uuid not null references public.cook_session (id) on delete cascade,
  from_at    timestamptz not null,
  to_at      timestamptz check (to_at >= from_at),
  primary key (session_id, from_at)
);
create unique index cook_pause_une_ouverte on public.cook_pause (session_id) where to_at is null;

create table public.cook_timer (
  id         uuid primary key default gen_random_uuid(),
  session_id uuid not null references public.cook_session (id) on delete cascade,
  step_id    text,
  kind       text not null check (kind in ('step', 'custom')),
  label_code text,
  minutes    int not null check (minutes > 0),
  started_at timestamptz not null,
  ends_at    timestamptz not null,
  generation int not null default 1 check (generation >= 1),
  state      text not null default 'running' check (state in ('running', 'done', 'cancelled')),
  done_at    timestamptz,
  appliance  text,
  recipe_ids uuid[] not null default '{}',
  created_by uuid references public.user_profile (id) on delete set null,
  foreign key (session_id, step_id) references public.cook_step_state (session_id, step_id) on delete cascade,
  check ((kind = 'step') = (step_id is not null)),
  check (ends_at >= started_at),
  check ((state = 'done') = (done_at is not null))
);
create unique index cook_timer_un_par_etape on public.cook_timer (session_id, step_id) where state = 'running';
create index cook_timer_par_session on public.cook_timer (session_id, ends_at);

create table public.cook_gesture (
  session_id uuid not null references public.cook_session (id) on delete cascade,
  key        uuid not null,
  person_id  uuid references public.user_profile (id) on delete set null,
  kind       text not null check (kind in ('done', 'out', 'plus5', 'skip', 'pause')),
  target_id  text check (kind = 'pause' or target_id is not null),
  at         timestamptz not null,
  offline    boolean not null default false,
  result     jsonb not null,
  created_at timestamptz not null default now(),
  primary key (session_id, key)
);

-- ── Les droits ──────────────────────────────────────────────────────────────
alter table public.cook_step_state enable row level security;
alter table public.cook_step_state force row level security;
alter table public.cook_pause enable row level security;
alter table public.cook_pause force row level security;
alter table public.cook_timer enable row level security;
alter table public.cook_timer force row level security;
alter table public.cook_gesture enable row level security;
alter table public.cook_gesture force row level security;

create policy cook_step_state_lecture on public.cook_step_state for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));
create policy cook_pause_lecture on public.cook_pause for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));
create policy cook_timer_lecture on public.cook_timer for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));
create policy cook_gesture_lecture on public.cook_gesture for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));

revoke all on table public.cook_step_state, public.cook_pause, public.cook_timer, public.cook_gesture
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.cook_step_state, public.cook_pause, public.cook_timer, public.cook_gesture
  to authenticated;

-- ── L'export ────────────────────────────────────────────────────────────────
-- Un objet de plus, joint par `||` : un appel de fonction prend au plus 100 arguments.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'  ) || jsonb_build_object(\n'
    || E'    \'cook_step_states\', (select coalesce(jsonb_agg(to_jsonb(e)), \'[]\'::jsonb)\n'
    || E'      from public.cook_step_state e join public.cook_session s on s.id = e.session_id, hh\n'
    || E'      where s.household_id = hh.id),\n'
    || E'    \'cook_pauses\', (select coalesce(jsonb_agg(to_jsonb(p)), \'[]\'::jsonb)\n'
    || E'      from public.cook_pause p join public.cook_session s on s.id = p.session_id, hh\n'
    || E'      where s.household_id = hh.id),\n'
    || E'    \'cook_timers\', (select coalesce(jsonb_agg(to_jsonb(t)), \'[]\'::jsonb)\n'
    || E'      from public.cook_timer t join public.cook_session s on s.id = t.session_id, hh\n'
    || E'      where s.household_id = hh.id),\n'
    || E'    \'cook_gestures\', (select coalesce(jsonb_agg(to_jsonb(g)), \'[]\'::jsonb)\n'
    || E'      from public.cook_gesture g join public.cook_session s on s.id = g.session_id, hh\n'
    || E'      where s.household_id = hh.id)\n';
begin
  if v_corps not like '%cook_gestures%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%cook_gestures%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
