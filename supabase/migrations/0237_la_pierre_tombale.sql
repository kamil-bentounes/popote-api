-- ═══════════════════════════════════════════════════════════════════════════
-- 0237 · LA PIERRE TOMBALE SE DIT (parcours « Aujourd'hui », avant A8 ; contrat P3)
--
-- Une pierre tombale (0234, étape 4) est la trace d'un envoi qui n'a rien écrit : le repas était déjà noté, la saisie
-- provisoire a été finie puis annulée dans le même appel. Elle n'a jamais été rendue (`entry: null`) et ne le sera
-- jamais. `note_un_repas` la reconnaissait à ce qu'elle n'avait rien écrit (un ajout annulé, sans part, sans case
-- créée, sans ligne) ; l'annulation d'un ajout (A8) retire ses extras, et ses lignes partent avec eux : un ajout
-- annulé ressemblerait à une pierre tombale, son rejeu ne le rendrait plus, et l'annulation ne saurait plus dire
-- « déjà annulée » plutôt qu'« introuvable ». Elle se dit donc : `meal_entry.tombstone`, posé avec la finalisation et
-- figé ensuite par la garde, comme le reste de la finalisation.
-- `note_un_repas` : la définition de 0236, à deux changements près (la pose et la lecture de `tombstone`).
--
-- COMPATIBLE avec l'appli en ligne : une colonne qui a une valeur par défaut ; la signature et la réponse de
-- `note_un_repas` ne changent pas. Rien n'annule encore une saisie (A8 vient après) : toute saisie annulée est une
-- pierre tombale.
--
-- RETOUR ARRIÈRE : rejouer les définitions de `public.note_un_repas` (0236) et de `private.garde_la_saisie` (0230),
-- avec leurs droits, puis `alter table public.meal_entry drop column tombstone;`. À faire avant qu'une saisie soit
-- annulée par A8 : ensuite, un ajout annulé ne se distingue plus d'une pierre tombale.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.meal_entry add column tombstone boolean not null default false;
-- Avant que la garde ne la fige.
update public.meal_entry set tombstone = true where cancelled_at is not null;

create or replace function private.garde_la_saisie() returns trigger
language plpgsql set search_path = '' as $$
begin
  if (new.id, new.household_id, new.person_id, new.day, new.meal, new.created_at, new.contenu)
     is distinct from (old.id, old.household_id, old.person_id, old.day, old.meal, old.created_at, old.contenu) then
    raise exception 'saisie_figee' using errcode = '42501';
  end if;
  if old.finalisee then
    if not new.finalisee
       or (new.kind, new.slot_created, new.prev_state, new.habit_id, new.tombstone)
          is distinct from (old.kind, old.slot_created, old.prev_state, old.habit_id, old.tombstone) then
      raise exception 'finalisation_figee' using errcode = '42501';
    end if;
    -- Une part ne se perd que parce qu'elle a disparu (clé étrangère `set null`) : jamais remplacée, jamais retirée à la main.
    if (new.portion_id is distinct from old.portion_id
        and (new.portion_id is not null or exists (select 1 from public.portion p where p.id = old.portion_id)))
       or (new.prev_portion_id is distinct from old.prev_portion_id
           and (new.prev_portion_id is not null or exists (select 1 from public.portion p where p.id = old.prev_portion_id))) then
      raise exception 'finalisation_figee' using errcode = '42501';
    end if;
  end if;
  if new.cancelled_at is distinct from old.cancelled_at then
    if old.cancelled_at is not null or new.cancelled_at is null or not old.finalisee
       or new.version <> old.version + 1 then
      raise exception 'annulation_interdite' using errcode = '42501';
    end if;
  elsif new.version <> old.version then
    raise exception 'version_figee' using errcode = '42501';
  end if;
  return new;
end $$;

revoke all on function private.garde_la_saisie()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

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
        -- Une pierre tombale n'a jamais été rendue ; une saisie annulée depuis, si.
        'entry', case when not v_existing.tombstone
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
        update public.meal_entry set finalisee = true, tombstone = true where id = p_entry;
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

revoke all on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb) to authenticated;
