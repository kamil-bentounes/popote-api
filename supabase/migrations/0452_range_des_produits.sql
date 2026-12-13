-- ═══════════════════════════════════════════════════════════════════════════
-- 0452 · RANGER DES PRODUITS (plan Semaine et Frigo, W16a, MS12a ; spec § 4.7, § 11 ; S10 à S12)
--
-- `public.range_des_produits(p_batch, p_items)` écrit un lot validé, tout ou rien : des plats tout prêts (des parts
-- achetées), des produits, et des changements de stock dont la base recalcule l'avant et l'après (« il me reste
-- 200 g de café », « j'ai fini le riz »). C'est la même fonction pour « Ranger » à la main (S10), après une photo (S11)
-- et pour le bloc `rangement` de Popote (S13). Les parts d'un plat ne se changent pas ici : ce sont les gestes de la
-- fiche.
--
-- `stock_item` gagne :
--  - `version` (comme `portion`) : un changement de stock porte la version lue ; une autre version refuse tout le lot
--    (`produit_change`) ;
--  - `thawed_on` : posé par le passage du congélateur au frigo (W16b), qui interdit de recongeler ;
--  - `aliment_id` : le produit « connu de Nos produits », dérivé du nom comparable, d'où que la ligne vienne
--    (l'ancienne appli, les courses, ce lot), et suivi quand un aliment est appris ou renommé.
--
-- Les dates : un produit n'a pas de `due_on`, il se lit de `expires_at` (0276) ; une date d'emballage est inclusive
-- (« jusqu'au 20/11 » : bon le 20 au soir), donc `expires_at` = le 21 à 0 h, Paris. Au congélateur sans date :
-- 90 jours, comme une part.
--
-- `public.frigo_etat` est réécrit sans changer sa réponse, sinon la version de chaque produit : ses trois lieux
-- (`private.lieux_du_frigo`) sont aussi la réponse du lot.
--
-- COMPATIBLE avec l'appli en ligne : colonnes neuves à valeur par défaut, qu'elle ne lit ni n'écrit ; elle écrit et
-- supprime ses lignes comme avant (RLS inchangée) ; les déclencheurs ne refusent rien.
--
-- Retour arrière :
--   drop function public.range_des_produits(uuid, jsonb), private.article_de_rangement(jsonb);
--   recréer `public.frigo_etat` de 0276, puis drop function private.lieux_du_frigo(uuid, timestamptz);
--   drop trigger aliment_lie_les_produits on public.aliment;
--   drop trigger stock_item_aliment on public.stock_item; drop trigger stock_item_zz_version on public.stock_item;
--   drop function private.tg_aliment_lie_les_produits(), private.tg_stock_item_aliment(),
--     private.tg_stock_item_zz_version(), private.aliment_du_produit(uuid, text);
--   drop index public.portion_dish;
--   alter table public.stock_item drop column aliment_id, drop column thawed_on, drop column version;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.stock_item
  add column version    int  not null default 1,
  add column thawed_on  date,
  add column aliment_id uuid references public.aliment (id) on delete set null;
create index stock_item_aliment on public.stock_item (aliment_id) where aliment_id is not null;
-- un plat neuf vérifie que son identifiant n'est pris dans aucun foyer
create index portion_dish on public.portion (dish_id);
comment on column public.stock_item.version is
  'Monte d''un à chaque changement de la ligne (stock_item_zz_version) ; jamais écrite par un client.';
comment on column public.stock_item.thawed_on is
  'Le jour où le produit a quitté le congélateur pour le frigo : il ne se recongèle pas.';
comment on column public.stock_item.aliment_id is
  'L''aliment du foyer au même nom comparable (stock_item_aliment) ; jamais écrit par un client.';

-- ── 1. La version ───────────────────────────────────────────────────────────
-- Passe en dernier (ordre des noms) : la version regarde la ligne finie. Le lien à l'aliment se suit sans rien changer
-- de ce que le client lit, et `updated_at` change à chaque écriture : ni l'un ni l'autre ne fait monter la version.
create function private.tg_stock_item_zz_version() returns trigger
language plpgsql set search_path = pg_catalog as $$
begin
  if tg_op = 'INSERT' then
    new.version := 1;
  elsif (to_jsonb(new) - 'version' - 'updated_at' - 'aliment_id')
        is distinct from (to_jsonb(old) - 'version' - 'updated_at' - 'aliment_id') then
    new.version := old.version + 1;
  else
    new.version := old.version;
  end if;
  return new;
end $$;
create trigger stock_item_zz_version before insert or update on public.stock_item
  for each row execute function private.tg_stock_item_zz_version();

-- ── 2. Le lien à « Nos produits » ───────────────────────────────────────────
-- Un nom comparable est unique par foyer (`aliment_label_unique`).
create function private.aliment_du_produit(p_household uuid, p_label text) returns uuid
language sql stable set search_path = public, pg_temp as $$
  select a.id from public.aliment a
   where a.household_id = p_household and public.nom_comparable(a.label) = public.nom_comparable(p_label)
$$;

-- `security definer` : le lien ne dépend pas du rôle qui écrit (RLS de l'ancienne appli, `popote_api`).
create function private.tg_stock_item_aliment() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
  new.aliment_id := private.aliment_du_produit(new.household_id, new.label);
  return new;
end $$;
create trigger stock_item_aliment before insert or update of household_id, label, aliment_id on public.stock_item
  for each row execute function private.tg_stock_item_aliment();

-- Un aliment appris lie les produits de son nom ; renommé, il lâche ceux qui ne le portent plus.
create function private.tg_aliment_lie_les_produits() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
  update public.stock_item s
     set aliment_id = new.id
   where s.household_id = new.household_id
     and (s.aliment_id = new.id or public.nom_comparable(s.label) = public.nom_comparable(new.label));
  return null;
end $$;
create trigger aliment_lie_les_produits after insert or update of label on public.aliment
  for each row execute function private.tg_aliment_lie_les_produits();

-- remplissage : les lignes déjà rangées dont le nom est celui d'un aliment du foyer
update public.stock_item s
   set aliment_id = a.id
  from public.aliment a
 where a.household_id = s.household_id and public.nom_comparable(a.label) = public.nom_comparable(s.label);
-- remplissage : fin

-- ── 3. Les trois lieux ──────────────────────────────────────────────────────
-- Le corps des onglets de 0276, et la version de chaque produit (celle qu'un changement de stock renvoie).
create function private.lieux_du_frigo(p_household uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = public, pg_temp as $$
  with jour as (
    select private.jour_de_paris(p_now) as today
  ), vivantes as (
    select p.id, p.dish_id, p.label, p.recipe_id, p.location, p.state, p.due_on, p.created_at,
           case p.location when 'congelateur' then 'freezer' else 'fridge' end as place,
           p.due_on <= j.today as a_jeter
      from jour j
      join public.portion p on p.household_id = p_household and p.state in ('au_frais', 'decongelee')
  ), premiers_repas as (
    -- « 2 à sortir mardi soir » : une part congelée se sort la veille de son premier repas à venir, si elle a encore
    -- deux jours devant elle ce soir-là (la règle de « Sortir »)
    select distinct on (r.portion_id) r.portion_id, v.dish_id, r.day
      from jour j
      join private.parts_reservees(p_household, p_now) r on r.slot_id is not null and r.day > j.today
      join vivantes v on v.id = r.portion_id
     where v.location = 'congelateur' and v.state = 'au_frais' and v.due_on > r.day
     order by r.portion_id, r.day
  ), a_sortir as (
    select distinct on (dish_id) dish_id, jsonb_build_object('count', count(*), 'day', day - 1) as etiquette
      from premiers_repas
     group by dish_id, day
     order by dish_id, day
  ), cartes as (
    select v.place, min(v.due_on) as plus_pressee, v.dish_id,
           jsonb_build_object(
             'dish_id', v.dish_id,
             'short_name', private.nom_court(min(v.label)),
             'image_id', (select img.id from public.recipe img
                           where img.id = (array_agg(v.recipe_id order by v.created_at, v.id)
                                             filter (where v.recipe_id is not null))[1]
                             and img.image_url is not null),
             'portions', count(*) filter (where not v.a_jeter),
             'to_discard', count(*) filter (where v.a_jeter),
             'urgency', (array_agg(private.urgence_de_la_part(v.location, v.state, v.due_on, j.today)
                                   order by v.due_on, v.id))[1],
             'take_out', case when v.place = 'freezer' then (select s.etiquette from a_sortir s
                                                               where s.dish_id = v.dish_id) end) as carte
      from vivantes v
     cross join jour j
     group by v.place, v.dish_id, j.today
  ), produits as (
    select case s.location when 'frigo' then 'fridge' when 'congelateur' then 'freezer' else 'pantry' end as place,
           s.id, s.label, d.due_on,
           jsonb_build_object('product_id', s.id, 'version', s.version, 'label', s.label, 'quantity', s.quantity,
                              'unit', s.unit, 'due_on', d.due_on,
                              'to_check', coalesce(d.due_on <= j.today, false)) as produit
      from jour j
      join public.stock_item s on s.household_id = p_household
      -- la date d'un produit se lit comme celle d'une part de l'ancienne appli (0270) : `expires_at` est le dernier
      -- moment bon, `due_on` le jour où il ne l'est plus
     cross join lateral (select private.jour_de_paris(s.expires_at - interval '1 second') + 1 as due_on) d
  ), lieux as (
    select l.place,
           coalesce((select jsonb_agg(c.carte order by c.plus_pressee, c.dish_id)
                       from cartes c where c.place = l.place), '[]') as dishes,
           coalesce((select jsonb_agg(s.produit order by s.due_on nulls last, s.label, s.id)
                       from produits s where s.place = l.place), '[]') as products
      from unnest(array['fridge', 'freezer', 'pantry']) as l(place)
  )
  select jsonb_build_object(
    'fridge', (select jsonb_build_object('dishes', l.dishes, 'products', l.products) from lieux l
                where l.place = 'fridge'),
    'freezer', (select jsonb_build_object('dishes', l.dishes, 'products', l.products) from lieux l
                 where l.place = 'freezer'),
    -- le placard n'a que des produits : une part est au frigo ou au congélateur
    'pantry', (select jsonb_build_object('products', l.products) from lieux l where l.place = 'pantry'))
$$;

create or replace function public.frigo_etat(p_arrival text) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
begin
  if p_arrival <> 'take_out_reminder' then
    raise exception 'arrivée inconnue' using errcode = '22023';
  end if;
  if auth.uid() is null or v_household is null then
    return null;
  end if;
  return jsonb_build_object(
    'server_now', v_now,
    'door', private.etat_du_frigo(v_household, v_now),
    'bubble', coalesce(
      private.chose_a_faire_du_foyer(v_household, v_now),
      (select jsonb_build_object('kind', 'eat_today', 'dish_id', m.dish_id,
                                 'dish_short_name', private.nom_court(min(p.label)),
                                 'portion_ids', to_jsonb((array_agg(m.portion_id order by m.portion_id))[1:50]))
         from private.parts_a_manger_aujourdhui(v_household, v_now) m
         join public.portion p on p.id = m.portion_id
        group by m.dish_id
        order by m.dish_id
        limit 1),
      jsonb_build_object('kind', case when p_arrival = 'take_out_reminder' then 'nothing_to_take_out'
                                      else 'all_fresh' end)),
    'places', private.lieux_du_frigo(v_household, v_now));
end $$;

-- ── 4. Une ligne du lot ─────────────────────────────────────────────────────
-- Rend la ligne lue, aux clés exactes, ou null : un plat tout prêt, un produit, un changement de stock. Les valeurs
-- qui dépendent du foyer ou du jour (l'identifiant libre, la version, la date d'un plat) se vérifient à l'écriture.
create function private.article_de_rangement(p_item jsonb) returns jsonb
language plpgsql immutable set search_path = pg_catalog as $$
declare
  v_keys text[];
  v_label text;
  v_unit text;
  v_number numeric;
begin
  if jsonb_typeof(p_item) is distinct from 'object' or jsonb_typeof(p_item -> 'type') is distinct from 'string' then
    return null;
  end if;
  v_keys := (select array_agg(k order by k) from jsonb_object_keys(p_item) as k);
  if p_item ->> 'type' in ('dish', 'product') then
    if jsonb_typeof(p_item -> 'id') is distinct from 'string' or not pg_input_is_valid(p_item ->> 'id', 'uuid')
       or jsonb_typeof(p_item -> 'label') is distinct from 'string'
       or not (jsonb_typeof(p_item -> 'best_before') = 'null'
               or (jsonb_typeof(p_item -> 'best_before') = 'string'
                   and p_item ->> 'best_before' ~ '^\d{4}-\d{2}-\d{2}$'
                   and pg_input_is_valid(p_item ->> 'best_before', 'date'))) then
      return null;
    end if;
    v_label := btrim(p_item ->> 'label');
    if char_length(v_label) not between 1 and 80 or v_label ~ '[[:cntrl:]]' then
      return null;
    end if;
  end if;

  if p_item ->> 'type' = 'dish' then
    if v_keys = array['best_before', 'grams_per_part', 'id', 'kcal_per_part', 'label', 'parts', 'place',
                      'protein_per_part', 'type', 'values_estimated']
       and jsonb_typeof(p_item -> 'parts') = 'number' and (p_item ->> 'parts')::numeric between 1 and 50
       and (p_item ->> 'parts')::numeric = trunc((p_item ->> 'parts')::numeric)
       and p_item ->> 'place' in ('fridge', 'freezer')
       and jsonb_typeof(p_item -> 'kcal_per_part') = 'number'
       and (p_item ->> 'kcal_per_part')::numeric between 0 and 5000
       and (p_item ->> 'kcal_per_part')::numeric = trunc((p_item ->> 'kcal_per_part')::numeric)
       and jsonb_typeof(p_item -> 'protein_per_part') = 'number'
       and (p_item ->> 'protein_per_part')::numeric between 0 and 500
       and (p_item ->> 'protein_per_part')::numeric = round((p_item ->> 'protein_per_part')::numeric, 1)
       and (jsonb_typeof(p_item -> 'grams_per_part') = 'null'
            or (jsonb_typeof(p_item -> 'grams_per_part') = 'number'
                and (p_item ->> 'grams_per_part')::numeric between 0.1 and 5000
                and (p_item ->> 'grams_per_part')::numeric = round((p_item ->> 'grams_per_part')::numeric, 1)))
       and jsonb_typeof(p_item -> 'values_estimated') = 'boolean' then
      return jsonb_build_object(
        'type', 'dish', 'id', (p_item ->> 'id')::uuid, 'label', v_label, 'parts', (p_item ->> 'parts')::int,
        'place', p_item ->> 'place', 'kcal_per_part', (p_item ->> 'kcal_per_part')::int,
        'protein_per_part', (p_item ->> 'protein_per_part')::numeric,
        'grams_per_part', (p_item ->> 'grams_per_part')::numeric,
        'values_estimated', (p_item ->> 'values_estimated')::boolean,
        'best_before', (p_item ->> 'best_before')::date);
    end if;
  elsif p_item ->> 'type' = 'product' then
    if v_keys = array['best_before', 'id', 'label', 'place', 'quantity', 'type', 'unit']
       and p_item ->> 'place' in ('fridge', 'freezer', 'pantry')
       and jsonb_typeof(p_item -> 'unit') in ('null', 'string') then
      if jsonb_typeof(p_item -> 'quantity') = 'number' then
        v_number := (p_item ->> 'quantity')::numeric;
        if v_number <= 0 or v_number > 100000 or v_number <> round(v_number, 3) then
          return null;
        end if;
      elsif jsonb_typeof(p_item -> 'quantity') <> 'null' or jsonb_typeof(p_item -> 'unit') <> 'null' then
        -- une unité dit de quoi est faite une quantité : sans quantité, elle ne dit rien
        return null;
      end if;
      v_unit := btrim(p_item ->> 'unit');
      if char_length(v_unit) not between 1 and 20 or v_unit ~ '[[:cntrl:]]' then
        return null;
      end if;
      return jsonb_build_object(
        'type', 'product', 'id', (p_item ->> 'id')::uuid, 'label', v_label, 'place', p_item ->> 'place',
        'quantity', v_number, 'unit', v_unit, 'best_before', (p_item ->> 'best_before')::date);
    end if;
  elsif p_item ->> 'type' = 'stock_change' then
    if v_keys = array['change', 'product_id', 'product_version', 'quantity', 'type']
       and jsonb_typeof(p_item -> 'product_id') = 'string' and pg_input_is_valid(p_item ->> 'product_id', 'uuid')
       and jsonb_typeof(p_item -> 'product_version') = 'number'
       and (p_item ->> 'product_version')::numeric between 1 and 2147483647
       and (p_item ->> 'product_version')::numeric = trunc((p_item ->> 'product_version')::numeric)
       and p_item ->> 'change' in ('set', 'add', 'remove', 'finish') then
      if p_item ->> 'change' = 'finish' then
        if jsonb_typeof(p_item -> 'quantity') <> 'null' then
          return null;
        end if;
      elsif jsonb_typeof(p_item -> 'quantity') = 'number' then
        v_number := (p_item ->> 'quantity')::numeric;
        if v_number <= 0 or v_number > 100000 or v_number <> round(v_number, 3) then
          return null;
        end if;
      else
        return null;
      end if;
      return jsonb_build_object(
        'type', 'stock_change', 'product_id', (p_item ->> 'product_id')::uuid,
        'product_version', (p_item ->> 'product_version')::int, 'change', p_item ->> 'change', 'quantity', v_number);
    end if;
  end if;
  return null;
end $$;

-- ── 5. Ranger un lot ────────────────────────────────────────────────────────
-- Tout ou rien. Le lot se rejoue par son identifiant (`week_operation`, kind `stock_batch`) : le même contenu du même
-- foyer est `already_done`, sinon `identifiant_deja_utilise` ; un plat ou un produit dont l'identifiant existe déjà
-- aussi. Les changements de stock verrouillent leurs lignes dans l'ordre des identifiants (deux lots qui se croisent ne
-- s'interbloquent pas) ; un produit d'un autre foyer, ou disparu, se lit comme changé, sans rien en dire. Un produit
-- qui tombe à zéro est supprimé et rendu dans `shopping_offers`. Un produit refusé (`produit_change`) rend aussi les
-- lieux relus, pour que le récapitulatif se corrige sans relire le frigo.
create function public.range_des_produits(p_batch uuid, p_items jsonb) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_items jsonb;
  v_contenu bytea;
  v_existing public.week_operation;
  v_change jsonb;
  v_product public.stock_item;
  v_after numeric;
  v_changes jsonb := '[]';
  v_offers jsonb := '[]';
  v_status text;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select jsonb_agg(private.article_de_rangement(i.value) order by i.ord) into v_items
    from jsonb_array_elements(case when jsonb_typeof(p_items) = 'array' then p_items else '[]' end)
         with ordinality as i(value, ord);
  if p_batch is null or v_items is null or jsonb_array_length(v_items) > 50
     or exists (select 1 from jsonb_array_elements(v_items) a where a.value = 'null')
     or (select count(distinct coalesce(a.value ->> 'id', a.value ->> 'product_id'))
           from jsonb_array_elements(v_items) a) <> jsonb_array_length(v_items)
     -- un plat tout prêt déjà périmé ne se range pas ; un produit, si : il sera « à vérifier »
     or exists (select 1 from jsonb_array_elements(v_items) a
                 where a.value ->> 'type' = 'dish' and (a.value ->> 'best_before')::date < v_today) then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  v_contenu := private.empreinte_d_envoi(v_items);

  begin
    insert into public.week_operation (id, household_id, person_id, kind, contenu, created_at)
    values (p_batch, v_household, v_me, 'stock_batch', v_contenu, v_now)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.week_operation o where o.id = p_batch;
      if v_existing.household_id is distinct from v_household or v_existing.kind <> 'stock_batch'
         or v_existing.contenu <> v_contenu then
        raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
      end if;
      return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'changes', '[]'::jsonb,
                                'shopping_offers', '[]'::jsonb, 'places', private.lieux_du_frigo(v_household, v_now),
                                'door', private.etat_du_frigo(v_household, v_now));
    end if;

    perform 1
       from public.stock_item s
      where s.household_id = v_household
        and s.id in (select (a.value ->> 'product_id')::uuid from jsonb_array_elements(v_items) a
                      where a.value ->> 'type' = 'stock_change')
      order by s.id
        for update;
    for v_change in
      select a.value from jsonb_array_elements(v_items) with ordinality as a(value, ord)
       where a.value ->> 'type' = 'stock_change' order by a.ord
    loop
      select * into v_product from public.stock_item s
       where s.id = (v_change ->> 'product_id')::uuid and s.household_id = v_household;
      if not found or v_product.version <> (v_change ->> 'product_version')::int then
        raise exception 'produit_change' using errcode = 'PR001';
      end if;
      if v_product.quantity is null and v_change ->> 'change' in ('add', 'remove') then
        raise exception 'donnees_invalides' using errcode = 'PR001';
      end if;
      v_after := case v_change ->> 'change'
                   when 'set' then (v_change ->> 'quantity')::numeric
                   when 'add' then v_product.quantity + (v_change ->> 'quantity')::numeric
                   when 'remove' then v_product.quantity - (v_change ->> 'quantity')::numeric
                   else 0
                 end;
      if v_after <= 0 then
        delete from public.stock_item s where s.id = v_product.id;
        v_offers := v_offers || jsonb_build_object('product_id', v_product.id, 'label', v_product.label,
                                                   'food_id', v_product.food_id);
      else
        update public.stock_item s set quantity = v_after where s.id = v_product.id;
      end if;
      v_changes := v_changes || jsonb_build_object(
        'product_id', v_product.id, 'label', v_product.label,
        'place', case v_product.location when 'frigo' then 'fridge' when 'congelateur' then 'freezer'
                                         else 'pantry' end,
        'before', jsonb_build_object('quantity', v_product.quantity, 'unit', v_product.unit),
        'after', case when v_after > 0 then jsonb_build_object('quantity', v_after, 'unit', v_product.unit) end);
    end loop;

    -- comme pour un produit, un plat pris dans un autre foyer est pris : deux foyers ne partagent jamais un plat
    if exists (select 1 from jsonb_array_elements(v_items) a
                 join public.portion p on p.dish_id = (a.value ->> 'id')::uuid
                where a.value ->> 'type' = 'dish') then
      raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
    end if;
    insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, location, state,
                                prepared_at, frozen_at, expires_at, source, dish_id, cooked_on, due_on, weight_known,
                                values_estimated)
    select v_household, d.label, coalesce(d.grams_per_part, 1), d.kcal_per_part, d.protein_per_part, 0, 0, 0,
           d.location, 'au_frais', v_now, case when d.location = 'congelateur' then v_now end,
           (j.due_on::timestamp at time zone 'Europe/Paris'), 'achete', d.id, v_today, j.due_on,
           d.grams_per_part is not null, d.values_estimated
      from jsonb_array_elements(v_items) a
     cross join lateral jsonb_to_record(a.value) as d0(id uuid, label text, parts int, place text,
                                                       kcal_per_part int, protein_per_part numeric,
                                                       grams_per_part numeric, values_estimated boolean,
                                                       best_before date)
     cross join lateral (select d0.*, case d0.place when 'freezer' then 'congelateur' else 'frigo' end as location) d
     -- la date d'emballage, inclusive ; sinon la règle d'une part cuite aujourd'hui (ou congelée aujourd'hui)
     cross join lateral (select coalesce(d.best_before + 1,
                                         private.jour_limite(d.location, 'au_frais', v_today,
                                                             case when d.location = 'congelateur' then v_today end,
                                                             null)) as due_on) j
     cross join generate_series(1, d.parts)
     where a.value ->> 'type' = 'dish';

    -- un identifiant déjà pris, ici ou dans un autre foyer, lève `unique_violation`
    insert into public.stock_item (id, household_id, label, quantity, unit, location, source, frozen_at, expires_at)
    select p.id, v_household, p.label, p.quantity, p.unit, l.location, 'manuel',
           case when l.location = 'congelateur' then v_now end,
           (coalesce(p.best_before + 1,
                     case when l.location = 'congelateur' then v_today + g.congelateur end)::timestamp
              at time zone 'Europe/Paris')
      from jsonb_array_elements(v_items) a
     cross join lateral jsonb_to_record(a.value) as p(id uuid, label text, place text, quantity numeric, unit text,
                                                     best_before date)
     cross join lateral (select case p.place when 'fridge' then 'frigo' when 'freezer' then 'congelateur'
                                             else 'placard' end as location) l
     cross join private.durees_de_garde() g
     where a.value ->> 'type' = 'product';

    return jsonb_build_object('status', 'ok', 'outcome', 'done', 'changes', v_changes, 'shopping_offers', v_offers,
                              'places', private.lieux_du_frigo(v_household, v_now),
                              'door', private.etat_du_frigo(v_household, v_now));
  exception
    when sqlstate 'PR001' then
      get stacked diagnostics v_status = message_text;
    when unique_violation then
      v_status := 'identifiant_deja_utilise';
  end;
  return jsonb_build_object('status', v_status)
      || case when v_status = 'produit_change'
              then jsonb_build_object('places', private.lieux_du_frigo(v_household, v_now)) else '{}' end;
end $$;

revoke all on function private.tg_stock_item_zz_version(), private.aliment_du_produit(uuid, text),
  private.tg_stock_item_aliment(), private.tg_aliment_lie_les_produits(), private.lieux_du_frigo(uuid, timestamptz),
  private.article_de_rangement(jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.range_des_produits(uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.range_des_produits(uuid, jsonb) to authenticated;
