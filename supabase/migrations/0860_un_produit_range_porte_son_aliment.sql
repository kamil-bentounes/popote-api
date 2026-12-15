-- ═══════════════════════════════════════════════════════════════════════════
-- 0860 · UN PRODUIT RANGÉ PORTE SON ALIMENT (défaut de la vérification finale, 15/12)
--
-- La liste de courses compte le stock par aliment (`food_id`, 0751) ; un produit rangé par
-- `public.range_des_produits` (0452 : à la main, après une photo, par Popote) n'en avait jamais : le lait, les œufs
-- et les pâtes rangés au placard ne couvraient aucune ligne, la liste les faisait racheter. L'API reconnaît
-- l'aliment que le nom du produit nomme sûrement, comme pour un ticket, et le donne dans la clé `food_id` du produit
-- (nulle ou un aliment du référentiel) ; la base l'écrit dans `stock_item.food_id`.
--
-- L'empreinte du lot ne compte pas `food_id` : l'aliment se déduit du nom, que l'empreinte compte déjà, et le même
-- lot rejoué après un changement du référentiel (ou un lot rangé avant cette migration) reste `already_done` au lieu
-- de devenir `identifiant_deja_utilise`.
--
-- NUMÉRO : tranche 0860-0869.
-- DROITS : `create or replace` garde ceux de 0452 (la fonction publique : `authenticated` seul), redits ici.
-- COMPATIBLE avec l'API en ligne : un produit sans clé `food_id` reste accepté, rangé sans aliment comme avant.
-- RETOUR ARRIÈRE : rejouer `private.article_de_rangement` et `public.range_des_produits` de 0452
--   (`create or replace`, avec leurs `revoke` et `grant`) ; les aliments déjà posés restent, justes.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.article_de_rangement(p_item jsonb) returns jsonb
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
    -- `food_id` : donné par l'API depuis 0860, absent avant
    if array_remove(v_keys, 'food_id') = array['best_before', 'id', 'label', 'place', 'quantity', 'type', 'unit']
       and p_item ->> 'place' in ('fridge', 'freezer', 'pantry')
       and jsonb_typeof(p_item -> 'unit') in ('null', 'string')
       and (jsonb_typeof(p_item -> 'food_id') is null or jsonb_typeof(p_item -> 'food_id') = 'null'
            or (jsonb_typeof(p_item -> 'food_id') = 'string' and pg_input_is_valid(p_item ->> 'food_id', 'uuid'))) then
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
        'quantity', v_number, 'unit', v_unit, 'best_before', (p_item ->> 'best_before')::date,
        'food_id', (p_item ->> 'food_id')::uuid);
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

create or replace function public.range_des_produits(p_batch uuid, p_items jsonb) returns jsonb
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
  v_contenu := private.empreinte_d_envoi((select jsonb_agg(a.value - 'food_id' order by a.ord)
                                            from jsonb_array_elements(v_items) with ordinality as a(value, ord)));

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
    -- un aliment que le référentiel n'a plus se perd : il aide la liste, il ne refuse jamais un rangement
    insert into public.stock_item (id, household_id, label, food_id, quantity, unit, location, source, frozen_at,
                                   expires_at)
    select p.id, v_household, p.label, (select f.id from public.food f where f.id = p.food_id), p.quantity, p.unit,
           l.location, 'manuel',
           case when l.location = 'congelateur' then v_now end,
           (coalesce(p.best_before + 1,
                     case when l.location = 'congelateur' then v_today + g.congelateur end)::timestamp
              at time zone 'Europe/Paris')
      from jsonb_array_elements(v_items) a
     cross join lateral jsonb_to_record(a.value) as p(id uuid, label text, place text, quantity numeric, unit text,
                                                     best_before date, food_id uuid)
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

revoke all on function private.article_de_rangement(jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.range_des_produits(uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.range_des_produits(uuid, jsonb) to authenticated;
