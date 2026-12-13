-- ═══════════════════════════════════════════════════════════════════════════
-- 0450 · MANGER EN PLUS (plan Semaine et Frigo, W14b ; D21, D23, A-1 ; critères 38, 66 à 69)
--
--  - L'item `chosen_portion` de `private.ecrit_un_repas` (plusieurs permis, chacun une fois) : une part du foyer,
--    choisie avec sa version (`portion_version`) ; celle d'un autre plat, prévue pour l'autre ou pour un autre jour, ou
--    du congélateur, alors sortie puis mangée. Une part à jeter est refusée, sauf « Je l'ai mangée » (`expired_ok`) sur
--    un repas passé (A-1). La part est consommée directement ; sa nutrition passe par un `meal_extra` non planifié.
--  - Sur un repas prévu (une part, ou « autre chose » planifié), la saisie est un ajout : le repas prévu n'est jamais
--    modifié. Un repas vide ou « pas là » devient « autre chose » ; un repas noté reçoit l'ajout.
--  - `public.meal_entry_portion` garde l'état d'avant de chaque part et la version laissée : l'annulation rend la part
--    à son état si elle n'a pas bougé depuis (sinon `part_plus_disponible`, rien n'est défait), celle du congélateur
--    SORTIE (`decongelee` au frigo), jamais recongelée.
--  - Le repas qui perdait la part le dit : `private.prend_la_part_des_autres` rend les repas perdus ; la réponse les
--    porte (`lost_meals`) avec, pour chaque repas à venir, une part libre et bonne à y poser (`replacement_offers`).
-- Verrous : les parts choisies sont verrouillées avec les autres parts, dans l'ordre des identifiants, avant la case
-- (l'ordre de 0272) ; une version relue sous verrou qui diffère : `parts_changees`.
--
-- COMPATIBLE avec l'appli en ligne : table neuve ; `ecrit_un_repas`, `annule_une_saisie` et
-- `prend_la_part_des_autres` gardent leurs signatures ; les réponses gagnent deux clés que l'ancienne appli ignore, et
-- l'item neuf n'est envoyé que par la nouvelle.
--
-- RETOUR ARRIÈRE :
--   rejouer `private.ecrit_un_repas` et `private.prend_la_part_des_autres` de 0289 (drop et create pour la seconde,
--     mêmes droits), `public.annule_une_saisie` de 0288, `private.ligne_de_repas` de 0236 ;
--   drop function private.offres_de_remplacement(uuid, jsonb, timestamptz) ; drop table public.meal_entry_portion ;
--   les parts déjà mangées en plus restent mangées, leurs extras comptent toujours.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. L'état d'avant des parts mangées en plus ─────────────────────────────
create table public.meal_entry_portion (
  entry_id      uuid not null references public.meal_entry (id) on delete cascade,
  portion_id    uuid not null references public.portion (id) on delete cascade,
  before        jsonb not null,
  version_after int not null,
  primary key (entry_id, portion_id)
);
create index meal_entry_portion_portion on public.meal_entry_portion (portion_id);
comment on table public.meal_entry_portion is
  'D23 : chaque part qu''une saisie a mangée en plus (`chosen_portion`) ; une part retirée depuis n''a plus de ligne.';
comment on column public.meal_entry_portion.before is
  'Lieu, état, `taken_out_on`, `due_on`, `frozen_at`, `expires_at` d''avant la saisie.';
comment on column public.meal_entry_portion.version_after is
  'La version que la saisie a laissée : l''annulation ne rend la part que si elle n''a pas bougé depuis.';

alter table public.meal_entry_portion enable row level security;
alter table public.meal_entry_portion force row level security;
revoke all on table public.meal_entry_portion from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. La ligne « une part choisie » ────────────────────────────────────────
-- Le corps de 0236, et la ligne `chosen_portion` : la part, sa version lue (un entier de la base), et `expired_ok` faux
-- s'il manque.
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
  v_version numeric;
begin
  if jsonb_typeof(p_item) is distinct from 'object' then
    return null;
  end if;
  v_keys := (select array_agg(k order by k) from jsonb_object_keys(p_item) as k);
  if p_item ->> 'type' = 'planned_dish' and v_keys = array['portion_id', 'type'] then
    if jsonb_typeof(p_item -> 'portion_id') = 'string' and p_item ->> 'portion_id' ~* v_uuid then
      return jsonb_build_object('type', 'planned_dish', 'portion_id', (p_item ->> 'portion_id')::uuid);
    end if;
  elsif p_item ->> 'type' = 'chosen_portion'
        and (v_keys = array['portion_id', 'portion_version', 'type']
             or v_keys = array['expired_ok', 'portion_id', 'portion_version', 'type']) then
    if jsonb_typeof(p_item -> 'portion_id') = 'string' and p_item ->> 'portion_id' ~* v_uuid
       and jsonb_typeof(p_item -> 'portion_version') = 'number'
       and coalesce(jsonb_typeof(p_item -> 'expired_ok'), 'boolean') = 'boolean' then
      v_version := (p_item ->> 'portion_version')::numeric;
      if v_version between 1 and 2147483647 and v_version = trunc(v_version) then
        return jsonb_build_object('type', 'chosen_portion', 'portion_id', (p_item ->> 'portion_id')::uuid,
                                  'portion_version', v_version::int,
                                  'expired_ok', coalesce((p_item ->> 'expired_ok')::boolean, false));
      end if;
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

-- ── 3. Les repas qui perdent leur part ──────────────────────────────────────
-- Le corps de 0289, qui rend les repas perdus de la semaine : `{day, meal, person_id, dish_id}`, le repas en nom de la
-- base et le plat de la part perdue, d'où partent les remplacements.
drop function private.prend_la_part_des_autres(uuid, uuid, uuid, timestamptz);
create function private.prend_la_part_des_autres(p_portion uuid, p_taker uuid, p_slot uuid, p_now timestamptz)
returns jsonb
language sql volatile set search_path = public, pg_temp as $$
  with lachees as (
    update public.meal_slot s set portion_id = null
     where s.portion_id = p_portion and s.state = 'prevu' and s.id is distinct from p_slot
    returning s.household_id, s.user_profile_id, s.day, s.meal
  ), perdus as (
    -- Un petit-déjeuner ou une collation de l'ancienne appli lâche aussi la part, sans avis : ce n'est pas un repas de
    -- la semaine.
    select l.*, p.dish_id
      from lachees l
      join public.portion p on p.id = p_portion
     where l.meal in ('dejeuner', 'diner')
  ), avis as (
    insert into public.portion_taken_notice (id, household_id, owner_id, taken_by, dish_id, day, meal, created_at)
    select gen_random_uuid(), d.household_id, d.user_profile_id, p_taker, d.dish_id, d.day, d.meal, p_now
      from perdus d
     where d.user_profile_id <> p_taker
  )
  select coalesce(jsonb_agg(jsonb_build_object('day', d.day, 'meal', d.meal, 'person_id', d.user_profile_id,
                                               'dish_id', d.dish_id)), '[]')
    from perdus d
$$;
comment on function private.prend_la_part_des_autres(uuid, uuid, uuid, timestamptz) is
  'D21 : la part mangée quitte les autres repas prévus ; un autre membre qui perd son repas en est averti ; rend les '
  'repas perdus.';

-- Pour chaque repas perdu encore à venir, dans l'ordre du jour, une part libre (qu'aucun repas ne réserve, ni déjà
-- offerte), bonne ce jour-là et pas gardée pour un autre : du même plat d'abord, du frigo d'abord, la plus pressée
-- d'abord (l'ordre du remplacement de la bulle, 0274). Une part par repas, tant qu'il en reste.
create function private.offres_de_remplacement(p_household uuid, p_lost jsonb, p_now timestamptz) returns jsonb
language plpgsql stable set search_path = public, pg_temp as $$
declare
  v_taken uuid[] := array(select r.portion_id from private.parts_reservees(p_household, p_now) r);
  v_offers jsonb := '[]';
  v_portion uuid;
  m record;
begin
  for m in select x.day, x.meal, x.person_id, x.dish_id
             from jsonb_to_recordset(p_lost) as x (day date, meal text, person_id uuid, dish_id uuid)
            where private.fin_du_repas(x.day, x.meal) > p_now
            order by x.day, x.meal = 'diner', x.person_id
  loop
    select p.id into v_portion
      from public.portion p
     where p.household_id = p_household and p.state in ('au_frais', 'decongelee') and p.due_on > m.day
       and (p.for_user_id is null or p.for_user_id = m.person_id)
       and not p.id = any(v_taken)
     order by p.dish_id = m.dish_id desc, p.location = 'frigo' desc, p.due_on, p.created_at, p.id
     limit 1;
    continue when v_portion is null;
    v_taken := v_taken || v_portion;
    v_offers := v_offers || jsonb_build_object(
      'portion_id', v_portion, 'day', m.day, 'meal', private.repas_de_l_api(m.meal), 'person_id', m.person_id,
      'slot_version', (select s.version from public.meal_slot s
                        where s.household_id = p_household and s.user_profile_id = m.person_id and s.day = m.day
                          and s.meal = m.meal));
  end loop;
  return v_offers;
end $$;
comment on function private.offres_de_remplacement(uuid, jsonb, timestamptz) is
  'D21 : une part libre à poser sur chaque repas à venir qui a perdu la sienne.';

-- ── 4. Écrire un repas : les parts choisies ─────────────────────────────────
-- Le corps de 0289 ; les lignes `chosen_portion`, verrouillées avec les autres parts et relues sous verrou, sont
-- mangées après la case ; chacune lâche d'abord les repas qui la portaient (ce qui monte sa version), puis sort du
-- congélateur s'il le faut, puis est mangée : la version laissée est lue en dernier.
create or replace function private.ecrit_un_repas(
  p_for uuid, p_by uuid, p_entry uuid, p_day date, p_meal text, p_habit uuid, p_items jsonb, p_part_fate text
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
  -- Sans devenir, l'empreinte de 0286 : une saisie déjà écrite se rejoue toujours.
  v_contenu := sha256(convert_to(
    (jsonb_build_object('day', p_day, 'meal', p_meal, 'habit_id', p_habit, 'items', v_lines)
     || case when p_part_fate is not null then jsonb_build_object('part_fate', p_part_fate) else '{}' end)::text,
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
        'release_offer', null, 'lost_meals', '[]'::jsonb, 'replacement_offers', '[]'::jsonb);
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

    -- Les parts choisies, relues sous verrou : jamais celle que porte le repas, du foyer, à la version lue, puis bonnes à
    -- manger ; une part à jeter ne l'est que reconnue mangée (`expired_ok`) sur un repas passé (A-1). Chacune devient
    -- l'extra de sa ligne, à ses valeurs.
    if cardinality(v_chosen) > 0 then
      if v_slot_portion = any(v_chosen) then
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
          'release_offer', null, 'lost_meals', '[]'::jsonb, 'replacement_offers', '[]'::jsonb);
      end if;
      -- Une saisie de repas vivante sans case (retirée par un autre chemin) : les extras n'auraient nulle part où aller.
      if v_slot_id is null then
        raise exception 'repas_change' using errcode = 'PR001';
      end if;
      update public.meal_entry set finalisee = true where id = p_entry;
    elsif v_portion is null and v_dish is null and cardinality(v_chosen) > 0 and v_slot_state = 'prevu'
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
      -- mangée, que le déclencheur consomme) ; son sort est la réponse donnée, ou une question qui attend.
      if v_slot_portion is distinct from v_portion and v_slot_portion is not null then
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
      'replacement_offers', private.offres_de_remplacement(v_household, v_lost, v_now));
  -- `PR001` : un refus de cette fonction, dit dans `v_refusal` s'il porte plus que son statut ; toute autre erreur
  -- remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    get stacked diagnostics v_status = message_text;
  end;
  return coalesce(v_refusal, jsonb_build_object('status', v_status));
end $$;
comment on function private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text) is
  'Le corps de note_un_repas pour un membre du foyer de qui note (A-2), avec le devenir de la part prévue (D20), les '
  'parts prises aux autres repas (D21) et les parts mangées en plus (D23).';


-- ── 5. Annuler une saisie : les parts mangées en plus reviennent ────────────
-- Le corps de 0288 ; chaque part mangée en plus, verrouillée avec les autres, revient à son état d'avant si elle n'a
-- pas bougé depuis (sinon rien n'est défait) ; celle du congélateur revient sortie (critère 69). Une part retirée
-- depuis n'a plus de ligne. Les repas qui l'ont perdue ne la retrouvent pas : ils ont pu être remplis depuis.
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

-- ── 6. Les droits ───────────────────────────────────────────────────────────
revoke all on function private.ligne_de_repas(jsonb), private.prend_la_part_des_autres(uuid, uuid, uuid, timestamptz),
  private.offres_de_remplacement(uuid, jsonb, timestamptz),
  private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text),
  public.annule_une_saisie(uuid, int, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.annule_une_saisie(uuid, int, date, text) to authenticated;
