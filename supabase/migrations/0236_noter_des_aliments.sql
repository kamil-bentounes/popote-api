-- ═══════════════════════════════════════════════════════════════════════════
-- 0236 · NOTER UN REPAS : DES ALIMENTS ET DES LIGNES LIBRES (parcours « Aujourd'hui », A7b ; contrat P3/P4)
--
-- `public.note_un_repas` (0235) prend aussi des lignes `food` (un aliment de « Nos produits » et une quantité) et
-- `free` (un libellé et des valeurs dites par la personne). Chacune devient un extra du repas (`meal_extra`,
-- `planifie = false`) et une ligne de la saisie (`meal_entry_line`). Au plus une ligne de plat, et plus forcément une.
--  · Les valeurs d'un aliment (R15) sont calculées ICI, jamais reçues : grammes de la quantité (au gramme, ou en
--    pièces de l'unité de l'aliment), kcal à l'unité et le reste au dixième, demi vers le haut (`round` de numeric),
--    sur le calcul exact. `domain/valeurs.py` en est le miroir ; `tests/unit/vecteurs_valeurs.json` lie les deux.
--    Une copie : corriger l'aliment ensuite ne change pas le repas. Un aliment d'un autre foyer, inconnu, ou une
--    unité qui n'est pas la sienne : `donnees_invalides` (même refus, aucune fuite).
--  · Un repas pas encore noté que seuls des aliments décrivent est posé par eux : ma case, créée ou non, passe à
--    `mange` sans part (ce qu'elle portait reste dans la saisie), la saisie est un repas (`kind = 'meal'`).
--  · Sur un repas déjà noté, les extras s'ajoutent (`kind = 'addition'`, case et part intactes) ; le plat prévu dit
--    `already_noted` et la saisie rend `partly_done`. Un ajout n'a pas de clé naturelle : deux yaourts restent deux.
--  · Verrous : ceux de 0235 (parts, puis case), puis les aliments en partage de clé (ils ne disparaissent pas avant
--    leur copie), puis les extras, créés ici.
-- `meal_entry_line.item_index` : la place de la ligne dans l'envoi, pour rendre au rejeu les valeurs de chaque ligne.
-- `private.lignes_rendues` lit aussi les extras de la saisie et rend le résultat du plat et celui des extras.
--
-- COMPATIBLE avec l'appli en ligne : rien ne l'appelle encore ; la signature de `note_un_repas` ne change pas.
-- Aucune fonction n'écrivait encore de ligne de saisie : la colonne ne se remplit que pour des lignes posées à la main
-- (bancs d'essai), rangées par extra, avant de devenir `not null`.
--
-- RETOUR ARRIÈRE : rejouer les définitions de `private.ligne_de_repas`, `private.lignes_rendues(uuid, jsonb, text, uuid)`
-- et `public.note_un_repas` de 0235 (avec leurs droits), puis
--   drop function private.lignes_rendues(uuid, uuid, jsonb, text, text, uuid);
--   drop function private.extra_d_un_aliment(jsonb, public.aliment);
--   alter table public.meal_entry_line drop column item_index;
-- (les extras écrits restent ceux de leur case, comme ceux de l'ancienne appli).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.meal_entry_line add column item_index smallint;
update public.meal_entry_line l
   set item_index = r.rang
  from (select entry_id, extra_id, row_number() over (partition by entry_id order by extra_id) - 1 as rang
          from public.meal_entry_line) r
 where r.entry_id = l.entry_id and r.extra_id = l.extra_id;
alter table public.meal_entry_line
  alter column item_index set not null,
  add constraint meal_entry_line_item_index_check check (item_index between 0 and 19),
  add constraint meal_entry_line_item_index_unique unique (entry_id, item_index);

-- Une ligne envoyée, normalisée (ses seules clés, les identifiants en minuscules, les nombres à leur précision), ou
-- null si elle n'est pas lisible. Des `if` imbriqués : l'ordre d'évaluation d'un `and` n'est pas garanti, et lire les
-- clés d'un non-objet ou convertir un non-nombre lève.
create or replace function private.ligne_de_repas(p_item jsonb) returns jsonb
language plpgsql immutable security invoker set search_path = pg_catalog as $$
declare
  v_uuid constant text := '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';
  v_keys text[];
  v_dish jsonb;
  v_quantity jsonb;
  v_amount numeric;
  v_label text;
  v_kcal numeric;
  v_protein numeric;
  v_grams numeric;
begin
  if jsonb_typeof(p_item) is distinct from 'object' then
    return null;
  end if;
  v_keys := (select array_agg(k order by k) from jsonb_object_keys(p_item) as k);
  if p_item ->> 'type' = 'planned_dish' and v_keys = array['portion_id', 'type'] then
    if jsonb_typeof(p_item -> 'portion_id') = 'string' and p_item ->> 'portion_id' ~* v_uuid then
      return jsonb_build_object('type', 'planned_dish', 'portion_id', (p_item ->> 'portion_id')::uuid);
    end if;
  elsif p_item ->> 'type' = 'stock_dish' and v_keys = array['dish', 'type']
        and jsonb_typeof(p_item -> 'dish') = 'object' then
    v_dish := p_item -> 'dish';
    if (select array_agg(k order by k) from jsonb_object_keys(v_dish) as k)
         = array['label', 'location', 'recipe_id', 'state']
       and jsonb_typeof(v_dish -> 'label') = 'string' and v_dish ->> 'label' <> ''
       and v_dish ->> 'location' in ('frigo', 'congelateur')
       and v_dish ->> 'state' in ('au_frais', 'decongelee')
       and (jsonb_typeof(v_dish -> 'recipe_id') = 'null'
            or (jsonb_typeof(v_dish -> 'recipe_id') = 'string' and v_dish ->> 'recipe_id' ~* v_uuid)) then
      return jsonb_build_object('type', 'stock_dish', 'dish', jsonb_build_object(
        'recipe_id', (v_dish ->> 'recipe_id')::uuid, 'label', v_dish ->> 'label',
        'location', v_dish ->> 'location', 'state', v_dish ->> 'state'));
    end if;
  elsif p_item ->> 'type' = 'food' and v_keys = array['food_id', 'quantity', 'type']
        and jsonb_typeof(p_item -> 'quantity') = 'object' then
    v_quantity := p_item -> 'quantity';
    if (select array_agg(k order by k) from jsonb_object_keys(v_quantity) as k) = array['amount', 'unit']
       and jsonb_typeof(v_quantity -> 'amount') = 'number' and jsonb_typeof(v_quantity -> 'unit') = 'string'
       and jsonb_typeof(p_item -> 'food_id') = 'string' and p_item ->> 'food_id' ~* v_uuid then
      v_amount := (v_quantity ->> 'amount')::numeric;
      -- Au gramme : 0,1 à 5 000 g au dixième. En pièces (l'unité de l'aliment, vérifiée avec lui) : 1 à 20.
      if v_quantity ->> 'unit' = 'g' then
        if v_amount between 0.1 and 5000 and v_amount = round(v_amount, 1) then
          return jsonb_build_object('type', 'food', 'food_id', (p_item ->> 'food_id')::uuid,
                                    'quantity', jsonb_build_object('amount', round(v_amount, 1), 'unit', 'g'));
        end if;
      elsif v_amount between 1 and 20 and v_amount = trunc(v_amount) then
        return jsonb_build_object('type', 'food', 'food_id', (p_item ->> 'food_id')::uuid,
                                  'quantity', jsonb_build_object('amount', trunc(v_amount),
                                                                 'unit', v_quantity ->> 'unit'));
      end if;
    end if;
  elsif p_item ->> 'type' = 'free' and v_keys = array['estimated', 'grams', 'kcal', 'label', 'protein_g', 'type'] then
    if jsonb_typeof(p_item -> 'label') = 'string' and jsonb_typeof(p_item -> 'kcal') = 'number'
       and jsonb_typeof(p_item -> 'protein_g') = 'number' and jsonb_typeof(p_item -> 'estimated') = 'boolean'
       and jsonb_typeof(p_item -> 'grams') in ('null', 'number') then
      -- Le libellé est une donnée, gardé tel quel une fois les espaces du bord retirés ; un caractère de contrôle n'a
      -- rien à y faire (la route les retire avant).
      v_label := btrim(p_item ->> 'label');
      v_kcal := (p_item ->> 'kcal')::numeric;
      v_protein := (p_item ->> 'protein_g')::numeric;
      v_grams := (p_item ->> 'grams')::numeric;
      if char_length(v_label) between 1 and 80 and v_label !~ '[[:cntrl:]]'
         and v_kcal between 0 and 5000 and v_kcal = trunc(v_kcal)
         and v_protein between 0 and 500 and v_protein = round(v_protein, 1)
         and (v_grams is null or (v_grams between 0.1 and 5000 and v_grams = round(v_grams, 1))) then
        return jsonb_build_object('type', 'free', 'label', v_label, 'kcal', trunc(v_kcal),
                                  'protein_g', round(v_protein, 1), 'grams', round(v_grams, 1),
                                  'estimated', p_item -> 'estimated');
      end if;
    end if;
  end if;
  return null;
end $$;

-- L'extra d'une ligne `food` normalisée (R15) : les grammes de la quantité, les valeurs de l'aliment pour ces grammes,
-- arrondies une fois, et le libellé qui dit la quantité, coupé dans le nom pour tenir en 80 caractères. Null si
-- l'aliment manque, si l'unité n'est ni le gramme ni la sienne (jamais « 2 pots » relus « 2 g »), ou au-delà de 5 kg.
create function private.extra_d_un_aliment(p_line jsonb, p_food public.aliment) returns jsonb
language plpgsql immutable security invoker set search_path = pg_catalog as $$
declare
  v_amount constant numeric := (p_line #>> '{quantity,amount}')::numeric;
  v_unit constant text := p_line #>> '{quantity,unit}';
  v_grams numeric;
  v_quantity text;
begin
  if p_food.id is null then
    return null;
  end if;
  if v_unit = 'g' then
    v_grams := v_amount;
    v_quantity := ', ' || replace(trim_scale(v_amount)::text, '.', ',') || ' g';
  elsif v_unit = p_food.unite then
    v_grams := v_amount * p_food.unite_g;
    v_quantity := ' × ' || v_amount || ' ' || btrim(p_food.unite)
                  || case when v_amount > 1 and btrim(p_food.unite) !~ '[sxz]$' then 's' else '' end;
  else
    return null;
  end if;
  if v_grams > 5000 then
    return null;
  end if;
  return jsonb_build_object(
    'label', left(btrim(p_food.label), 80 - char_length(v_quantity)) || v_quantity,
    'aliment_id', p_food.id, 'grams', v_grams, 'estimated', false,
    'kcal', round(p_food.kcal_100g * v_grams / 100),
    'protein_g', round(p_food.protein_100g * v_grams / 100, 1),
    'carb_g', round(p_food.carb_100g * v_grams / 100, 1),
    'fat_g', round(p_food.fat_100g * v_grams / 100, 1),
    'fiber_g', round(p_food.fiber_100g * v_grams / 100, 1));
end $$;

-- Chaque ligne avec son résultat et ses valeurs, celles de la base, jamais celles du client : la ligne de plat rend la
-- part mangée (dans le foyer), une ligne d'aliment ou libre l'extra que la saisie a écrit à sa place. Une part ou un
-- extra disparu depuis (rejeu) n'a plus de valeurs : null plutôt qu'un zéro inventé.
drop function private.lignes_rendues(uuid, jsonb, text, uuid);
create function private.lignes_rendues(
  p_household uuid, p_entry uuid, p_lines jsonb, p_dish_result text, p_extra_result text, p_dish_portion uuid
) returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  select jsonb_agg(jsonb_build_object(
           'index', l.n - 1,
           'result', case when l.value ->> 'type' in ('planned_dish', 'stock_dish') then p_dish_result
                          else p_extra_result end,
           'kcal', round(coalesce(p.kcal, x.kcal))::int,
           'protein_g', round(coalesce(p.protein_g, x.protein_g), 1)) order by l.n)
    from jsonb_array_elements(p_lines) with ordinality as l (value, n)
    left join public.portion p
      on l.value ->> 'type' in ('planned_dish', 'stock_dish') and p.id = p_dish_portion and p.household_id = p_household
    left join public.meal_entry_line e on e.entry_id = p_entry and e.item_index = l.n - 1
    left join public.meal_extra x on x.id = e.extra_id and x.household_id = p_household
$$;

create or replace function public.note_un_repas(
  p_entry uuid, p_day date, p_meal text, p_today_day date, p_today_meal text, p_habit uuid, p_items jsonb
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := (v_now at time zone 'Europe/Paris')::date;
  v_lines jsonb;
  v_dish jsonb;
  v_contenu bytea;
  v_portion uuid;
  v_locked uuid[];
  v_slot_id uuid;
  v_slot_state text;
  v_slot_portion uuid;
  v_slot_created boolean;
  v_extras jsonb;
  v_noted boolean;
  v_existing public.meal_entry;
  v_status text;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;

  if jsonb_typeof(p_items) = 'array' then
    if jsonb_array_length(p_items) between 1 and 20 then
      select jsonb_agg(private.ligne_de_repas(i.value) order by i.n) into v_lines
        from jsonb_array_elements(p_items) with ordinality as i (value, n);
    end if;
  end if;
  if p_entry is null or p_habit is not null or v_lines is null or v_lines @> '[null]'
     or (select count(*) from jsonb_array_elements(v_lines) l
          where l ->> 'type' in ('planned_dish', 'stock_dish')) > 1 then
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
  v_contenu := sha256(convert_to(
    jsonb_build_object('day', p_day, 'meal', p_meal, 'habit_id', p_habit, 'items', v_lines)::text, 'UTF8'));

  perform pg_advisory_xact_lock(hashtext('repas'), hashtext(v_person::text || to_char(p_day, 'YYYY-MM-DD') || p_meal));

  begin
    -- Les parts d'abord (celle de la ligne, celles du plat du stock et celle que porte ma case), puis ma case : l'ordre
    -- de `mange_une_part`.
    select s.portion_id into v_slot_portion
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = v_person and s.day = p_day and s.meal = p_meal;
    select coalesce(array_agg(p.id), '{}') into v_locked
      from (select p.id from public.portion p
             where p.household_id = v_household
               and (p.id in (v_portion, v_slot_portion)
                    or (p.label = v_dish ->> 'label' and p.recipe_id is not distinct from (v_dish ->> 'recipe_id')::uuid
                        and p.location = v_dish ->> 'location' and p.state = v_dish ->> 'state'))
             order by p.id
               for update) p;
    select s.id, s.state, s.portion_id into v_slot_id, v_slot_state, v_slot_portion
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = v_person and s.day = p_day and s.meal = p_meal
       for update;

    insert into public.meal_entry (id, household_id, person_id, day, meal, kind, contenu)
    values (p_entry, v_household, v_person, p_day, p_meal, 'addition', v_contenu)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.meal_entry e where e.id = p_entry;
      if v_existing.person_id is distinct from v_person or v_existing.contenu <> v_contenu then
        raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
      end if;
      return jsonb_build_object(
        'status', 'ok', 'replay', true, 'outcome', 'already_done',
        -- Une pierre tombale est une saisie annulée qui n'a jamais rien écrit : elle n'a jamais été rendue.
        'entry', case when not (v_existing.cancelled_at is not null and v_existing.kind = 'addition'
                                and v_existing.portion_id is null and v_existing.prev_state is null
                                and not v_existing.slot_created
                                and not exists (select 1 from public.meal_entry_line l where l.entry_id = p_entry))
                      then jsonb_build_object('id', v_existing.id, 'version', v_existing.version,
                                              'kind', v_existing.kind, 'day', v_existing.day,
                                              'meal', private.repas_de_l_api(v_existing.meal)) end,
        'lines', private.lignes_rendues(v_household, p_entry, v_lines, 'already_noted', 'already_noted',
                                        coalesce(v_existing.portion_id, v_portion)),
        'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
    end if;

    -- Les aliments de mon foyer, gardés jusqu'à leur copie, puis la copie de chaque ligne `food` ou `free`, à sa place.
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

    v_noted := v_slot_state is not distinct from 'mange'
               or exists (select 1 from public.meal_entry e
                           where e.person_id = v_person and e.day = p_day and e.meal = p_meal
                             and e.kind = 'meal' and e.cancelled_at is null);
    if v_noted then
      if v_dish is not null then
        raise exception 'repas_deja_note' using errcode = 'PR001';
      end if;
      if v_extras = '[]' then
        update public.meal_entry set finalisee = true where id = p_entry;
        update public.meal_entry set cancelled_at = v_now, version = 2 where id = p_entry;
        return jsonb_build_object(
          'status', 'ok', 'replay', false, 'outcome', 'already_done', 'entry', null,
          'lines', private.lignes_rendues(v_household, p_entry, v_lines, 'already_noted', 'already_noted', v_portion),
          'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
      end if;
      -- Une saisie de repas vivante sans case (retirée par un autre chemin) : les extras n'auraient nulle part où aller.
      if v_slot_id is null then
        raise exception 'repas_change' using errcode = 'PR001';
      end if;
      update public.meal_entry set finalisee = true where id = p_entry;
    else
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
      elsif v_dish is not null then
        v_portion := (
          select p.id from public.portion p
           where p.id = any(v_locked)
             and p.label = v_dish ->> 'label' and p.recipe_id is not distinct from (v_dish ->> 'recipe_id')::uuid
             and p.location = v_dish ->> 'location' and p.state = v_dish ->> 'state'
             and (p.id = v_slot_portion or p.for_user_id = v_person or p.for_user_id is null)
             and not exists (select 1 from public.meal_slot s
                              where s.portion_id = p.id and s.state = 'prevu' and s.id is distinct from v_slot_id)
           order by case when p.id = v_slot_portion then 0 when p.for_user_id = v_person then 1 else 2 end,
                    p.expires_at, p.id
           limit 1);
        if v_portion is null then
          raise exception 'part_plus_disponible' using errcode = 'PR001';
        end if;
      end if;

      -- À l'heure habituelle du repas, ou maintenant si elle n'est pas encore passée. Le déclencheur consomme la part ;
      -- un repas que seuls des aliments décrivent n'en porte aucune.
      v_slot_created := v_slot_id is null;
      if v_slot_created then
        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at, portion_id)
        values (v_household, v_person, p_day, p_meal, 'mange', least(private.moment_du_repas(p_day, p_meal), v_now),
                v_portion)
        on conflict on constraint meal_slot_unique do nothing
        returning id into v_slot_id;
        if v_slot_id is null then
          raise exception 'repas_change' using errcode = 'PR001';
        end if;
      else
        update public.meal_slot
           set state = 'mange', eaten_at = least(private.moment_du_repas(p_day, p_meal), v_now), portion_id = v_portion
         where id = v_slot_id;
      end if;
      update public.meal_entry
         set kind = 'meal', portion_id = v_portion, prev_portion_id = v_slot_portion, prev_state = v_slot_state,
             slot_created = v_slot_created, finalisee = true
       where id = p_entry;
    end if;

    insert into public.meal_extra (id, household_id, meal_slot_id, label, aliment_id, grams, kcal, protein_g, carb_g,
                                   fat_g, fiber_g, planifie)
    select (x ->> 'id')::uuid, v_household, v_slot_id, x ->> 'label', (x ->> 'aliment_id')::uuid,
           (x ->> 'grams')::numeric, (x ->> 'kcal')::numeric, (x ->> 'protein_g')::numeric, (x ->> 'carb_g')::numeric,
           (x ->> 'fat_g')::numeric, (x ->> 'fiber_g')::numeric, false
      from jsonb_array_elements(v_extras) x;
    insert into public.meal_entry_line (entry_id, extra_id, item_index, estimated)
    select p_entry, (x ->> 'id')::uuid, (x ->> 'index')::smallint, (x ->> 'estimated')::boolean
      from jsonb_array_elements(v_extras) x;

    return jsonb_build_object(
      'status', 'ok', 'replay', false,
      'outcome', case when v_noted and v_portion is not null then 'partly_done' else 'done' end,
      'entry', jsonb_build_object('id', p_entry, 'version', 1, 'kind', case when v_noted then 'addition' else 'meal' end,
                                  'day', p_day, 'meal', private.repas_de_l_api(p_meal)),
      'lines', private.lignes_rendues(v_household, p_entry, v_lines,
                                      case when v_noted then 'already_noted' else 'noted' end, 'noted', v_portion),
      'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  -- `PR001` : un refus de cette fonction ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    get stacked diagnostics v_status = message_text;
  end;
  return jsonb_build_object('status', v_status, 'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
end $$;

revoke all on function private.ligne_de_repas(jsonb), private.extra_d_un_aliment(jsonb, public.aliment),
                       private.lignes_rendues(uuid, uuid, jsonb, text, text, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb) to authenticated;
