-- ═══════════════════════════════════════════════════════════════════════════
-- 0370 · LA LISTE DU FOYER : LES TABLES ET LEURS GARDES (plan Cuisiner, voie courses, C2a ; spec § 9.1, § 9.2, K8)
--
-- La liste de courses est dérivée des sessions et du placard (C2b, C2c) ; ces tables gardent seulement ce que la
-- dérivation ne peut pas retrouver :
--  - `shopping_line` : l'état d'une ligne du foyer, sous sa clé `line_key` (`food:<aliment>` ou `label:<nom>`) :
--    la quantité prise (`taken`, celle que la personne avait sous les yeux), qui l'a cochée, une ligne détachée
--    (« Garde-les », ajoutée à la main), « Je repasserai », « Toujours », retirée ;
--  - `cook_substitution` : « Remplacer », noté par la recette de la session ;
--  - `cook_need_override` : « Je les ai », « Garde-les », « On fait sans » d'un aliment de la session ;
--  - `stock_item.shopping_line_id` : l'article du placard entré par un cochage (C3) ; sans clé étrangère, une ligne
--    cochée part 24 h après (T19), l'article reste ;
--  - `portion.cook_session_id` : la barquette rangée par une session (C7).
-- Recettes et aliments de `cook_substitution` et `cook_need_override` sont des identifiants sans clé étrangère (A3) :
-- l'ancienne appli supprime une recette ou un aliment sans que la session l'en empêche.
-- Le foyer lit ; aucun rôle de l'appli n'écrit les tables neuves : les fonctions `security definer` de C3 et C4
-- écriront. Les gardes tiennent aussi contre elles :
--  - le foyer et la clé d'une ligne ne changent pas ; une clé `food:` porte son aliment, qui ne change pas, sauf vers
--    nul quand l'aliment est supprimé ;
--  - une ligne naît en version 1 ; chaque modification avance `version` de un, quoi qu'elle écrive ;
--  - `taken` est un tableau d'une ou deux quantités `{amount > 0, unit}`, en `g`, `cl` ou `piece`, d'unités
--    distinctes (« Courgettes 300 g + 2 »), posé avec `checked_at` ;
--  - une barquette ne suit qu'une session de son foyer : l'ancienne appli écrit `portion` en direct.
--
-- Écarts au plan (relecture A27, issue #560) : la clé d'un libellé est la forme slug de `nom_comparable` (le motif du
-- plan refuse les espaces) ; motif d'uuid strict ; index `shopping_line_actives` retiré, la clé primaire sert la
-- lecture du foyer ; contraintes de cohérence ajoutées (quantité détachée et son unité, « Toujours » et sa date,
-- remplacement) ; garde du foyer de `portion.cook_session_id`.
--
-- VERROUS : aucun pris par les gardes ; ajouter les deux colonnes prend un instant `stock_item` et `portion` (la clé
-- étrangère vers `cook_session` se vérifie sur une colonne toute nulle : rien à comparer).
--
-- COMPATIBLE avec l'appli en ligne : des tables neuves que rien n'appelle encore, trois clés de plus dans l'export ;
-- deux colonnes nulles que l'ancienne appli n'écrit pas (une barquette sans session passe la garde).
-- RETOUR ARRIÈRE : `drop trigger portion_cook_session_garde on public.portion; drop table public.cook_need_override,
-- public.cook_substitution, public.shopping_line; drop function private.cuisiner_garde_une_ligne(),
-- private.cuisiner_garde_la_session_d_une_barquette(); alter table public.stock_item drop column shopping_line_id;
-- alter table public.portion drop column cook_session_id;` (les index partent avec), puis `create or replace
-- public.export_my_data()` avec sa définition d'avant cette migration, sans le dernier objet.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.shopping_line (
  household_id     uuid not null references public.household (id) on delete cascade,
  line_key         text not null check (line_key ~ ('^(food:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
                                                     || '|label:[a-z0-9-]{1,80})$')),
  food_id          uuid references public.food (id) on delete set null,
  label            text not null check (char_length(label) between 1 and 80),
  aisle            text check (aisle in ('produce', 'butcher_fish', 'chilled', 'frozen', 'dry_savory', 'dry_sweet',
                                         'drinks', 'cleaning', 'hygiene', 'other')),
  taken            jsonb,
  checked_by       uuid references public.user_profile (id) on delete set null,
  checked_at       timestamptz,
  detached         boolean not null default false,
  detached_amount  numeric check (detached_amount > 0),
  detached_unit    text check (detached_unit in ('g', 'cl', 'piece')),
  resume_later     boolean not null default false,
  recurring        boolean not null default false,
  recurring_since  timestamptz,
  removed_at       timestamptz,
  version          int not null default 1,
  primary key (household_id, line_key),
  check (food_id is null or line_key = 'food:' || food_id),
  check ((taken is null) = (checked_at is null)),
  check ((detached_amount is null) = (detached_unit is null)),
  check (recurring = (recurring_since is not null))
);

create table public.cook_substitution (
  session_id   uuid not null references public.cook_session (id) on delete cascade,
  recipe_id    uuid not null,
  from_food_id uuid not null,
  to_food_id   uuid not null,
  to_amount    numeric not null check (to_amount > 0),
  to_unit      text not null check (to_unit in ('g', 'cl', 'piece')),
  primary key (session_id, recipe_id, from_food_id),
  check (to_food_id <> from_food_id)
);

create table public.cook_need_override (
  session_id uuid not null references public.cook_session (id) on delete cascade,
  food_id    uuid not null,
  mode       text not null check (mode in ('have', 'kept', 'without')),
  primary key (session_id, food_id)
);

alter table public.stock_item add column shopping_line_id text;
alter table public.portion add column cook_session_id uuid references public.cook_session (id) on delete set null;
create index stock_item_par_ligne on public.stock_item (household_id, shopping_line_id)
  where shopping_line_id is not null;
create index portion_par_session on public.portion (cook_session_id) where cook_session_id is not null;

-- ── Les droits ──────────────────────────────────────────────────────────────
alter table public.shopping_line enable row level security;
alter table public.shopping_line force row level security;
alter table public.cook_substitution enable row level security;
alter table public.cook_substitution force row level security;
alter table public.cook_need_override enable row level security;
alter table public.cook_need_override force row level security;

create policy shopping_line_lecture on public.shopping_line for select to authenticated
  using (household_id = (select public.current_household()));
create policy cook_substitution_lecture on public.cook_substitution for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));
create policy cook_need_override_lecture on public.cook_need_override for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));

revoke all on table public.shopping_line, public.cook_substitution, public.cook_need_override
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.shopping_line, public.cook_substitution, public.cook_need_override to authenticated;

-- ── Les gardes ──────────────────────────────────────────────────────────────
/* Quand la clé étrangère efface l'aliment, la ligne de l'aliment n'existe déjà plus : seul ce cas mène `food_id`
   vers nul. Les quantités se vérifient pas à pas : une fonction JSON appelée sur une forme inattendue lèverait une
   autre erreur que la violation de contrainte. */
create function private.cuisiner_garde_une_ligne() returns trigger
language plpgsql set search_path = '' as $$
begin
  if tg_op = 'INSERT' then
    if new.line_key like 'food:%' and new.food_id is null then
      raise exception 'une ligne d''aliment porte son aliment' using errcode = 'check_violation';
    end if;
    new.version := 1;
  else
    if new.household_id is distinct from old.household_id or new.line_key is distinct from old.line_key then
      raise exception 'le foyer et la clé d''une ligne ne changent pas' using errcode = 'check_violation';
    end if;
    if new.food_id is distinct from old.food_id
       and (new.food_id is not null or exists (select 1 from public.food f where f.id = old.food_id)) then
      raise exception 'l''aliment d''une ligne ne change pas' using errcode = 'check_violation';
    end if;
    new.version := old.version + 1;
  end if;
  if new.taken is null then
    return new;
  end if;
  if (case when jsonb_typeof(new.taken) <> 'array' then true
           else jsonb_array_length(new.taken) not between 1 and 2 end) then
    raise exception 'la quantité prise est un tableau d''une ou deux quantités' using errcode = 'check_violation';
  end if;
  if exists (select 1 from jsonb_array_elements(new.taken) q (quantity)
              where case when jsonb_typeof(quantity) <> 'object' then true
                         when (select array_agg(k order by k) from jsonb_object_keys(quantity) k)
                              <> array['amount', 'unit'] then true
                         when jsonb_typeof(quantity -> 'amount') <> 'number' then true
                         else (quantity ->> 'amount')::numeric <= 0
                              or coalesce(quantity ->> 'unit', '') not in ('g', 'cl', 'piece')
                    end)
     or (select count(distinct quantity ->> 'unit') from jsonb_array_elements(new.taken) q (quantity))
        < jsonb_array_length(new.taken) then
    raise exception 'une quantité prise est {amount > 0, unit en g, cl ou piece}, une unité une fois'
      using errcode = 'check_violation';
  end if;
  return new;
end $$;

/* Lue avec les droits de l'appelant. Le droit sur `cook_session` se vérifie dès que la requête démarre : la sortie
   tôt laisse l'ancienne appli (`service_role` compris, sans droit sur les sessions) écrire une barquette sans session. */
create function private.cuisiner_garde_la_session_d_une_barquette() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.cook_session_id is null then
    return new;
  end if;
  if not exists (
       select 1 from public.cook_session s where s.id = new.cook_session_id and s.household_id = new.household_id) then
    raise exception 'une barquette suit une session de son foyer' using errcode = 'check_violation';
  end if;
  return new;
end $$;

create trigger shopping_line_garde before insert or update on public.shopping_line
  for each row execute function private.cuisiner_garde_une_ligne();
create trigger portion_cook_session_garde before insert or update of cook_session_id, household_id on public.portion
  for each row execute function private.cuisiner_garde_la_session_d_une_barquette();

revoke all on function private.cuisiner_garde_une_ligne(), private.cuisiner_garde_la_session_d_une_barquette()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── L'export ────────────────────────────────────────────────────────────────
-- Un objet de plus, joint par `||`, comme en 0330.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'  ) || jsonb_build_object(\n    \'shopping_lines\', (select coalesce(jsonb_agg(to_jsonb(l)), \'[]\'::jsonb)\n'
    || E'      from public.shopping_line l, hh where l.household_id = hh.id),\n'
    || E'    \'cook_substitutions\', (select coalesce(jsonb_agg(to_jsonb(r)), \'[]\'::jsonb)\n'
    || E'      from public.cook_substitution r join public.cook_session s on s.id = r.session_id, hh\n'
    || E'      where s.household_id = hh.id),\n'
    || E'    \'cook_need_overrides\', (select coalesce(jsonb_agg(to_jsonb(o)), \'[]\'::jsonb)\n'
    || E'      from public.cook_need_override o join public.cook_session s on s.id = o.session_id, hh\n'
    || E'      where s.household_id = hh.id)\n';
begin
  if v_corps not like '%cook_need_overrides%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%cook_need_overrides%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
