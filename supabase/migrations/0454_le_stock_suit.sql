-- ═══════════════════════════════════════════════════════════════════════════
-- 0454 · LE STOCK SUIT LA SAISIE (plan Semaine et Frigo, W16c, MS12c ; A-10 ; spec § 4.7, critère 19)
--
-- Une ligne `food` écrite par `private.ecrit_un_repas` prend sa quantité aux produits du foyer liés au même aliment
-- (`stock_item.aliment_id`, 0452), dans les trois lieux, la date la plus proche d'abord (`private.suit_le_stock`). La
-- quantité se prend dans l'unité du produit : la même unité (un pot, une pièce… par son mot, sans casse, accent ni
-- pluriel), entre g et kg ou entre ml, cl et l, ou par le poids de la ligne vers un produit compté en masse. Un produit
-- sans quantité ne compte pas ; un produit qui ne se convertit pas laisse la ligne `untouched` (« Je n'ai pas touché au
-- stock. »). Le stock ne descend jamais sous zéro et ne refuse jamais une saisie : à zéro, la ligne du produit part.
--
-- `meal_line_stock` garde chaque prise (le produit d'avant entier, la quantité prise dans son unité). Annuler la saisie
-- la rend (`private.rend_le_stock`, que W14 appellera avant de reprendre une ligne changée) :
--  - un produit encore là reçoit ce qui a été pris, converti dans son unité du moment ; sans quantité ou dans une unité
--    qui ne se convertit plus, il ne bouge pas ;
--  - un produit qu'une prise a vidé revient avec son identifiant, tel que la dernière prise l'a trouvé, à une version de
--    plus (un client qui l'avait lu avant ne l'écrit pas sans le relire) ;
--  - un produit dit « Fini » ou supprimé autrement ne revient pas.
--
-- La réponse de l'écriture porte `pantry: {outcome, lines}`, une ligne par ligne `food` qui avait des produits à suivre ;
-- `outcome` : `none` (rien à suivre), `untouched` dès qu'une ligne n'a pas été suivie, sinon `followed`. Le rejeu rend
-- `pantry: null` : il ne reprend rien.
--
-- Verrous : ceux de la saisie et de l'annulation (le repas, les parts, la case, la saisie), puis les produits concernés,
-- tous ensemble dans l'ordre de leurs identifiants, comme `range_des_produits` (0452) : deux repas qui mangent les mêmes
-- produits s'attendent, sans interblocage.
-- Données : une prise est à la personne dont c'est le repas (`export_my_data`, clé `meal_line_stocks`) ; elle part avec
-- la ligne du repas et se purge 8 jours après (une saisie s'annule jusqu'à son jour + 7) : `prises-de-stock-purge`,
-- chaque nuit. La table est fermée au client.
--
-- COMPATIBLE avec l'appli en ligne : table et fonctions neuves ; `ecrit_un_repas` et `annule_une_saisie` gardent leurs
-- signatures, leurs refus et leurs réponses, celle de l'écriture gagne la clé `pantry`. L'ancienne appli ne note pas
-- d'aliments : son stock ne bouge pas.
--
-- RETOUR ARRIÈRE :
--   select cron.unschedule('prises-de-stock-purge');
--   `create or replace private.ecrit_un_repas` avec la définition de 0451, `public.annule_une_saisie` avec celle de
--   0450 (les droits restent) ;
--   `create or replace public.export_my_data()` avec la définition d'avant (sans la clé `meal_line_stocks`) ;
--   drop function private.purge_des_prises_de_stock(timestamptz), private.rend_le_stock(uuid),
--     private.suit_le_stock(uuid, numeric, text), private.convertit(numeric, text, text);
--   drop table public.meal_line_stock;
--   le stock déjà pris reste pris : une saisie annulée ensuite ne le rend plus.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Les prises, fermées au client : seules les fonctions les lisent et les écrivent ─────────────────────────
create table public.meal_line_stock (
  extra_id     uuid not null references public.meal_extra (id) on delete cascade,
  product_id   uuid not null,
  household_id uuid not null references public.household (id) on delete cascade,
  person_id    uuid not null references public.user_profile (id) on delete cascade,
  product      jsonb not null,
  taken        numeric not null check (taken > 0),
  emptied      boolean not null,
  created_at   timestamptz not null,
  primary key (extra_id, product_id)
);
create index meal_line_stock_purge on public.meal_line_stock (created_at);
create index meal_line_stock_product on public.meal_line_stock (product_id);
comment on table public.meal_line_stock is
  'A-10 : ce qu''une ligne de repas a pris à un produit du stock, rendu à l''annulation ; purgé à 8 jours.';
comment on column public.meal_line_stock.product_id is 'Sans clé étrangère : la ligne du produit part à zéro.';
comment on column public.meal_line_stock.person_id is 'La personne dont c''est le repas, pas celle qui l''a noté.';
comment on column public.meal_line_stock.product is 'La ligne `stock_item` entière avant la prise.';
comment on column public.meal_line_stock.taken is 'Dans l''unité du produit au moment de la prise.';
comment on column public.meal_line_stock.emptied is
  'La prise a vidé le produit, et il n''est pas revenu depuis : l''annulation le fait revenir.';

alter table public.meal_line_stock enable row level security;
alter table public.meal_line_stock force row level security;

revoke all on table public.meal_line_stock
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. Les unités ───────────────────────────────────────────────────────────
-- Une quantité dite dans une unité, dans une autre : null si elles ne se convertissent pas. Un mot se compare sans
-- casse, accent, espace autour ni marque du pluriel (« Œufs » est « œuf »).
create function private.convertit(p_amount numeric, p_from text, p_to text) returns numeric
language sql immutable parallel safe set search_path = pg_catalog as $$
  with mesures (mot, grandeur, facteur) as (
         values ('g', 'masse', 1), ('kg', 'masse', 1000), ('ml', 'volume', 1), ('cl', 'volume', 10),
                ('l', 'volume', 1000)),
       mots (de, vers) as (
         select regexp_replace(public.nom_comparable(p_from), '[sx]$', ''),
                regexp_replace(public.nom_comparable(p_to), '[sx]$', ''))
  select case when d.grandeur = v.grandeur then trim_scale(p_amount * d.facteur / v.facteur)
              when m.de = m.vers and m.de <> '' then p_amount end
    from mots m
    left join mesures d on d.mot = m.de
    left join mesures v on v.mot = m.vers
$$;

-- ── 3. Prendre au stock ─────────────────────────────────────────────────────
-- Ce qu'une ligne `food` (l'extra écrit à sa place, `p_amount` en `p_unit`) prend aux produits de son aliment, que
-- l'appelant a verrouillés dans l'ordre de leurs identifiants. Null quand aucun produit de l'aliment n'a de quantité.
create function private.suit_le_stock(p_extra uuid, p_amount numeric, p_unit text) returns jsonb
language plpgsql volatile security invoker set search_path = public, pg_temp as $$
declare
  v_now constant timestamptz := public.maintenant();
  v_extra record;
  v_product public.stock_item;
  v_rest numeric := p_amount;
  v_rest_grams numeric;
  v_need numeric;
  v_by_weight boolean;
  v_taken numeric;
  v_after numeric;
  v_counted boolean := false;
  v_products jsonb := '[]';
begin
  select x.household_id, x.aliment_id, x.grams, l.item_index, e.person_id into v_extra
    from public.meal_extra x
    join public.meal_entry_line l on l.extra_id = x.id
    join public.meal_entry e on e.id = l.entry_id
   where x.id = p_extra;
  if v_extra.aliment_id is null then
    return null;
  end if;
  v_rest_grams := v_extra.grams;

  for v_product in
    select * from public.stock_item s
     where s.household_id = v_extra.household_id and s.aliment_id = v_extra.aliment_id
       and s.quantity is not null and s.unit is not null
     order by s.expires_at nulls last, s.created_at, s.id
       for update
  loop
    v_counted := true;
    exit when v_rest <= 0 or v_rest_grams <= 0;
    -- Dans l'unité de la ligne si elle se convertit, sinon par le poids de la ligne vers un produit compté en masse.
    v_need := private.convertit(v_rest, p_unit, v_product.unit);
    v_by_weight := v_need is null;
    if v_by_weight then
      v_need := private.convertit(v_rest_grams, 'g', v_product.unit);
    end if;
    continue when v_need is null;
    v_taken := trim_scale(round(least(v_need, v_product.quantity), 6));
    continue when v_taken <= 0;

    v_after := trim_scale(v_product.quantity - v_taken);
    insert into public.meal_line_stock (extra_id, product_id, household_id, person_id, product, taken, emptied,
                                        created_at)
    values (p_extra, v_product.id, v_extra.household_id, v_extra.person_id, to_jsonb(v_product), v_taken,
            v_after = 0, v_now);
    if v_after = 0 then
      delete from public.stock_item s where s.id = v_product.id;
    else
      update public.stock_item s set quantity = v_after where s.id = v_product.id;
    end if;
    v_products := v_products || jsonb_build_object(
      'product_id', v_product.id, 'label', v_product.label,
      'place', case v_product.location when 'frigo' then 'fridge' when 'congelateur' then 'freezer' else 'pantry' end,
      'unit', v_product.unit, 'before', v_product.quantity, 'after', v_after);

    exit when v_after > 0;
    -- Le produit vidé, il reste à prendre au suivant : dans l'unité de la ligne et en grammes, chaque compte exact
    -- tant que les produits se prennent par lui.
    if v_by_weight then
      v_rest_grams := v_rest_grams - private.convertit(v_taken, v_product.unit, 'g');
      v_rest := round(v_rest_grams * p_amount / v_extra.grams, 6);
    else
      v_rest := v_rest - private.convertit(v_taken, v_product.unit, p_unit);
      v_rest_grams := round(v_rest * v_extra.grams / p_amount, 6);
    end if;
  end loop;

  if not v_counted then
    return null;
  end if;
  return jsonb_build_object('index', v_extra.item_index,
                            'outcome', case when v_products = '[]' then 'untouched' else 'followed' end,
                            'products', v_products);
end $$;
comment on function private.suit_le_stock(uuid, numeric, text) is
  'A-10 : une ligne de repas prend sa quantité aux produits de son aliment, la date la plus proche d''abord.';

-- ── 4. Rendre au stock ──────────────────────────────────────────────────────
-- Ce que l'extra avait pris revient à ses produits, que l'appelant a verrouillés dans l'ordre de leurs identifiants ;
-- ses prises s'effacent.
create function private.rend_le_stock(p_extra uuid) returns void
language plpgsql volatile security invoker set search_path = public, pg_temp as $$
declare
  v_now constant timestamptz := public.maintenant();
  v_take public.meal_line_stock;
  v_product public.stock_item;
  v_last jsonb;
  v_back numeric;
begin
  for v_take in select * from public.meal_line_stock k where k.extra_id = p_extra order by k.product_id loop
    select * into v_product from public.stock_item s where s.id = v_take.product_id for update;
    if found then
      v_back := private.convertit(v_take.taken, v_take.product ->> 'unit', v_product.unit);
      if v_product.quantity is not null and v_back is not null then
        update public.stock_item s set quantity = trim_scale(s.quantity + v_back) where s.id = v_product.id;
      end if;
    else
      -- Parti à zéro, il revient tel que la prise qui l'a vidé l'a trouvé ; dit « Fini » ou supprimé autrement, il
      -- n'a pas de telle prise. Une course ou un aliment de référence supprimé entre-temps ne revient pas avec lui.
      select k.product into v_last from public.meal_line_stock k
       where k.product_id = v_take.product_id and k.emptied
       order by k.created_at desc
       limit 1;
      v_back := private.convertit(v_take.taken, v_take.product ->> 'unit', v_last ->> 'unit');
      if v_back is not null then
        perform set_config('popote.produit', 'rendu', true);
        -- Deux annulations à la fois : la seconde attend la ligne rendue par la première, puis y ajoute.
        insert into public.stock_item as s
        select * from jsonb_populate_record(null::public.stock_item, v_last || jsonb_build_object(
          'quantity', v_back, 'version', (v_last ->> 'version')::int + 1,
          'shopping_item_id', (select to_jsonb(i.id) from public.shopping_item i
                                where i.id = (v_last ->> 'shopping_item_id')::uuid),
          'food_id', (select to_jsonb(f.id) from public.food f where f.id = (v_last ->> 'food_id')::uuid),
          'updated_at', v_now))
        on conflict (id) do update set quantity = trim_scale(s.quantity + excluded.quantity)
          where s.household_id = excluded.household_id and s.unit = excluded.unit and s.quantity is not null;
        perform set_config('popote.produit', '', true);
        -- Revenu, il n'est plus vidé par ces prises : dit « Fini » ensuite, il ne reviendra pas.
        update public.meal_line_stock k set emptied = false where k.product_id = v_take.product_id and k.emptied;
      end if;
    end if;
  end loop;
  delete from public.meal_line_stock k where k.extra_id = p_extra;
end $$;
comment on function private.rend_le_stock(uuid) is
  'A-10 : ce qu''une ligne de repas avait pris revient au stock ; un produit vidé par elle revient.';

-- ── 5. Écrire un repas : le stock suit ──────────────────────────────────────
-- Le corps de 0451 ; les lignes `food` écrites, chacune prend au stock, dans l'ordre des lignes, et la réponse le dit.
create or replace function private.ecrit_un_repas(
  p_for uuid, p_by uuid, p_entry uuid, p_day date, p_meal text, p_habit uuid, p_items jsonb, p_part_fate text,
  p_replaces_planned boolean default false
) returns jsonb
language plpgsql volatile security invoker set search_path = public, pg_temp as $$
declare
  v_household constant uuid := (select u.household_id from public.user_profile u where u.id = p_by);
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_lines jsonb;
  v_dish jsonb;
  v_contenu bytea;
  v_portion uuid;
  v_eligible boolean;
  v_locked uuid[];
  v_slot_id uuid;
  v_slot_state text;
  v_slot_portion uuid;
  v_slot_created boolean;
  v_eaten_at timestamptz;
  v_extras jsonb;
  v_chosen uuid[];
  v_part public.portion;
  v_version_after int;
  v_noted boolean;
  v_kind text := 'addition';
  v_lost jsonb := '[]';
  v_existing public.meal_entry;
  v_fate jsonb;
  v_refusal jsonb;
  v_status text;
  v_extra jsonb;
  v_followed jsonb;
  v_pantry jsonb := '[]';
begin
  if v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if not exists (select 1 from public.user_profile u where u.id = p_for and u.household_id = v_household) then
    return jsonb_build_object('status', 'introuvable');
  end if;

  if jsonb_typeof(p_items) = 'array' then
    if jsonb_array_length(p_items) between 1 and 20 then
      select jsonb_agg(private.ligne_de_repas(i.value) order by i.n) into v_lines
        from jsonb_array_elements(p_items) with ordinality as i (value, n);
    end if;
  end if;
  v_chosen := array(select (l ->> 'portion_id')::uuid from jsonb_array_elements(v_lines) l
                     where l ->> 'type' = 'chosen_portion');
  if p_entry is null or v_lines is null or v_lines @> '[null]'
     or (p_habit is not null
         and not exists (select 1 from public.habit h where h.id = p_habit and h.person_id = p_by))
     or (select count(*) from jsonb_array_elements(v_lines) l
          where l ->> 'type' in ('planned_dish', 'stock_dish')) > 1
     -- Une part choisie se mange une fois, et jamais en plus d'elle-même.
     or (select count(distinct c) from unnest(v_chosen) as c) <> cardinality(v_chosen)
     or exists (select 1 from jsonb_array_elements(v_lines) l
                 where l ->> 'type' = 'planned_dish' and (l ->> 'portion_id')::uuid = any(v_chosen))
     or p_part_fate not in ('fridge', 'freezer', 'trash') then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  if p_day is null or not coalesce(p_meal in ('dejeuner', 'diner'), false)
     or p_day not between v_today - 7 and v_today then
    return jsonb_build_object('status', 'cible_impossible');
  end if;

  -- Le plat prévu désigne sa part ; celui du stock désigne un groupe de parts, dont la part sera choisie sous verrou.
  v_portion := (select (l ->> 'portion_id')::uuid from jsonb_array_elements(v_lines) l
                 where l ->> 'type' = 'planned_dish');
  v_dish := (select l -> 'dish' from jsonb_array_elements(v_lines) l where l ->> 'type' = 'stock_dish');
  -- Sans devenir ni remplacement, l'empreinte de 0286 : une saisie déjà écrite se rejoue toujours. Le remplacement y
  -- entre : le même identifiant ne se rejoue pas d'une route à l'autre.
  v_contenu := sha256(convert_to(
    (jsonb_build_object('day', p_day, 'meal', p_meal, 'habit_id', p_habit, 'items', v_lines)
     || case when p_part_fate is not null then jsonb_build_object('part_fate', p_part_fate) else '{}' end
     || case when p_replaces_planned then jsonb_build_object('replaces_planned', true) else '{}' end)::text,
    'UTF8'));

  perform private.verrouille_le_repas(p_for, p_day, p_meal);

  begin
    -- Les parts d'abord (celle de la ligne, les parts choisies, celles du plat du stock et celle que porte la case), puis
    -- la case : l'ordre de `mange_une_part`.
    select s.portion_id into v_slot_portion
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = p_for and s.day = p_day and s.meal = p_meal;
    select coalesce(array_agg(p.id), '{}') into v_locked
      from (select p.id from public.portion p
             where p.household_id = v_household
               and (p.id in (v_portion, v_slot_portion) or p.id = any(v_chosen)
                    or (p.label = v_dish ->> 'label' and p.recipe_id is not distinct from (v_dish ->> 'recipe_id')::uuid
                        and p.location = v_dish ->> 'location' and p.state = v_dish ->> 'state'))
             order by p.id
               for update) p;
    select s.id, s.state, s.portion_id into v_slot_id, v_slot_state, v_slot_portion
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = p_for and s.day = p_day and s.meal = p_meal
       for update;

    insert into public.meal_entry (id, household_id, person_id, noted_by, day, meal, kind, habit_id, contenu)
    values (p_entry, v_household, p_for, p_by, p_day, p_meal, 'addition', p_habit, v_contenu)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.meal_entry e where e.id = p_entry;
      if v_existing.person_id is distinct from p_for or v_existing.noted_by is distinct from p_by
         or v_existing.contenu <> v_contenu then
        raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
      end if;
      return jsonb_build_object(
        'status', 'ok', 'replay', true, 'outcome', 'already_done',
        -- Une pierre tombale n'a jamais été rendue ; une saisie annulée depuis, si.
        'entry', case when not v_existing.tombstone
                      then jsonb_build_object('id', v_existing.id, 'version', v_existing.version,
                                              'kind', v_existing.kind, 'day', v_existing.day,
                                              'meal', private.repas_de_l_api(v_existing.meal)) end,
        'lines', private.lignes_rendues(v_household, p_entry, v_lines, 'already_noted', 'already_noted',
                                        coalesce(v_existing.portion_id, v_portion)),
        'release_offer', null, 'lost_meals', '[]'::jsonb, 'replacement_offers', '[]'::jsonb,
        'pantry', null);
    end if;

    -- Les aliments du foyer, gardés jusqu'à leur copie, puis la copie de chaque ligne `food` ou `free`, à sa place.
    perform 1 from public.aliment a
      where a.household_id = v_household
        and a.id in (select (l ->> 'food_id')::uuid from jsonb_array_elements(v_lines) l where l ->> 'type' = 'food')
      order by a.id
        for key share;
    select coalesce(jsonb_agg(jsonb_build_object('id', gen_random_uuid(), 'index', l.n - 1)
                              || case l.value ->> 'type'
                                   when 'food' then private.extra_d_un_aliment(l.value, a)
                                   else jsonb_build_object('label', l.value -> 'label', 'aliment_id', null,
                                                           'grams', l.value -> 'grams', 'kcal', l.value -> 'kcal',
                                                           'protein_g', l.value -> 'protein_g', 'carb_g', 0,
                                                           'fat_g', 0, 'fiber_g', 0,
                                                           'estimated', l.value -> 'estimated') end
                              order by l.n), '[]')
      into v_extras
      from jsonb_array_elements(v_lines) with ordinality as l (value, n)
      left join public.aliment a
        on l.value ->> 'type' = 'food' and a.id = (l.value ->> 'food_id')::uuid and a.household_id = v_household
     where l.value ->> 'type' in ('food', 'free');
    if v_extras @> '[null]' then
      raise exception 'donnees_invalides' using errcode = 'PR001';
    end if;

    -- Les parts choisies, relues sous verrou : jamais celle que porte le repas, sauf quand elles le remplacent ; du
    -- foyer, à la version lue, puis bonnes à manger ; une part à jeter ne l'est que reconnue mangée (`expired_ok`) sur un
    -- repas passé (A-1). Chacune devient l'extra de sa ligne, à ses valeurs.
    if cardinality(v_chosen) > 0 then
      if not p_replaces_planned and v_slot_portion = any(v_chosen) then
        raise exception 'donnees_invalides' using errcode = 'PR001';
      end if;
      if (select count(*) from unnest(v_locked) as l where l = any(v_chosen)) <> cardinality(v_chosen) then
        raise exception 'part_plus_disponible' using errcode = 'PR001';
      end if;
      if exists (select 1 from jsonb_array_elements(v_lines) l
                   join public.portion p on p.id = (l ->> 'portion_id')::uuid
                  where l ->> 'type' = 'chosen_portion' and p.version <> (l ->> 'portion_version')::int) then
        raise exception 'parts_changees' using errcode = 'PR001';
      end if;
      v_refusal := (
        select jsonb_build_object('status', 'part_non_eligible', 'parts', jsonb_agg(jsonb_build_object(
                 'portion_id', p.id,
                 'reason', case p.state when 'mangee' then 'eaten' when 'jetee' then 'discarded' else 'to_discard' end)
                 order by p.id))
          from jsonb_array_elements(v_lines) l
          join public.portion p on p.id = (l ->> 'portion_id')::uuid
         where l ->> 'type' = 'chosen_portion'
           and (p.state not in ('au_frais', 'decongelee')
                or (p.due_on <= v_today
                    and not ((l ->> 'expired_ok')::boolean and private.fin_du_repas(p_day, p_meal) <= v_now)))
        having count(*) > 0);
      if v_refusal is not null then
        raise exception 'part_non_eligible' using errcode = 'PR001';
      end if;
      select v_extras || jsonb_agg(jsonb_build_object(
               'id', gen_random_uuid(), 'index', l.n - 1, 'label', p.label, 'aliment_id', null,
               'grams', case when p.weight_known then p.grams end, 'kcal', p.kcal, 'protein_g', p.protein_g,
               'carb_g', p.carb_g, 'fat_g', p.fat_g, 'fiber_g', p.fiber_g, 'estimated', p.values_estimated))
        into v_extras
        from jsonb_array_elements(v_lines) with ordinality as l (value, n)
        join public.portion p on p.id = (l.value ->> 'portion_id')::uuid
       where l.value ->> 'type' = 'chosen_portion';
    end if;

    -- « Rien mangé » est une réponse entière : rien ne s'y ajoute, il s'annule d'abord.
    if exists (select 1 from public.meal_entry e
                where e.person_id = p_for and e.day = p_day and e.meal = p_meal
                  and e.kind = 'nothing' and e.cancelled_at is null) then
      raise exception 'repas_deja_note' using errcode = 'PR001';
    end if;
    v_noted := v_slot_state is not distinct from 'mange'
               or exists (select 1 from public.meal_entry e
                           where e.person_id = p_for and e.day = p_day and e.meal = p_meal
                             and e.kind = 'meal' and e.cancelled_at is null);
    if v_noted then
      if v_dish is not null then
        raise exception 'repas_deja_note' using errcode = 'PR001';
      end if;
      if v_extras = '[]' then
        update public.meal_entry set finalisee = true, tombstone = true where id = p_entry;
        update public.meal_entry set cancelled_at = v_now, version = 2 where id = p_entry;
        return jsonb_build_object(
          'status', 'ok', 'replay', false, 'outcome', 'already_done', 'entry', null,
          'lines', private.lignes_rendues(v_household, p_entry, v_lines, 'already_noted', 'already_noted', v_portion),
          'release_offer', null, 'lost_meals', '[]'::jsonb, 'replacement_offers', '[]'::jsonb,
          'pantry', jsonb_build_object('outcome', 'none', 'lines', '[]'::jsonb));
      end if;
      -- Une saisie de repas vivante sans case (retirée par un autre chemin) : les extras n'auraient nulle part où aller.
      if v_slot_id is null then
        raise exception 'repas_change' using errcode = 'PR001';
      end if;
      update public.meal_entry set finalisee = true where id = p_entry;
    elsif not p_replaces_planned and v_portion is null and v_dish is null and cardinality(v_chosen) > 0
          and v_slot_state = 'prevu'
          and (v_slot_portion is not null
               or exists (select 1 from public.meal_extra x where x.meal_slot_id = v_slot_id and x.planifie)) then
      -- Manger en plus d'un repas prévu (D23) : le repas prévu reste prévu, la saisie n'y ajoute que ses extras.
      update public.meal_entry set finalisee = true where id = p_entry;
    else
      v_kind := 'meal';
      if v_portion is not null then
        if v_slot_state is distinct from 'prevu' or v_slot_portion is null then
          raise exception 'aucun_plat_prevu' using errcode = 'PR001';
        end if;
        if v_slot_portion <> v_portion then
          raise exception 'repas_change' using errcode = 'PR001';
        end if;
        if not exists (select 1 from public.portion p where p.id = v_portion and p.state in ('au_frais', 'decongelee')) then
          raise exception 'part_plus_disponible' using errcode = 'PR001';
        end if;
        -- A-1 : à jeter, elle ne se mange plus ; seul le repas passé où elle était prévue la reconnaît mangée (B2).
        if private.fin_du_repas(p_day, p_meal) > v_now
           and exists (select 1 from public.portion p where p.id = v_portion and p.due_on <= v_today) then
          raise exception 'part_non_eligible' using errcode = 'PR001';
        end if;
      elsif v_dish is not null then
        -- Les parts du plat que je peux prendre, bonnes d'abord : une part à jeter n'est jamais prise (A-1), mais si
        -- elle seule reste, le refus le dit (`part_non_eligible`) plutôt que de dire le plat parti.
        select p.id, p.due_on > v_today into v_portion, v_eligible
          from public.portion p
         where p.id = any(v_locked)
           and p.label = v_dish ->> 'label' and p.recipe_id is not distinct from (v_dish ->> 'recipe_id')::uuid
           and p.location = v_dish ->> 'location' and p.state = v_dish ->> 'state'
           and not p.id = any(v_chosen)
           and (p.id = v_slot_portion or p.for_user_id = p_for or p.for_user_id is null)
           and not exists (select 1 from public.meal_slot s
                            where s.portion_id = p.id and s.state = 'prevu' and s.id is distinct from v_slot_id)
         -- Une part qui attend la réponse d'un autre membre se prend, mais en dernier (D20).
         order by p.due_on > v_today desc,
                  exists (select 1 from public.part_fate_pending f where f.portion_id = p.id and f.person_id <> p_for),
                  case when p.id = v_slot_portion then 0 when p.for_user_id = p_for then 1 else 2 end,
                  p.expires_at, p.id
         limit 1;
        if v_portion is null then
          raise exception 'part_plus_disponible' using errcode = 'PR001';
        end if;
        if not v_eligible then
          raise exception 'part_non_eligible' using errcode = 'PR001';
        end if;
      end if;

      -- À l'heure habituelle du repas, ou maintenant si elle n'est pas encore passée (D17 : les 12 h et 19 h ne datent
      -- que `eaten_at`). Le déclencheur consomme la part ; un repas que seuls des aliments décrivent n'en porte aucune.
      v_eaten_at := least(private.moment_du_repas(p_day, p_meal), v_now);
      v_slot_created := v_slot_id is null;
      if v_slot_created then
        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at, portion_id)
        values (v_household, p_for, p_day, p_meal, 'mange', v_eaten_at, v_portion)
        on conflict on constraint meal_slot_unique do nothing
        returning id into v_slot_id;
        if v_slot_id is null then
          raise exception 'repas_change' using errcode = 'PR001';
        end if;
      else
        update public.meal_slot
           set state = 'mange', eaten_at = v_eaten_at, portion_id = v_portion
         where id = v_slot_id;
      end if;
      update public.meal_entry
         set kind = 'meal', portion_id = v_portion, prev_portion_id = v_slot_portion, prev_state = v_slot_state,
             slot_created = v_slot_created, finalisee = true
       where id = p_entry;
      -- D21 : la part mangée quitte les autres repas prévus qui la portaient encore (réservée deux fois) ; un autre
      -- membre en est averti.
      if v_portion is not null then
        v_lost := private.prend_la_part_des_autres(v_portion, p_for, v_slot_id, v_now);
      end if;

      delete from public.part_fate_pending f where f.portion_id = v_portion;
      -- D20 : la part que la case portait et qu'on ne mange pas ne la suit plus (la case `mange` ne porte que la part
      -- mangée, que le déclencheur consomme) ; son sort est la réponse donnée, ou une question qui attend. Choisie, elle
      -- est mangée avec les autres : il n'y a rien à décider.
      if v_slot_portion is distinct from v_portion and v_slot_portion is not null
         and not v_slot_portion = any(v_chosen) then
        -- Lue avant le verrou de la case : une part posée entre-temps n'est pas verrouillée.
        if not v_slot_portion = any(v_locked) then
          raise exception 'repas_change' using errcode = 'PR001';
        end if;
        v_fate := private.decide_du_devenir(v_slot_portion, p_for, p_day, p_meal, p_part_fate, v_now);
        if v_fate ? 'refusal' then
          v_refusal := jsonb_build_object('status', 'devenir_non_eligible', 'parts', jsonb_build_array(
            jsonb_build_object('portion_id', v_slot_portion, 'reason', v_fate ->> 'refusal')));
          raise exception 'devenir_non_eligible' using errcode = 'PR001';
        end if;
      end if;
    end if;

    -- Chaque part choisie lâche d'abord les repas qui la portaient, sort du congélateur s'il le faut, puis est mangée.
    for v_part in select * from public.portion p where p.id = any(v_chosen) order by p.id loop
      v_lost := v_lost || private.prend_la_part_des_autres(v_part.id, p_for, v_slot_id, v_now);
      if v_part.location = 'congelateur' then
        update public.portion set location = 'frigo' where id = v_part.id;
      end if;
      update public.portion set state = 'mangee' where id = v_part.id returning version into v_version_after;
      insert into public.meal_entry_portion (entry_id, portion_id, before, version_after)
      values (p_entry, v_part.id,
              jsonb_build_object('location', v_part.location, 'state', v_part.state,
                                 'taken_out_on', v_part.taken_out_on, 'due_on', v_part.due_on,
                                 'frozen_at', v_part.frozen_at, 'expires_at', v_part.expires_at),
              v_version_after);
    end loop;
    delete from public.part_fate_pending f where f.portion_id = any(v_chosen);

    insert into public.meal_extra (id, household_id, meal_slot_id, label, aliment_id, grams, kcal, protein_g, carb_g,
                                   fat_g, fiber_g, planifie)
    select (x ->> 'id')::uuid, v_household, v_slot_id, x ->> 'label', (x ->> 'aliment_id')::uuid,
           (x ->> 'grams')::numeric, (x ->> 'kcal')::numeric, (x ->> 'protein_g')::numeric, (x ->> 'carb_g')::numeric,
           (x ->> 'fat_g')::numeric, (x ->> 'fiber_g')::numeric, false
      from jsonb_array_elements(v_extras) x;
    insert into public.meal_entry_line (entry_id, extra_id, item_index, estimated)
    select p_entry, (x ->> 'id')::uuid, (x ->> 'index')::smallint, (x ->> 'estimated')::boolean
      from jsonb_array_elements(v_extras) x;

    -- A-10 : chaque ligne `food` prend au stock, dans l'ordre des lignes ; les produits de leurs aliments sont
    -- verrouillés d'abord, tous ensemble, dans l'ordre de leurs identifiants (celui de `range_des_produits`).
    perform 1 from public.stock_item s
      where s.household_id = v_household
        and s.aliment_id in (select (x ->> 'aliment_id')::uuid from jsonb_array_elements(v_extras) x)
      order by s.id
        for update;
    for v_extra in select x from jsonb_array_elements(v_extras) x
                    where x ->> 'aliment_id' is not null
                    order by (x ->> 'index')::int loop
      v_followed := private.suit_le_stock(
        (v_extra ->> 'id')::uuid, (v_lines -> (v_extra ->> 'index')::int #>> '{quantity,amount}')::numeric,
        v_lines -> (v_extra ->> 'index')::int #>> '{quantity,unit}');
      if v_followed is not null then
        v_pantry := v_pantry || jsonb_build_array(v_followed);
      end if;
    end loop;

    update public.habit set times_used = times_used + 1, last_used_at = v_now where id = p_habit;

    return jsonb_build_object(
      'status', 'ok', 'replay', false,
      'outcome', case when v_noted and v_portion is not null then 'partly_done' else 'done' end,
      'entry', jsonb_build_object('id', p_entry, 'version', 1, 'kind', v_kind,
                                  'day', p_day, 'meal', private.repas_de_l_api(p_meal)),
      'lines', private.lignes_rendues(v_household, p_entry, v_lines,
                                      case when v_noted then 'already_noted' else 'noted' end, 'noted', v_portion),
      'release_offer', v_fate -> 'offer',
      'lost_meals', (select coalesce(jsonb_agg(jsonb_build_object('day', x.day, 'meal', private.repas_de_l_api(x.meal),
                                                                  'person_id', x.person_id)
                                               order by x.day, x.meal = 'diner', x.person_id), '[]')
                       from jsonb_to_recordset(v_lost) as x (day date, meal text, person_id uuid)),
      'replacement_offers', private.offres_de_remplacement(v_household, v_lost, v_now),
      'pantry', jsonb_build_object(
        'outcome', case when v_pantry @> '[{"outcome": "untouched"}]' then 'untouched'
                        when v_pantry <> '[]' then 'followed' else 'none' end,
        'lines', v_pantry));
  -- `PR001` : un refus de cette fonction, dit dans `v_refusal` s'il porte plus que son statut ; toute autre erreur
  -- remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    get stacked diagnostics v_status = message_text;
  end;
  return coalesce(v_refusal, jsonb_build_object('status', v_status));
end $$;

comment on function private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean) is
  'Le corps de note_un_repas pour un membre du foyer de qui note (A-2), avec le devenir de la part prévue (D20), les '
  'parts prises aux autres repas (D21), les parts mangées en plus (D23) ou à la place du repas prévu (S8), et le '
  'stock qui suit les lignes d''aliments (A-10).';

-- ── 6. Annuler une saisie : le stock revient ────────────────────────────────
-- Le corps de 0450 ; avant que les extras de la saisie partent, ce qu'ils avaient pris revient au stock.
create or replace function public.annule_une_saisie(p_entry uuid, p_version int, p_today_day date, p_today_meal text)
returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_entry public.meal_entry;
  v_slot public.meal_slot;
  v_restored boolean;
  v_replay boolean := false;
  v_status text;
  v_extra uuid;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;

  select * into v_entry from public.meal_entry e
   where e.id = p_entry and e.household_id = v_household and e.finalisee and not e.tombstone;
  if not found then
    return jsonb_build_object('status', 'saisie_introuvable');
  end if;
  if v_entry.day < v_today - 7 then
    return jsonb_build_object('status', 'cible_impossible');
  end if;

  perform private.verrouille_le_repas(v_entry.person_id, v_entry.day, v_entry.meal);

  begin
    perform 1 from public.portion p
      where p.household_id = v_household
        and (p.id in (v_entry.portion_id, v_entry.prev_portion_id)
             or p.id in (select m.portion_id from public.meal_entry_portion m where m.entry_id = p_entry))
      order by p.id
        for update;
    select * into v_slot from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = v_entry.person_id and s.day = v_entry.day
       and s.meal = v_entry.meal
       for update;
    -- Relue sous les verrous : une annulation concurrente l'a peut-être annulée, une part disparue l'a peut-être changée.
    select * into v_entry from public.meal_entry e where e.id = p_entry for update;

    if v_entry.cancelled_at is not null then
      if p_version is distinct from v_entry.version - 1 then
        raise exception 'saisie_perimee' using errcode = 'PR001';
      end if;
      v_replay := true;
      v_restored := v_entry.restored_planned;
    else
      if p_version is distinct from v_entry.version then
        raise exception 'saisie_perimee' using errcode = 'PR001';
      end if;
      if exists (select 1 from public.meal_entry e
                  where e.person_id = v_entry.person_id and e.household_id = v_household and e.day = v_entry.day
                    and e.meal = v_entry.meal and e.finalisee and e.cancelled_at is null
                    and (e.created_at, e.id) > (v_entry.created_at, v_entry.id)) then
        raise exception 'saisie_non_derniere' using errcode = 'PR001';
      end if;
      if exists (select 1 from public.meal_entry_portion m
                   join public.portion p on p.id = m.portion_id
                  where m.entry_id = p_entry and (p.state <> 'mangee' or p.version <> m.version_after)) then
        raise exception 'part_plus_disponible' using errcode = 'PR001';
      end if;
      update public.portion p
         set state = case m.before ->> 'location' when 'congelateur' then 'decongelee' else m.before ->> 'state' end
        from public.meal_entry_portion m
       where m.entry_id = p_entry and p.id = m.portion_id;

      -- A-10 : les produits que ses lignes avaient pris, verrouillés dans l'ordre de leurs identifiants comme à la
      -- saisie, puis ce qu'elles avaient pris y revient.
      perform 1 from public.stock_item s
        where s.id in (select k.product_id from public.meal_line_stock k
                         join public.meal_entry_line l on l.extra_id = k.extra_id
                         join public.meal_extra x on x.id = l.extra_id
                        where l.entry_id = p_entry and x.meal_slot_id = v_slot.id)
        order by s.id
          for update;
      for v_extra in select l.extra_id from public.meal_entry_line l
                       join public.meal_extra x on x.id = l.extra_id
                      where l.entry_id = p_entry and x.meal_slot_id = v_slot.id
                      order by l.item_index loop
        perform private.rend_le_stock(v_extra);
      end loop;

      delete from public.meal_extra x
       using public.meal_entry_line l
       where l.entry_id = p_entry and x.id = l.extra_id and x.meal_slot_id = v_slot.id;

      delete from public.part_fate_pending f
       where f.portion_id = v_entry.prev_portion_id and f.person_id = v_entry.person_id
         and f.day = v_entry.day and f.meal = v_entry.meal;

      if v_entry.kind = 'addition' then
        v_restored := true;
      elsif v_entry.kind = 'nothing' then
        if v_slot.state = 'saute' and v_slot.portion_id is null then
          v_restored := exists (select 1 from public.portion p
                                 where p.id = v_entry.prev_portion_id and p.state in ('au_frais', 'decongelee')
                                   and not exists (select 1 from public.meal_slot o
                                                    where o.portion_id = p.id and o.state = 'prevu'
                                                      and o.id <> v_slot.id));
          update public.meal_slot
             set state = coalesce(v_entry.prev_state, 'prevu'),
                 portion_id = case when v_restored then v_entry.prev_portion_id end
           where id = v_slot.id
          returning * into v_slot;
        else
          -- Un autre chemin a déjà rempli le repas : il n'y a plus rien à défaire.
          v_restored := coalesce(v_slot.state <> 'saute' and v_slot.portion_id = v_entry.prev_portion_id, false);
        end if;
      elsif v_slot.state = 'mange' and v_slot.portion_id is not distinct from v_entry.portion_id then
        if v_entry.portion_id is not null
           and not exists (select 1 from public.portion p
                            where p.id = v_entry.portion_id and p.state = 'mangee'
                              and not exists (select 1 from public.meal_slot o
                                               where o.portion_id = p.id and o.state = 'mange' and o.id <> v_slot.id))
        then
          raise exception 'part_plus_disponible' using errcode = 'PR001';
        end if;
        perform private.rend_le_repas_mange(v_slot.id);
        v_restored := exists (select 1 from public.portion p
                               where p.id = v_entry.prev_portion_id and p.state in ('au_frais', 'decongelee')
                                 and not exists (select 1 from public.meal_slot o
                                                  where o.portion_id = p.id and o.state = 'prevu'
                                                    and o.id <> v_slot.id));
        update public.meal_slot
           set state = coalesce(v_entry.prev_state, 'prevu'),
               portion_id = case when v_restored then v_entry.prev_portion_id end
         where id = v_slot.id
        returning * into v_slot;
      else
        -- Un autre chemin a défait le repas, remis un autre plat ou retiré la case : il n'y a plus rien à défaire.
        v_restored := coalesce(v_slot.state <> 'mange' and v_slot.portion_id = v_entry.prev_portion_id, false);
      end if;

      if v_entry.slot_created and v_slot.state = 'prevu' and v_slot.portion_id is null
         and not exists (select 1 from public.meal_extra x where x.meal_slot_id = v_slot.id) then
        delete from public.meal_slot where id = v_slot.id;
      end if;
      update public.meal_entry
         set cancelled_at = v_now, version = version + 1, restored_planned = v_restored
       where id = p_entry
      returning * into v_entry;
    end if;

    return jsonb_build_object(
      'status', 'ok', 'replay', v_replay,
      'entry', jsonb_build_object('id', v_entry.id, 'version', v_entry.version, 'kind', v_entry.kind,
                                  'day', v_entry.day, 'meal', private.repas_de_l_api(v_entry.meal), 'cancelled', true),
      'restored_planned', v_restored,
      'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  -- `PR001` : un refus de cette fonction ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    get stacked diagnostics v_status = message_text;
  end;
  return jsonb_build_object('status', v_status, 'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
end $$;

-- ── 7. La purge, 8 jours après la prise ─────────────────────────────────────
create function private.purge_des_prises_de_stock(p_now timestamptz) returns integer
language sql volatile security definer set search_path = '' as $$
  with parties as (
    delete from public.meal_line_stock k where k.created_at < p_now - interval '8 days' returning 1
  )
  select count(*)::integer from parties;
$$;

-- Planification gardée comme 0181 : sans `pg_cron`, la migration passe et un avertissement le dit.
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('prises-de-stock-purge', '41 3 * * *',
                                      'select private.purge_des_prises_de_stock(now())')$q$;
    exception when others then
      raise warning 'LA PURGE DES PRISES DE STOCK N''EST PAS PLANIFIÉE : % (job « prises-de-stock-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DES PRISES DE STOCK N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > '
      'Extensions), puis : select cron.schedule(''prises-de-stock-purge'', ''41 3 * * *'', '
      '''select private.purge_des_prises_de_stock(now())'').';
  end if;
end $$;

-- ── 8. L'export de la personne : ses prises ─────────────────────────────────
-- `export_my_data` est `security definer` : les droits des tables ne comptent pas ici. La clé s'ajoute dans un objet de
-- plus : un appel de fonction prend au plus 100 arguments.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text := $ajout$  ) || jsonb_build_object(
    'meal_line_stocks', (select coalesce(jsonb_agg(jsonb_build_object(
                                  'extra_id', k.extra_id, 'product_id', k.product_id, 'product', k.product,
                                  'taken', k.taken, 'emptied', k.emptied, 'created_at', k.created_at)
                                order by k.created_at, k.extra_id, k.product_id), '[]'::jsonb)
                            from public.meal_line_stock k where k.person_id = auth.uid())
$ajout$;
begin
  if v_corps not like '%meal_line_stocks%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%meal_line_stocks%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── 9. Les droits ───────────────────────────────────────────────────────────
revoke all on function private.convertit(numeric, text, text), private.suit_le_stock(uuid, numeric, text),
  private.rend_le_stock(uuid), private.purge_des_prises_de_stock(timestamptz),
  private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.annule_une_saisie(uuid, int, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.annule_une_saisie(uuid, int, date, text) to authenticated;
