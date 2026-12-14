-- ═══════════════════════════════════════════════════════════════════════════
-- 0671 · LA DERNIÈRE PART PRISE PAR L'AUTRE MEMBRE (spec Aujourd'hui § 5.1 et P3 ; vu au test total de l'essai)
--
-- Sam mange, par la fiche du plat, la part prévue au repas de Léa : la part quitte la case de Léa (D21,
-- `prend_la_part_des_autres`) et un avis le lui dit. Le « Mangé » que Léa touche ensuite sur un écran resté ouvert
-- était refusé par `422 aucun_plat_prevu` : « Oups, pas noté. Réessaie. », et Réessayer échouait toujours.
--
-- 1. `ecrit_un_repas` : un plat prévu dont la case ne porte plus la part est un état périmé, refusé par un conflit
--    qui rend l'état à jour : `part_plus_disponible` si la part est partie (mangée, jetée), `repas_change` sinon
--    (« Vider », un autre plat). Seule une part inconnue du foyer reste `aucun_plat_prevu`.
-- 2. P1 : `other_ate_planned` dit aussi qui a pris ma part prévue quand ma case n'a plus de plat, d'après le dernier
--    avis de ce repas : « Sam vient de prendre la dernière part. ». L'index sert cette lecture, à chaque écran.
--
-- COMPATIBLE : mêmes signatures, mêmes codes ; un refus passe de 422 à 409 avec l'état à jour, que le client sait lire.
--
-- RETOUR ARRIÈRE :
--   rejouer la définition de private.ecrit_un_repas de 0456 et celle de public.aujourdhui_etat de 0459 (avec ses
--   droits) ;
--   drop index public.portion_taken_notice_repas;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create index portion_taken_notice_repas on public.portion_taken_notice (owner_id, day, meal);

-- ── 1. Écrire un repas : la part prévue partie est un conflit ───────────────
-- Le corps de 0456 ; seul change le refus d'un plat prévu que la case ne porte plus.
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
                                   -- Null si l'aliment ne se lit pas : la ligne entière l'est, et le refus suit.
                                   when 'food' then private.extra_d_un_aliment(l.value, a) || jsonb_build_object(
                                     'amount', l.value #> '{quantity,amount}', 'unit', l.value #> '{quantity,unit}',
                                     'unit_g', case when l.value #>> '{quantity,unit}' = 'g' then 1 else a.unite_g end)
                                   else jsonb_build_object('label', l.value -> 'label', 'aliment_id', null,
                                                           'grams', l.value -> 'grams', 'kcal', l.value -> 'kcal',
                                                           'protein_g', l.value -> 'protein_g', 'carb_g', 0,
                                                           'fat_g', 0, 'fiber_g', 0,
                                                           'estimated', l.value -> 'estimated')
                                        || case when l.value ->> 'grams' is not null then jsonb_build_object(
                                             'amount', l.value -> 'grams', 'unit', 'g', 'unit_g', 1) else '{}' end
                                 end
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
               'carb_g', p.carb_g, 'fat_g', p.fat_g, 'fiber_g', p.fiber_g, 'estimated', p.values_estimated,
               'portion_id', p.id))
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
        -- Une part du foyer que la case ne porte plus : l'écran qui l'a montrée est périmé, et se relit (P3). Partie,
        -- c'est qu'un autre l'a prise : l'état à jour dit qui (§ 5.1).
        if v_slot_state is distinct from 'prevu' or v_slot_portion is distinct from v_portion then
          if not v_portion = any(v_locked) then
            raise exception 'aucun_plat_prevu' using errcode = 'PR001';
          end if;
          if exists (select 1 from public.portion p
                      where p.id = v_portion and p.state not in ('au_frais', 'decongelee')) then
            raise exception 'part_plus_disponible' using errcode = 'PR001';
          end if;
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
    insert into public.meal_entry_line (entry_id, extra_id, item_index, estimated, amount, unit, unit_g, portion_id)
    select p_entry, (x ->> 'id')::uuid, (x ->> 'index')::smallint, (x ->> 'estimated')::boolean,
           (x ->> 'amount')::numeric, x ->> 'unit', (x ->> 'unit_g')::numeric, (x ->> 'portion_id')::uuid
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
  'stock qui suit les lignes d''aliments (A-10) ; chaque ligne garde sa quantité et sa part (A-7).';

-- ── 2. P1 : qui a pris ma part prévue ──────────────────────────────────────
-- Le corps de 0459 ; `other_ate_planned` lit aussi l'avis de la part prise (`le_preneur`).
create or replace function public.aujourdhui_etat(p_day date, p_meal text) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  p_now constant timestamptz := public.maintenant();
begin
  if p_day is null or not coalesce(p_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;
  if v_person is null or v_household is null then
    return null;
  end if;
  return (
    with membres as (
      select m.id, m.display_name, m.color_slot, row_number() over (order by m.created_at, m.id) as rang
        from public.user_profile m
       where m.household_id = v_household
    ), ma_case as (
      select case
               when r.state = 'planned' and r.plan_kind = 'portion' then 'planned'
               when r.state = 'planned' then 'other_planned'
               when r.state = 'away' then 'away'
               when r.state = 'eaten' then 'eaten'
               when r.state = 'eaten_other' then 'other_noted'
               else 'nothing_planned'
             end as state,
             r.slot_id, r.portion_id, r.other_label
        from private.repas_effectifs(v_household, p_day, p_day, p_now) r
       where r.person_id = v_person and r.meal = p_meal
    ), mon_plat as (
      select p.id as portion_id, p.recipe_id, p.label, r.id as image_id
        from ma_case c
        join public.portion p on p.id = c.portion_id
        left join public.recipe r on r.id = p.recipe_id and r.image_url is not null
       where c.state in ('planned', 'eaten')
      union all
      select null, null, x.label, null
        from ma_case c
        cross join lateral (select e.label
                              from public.meal_extra e
                             where e.meal_slot_id = c.slot_id
                             order by e.created_at, e.id
                             limit 1) x
       where c.state = 'other_noted'
    ), derniere_saisie as (
      select e.id, e.version, e.kind,
             exists (select 1 from public.meal_entry_line l where l.entry_id = e.id and l.estimated) as estimated
        from public.meal_entry e
       where e.person_id = v_person and e.household_id = v_household and e.day = p_day and e.meal = p_meal
         and e.finalisee and e.cancelled_at is null
       order by e.created_at desc, e.id desc
       limit 1
    ), l_autre as (
      -- Seulement quand mon plat est prévu : l'autre a mangé, à ce repas, la même recette, ou sans recette le même
      -- libellé. Ma case, prévue, n'est pas mangée : elle n'entre pas.
      select m.display_name
        from ma_case c
        join mon_plat mp on true
        join public.meal_slot o
          on o.household_id = v_household and o.day = p_day and o.meal = p_meal and o.state = 'mange'
        join public.portion op on op.id = o.portion_id
        join membres m on m.id = o.user_profile_id
       where c.state = 'planned'
         and (op.recipe_id = mp.recipe_id
              or (mp.recipe_id is null and op.recipe_id is null and op.label = mp.label))
       order by m.rang
       limit 1
    ), le_preneur as (
      -- Ma part prévue, prise par l'autre membre (D21) : la case n'a plus de plat, l'avis dit qui l'a mangée.
      select m.display_name
        from ma_case c
        join public.portion_taken_notice n
          on n.owner_id = v_person and n.day = p_day and n.meal = p_meal
        join membres m on m.id = n.taken_by
       where c.state = 'nothing_planned'
       order by n.created_at desc, n.id desc
       limit 1
    )
    select jsonb_build_object(
      'person', (select jsonb_build_object('first_name', m.display_name, 'color_slot', m.color_slot)
                   from membres m where m.id = v_person),
      'streak', (select jsonb_build_object('days', s.days, 'counts_today', s.counts_today)
                   from private.serie_de(v_person, p_day) s),
      'meal_row', (select jsonb_build_object(
                     'state', c.state,
                     'dish', (select jsonb_build_object('name', mp.label, 'short_name', private.nom_court(mp.label),
                                                        'image_id', mp.image_id, 'portion_id', mp.portion_id)
                                from mon_plat mp),
                     'label', case when c.state = 'other_planned' then c.other_label end,
                     'last_entry', (select jsonb_build_object('id', d.id, 'version', d.version, 'kind', d.kind,
                                                              'estimated', d.estimated)
                                      from derniere_saisie d),
                     'other_ate_planned', (select jsonb_build_object('first_name', a.display_name)
                                             from (select display_name from l_autre
                                                   union all
                                                   select display_name from le_preneur) a))
                     from ma_case c),
      'journey', (select jsonb_build_object(
                    'goals_set', j.goals_set,
                    'energy', jsonb_build_object('value', j.energy, 'goal', j.energy_goal),
                    'protein', jsonb_build_object('value', j.protein, 'goal', j.protein_goal))
                    from private.journee_de(v_person, p_day) j),
      'chore', private.chose_a_faire(v_person, v_household, p_now, p_day, p_meal),
      'worlds', jsonb_build_object(
        'week', private.etat_monde_semaine(v_person, v_household, p_now, p_day, p_meal),
        'fridge', private.etat_monde_frigo(v_person, v_household, p_now, p_day, p_meal),
        'budget', private.etat_monde_budget(v_person, v_household, p_now, p_day, p_meal),
        'kitchen', private.etat_monde_cuisine(v_person, v_household, p_now, p_day, p_meal)),
      'popote', (select jsonb_build_object('available', d.available, 'back_at', d.back_at)
                   from private.popote_disponible(v_household, p_now) d))
  );
end $$;
revoke all on function public.aujourdhui_etat(date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.aujourdhui_etat(date, text) to authenticated;
