-- ═══════════════════════════════════════════════════════════════════════════
-- 0288 · LE DEVENIR D'UNE PART PRÉVUE QU'ON NE MANGE PAS (plan Semaine et Frigo, W13c1, MS7c1 ; D20, A-11 ;
--        critères 39, 40, 65)
--
-- Noter « autre chose » ou « rien » sur un repas qui portait une part : Popote ne décide jamais seule de son sort.
-- `private.decide_du_devenir` : une part bonne du frigo (ou sortie) va au frigo (libre, sa date inchangée, avec le
-- prochain repas vide de la personne avant cette date : « Je te la mets ce soir ? »), au congélateur (les règles de
-- « Congeler », 0284 : refusé avec sa raison) ou à la poubelle ; sans réponse, elle attend (`part_fate_pending`),
-- réservée sans limite de jour. Une part congelée n'a pas de question ; une part à jeter est déliée (« à jeter »
-- simple), et « À la poubelle » la jette.
--  - `private.ecrit_un_repas` gagne `p_part_fate` : la part que la case portait et qu'on ne mange pas suit la réponse,
--    dans la même écriture ; « Au congélateur » refusé n'écrit rien (`devenir_non_eligible`, avec `parts`). La réponse
--    porte `release_offer`. Le devenir entre dans l'empreinte de la saisie s'il est donné : les saisies déjà écrites se
--    rejouent toujours. Une part mangée n'attend plus.
--  - `public.note_un_repas_pour` gagne `p_part_fate` ; l'ancienne signature en devient l'enveloppe, sans devenir.
--  - `public.rattrape_un_repas` gagne `p_part_fate` (pour « Rien » seulement) et `release_offer` ; l'ancienne
--    signature en devient l'enveloppe. Une part rattrapée n'est jamais réservée ailleurs : aucun remplacement à offrir.
--  - `public.annule_une_saisie` : annuler « autre chose » efface aussi l'attente de la part, rendue à sa case.
--  - `public.repond_a_une_part(p_op, p_portion, p_version, p_fate)` répond plus tard (`part_fate`, 0279).
--
-- COMPATIBLE avec l'appli en ligne : les signatures d'avant restent, mêmes réponses, plus `release_offer`.
--
-- RETOUR ARRIÈRE (avant qu'une saisie ne porte un devenir ; sinon corriger en avant) :
--   rejouer `private.ecrit_un_repas`, `public.note_un_repas_pour` et `public.annule_une_saisie` de 0286,
--   `public.rattrape_un_repas` de 0287, avec leurs droits ;
--   drop function public.repond_a_une_part(uuid, uuid, integer, text);
--   drop function public.rattrape_un_repas(uuid, uuid, date, text, integer, text, text);
--   drop function public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb, text);
--   drop function private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text);
--   drop function private.decide_du_devenir(uuid, uuid, date, text, text, timestamptz);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Le devenir d'une part ────────────────────────────────────────────────
-- La part, verrouillée par l'appelant, ne porte plus le repas de `p_person` (`p_day`, `p_meal`). Rend `{offer}`, ou
-- `{refusal}` quand le congélateur la refuse, sans rien écrire. Une réponse efface l'attente.
create function private.decide_du_devenir(
  p_portion uuid, p_person uuid, p_day date, p_meal text, p_fate text, p_now timestamptz
) returns jsonb
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_today constant date := private.jour_de_paris(p_now);
  v_portion public.portion;
  v_refusal text;
begin
  select * into v_portion from public.portion p where p.id = p_portion;
  -- Congelée, elle reste libre au congélateur ; mangée ou jetée, il n'y a plus rien à décider.
  if v_portion.location = 'congelateur' or v_portion.state not in ('au_frais', 'decongelee') then
    delete from public.part_fate_pending f where f.portion_id = p_portion;
    return jsonb_build_object('offer', null);
  end if;

  if p_fate is null then
    -- À jeter, elle n'attend rien : « à jeter » simple.
    if v_portion.due_on > v_today then
      insert into public.part_fate_pending (portion_id, household_id, person_id, day, meal, created_at)
      values (p_portion, v_portion.household_id, p_person, p_day, p_meal, p_now)
      on conflict (portion_id) do update
        set person_id = excluded.person_id, day = excluded.day, meal = excluded.meal,
            created_at = excluded.created_at;
    end if;
    return jsonb_build_object('offer', null);
  end if;

  if p_fate = 'freezer' then
    -- Une part sortie que l'ancienne appli a remise « au frais » garde son jour de sortie (0284).
    v_refusal := coalesce(private.refus_de_congeler(v_portion.location, v_portion.state, v_portion.due_on,
                                                    v_portion.recipe_id, v_portion.cooked_on, v_today),
                          case when v_portion.taken_out_on is not null then 'taken_out' end);
    if v_refusal is not null then
      return jsonb_build_object('refusal', v_refusal);
    end if;
  end if;

  delete from public.part_fate_pending f where f.portion_id = p_portion;
  if p_fate = 'freezer' then
    update public.portion p
       set location = 'congelateur', frozen_at = p_now, due_on = v_today + g.congelateur
      from private.durees_de_garde() g
     where p.id = p_portion;
  elsif p_fate = 'trash' then
    update public.portion set state = 'jetee' where id = p_portion;
  elsif v_portion.due_on > v_today then
    return jsonb_build_object('offer', (
      select jsonb_build_object('portion_id', p_portion, 'day', v.day, 'meal', private.repas_de_l_api(v.meal),
                                'person_id', p_person, 'slot_version', v.version)
        from private.repas_vides(p_person, v_today, v_portion.due_on - v_today, p_now) v
       order by v.day, v.meal = 'diner'
       limit 1));
  end if;
  return jsonb_build_object('offer', null);
end $$;
comment on function private.decide_du_devenir(uuid, uuid, date, text, text, timestamptz) is
  'D20 : au frigo, au congélateur, à la poubelle, ou en attente de réponse, la part prévue qu''on n''a pas mangée.';

-- ── 2. Écrire un repas : le devenir de la part prévue ───────────────────────
-- Le corps de 0286, et le devenir de la part que la case portait (`p_part_fate`).
drop function private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb);
create function private.ecrit_un_repas(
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
  v_noted boolean;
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
  if p_entry is null or v_lines is null or v_lines @> '[null]'
     or (p_habit is not null
         and not exists (select 1 from public.habit h where h.id = p_habit and h.person_id = p_by))
     or (select count(*) from jsonb_array_elements(v_lines) l
          where l ->> 'type' in ('planned_dish', 'stock_dish')) > 1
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
    -- Les parts d'abord (celle de la ligne, celles du plat du stock et celle que porte la case), puis la case : l'ordre
    -- de `mange_une_part`.
    select s.portion_id into v_slot_portion
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = p_for and s.day = p_day and s.meal = p_meal;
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
        'release_offer', null);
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
          'release_offer', null);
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
      'entry', jsonb_build_object('id', p_entry, 'version', 1, 'kind', case when v_noted then 'addition' else 'meal' end,
                                  'day', p_day, 'meal', private.repas_de_l_api(p_meal)),
      'lines', private.lignes_rendues(v_household, p_entry, v_lines,
                                      case when v_noted then 'already_noted' else 'noted' end, 'noted', v_portion),
      'release_offer', v_fate -> 'offer');
  -- `PR001` : un refus de cette fonction, dit dans `v_refusal` s'il porte plus que son statut ; toute autre erreur
  -- remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    get stacked diagnostics v_status = message_text;
  end;
  return coalesce(v_refusal, jsonb_build_object('status', v_status));
end $$;
comment on function private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text) is
  'Le corps de note_un_repas pour un membre du foyer de qui note (A-2), avec le devenir de la part prévue (D20).';

revoke all on function private.decide_du_devenir(uuid, uuid, date, text, text, timestamptz),
  private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Les enveloppes ───────────────────────────────────────────────────────
create function public.note_un_repas_pour(
  p_person uuid, p_entry uuid, p_day date, p_meal text, p_today_day date, p_today_meal text, p_habit uuid,
  p_items jsonb, p_part_fate text
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_result jsonb;
begin
  if v_me is null or public.current_household() is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;
  v_result := private.ecrit_un_repas(p_person, v_me, p_entry, p_day, p_meal, p_habit, p_items, p_part_fate);
  if v_result ->> 'status' in ('aucun_foyer', 'introuvable', 'donnees_invalides', 'cible_impossible') then
    return v_result;
  end if;
  return v_result || jsonb_build_object('today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
end $$;
comment on function public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb, text) is
  'Note un repas pour un membre de mon foyer (A-2), avec le devenir de la part prévue (D20) ; l''« Aujourd''hui » rendu est le mien.';

-- La signature de 0286 : sans devenir, la part attend sa réponse.
create or replace function public.note_un_repas_pour(
  p_person uuid, p_entry uuid, p_day date, p_meal text, p_today_day date, p_today_meal text, p_habit uuid,
  p_items jsonb
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
begin
  return public.note_un_repas_pour(p_person, p_entry, p_day, p_meal, p_today_day, p_today_meal, p_habit, p_items,
                                   null);
end $$;

revoke all on function public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb, text)
  to authenticated;
-- ── 4. Annuler une saisie ───────────────────────────────────────────────────
-- Le corps de 0286 ; la part qui attendait sa réponse parce que le repas était noté « rien » OU « autre chose »
-- n'attend plus : elle revient à sa case si elle y est encore.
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
      where p.household_id = v_household and p.id in (v_entry.portion_id, v_entry.prev_portion_id)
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

revoke all on function public.annule_une_saisie(uuid, int, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.annule_une_saisie(uuid, int, date, text) to authenticated;

-- ── 5. Rattraper ────────────────────────────────────────────────────────────
-- Le corps de 0287 : « Rien » porte le devenir de la part prévue (`p_part_fate`), refusé pour les autres réponses ;
-- « Au congélateur » refusé n'écrit rien (`part_non_eligible`, avec `parts`). La réponse porte `release_offer`.
create function public.rattrape_un_repas(
  p_op uuid, p_person uuid, p_day date, p_meal text, p_slot_version integer, p_answer text, p_part_fate text
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_meal constant text := private.repas_de_la_base(p_meal);
  v_contenu bytea;
  v_existing public.week_operation;
  v_planned uuid;
  v_slot public.meal_slot;
  v_portion public.portion;
  v_written jsonb;
  v_fate jsonb;
  v_refusal jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_op is null or p_person is null or p_day is null or p_slot_version is null or p_slot_version < 0
     or not coalesce(p_answer in ('eaten_planned', 'nothing', 'skip'), false)
     or p_part_fate not in ('fridge', 'freezer', 'trash')
     or (p_part_fate is not null and p_answer <> 'nothing') then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  if v_meal is null then
    return jsonb_build_object('status', 'cible_impossible');
  end if;
  -- Sans devenir, l'empreinte de 0287 : une réponse déjà écrite se rejoue toujours.
  v_contenu := private.empreinte_d_envoi(
    jsonb_build_object('person_id', p_person, 'day', p_day, 'meal', p_meal, 'slot_version', p_slot_version,
                       'answer', p_answer)
    || case when p_part_fate is not null then jsonb_build_object('part_fate', p_part_fate) else '{}' end);

  begin
    insert into public.week_operation (id, household_id, person_id, kind, contenu, created_at)
    values (p_op, v_household, v_me, 'catch_up', v_contenu, v_now)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.week_operation o where o.id = p_op;
      if v_existing.person_id is distinct from v_me or v_existing.kind <> 'catch_up'
         or v_existing.contenu <> v_contenu then
        v_refusal := jsonb_build_object('status', 'identifiant_deja_utilise');
        raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
      end if;
      return jsonb_build_object('status', 'ok', 'outcome', 'already_done',
                                'day_complete', private.jour_complet(v_household, p_person, p_day, v_now),
                                'release_offer', null, 'week', public.semaine_etat());
    end if;

    if not exists (select 1 from public.user_profile u where u.id = p_person and u.household_id = v_household) then
      v_refusal := jsonb_build_object('status', 'introuvable');
      raise exception 'introuvable' using errcode = 'PR001';
    end if;
    if private.fin_du_repas(p_day, v_meal) > v_now or p_day < v_today - 7 then
      v_refusal := jsonb_build_object('status', 'cible_impossible');
      raise exception 'cible_impossible' using errcode = 'PR001';
    end if;

    perform private.verrouille_le_repas(p_person, p_day, v_meal);
    -- Lue avant son verrou : une case changée depuis a une autre version, refusée plus bas.
    select s.portion_id into v_planned
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = p_person and s.day = p_day and s.meal = v_meal;
    perform 1
       from public.portion p
      where p.household_id = v_household
        and (p.id = v_planned
             or (p_answer = 'eaten_planned' and p.state in ('au_frais', 'decongelee')
                 and p.dish_id = (select o.dish_id from public.portion o where o.id = v_planned)))
      order by p.id
        for update;
    select * into v_slot
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = p_person and s.day = p_day and s.meal = v_meal
       for update;

    if (select r.version from private.repas_effectifs(v_household, p_day, p_day, v_now) r
         where r.person_id = p_person and r.meal = v_meal) <> p_slot_version then
      v_refusal := jsonb_build_object('status', 'semaine_changee');
      raise exception 'semaine_changee' using errcode = 'PR001';
    end if;
    -- Une saisie vivante sans case notée : un autre chemin a défait la case, la saisie dit toujours le repas.
    if exists (select 1 from private.repas_effectifs(v_household, p_day, p_day, v_now) r
                where r.person_id = p_person and r.meal = v_meal
                  and r.state in ('eaten', 'eaten_other', 'nothing_eaten'))
       or exists (select 1 from public.meal_entry e
                   where e.person_id = p_person and e.day = p_day and e.meal = v_meal
                     and e.kind in ('meal', 'nothing') and e.cancelled_at is null) then
      v_refusal := jsonb_build_object('status', 'repas_note');
      raise exception 'repas_note' using errcode = 'PR001';
    end if;

    if p_answer = 'eaten_planned' then
      if v_slot.portion_id is null then
        v_refusal := jsonb_build_object('status', 'cible_impossible');
        raise exception 'cible_impossible' using errcode = 'PR001';
      end if;
      select p.* into v_portion
        from public.portion p
       where p.id = v_slot.portion_id and p.state in ('au_frais', 'decongelee')
         and not exists (select 1 from public.meal_slot o
                          where o.portion_id = p.id and o.state = 'prevu' and o.id <> v_slot.id);
      if v_portion.id is null then
        select p.* into v_portion
          from public.portion p
         where p.household_id = v_household
           and p.dish_id = (select o.dish_id from public.portion o where o.id = v_slot.portion_id)
           and p.location = 'frigo' and p.state in ('au_frais', 'decongelee') and p.due_on > v_today
           and not exists (select 1 from private.parts_reservees(v_household, v_now) r where r.portion_id = p.id)
         order by case when p.for_user_id = p_person then 0 when p.for_user_id is null then 1 else 2 end,
                  p.due_on, p.id
         limit 1;
        if v_portion.id is null then
          v_refusal := jsonb_build_object('status', 'plus_de_part', 'dish_id',
                                          (select o.dish_id from public.portion o where o.id = v_slot.portion_id));
          raise exception 'plus_de_part' using errcode = 'PR001';
        end if;
        update public.meal_slot set portion_id = v_portion.id where id = v_slot.id;
      end if;
      v_written := private.ecrit_un_repas(
        p_person, v_me, gen_random_uuid(), p_day, v_meal, null,
        jsonb_build_array(jsonb_build_object('type', 'planned_dish', 'portion_id', v_portion.id)), null);
      -- Sous les verrous pris ici, la case et la part viennent d'être vérifiées : un refus serait un défaut.
      if v_written ->> 'status' <> 'ok' then
        raise exception 'rattrape_un_repas : écriture refusée (%)', v_written ->> 'status';
      end if;

    elsif p_answer = 'nothing' then
      insert into public.meal_entry (id, household_id, person_id, noted_by, day, meal, kind, prev_portion_id,
                                     prev_state, slot_created, finalisee, contenu)
      values (gen_random_uuid(), v_household, p_person, v_me, p_day, v_meal, 'nothing', v_slot.portion_id,
              v_slot.state, v_slot.id is null, true, v_contenu);
      if v_slot.id is null then
        insert into public.meal_slot (household_id, user_profile_id, day, meal, state)
        values (v_household, p_person, p_day, v_meal, 'saute')
        on conflict (household_id, user_profile_id, day, meal) do nothing;
        if not found then
          v_refusal := jsonb_build_object('status', 'semaine_changee');
          raise exception 'semaine_changee' using errcode = 'PR001';
        end if;
      else
        update public.meal_slot set state = 'saute', portion_id = null where id = v_slot.id;
      end if;
      if v_slot.portion_id is not null then
        v_fate := private.decide_du_devenir(v_slot.portion_id, p_person, p_day, v_meal, p_part_fate, v_now);
        if v_fate ? 'refusal' then
          v_refusal := jsonb_build_object('status', 'part_non_eligible', 'parts', jsonb_build_array(
            jsonb_build_object('portion_id', v_slot.portion_id, 'reason', v_fate ->> 'refusal')));
          raise exception 'part_non_eligible' using errcode = 'PR001';
        end if;
      end if;

    else
      if v_slot.id is null then
        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, catchup_skipped)
        values (v_household, p_person, p_day, v_meal, 'prevu', true)
        on conflict (household_id, user_profile_id, day, meal) do nothing;
        if not found then
          v_refusal := jsonb_build_object('status', 'semaine_changee');
          raise exception 'semaine_changee' using errcode = 'PR001';
        end if;
      else
        update public.meal_slot set catchup_skipped = true where id = v_slot.id;
      end if;
    end if;

    return jsonb_build_object('status', 'ok', 'outcome', 'done',
                              'day_complete', private.jour_complet(v_household, p_person, p_day, v_now),
                              'release_offer', v_fate -> 'offer', 'week', public.semaine_etat());
  -- `PR001` : un refus de cette fonction, dit dans `v_refusal` ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    null;
  end;
  if v_refusal ->> 'status' in ('semaine_changee', 'repas_note', 'plus_de_part', 'part_non_eligible') then
    return v_refusal || jsonb_build_object('week', public.semaine_etat());
  end if;
  return v_refusal;
end $$;
comment on function public.rattrape_un_repas(uuid, uuid, date, text, integer, text, text) is
  'Répond à une carte de rattrapage (oui, mangé ; rien, avec le devenir de la part prévue ; je ne sais plus).';

-- La signature de 0287 : sans devenir, la part attend sa réponse.
create or replace function public.rattrape_un_repas(
  p_op uuid, p_person uuid, p_day date, p_meal text, p_slot_version integer, p_answer text
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
begin
  return public.rattrape_un_repas(p_op, p_person, p_day, p_meal, p_slot_version, p_answer, null);
end $$;

revoke all on function public.rattrape_un_repas(uuid, uuid, date, text, integer, text, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.rattrape_un_repas(uuid, uuid, date, text, integer, text, text) to authenticated;

-- ── 6. Répondre plus tard ───────────────────────────────────────────────────
-- « Et ta part de lasagnes ? », depuis la bulle du frigo ou l'accueil, par n'importe quel membre du foyer. Statut rendu,
-- jamais une exception : `ok` (`outcome` `done` ou `already_done`, `offer`), `aucun_foyer`, `donnees_invalides`,
-- `identifiant_deja_utilise`, `introuvable`, `parts_changees` et `part_non_eligible` (avec la fiche relue, `dish`).
-- Verrous : le repas qui attend (la clé de `note_un_repas`), puis la part ; l'attente est relue sous eux.
create function public.repond_a_une_part(p_op uuid, p_portion uuid, p_version integer, p_fate text) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_contenu bytea;
  v_existing public.week_operation;
  v_waiting public.part_fate_pending;
  v_locked public.part_fate_pending;
  v_portion public.portion;
  v_fate jsonb;
  v_refusal jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_op is null or p_portion is null or p_version is null or p_version < 1
     or not coalesce(p_fate in ('fridge', 'freezer', 'trash'), false) then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  v_contenu := private.empreinte_d_envoi(jsonb_build_object('portion_id', p_portion, 'version', p_version,
                                                            'fate', p_fate));

  begin
    insert into public.week_operation (id, household_id, person_id, kind, contenu, created_at)
    values (p_op, v_household, v_me, 'part_fate', v_contenu, v_now)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.week_operation o where o.id = p_op;
      if v_existing.person_id is distinct from v_me or v_existing.kind <> 'part_fate'
         or v_existing.contenu <> v_contenu then
        v_refusal := jsonb_build_object('status', 'identifiant_deja_utilise');
        raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
      end if;
      return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'offer', null);
    end if;

    select * into v_portion from public.portion p where p.id = p_portion and p.household_id = v_household;
    if v_portion.id is null then
      v_refusal := jsonb_build_object('status', 'introuvable');
      raise exception 'introuvable' using errcode = 'PR001';
    end if;

    -- Lue avant son verrou : une attente changée depuis est refusée plus bas.
    select * into v_waiting from public.part_fate_pending f where f.portion_id = p_portion;
    if v_waiting.portion_id is not null then
      perform private.verrouille_le_repas(v_waiting.person_id, v_waiting.day, v_waiting.meal);
    end if;
    select * into v_portion from public.portion p where p.id = p_portion for update;
    select * into v_locked from public.part_fate_pending f where f.portion_id = p_portion;
    if v_locked.portion_id is null or v_portion.version <> p_version
       or (v_locked.person_id, v_locked.day, v_locked.meal)
          is distinct from (v_waiting.person_id, v_waiting.day, v_waiting.meal) then
      v_refusal := jsonb_build_object('status', 'parts_changees');
      raise exception 'parts_changees' using errcode = 'PR001';
    end if;

    v_fate := private.decide_du_devenir(p_portion, v_locked.person_id, v_locked.day, v_locked.meal, p_fate, v_now);
    if v_fate ? 'refusal' then
      v_refusal := jsonb_build_object('status', 'part_non_eligible', 'parts', jsonb_build_array(
        jsonb_build_object('portion_id', p_portion, 'reason', v_fate ->> 'refusal')));
      raise exception 'part_non_eligible' using errcode = 'PR001';
    end if;
    return jsonb_build_object('status', 'ok', 'outcome', 'done', 'offer', v_fate -> 'offer');
  -- `PR001` : un refus de cette fonction, dit dans `v_refusal` ; toute autre erreur remonte et annule l'appel entier,
  -- l'opération comprise.
  exception when sqlstate 'PR001' then
    null;
  end;
  if v_refusal ->> 'status' in ('parts_changees', 'part_non_eligible') then
    return v_refusal || jsonb_build_object('dish', public.plat_detail(v_portion.dish_id));
  end if;
  return v_refusal;
end $$;
comment on function public.repond_a_une_part(uuid, uuid, integer, text) is
  'D20 : « Et ta part de lasagnes ? » ; au frigo (avec une offre de repas), au congélateur ou à la poubelle.';

revoke all on function public.repond_a_une_part(uuid, uuid, integer, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.repond_a_une_part(uuid, uuid, integer, text) to authenticated;
