-- ═══════════════════════════════════════════════════════════════════════════
-- 0261 · CE QUE LE FOYER GARDE DE SES RECETTES (plan Cuisiner, voie recettes, R2b ; spec § 7.2, K4 à K8, § 8)
--
-- Quatre tables du foyer :
--  - `recipe_preference` : « On aime » (`like`) ou « Plus jamais » (`never`), un goût du foyer, pas une donnée de santé ;
--    versionnée pour `If-Match` (sans ligne, la version attendue est 0).
--  - `household_recipe_override` : la copie du foyer qui remplace une recette du catalogue pour ce foyer ; une copie ne
--    remplace qu'une recette (`unique (recipe_id)`).
--  - `household_container_weight` : « un pot de crème, c'est 125 g », par aliment, jamais d'un aliment à l'autre.
--  - `cook_quota` : le compteur du mois par sorte de lecture (`read`, `invent`, `ticket`), une vue pour la personne ; le
--    plafond du jour reste celui de l'IA.
-- Le foyer les lit ; aucun rôle de l'appli n'y écrit : seules les fonctions `security definer` écrivent. Les gardes en
-- déclencheur que le plan envisageait (`set_by`, `household_id` immuable, `used`) n'ont donc rien à garder : sans droit
-- d'écriture, un client n'atteint pas ces colonnes, et `cuisiner_prefere_une_recette` pose `set_by` elle-même. Une garde
-- reste, parce qu'elle tient contre les fonctions aussi : une copie du foyer ne remplace qu'une recette du catalogue.
-- `public.cuisiner_prefere_une_recette` pose ou retire une préférence ; une recette d'un autre foyer et une recette
-- inconnue y rendent le même statut (aucun oracle). `public.export_my_data()` gagne les quatre tables.
--
-- COMPATIBLE avec l'appli en ligne : quatre tables neuves que rien n'appelle encore, une fonction neuve, une clé de plus
-- par table dans l'export.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_prefere_une_recette(uuid, text, integer);` puis `drop table
-- public.recipe_preference, public.household_recipe_override, public.household_container_weight, public.cook_quota;`
-- (les données apprises par le foyer partent avec), `drop function private.tg_remplacement_garde_ses_recettes();`,
-- puis `create or replace public.export_my_data()` avec sa définition d'avant cette migration, sans le second objet.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.recipe_preference (
  household_id uuid not null references public.household (id) on delete cascade,
  recipe_id    uuid not null references public.recipe (id) on delete cascade,
  kind         text not null check (kind in ('like', 'never')),
  version      int not null default 1 check (version > 0),
  set_by       uuid references public.user_profile (id) on delete set null,
  set_at       timestamptz not null default now(),
  primary key (household_id, recipe_id)
);
create index recipe_preference_par_recette on public.recipe_preference (recipe_id);

create table public.household_recipe_override (
  household_id        uuid not null references public.household (id) on delete cascade,
  catalogue_recipe_id uuid not null references public.recipe (id) on delete cascade,
  recipe_id           uuid not null unique references public.recipe (id) on delete cascade,
  primary key (household_id, catalogue_recipe_id)
);
-- La suppression d'une recette du catalogue cherche ses remplaçantes : la clé primaire commence par le foyer.
create index household_recipe_override_par_catalogue on public.household_recipe_override (catalogue_recipe_id);

/* La clé étrangère ne dit pas à qui est la recette : une copie mal rattachée ferait disparaître, avec la recette d'un
   autre foyer, la ligne de ce foyer-ci. Les écrivains sont des fonctions `security definer` : la garde les tient aussi. */
create function private.tg_remplacement_garde_ses_recettes() returns trigger
language plpgsql set search_path = '' as $$
begin
  if not exists (select 1 from public.recipe r
                  where r.id = new.recipe_id and r.owner_household_id = new.household_id)
     or not exists (select 1 from public.recipe r
                     where r.id = new.catalogue_recipe_id and r.owner_household_id is null) then
    raise exception 'Une copie du foyer ne remplace qu''une recette du catalogue.' using errcode = '23514';
  end if;
  return new;
end $$;
revoke all on function private.tg_remplacement_garde_ses_recettes()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger household_recipe_override_garde before insert or update on public.household_recipe_override
  for each row execute function private.tg_remplacement_garde_ses_recettes();

create table public.household_container_weight (
  household_id uuid not null references public.household (id) on delete cascade,
  food_id      uuid not null references public.food (id) on delete cascade,
  container    text not null check (container in ('pot', 'box', 'can', 'bag', 'pack', 'bottle', 'jar')),
  grams        numeric not null check (grams > 0 and grams <= 5000),
  updated_at   timestamptz not null default now(),
  primary key (household_id, food_id, container)
);
create index household_container_weight_par_aliment on public.household_container_weight (food_id);

create table public.cook_quota (
  household_id uuid not null references public.household (id) on delete cascade,
  -- `extract` rend nul sur une date infinie, et un CHECK nul passe.
  month        date not null check (isfinite(month) and extract(day from month) = 1),
  kind         text not null check (kind in ('read', 'invent', 'ticket')),
  used         int not null default 0 check (used >= 0),
  primary key (household_id, month, kind)
);

alter table public.recipe_preference enable row level security;
alter table public.recipe_preference force row level security;
alter table public.household_recipe_override enable row level security;
alter table public.household_recipe_override force row level security;
alter table public.household_container_weight enable row level security;
alter table public.household_container_weight force row level security;
alter table public.cook_quota enable row level security;
alter table public.cook_quota force row level security;

create policy recipe_preference_lecture on public.recipe_preference for select to authenticated
  using (household_id = (select public.current_household()));
create policy household_recipe_override_lecture on public.household_recipe_override for select to authenticated
  using (household_id = (select public.current_household()));
create policy household_container_weight_lecture on public.household_container_weight for select to authenticated
  using (household_id = (select public.current_household()));
create policy cook_quota_lecture on public.cook_quota for select to authenticated
  using (household_id = (select public.current_household()));

revoke all on table public.recipe_preference, public.household_recipe_override, public.household_container_weight,
  public.cook_quota
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.recipe_preference, public.household_recipe_override, public.household_container_weight,
  public.cook_quota
  to authenticated;

-- ── « On aime », « Plus jamais » ────────────────────────────────────────────
/* Demander ce qui est déjà posé est un rejeu, avant la version : la réponse perdue d'un premier envoi ne finit pas en
   `version_perimee`. Le verrou du foyer sérialise deux membres sur la même recette ; le verrou partagé de la recette
   empêche qu'elle disparaisse entre la vérification et l'écriture. Retirer remet la version à 0 (sans ligne, `If-Match:
   "0"`) : une ligne recréée reprend à 1, et un client resté sur l'ancienne version 1 pourrait retirer la nouvelle. */
create function public.cuisiner_prefere_une_recette(p_recipe uuid, p_kind text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_current public.recipe_preference;
  v_version int;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_recipe is null or p_version is null or p_version < 0
     or (p_kind is not null and p_kind not in ('like', 'never')) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_household);
  perform 1 from public.recipe r
   where r.id = p_recipe and (r.owner_household_id is null or r.owner_household_id = v_household)
     for key share;
  if not found then
    return jsonb_build_object('status', 'recette_introuvable');
  end if;

  select * into v_current from public.recipe_preference
   where household_id = v_household and recipe_id = p_recipe
     for update;
  v_version := coalesce(v_current.version, 0);
  if v_current.kind is not distinct from p_kind then
    return jsonb_build_object('status', 'ok', 'kind', p_kind, 'version', v_version);
  end if;
  if v_version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'kind', v_current.kind, 'version', v_version);
  end if;

  if p_kind is null then
    delete from public.recipe_preference where household_id = v_household and recipe_id = p_recipe;
    v_version := 0;
  else
    v_version := v_version + 1;
    insert into public.recipe_preference (household_id, recipe_id, kind, version, set_by, set_at)
    values (v_household, p_recipe, p_kind, v_version, v_person, public.maintenant())
    on conflict (household_id, recipe_id) do update
      set kind = excluded.kind, version = excluded.version, set_by = excluded.set_by, set_at = excluded.set_at;
  end if;
  return jsonb_build_object('status', 'ok', 'kind', p_kind, 'version', v_version);
end $$;
revoke all on function public.cuisiner_prefere_une_recette(uuid, text, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_prefere_une_recette(uuid, text, integer) to authenticated;

-- ── L'export ────────────────────────────────────────────────────────────────
-- Un second objet, joint par `||` : `jsonb_build_object` ne prend que 100 arguments et le premier en approche.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'  ) || jsonb_build_object(\n    \'recipe_preferences\', (select coalesce(jsonb_agg(to_jsonb(p)), \'[]\'::jsonb)\n'
    || E'                            from public.recipe_preference p, hh where p.household_id = hh.id),\n'
    || E'    \'household_recipe_overrides\', (select coalesce(jsonb_agg(to_jsonb(o)), \'[]\'::jsonb)\n'
    || E'                            from public.household_recipe_override o, hh where o.household_id = hh.id),\n'
    || E'    \'household_container_weights\', (select coalesce(jsonb_agg(to_jsonb(w)), \'[]\'::jsonb)\n'
    || E'                            from public.household_container_weight w, hh where w.household_id = hh.id),\n'
    || E'    \'cook_quotas\', (select coalesce(jsonb_agg(to_jsonb(q)), \'[]\'::jsonb)\n'
    || E'                            from public.cook_quota q, hh where q.household_id = hh.id)\n';
begin
  if v_corps not like '%recipe_preferences%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%recipe_preferences%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
