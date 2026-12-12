-- ════════════════════════════════════════════════════════════════════════════════════════════════════════════
-- 0293 · LA CUISINE DU FOYER : SES APPAREILS, SON COMPLÉMENT, SES PRODUITS CORRIGÉS OU RETIRÉS (plan Foyer et réglages,
--        G7, migration GM4 ; K2, K3, D5)
--
-- `household_kitchen` existe dès que le foyer a réglé sa cuisine une fois : sa création recopie tout le catalogue dans
-- `household_appliance`, avec les capacités par défaut, puis applique le geste. Un appareil « éteint » est une ligne
-- absente. Sans cuisine, tout le catalogue compte (D5) : `private.appareils_du_foyer` le rend, et c'est la fonction que
-- « Cuisiner » et « Semaine et Frigo » liront ; sa signature est figée par un test. Une session déjà planifiée garde
-- son équipement (`session_appliance`) : rien ici ne l'écrit.
--
-- La version (`If-Match`) : une cuisine absente a la version 0. Elle naît à 0 et la même écriture la porte à 1, sinon un
-- premier `If-Match: 0` serait périmé. `aliment` gagne la sienne. Un déclencheur la monte d'un pas quand une autre
-- colonne change, sans jamais suivre la valeur écrite : l'ancienne appli écrit encore `aliment` directement, et la
-- suppression d'un produit choisi comme complément remet `supplement_food_id` à null par la clé étrangère. La cuisine
-- rend le nom et les protéines de son complément : les changer monte aussi sa version, d'où qu'ils changent.
--
-- Les repas à remplir ne sont pas ici : ils sont à la personne (amendement transverse n° 1, plan Semaine-frigo).
--
-- Les écritures prennent le verrou du foyer (`public.verrou_du_foyer`), puis le produit, puis la cuisine, puis ses
-- appareils. Le produit passe AVANT la cuisine, à rebours du plan : l'ancienne appli supprime un produit sans le verrou
-- du foyer ; elle tient la ligne du produit, puis la clé étrangère écrit la cuisine. Prendre la cuisine puis le
-- produit s'interbloquerait avec elle quand on choisit ce même produit comme complément.
--
-- Les statuts suivent l'ordre des réponses : la ressource du chemin (`appareil_inconnu`, `produit_introuvable`), puis la
-- précondition (`version_perimee`, avec la version courante), puis le contenu (`complement_sans_proteines`,
-- `produit_complement`, `aliment_existe`). Rien n'est écrit avant le dernier contrôle.
--
-- DROITS : les deux tables, `select` à `authenticated` par la RLS du foyer, aucune écriture ; `ma_cuisine` et les quatre
-- écritures, `authenticated` seul ; les fonctions de `private`, à personne.
-- COMPATIBLE avec l'appli en ligne : tables et fonctions neuves ; `aliment.version` a une valeur par défaut constante
-- (pas de réécriture) et ses écritures directes la font monter sans rien changer à leur forme ; l'export gagne deux
-- clés.
-- RETOUR ARRIÈRE :
--   drop function public.ma_cuisine(), public.regle_un_appareil(text, boolean, integer, integer),
--     public.regle_le_complement(uuid, integer), public.corrige_un_produit(uuid, jsonb, integer),
--     public.retire_un_produit(uuid, integer), private.appareils_du_foyer(uuid), private.verrouille_mon_foyer(),
--     private.cree_la_cuisine(uuid);
--   drop trigger aliment_version on public.aliment;
--   drop trigger aliment_complement_change on public.aliment;
--   drop table public.household_appliance, public.household_kitchen;
--   drop function private.tg_monte_la_version(), private.tg_complement_change();
--   alter table public.aliment drop column version;
--   l'export : redéfinir `public.export_my_data()` sans les clés `household_kitchens` et `household_appliances`.
-- ════════════════════════════════════════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. La version ───────────────────────────────────────────────────────────────────────────────────────────
-- Seul le contenu la fait monter, d'un pas : l'ancienne appli écrit `aliment` en direct, et une valeur choisie par
-- l'appelant la ferait reculer (une précondition passée redeviendrait valable) ou sauter à la borne de `integer`
-- (plus aucune écriture ne passerait). Une écriture qui ne demande qu'une version plus haute la monte aussi d'un :
-- c'est ainsi qu'un changement d'appareil monte la cuisine. `version` et `updated_at` sont écartées de la
-- comparaison : `updated_at` bouge à chaque écriture. À l'insertion, la version initiale vient du déclencheur.
create function private.tg_monte_la_version()
returns trigger
language plpgsql set search_path = '' as $$
begin
  if tg_op = 'INSERT' then
    new.version := tg_argv[0]::integer;
  else
    new.version := old.version + case
      when new.version > old.version
        or (pg_catalog.to_jsonb(new) - array['version', 'updated_at'])
           <> (pg_catalog.to_jsonb(old) - array['version', 'updated_at'])
        then 1 else 0 end;
  end if;
  return new;
end $$;

alter table public.aliment add column version integer not null default 1;
create trigger aliment_version before insert or update on public.aliment
  for each row execute function private.tg_monte_la_version('1');

-- ── 2. Les données ──────────────────────────────────────────────────────────────────────────────────────────
create table public.household_kitchen (
  household_id uuid primary key references public.household (id) on delete cascade,
  version integer not null default 0,
  supplement_food_id uuid references public.aliment (id) on delete set null,
  updated_at timestamptz not null default now()
);
create index household_kitchen_supplement_food_id on public.household_kitchen (supplement_food_id);
create trigger household_kitchen_touch before update on public.household_kitchen
  for each row execute function public.tg_touch_updated_at();
create trigger household_kitchen_version before insert or update on public.household_kitchen
  for each row execute function private.tg_monte_la_version('0');

-- La cuisine rend le nom et les protéines de son complément, et son `ETag` est sa version : les changer la monte.
-- Après le produit, comme la clé étrangère : l'ordre produit puis cuisine. `definer` : l'ancienne appli corrige un
-- produit en `authenticated`, qui n'écrit pas la cuisine.
create function private.tg_complement_change()
returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  update public.household_kitchen k set version = k.version + 1 where k.supplement_food_id = new.id;
  return null;
end $$;
create trigger aliment_complement_change after update of label, protein_100g on public.aliment
  for each row when (old.label is distinct from new.label or old.protein_100g is distinct from new.protein_100g)
  execute function private.tg_complement_change();

create table public.household_appliance (
  household_id uuid not null references public.household_kitchen (household_id) on delete cascade,
  appliance_code text not null references public.appliance_catalog (code) on delete cascade,
  capacity smallint not null check (capacity between 1 and 8),
  primary key (household_id, appliance_code)
);
create index household_appliance_appliance_code on public.household_appliance (appliance_code);

alter table public.household_kitchen enable row level security;
alter table public.household_kitchen force row level security;
alter table public.household_appliance enable row level security;
alter table public.household_appliance force row level security;
create policy household_kitchen_select on public.household_kitchen for select to authenticated
  using (household_id = public.current_household());
create policy household_appliance_select on public.household_appliance for select to authenticated
  using (household_id = public.current_household());
revoke all on public.household_kitchen, public.household_appliance
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on public.household_kitchen, public.household_appliance to authenticated;

-- ── 3. Les lectures ─────────────────────────────────────────────────────────────────────────────────────────
-- Les appareils que le foyer a choisis ; tout le catalogue tant qu'il n'a pas réglé sa cuisine (D5).
create function private.appareils_du_foyer(p_household uuid)
returns table (appliance_code text, capacity smallint)
language sql stable set search_path = '' as $$
  select a.appliance_code, a.capacity from public.household_appliance a where a.household_id = p_household
  union all
  select c.code, c.default_capacity::smallint from public.appliance_catalog c
   where not exists (select 1 from public.household_kitchen k where k.household_id = p_household)
$$;

-- `null` sans foyer. Les appareils dans l'ordre du code, tout le catalogue, éteints compris.
create function public.ma_cuisine()
returns jsonb
language sql stable security invoker set search_path = '' as $$
  with foyer as (select public.current_household() as id),
  cuisine as (select k.version, k.supplement_food_id from public.household_kitchen k, foyer f where k.household_id = f.id)
  select case when f.id is not null then pg_catalog.jsonb_build_object(
    'version', coalesce((select c.version from cuisine c), 0),
    'configured', exists (select 1 from cuisine),
    'appliances', (
      select coalesce(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
               'code', c.code,
               'owned', a.appliance_code is not null or not exists (select 1 from cuisine),
               'capacity', case when exists (select 1 from cuisine) then a.capacity else c.default_capacity end,
               'default_capacity', c.default_capacity) order by c.code), '[]'::jsonb)
        from public.appliance_catalog c
        left join public.household_appliance a on a.household_id = f.id and a.appliance_code = c.code),
    'supplement', (
      select pg_catalog.jsonb_build_object('food_id', al.id, 'name', al.label, 'protein_100g', al.protein_100g)
        from cuisine c join public.aliment al on al.id = c.supplement_food_id))
  end
  from foyer f
$$;

-- ── 4. Les écritures ────────────────────────────────────────────────────────────────────────────────────────
-- Le foyer de l'appelant, sous son verrou ; `null` sans foyer. Relu sous le verrou : un départ concurrent a pu
-- supprimer son profil, une arrivée ailleurs l'aurait mis sous le verrou d'un autre foyer.
create function private.verrouille_mon_foyer()
returns uuid
language plpgsql volatile set search_path = '' as $$
declare
  v_household uuid := public.current_household();
  v_relu uuid;
begin
  if v_household is null then
    return null;
  end if;
  perform public.verrou_du_foyer(v_household);
  v_relu := public.current_household();
  if v_relu is distinct from v_household and v_relu is not null then
    raise exception 'Le foyer de la personne a changé pendant son réglage.' using errcode = '40001';
  end if;
  return v_relu;
end $$;

-- Sous le verrou du foyer, après tous les contrôles : la cuisine à la version 0 et tout le catalogue.
create function private.cree_la_cuisine(p_household uuid)
returns void
language sql volatile set search_path = '' as $$
  insert into public.household_kitchen (household_id) values (p_household);
  insert into public.household_appliance (household_id, appliance_code, capacity)
  select p_household, c.code, c.default_capacity from public.appliance_catalog c order by c.code;
$$;

-- Rendent `etat` (`ok`, `aucun_foyer` ou un motif) et la version de la cuisine ou du produit.
create function public.regle_un_appareil(p_code text, p_owned boolean, p_capacity integer, p_version integer)
returns table (etat text, version integer)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_household uuid;
  v_default integer;
  v_version integer;
  v_created boolean;
  v_changes integer;
begin
  if p_code is null or p_owned is null or p_version is null then
    raise exception 'L''appareil, son état et la version sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  if not p_owned and p_capacity is not null then
    raise exception 'Un appareil éteint n''a pas de capacité.' using errcode = 'invalid_parameter_value';
  end if;
  v_household := private.verrouille_mon_foyer();
  if v_household is null then
    return query select 'aucun_foyer'::text, null::integer;
    return;
  end if;
  select c.default_capacity into v_default from public.appliance_catalog c where c.code = p_code;
  if not found then
    return query select 'appareil_inconnu'::text, null::integer;
    return;
  end if;
  select k.version into v_version from public.household_kitchen k where k.household_id = v_household for update;
  v_created := not found;
  if coalesce(v_version, 0) <> p_version then
    return query select 'version_perimee'::text, coalesce(v_version, 0);
    return;
  end if;
  if v_created then
    perform private.cree_la_cuisine(v_household);
  end if;
  if p_owned then
    insert into public.household_appliance as a (household_id, appliance_code, capacity)
    values (v_household, p_code, coalesce(p_capacity, v_default))
    on conflict (household_id, appliance_code) do update set capacity = coalesce(p_capacity, a.capacity)
     where a.capacity is distinct from coalesce(p_capacity, a.capacity);
  else
    delete from public.household_appliance a where a.household_id = v_household and a.appliance_code = p_code;
  end if;
  get diagnostics v_changes = row_count;
  if v_created or v_changes > 0 then
    update public.household_kitchen k set version = k.version + 1
     where k.household_id = v_household
    returning k.version into v_version;
  end if;
  return query select 'ok'::text, v_version;
end $$;

-- `p_food` null : aucun complément.
create function public.regle_le_complement(p_food uuid, p_version integer)
returns table (etat text, version integer)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_household uuid;
  v_protein numeric;
  v_kitchen public.household_kitchen;
begin
  if p_version is null then
    raise exception 'La version est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  v_household := private.verrouille_mon_foyer();
  if v_household is null then
    return query select 'aucun_foyer'::text, null::integer;
    return;
  end if;
  if p_food is not null then
    -- `for share` attend l'ancienne appli qui renomme le produit : sinon la version écrite ici précéderait
    -- le renommage, que la cuisine rendrait sans changer de version.
    select a.protein_100g into v_protein from public.aliment a
     where a.id = p_food and a.household_id = v_household
       for share;
    if not found then
      return query select 'produit_introuvable'::text, null::integer;
      return;
    end if;
  end if;
  select * into v_kitchen from public.household_kitchen k where k.household_id = v_household for update;
  if coalesce(v_kitchen.version, 0) <> p_version then
    return query select 'version_perimee'::text, coalesce(v_kitchen.version, 0);
    return;
  end if;
  if v_protein = 0 then
    return query select 'complement_sans_proteines'::text, null::integer;
    return;
  end if;
  if v_kitchen.household_id is null then
    perform private.cree_la_cuisine(v_household);
  elsif v_kitchen.supplement_food_id is not distinct from p_food then
    return query select 'ok'::text, v_kitchen.version;
    return;
  end if;
  update public.household_kitchen k
     set supplement_food_id = p_food, version = k.version + 1
   where k.household_id = v_household
  returning k.version into v_kitchen.version;
  return query select 'ok'::text, v_kitchen.version;
end $$;

-- `p_patch` : les colonnes à corriger et leur valeur ; une clé hors liste ou d'un autre type est refusée.
create function public.corrige_un_produit(p_id uuid, p_patch jsonb, p_version integer)
returns table (etat text, version integer)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_household uuid;
  v_version integer;
  v_refuses text;
begin
  if p_id is null or p_version is null or pg_catalog.jsonb_typeof(p_patch) is distinct from 'object' then
    raise exception 'Le produit, la correction et la version sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  select pg_catalog.string_agg(e.key, ', ' order by e.key) into v_refuses
    from pg_catalog.jsonb_each(p_patch) e
   where not case
     when e.key in ('label', 'unite') then
       pg_catalog.jsonb_typeof(e.value) = 'string' and e.value #>> '{}' !~ '[[:cntrl:]]'
     when e.key in ('kcal_100g', 'protein_100g', 'carb_100g', 'fat_100g', 'fiber_100g', 'unite_g') then
       pg_catalog.jsonb_typeof(e.value) = 'number'
     else false
   end;
  if v_refuses is not null then
    raise exception 'Champs refusés : %.', v_refuses using errcode = 'invalid_parameter_value';
  end if;
  v_household := private.verrouille_mon_foyer();
  if v_household is null then
    return query select 'aucun_foyer'::text, null::integer;
    return;
  end if;
  select a.version into v_version from public.aliment a
   where a.id = p_id and a.household_id = v_household
     for update;
  if not found then
    return query select 'produit_introuvable'::text, null::integer;
    return;
  end if;
  if v_version <> p_version then
    return query select 'version_perimee'::text, v_version;
    return;
  end if;
  if (p_patch ->> 'protein_100g')::numeric = 0
     and exists (select 1 from public.household_kitchen k
                  where k.household_id = v_household and k.supplement_food_id = p_id) then
    return query select 'complement_sans_proteines'::text, null::integer;
    return;
  end if;
  begin
    update public.aliment a set
      label = coalesce(pg_catalog.btrim(p_patch ->> 'label'), a.label),
      unite = coalesce(pg_catalog.btrim(p_patch ->> 'unite'), a.unite),
      kcal_100g = coalesce((p_patch ->> 'kcal_100g')::numeric, a.kcal_100g),
      protein_100g = coalesce((p_patch ->> 'protein_100g')::numeric, a.protein_100g),
      carb_100g = coalesce((p_patch ->> 'carb_100g')::numeric, a.carb_100g),
      fat_100g = coalesce((p_patch ->> 'fat_100g')::numeric, a.fat_100g),
      fiber_100g = coalesce((p_patch ->> 'fiber_100g')::numeric, a.fiber_100g),
      unite_g = coalesce((p_patch ->> 'unite_g')::numeric, a.unite_g)
     where a.id = p_id
    returning a.version into v_version;
  exception when unique_violation then
    return query select 'aliment_existe'::text, null::integer;
    return;
  end;
  return query select 'ok'::text, v_version;
end $$;

-- Le complément ne se retire pas : on en choisit un autre, ou aucun, d'abord.
create function public.retire_un_produit(p_id uuid, p_version integer)
returns table (etat text, version integer)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_household uuid;
  v_version integer;
begin
  if p_id is null or p_version is null then
    raise exception 'Le produit et la version sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  v_household := private.verrouille_mon_foyer();
  if v_household is null then
    return query select 'aucun_foyer'::text, null::integer;
    return;
  end if;
  select a.version into v_version from public.aliment a
   where a.id = p_id and a.household_id = v_household
     for update;
  if not found then
    return query select 'produit_introuvable'::text, null::integer;
    return;
  end if;
  if v_version <> p_version then
    return query select 'version_perimee'::text, v_version;
    return;
  end if;
  if exists (select 1 from public.household_kitchen k
              where k.household_id = v_household and k.supplement_food_id = p_id) then
    return query select 'produit_complement'::text, null::integer;
    return;
  end if;
  delete from public.aliment a where a.id = p_id;
  return query select 'ok'::text, null::integer;
end $$;

revoke all on function private.tg_monte_la_version(), private.tg_complement_change(),
  private.appareils_du_foyer(uuid), private.verrouille_mon_foyer(), private.cree_la_cuisine(uuid), public.ma_cuisine(),
  public.regle_un_appareil(text, boolean, integer, integer), public.regle_le_complement(uuid, integer),
  public.corrige_un_produit(uuid, jsonb, integer), public.retire_un_produit(uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ma_cuisine(), public.regle_un_appareil(text, boolean, integer, integer),
  public.regle_le_complement(uuid, integer), public.corrige_un_produit(uuid, jsonb, integer),
  public.retire_un_produit(uuid, integer) to authenticated;

-- ── 5. L'export de la personne connaît la cuisine ───────────────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_catalog.pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'household_kitchens\', (select coalesce(jsonb_agg(to_jsonb(k)), \'[]\'::jsonb)\n'
    || E'                            from public.household_kitchen k, hh where k.household_id = hh.id),\n'
    || E'    \'household_appliances\', (select coalesce(jsonb_agg(to_jsonb(a)), \'[]\'::jsonb)\n'
    || E'                            from public.household_appliance a, hh where a.household_id = hh.id)\n';
begin
  v_corps := pg_catalog.replace(v_corps, v_fin, v_ajout || v_fin);
  if v_corps not like '%household_kitchens%' then
    raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
  end if;
  execute v_corps;
end $migration$;
