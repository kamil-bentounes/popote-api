-- ═══════════════════════════════════════════════════════════════════════════
-- 0330 · LA SESSION DE CUISINE (plan Cuisiner, voie session, S4 ; spec § 4.2, K2, décision D5)
--
-- Une session réunit un menu, des parts, un équipage et des appareils, du menu jusqu'au rangement. Cinq tables :
--  - `cook_session` : l'identifiant vient du client (le rejeu relit la même ligne) ; `version` sert d'ETag ;
--    `inputs_epoch` avance à chaque changement d'une entrée du plan, par la fonction qui le fait (amendement T3).
--  - `cook_session_recipe` : `recipe_id` SANS clé étrangère, le titre est copié (A3) : l'ancienne appli supprime une
--    recette du foyer sans qu'une session l'en empêche.
--  - `cook_session_cook` : quatre au plus ; un membre du foyer de la session, ou un nom sans compte.
--  - `cook_session_appliance` : `appliance_code` SANS clé étrangère, validé par la fonction qui l'écrit.
--  - `cook_session_transition` : la machine à états, en données, comme `cycle_transition`.
-- Le foyer lit ses sessions ; aucun rôle de l'appli n'y écrit : les fonctions `security definer` écriront. Les gardes
-- sont des déclencheurs, pas des politiques, pour tenir contre ces fonctions aussi :
--  - une session naît au menu, en version 1 ; chaque modification avance `version` de un, quoi qu'elle écrive ;
--    le foyer et le jour de création ne changent pas ; un changement d'état absent de la table est refusé ;
--  - une recette n'entre que dans une session `menu`, `shopping` ou `ready` ;
--  - un cuisinier avec compte est membre du foyer de la session ; une session a quatre cuisiniers au plus, partis
--    compris ;
--  - une recette retenue et un cuisinier ne changent pas de session ; une garde qui ne lit pas la session refuse.
-- Une seule session en cuisine par foyer (`cooking`, `paused`, `to_store`) : un index unique partiel.
--
-- Écarts au plan, repris des amendements qui priment :
--  - `cook_session_cook.person_id` en `on delete set null` (A26), `departed_at`, et la contrainte devient « un compte,
--    un nom ou un départ » (T7). Le déclencheur pose lui-même le départ quand la clé étrangère efface la personne :
--    l'effacement d'un compte n'est jamais refusé, même avant que `efface_cuisiner_de` existe.
--  - `public.export_my_data()` gagne les quatre tables lisibles : la session est une donnée du foyer, l'équipage porte
--    des noms.
--
-- VERROUS : la garde des cuisiniers prend le verrou du foyer (`public.verrou_du_foyer`), celui d'un départ : le compte
-- et l'appartenance se lisent sans course. Elle ne le prend pas quand la clé étrangère efface la personne : l'action
-- tient déjà sa ligne parente et s'interbloquerait. La garde des recettes prend la ligne de session en partage : un
-- départ en cuisine en cours la fait attendre. Une fonction qui écrit ces tables prend le verrou du foyer d'abord.
--
-- COMPATIBLE avec l'appli en ligne : des tables neuves que rien n'appelle encore, quatre clés de plus dans l'export ;
-- aucune table de l'ancien monde ne change.
-- RETOUR ARRIÈRE : `drop table public.cook_session_appliance, public.cook_session_cook, public.cook_session_recipe,
-- public.cook_session, public.cook_session_transition;` (les sessions partent avec), `drop function
-- private.cuisiner_garde_la_session(), private.cuisiner_garde_une_recette_retenue(),
-- private.cuisiner_garde_un_cuisinier();`, puis `create or replace public.export_my_data()` avec sa définition
-- d'avant cette migration, sans le dernier objet.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.cook_session_transition (
  from_state text not null,
  to_state   text not null,
  primary key (from_state, to_state)
);
insert into public.cook_session_transition (from_state, to_state) values
  ('menu', 'shopping'), ('menu', 'ready'), ('menu', 'cancelled'),
  ('shopping', 'ready'), ('shopping', 'menu'), ('shopping', 'cancelled'),
  ('ready', 'shopping'), ('ready', 'cooking'), ('ready', 'cancelled'),
  ('cooking', 'paused'), ('cooking', 'to_store'), ('cooking', 'stopped'),
  ('paused', 'cooking'), ('paused', 'stopped'), ('paused', 'to_store'),
  ('to_store', 'stored');

create table public.cook_session (
  id                uuid primary key,
  household_id      uuid not null references public.household (id) on delete cascade,
  created_by        uuid references public.user_profile (id) on delete set null,
  state             text not null default 'menu'
                    check (state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store', 'stored', 'stopped',
                                     'cancelled')),
  target_servings   int not null check (target_servings between 1 and 40),
  -- « C'est pour dimanche », jour de Paris ; nul : la session porte le jour de sa création.
  day               date,
  created_on        date not null,
  version           int not null default 1,
  menu_validated_at timestamptz,
  started_at        timestamptz,
  ended_at          timestamptz,
  last_activity_at  timestamptz not null default now(),
  last_gesture_at   timestamptz,
  -- Un seul appareil en mains libres par session.
  hands_free_device uuid,
  plan_version      text,
  current_plan_id   uuid,
  dressing_version  int not null default 1,
  inputs_epoch      bigint not null default 0,
  created_at        timestamptz not null default now()
);
create unique index cook_session_une_active on public.cook_session (household_id)
  where state in ('cooking', 'paused', 'to_store');
create index cook_session_par_foyer on public.cook_session (household_id, state, created_at desc);

create table public.cook_session_recipe (
  session_id uuid not null references public.cook_session (id) on delete cascade,
  recipe_id  uuid not null,
  title_copy text,
  servings   int not null check (servings between 1 and 20),
  position   int not null,
  dropped_at timestamptz,
  primary key (session_id, recipe_id)
);

create table public.cook_session_cook (
  id           uuid primary key default gen_random_uuid(),
  session_id   uuid not null references public.cook_session (id) on delete cascade,
  person_id    uuid references public.user_profile (id) on delete set null,
  display_name text check (display_name is null or char_length(display_name) between 1 and 40),
  added_by     uuid references public.user_profile (id) on delete set null,
  rank         int not null,
  present      boolean not null default true,
  departed_at  timestamptz,
  check (person_id is not null or display_name is not null or departed_at is not null),
  unique (session_id, person_id)
);

create table public.cook_session_appliance (
  session_id     uuid not null references public.cook_session (id) on delete cascade,
  appliance_code text not null,
  places         int not null check (places between 1 and 8),
  available      boolean not null default true,
  primary key (session_id, appliance_code)
);

-- ── Les droits ──────────────────────────────────────────────────────────────
alter table public.cook_session enable row level security;
alter table public.cook_session force row level security;
alter table public.cook_session_recipe enable row level security;
alter table public.cook_session_recipe force row level security;
alter table public.cook_session_cook enable row level security;
alter table public.cook_session_cook force row level security;
alter table public.cook_session_appliance enable row level security;
alter table public.cook_session_appliance force row level security;
alter table public.cook_session_transition enable row level security;
alter table public.cook_session_transition force row level security;

create policy cook_session_lecture on public.cook_session for select to authenticated
  using (household_id = (select public.current_household()));
create policy cook_session_recipe_lecture on public.cook_session_recipe for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));
create policy cook_session_cook_lecture on public.cook_session_cook for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));
create policy cook_session_appliance_lecture on public.cook_session_appliance for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));

revoke all on table public.cook_session, public.cook_session_recipe, public.cook_session_cook,
  public.cook_session_appliance, public.cook_session_transition
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.cook_session, public.cook_session_recipe, public.cook_session_cook,
  public.cook_session_appliance to authenticated;

-- ── Les gardes ──────────────────────────────────────────────────────────────
create function private.cuisiner_garde_la_session() returns trigger
language plpgsql set search_path = '' as $$
begin
  if tg_op = 'INSERT' then
    if new.state <> 'menu' then
      raise exception 'une session naît au menu, pas en %', new.state using errcode = 'check_violation';
    end if;
    new.version := 1;
    return new;
  end if;
  if new.household_id is distinct from old.household_id or new.created_on is distinct from old.created_on then
    raise exception 'le foyer et le jour de création d''une session ne changent pas' using errcode = 'check_violation';
  end if;
  if new.state <> old.state and not exists (
       select 1 from public.cook_session_transition t where t.from_state = old.state and t.to_state = new.state) then
    raise exception 'transition de session interdite : % -> %', old.state, new.state using errcode = 'check_violation';
  end if;
  new.version := old.version + 1;
  return new;
end $$;

/* Le partage de la ligne de session attend un changement d'état en cours, puis lit l'état qu'il a posé. Une session
   illisible est refusée comme une session en cuisine : la garde ne passe jamais faute d'avoir lu. */
create function private.cuisiner_garde_une_recette_retenue() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_state text;
begin
  if tg_op = 'UPDATE' then
    raise exception 'une recette retenue ne change pas de session' using errcode = 'check_violation';
  end if;
  select s.state into v_state from public.cook_session s where s.id = new.session_id for share;
  if v_state is null or v_state not in ('menu', 'shopping', 'ready') then
    raise exception 'une recette n''entre plus dans la session' using errcode = 'check_violation';
  end if;
  return new;
end $$;

/* Le compte et l'appartenance se lisent après le verrou, chacun dans sa propre requête : elles voient ce qu'un ajout
   ou un départ concurrent vient de valider. */
create function private.cuisiner_garde_un_cuisinier() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_household uuid;
begin
  if tg_op = 'UPDATE' and new.session_id is distinct from old.session_id then
    raise exception 'un cuisinier ne change pas de session' using errcode = 'check_violation';
  end if;
  if tg_op = 'UPDATE' and new.person_id is null and old.person_id is not null then
    new.present := false;
    new.departed_at := coalesce(new.departed_at, public.maintenant());
    return new;
  end if;
  select s.household_id into v_household from public.cook_session s where s.id = new.session_id;
  if v_household is null then
    raise exception 'un cuisinier rejoint une session connue' using errcode = 'check_violation';
  end if;
  perform public.verrou_du_foyer(v_household);
  if tg_op = 'INSERT'
     and (select count(*) from public.cook_session_cook c where c.session_id = new.session_id) >= 4 then
    raise exception 'une session a quatre cuisiniers au plus' using errcode = 'check_violation';
  end if;
  if new.person_id is not null and not exists (
       select 1 from public.user_profile p where p.id = new.person_id and p.household_id = v_household) then
    raise exception 'un cuisinier avec compte est membre du foyer de la session' using errcode = 'check_violation';
  end if;
  return new;
end $$;

create trigger cook_session_garde before insert or update on public.cook_session
  for each row execute function private.cuisiner_garde_la_session();
create trigger cook_session_recipe_garde before insert or update of session_id on public.cook_session_recipe
  for each row execute function private.cuisiner_garde_une_recette_retenue();
create trigger cook_session_cook_garde before insert or update of person_id, session_id on public.cook_session_cook
  for each row execute function private.cuisiner_garde_un_cuisinier();

revoke all on function private.cuisiner_garde_la_session(), private.cuisiner_garde_une_recette_retenue(),
  private.cuisiner_garde_un_cuisinier()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── L'export ────────────────────────────────────────────────────────────────
-- Un objet de plus, joint par `||`, comme en 0261.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'  ) || jsonb_build_object(\n    \'cook_sessions\', (select coalesce(jsonb_agg(to_jsonb(s)), \'[]\'::jsonb)\n'
    || E'      from public.cook_session s, hh where s.household_id = hh.id),\n'
    || E'    \'cook_session_recipes\', (select coalesce(jsonb_agg(to_jsonb(r)), \'[]\'::jsonb)\n'
    || E'      from public.cook_session_recipe r join public.cook_session s on s.id = r.session_id, hh\n'
    || E'      where s.household_id = hh.id),\n'
    || E'    \'cook_session_cooks\', (select coalesce(jsonb_agg(to_jsonb(c)), \'[]\'::jsonb)\n'
    || E'      from public.cook_session_cook c join public.cook_session s on s.id = c.session_id, hh\n'
    || E'      where s.household_id = hh.id),\n'
    || E'    \'cook_session_appliances\', (select coalesce(jsonb_agg(to_jsonb(a)), \'[]\'::jsonb)\n'
    || E'      from public.cook_session_appliance a join public.cook_session s on s.id = a.session_id, hh\n'
    || E'      where s.household_id = hh.id)\n';
begin
  if v_corps not like '%cook_session_appliances%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%cook_session_appliances%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
