-- ═══════════════════════════════════════════════════════════════════════════
-- 0289 · LE JOUR QU'ON NE NOTE PAS, LES PARTS PRISES (plan Semaine et Frigo, W13c2, W13c3, MS7c2, MS7c3 ; D21, D22 ;
--        critères 38, 42, 68)
--
--  - `public.marque_un_jour(p_day, p_marked)` : « Je ne note pas ce jour », pour soi seulement, d'aujourd'hui à 7 jours
--    en arrière (`day_not_noted`, 0271). Un jour marqué sort des cartes de rattrapage et de la bulle 4
--    (`private.repas_a_rattraper`, 0273) et des relances ; il n'est jamais complet à sa place (`private.jour_complet`
--    l'ignore). Marquer un jour marqué, ou démarquer un jour qui ne l'est pas, ne change rien.
--  - `private.jours_a_renseigner(p_person, p_now)` : la condition de la relance « Jour à renseigner » du plan Foyer
--    (`day_reminder`) : les jours des 7 derniers, aujourd'hui exclu, où un repas reste à noter (hors jours marqués et
--    repas « je ne sais plus »), pas avant l'arrivée au foyer ni la création du profil (lue à Paris).
--  - `private.prend_la_part_des_autres` : la part mangée quitte les autres repas prévus qui la portaient encore (une
--    part réservée deux fois par l'ancienne appli ; demain, la part d'un autre prise en plus) ; quand le repas perdu est
--    celui d'un autre membre, une `portion_taken_notice` le lui dit (D21), sans notification. Passés compris (critère
--    68). `private.ecrit_un_repas` l'appelle sur la part qu'il mange : noter, noter pour l'autre, rattraper.
--  - `public.lit_les_parts_prises(p_ids)` : la personne connectée lit ses avis ; un avis qui n'est pas à elle :
--    `introuvable`, et rien n'est lu.
-- Verrous : la part mangée est déjà verrouillée (`for update`) quand les autres cases la lâchent, après elle : l'ordre
-- de 0272 (les parts, puis les cases). Le verrou du repas de l'autre n'est pas pris : sa case, relue sous verrou par
-- tout écrivain, n'a plus de part.
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves ; `ecrit_un_repas` garde sa signature et ses réponses. L'ancienne
-- appli ne lit pas les avis ; une case qui ne porte plus la part mangée y est « rien de prévu », comme avant.
--
-- RETOUR ARRIÈRE :
--   rejouer `private.ecrit_un_repas` de 0288 (`create or replace`, mêmes droits) ;
--   drop function public.lit_les_parts_prises(uuid[]), private.prend_la_part_des_autres(uuid, uuid, uuid, timestamptz),
--     private.jours_a_renseigner(uuid, timestamptz), public.marque_un_jour(date, boolean);
--   les jours marqués et les avis écrits restent, inoffensifs.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. « Je ne note pas ce jour » ───────────────────────────────────────────
-- Le profil est lu `for key share` : un départ qui l'efface attend la fin de l'écriture, ou passe avant et la fonction
-- rend `aucun_foyer`.
create function public.marque_un_jour(p_day date, p_marked boolean) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_household uuid;
begin
  select u.household_id into v_household from public.user_profile u where u.id = v_me for key share;
  if v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_day is null or p_marked is null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  if p_day not between v_today - 7 and v_today then
    return jsonb_build_object('status', 'cible_impossible');
  end if;

  if p_marked then
    insert into public.day_not_noted (person_id, day, created_at) values (v_me, p_day, v_now)
    on conflict (person_id, day) do nothing;
  else
    delete from public.day_not_noted d where d.person_id = v_me and d.day = p_day;
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', case when found then 'done' else 'already_done' end,
                            'day', p_day, 'marked', p_marked, 'week', public.semaine_etat());
end $$;
comment on function public.marque_un_jour(date, boolean) is
  'D22 : « Je ne note pas ce jour » (vrai) ou « Je le note finalement » (faux), pour la personne connectée.';

-- ── 2. Les jours à renseigner ───────────────────────────────────────────────
-- `p_person` est explicite : la planification des relances n'a pas de personne de session.
create function private.jours_a_renseigner(p_person uuid, p_now timestamptz) returns setof date
language sql stable set search_path = public, pg_temp as $$
  select distinct r.day
    from public.user_profile u
   cross join lateral private.repas_a_rattraper(u.id, p_now) r
   where u.id = p_person
     and r.day < private.jour_de_paris(p_now)
     and r.day >= u.entre_le
     and r.day >= (u.created_at at time zone 'Europe/Paris')::date
   order by r.day
$$;
comment on function private.jours_a_renseigner(uuid, timestamptz) is
  'Les jours incomplets des 7 derniers (aujourd''hui exclu) qu''une relance peut rappeler à la personne.';

-- ── 3. Les parts prises ─────────────────────────────────────────────────────
-- La part `p_portion`, verrouillée par l'appelant, vient d'être mangée par `p_taker` sur la case `p_slot`.
create function private.prend_la_part_des_autres(p_portion uuid, p_taker uuid, p_slot uuid, p_now timestamptz)
returns void
language sql volatile set search_path = public, pg_temp as $$
  with lachees as (
    update public.meal_slot s set portion_id = null
     where s.portion_id = p_portion and s.state = 'prevu' and s.id <> p_slot
    returning s.household_id, s.user_profile_id, s.day, s.meal
  )
  -- Un petit-déjeuner ou une collation de l'ancienne appli lâche aussi la part, sans avis : ce n'est pas un repas de
  -- la semaine.
  insert into public.portion_taken_notice (id, household_id, owner_id, taken_by, dish_id, day, meal, created_at)
  select gen_random_uuid(), l.household_id, l.user_profile_id, p_taker, p.dish_id, l.day, l.meal, p_now
    from lachees l
    join public.portion p on p.id = p_portion
   where l.user_profile_id <> p_taker and l.meal in ('dejeuner', 'diner')
$$;
comment on function private.prend_la_part_des_autres(uuid, uuid, uuid, timestamptz) is
  'D21 : la part mangée quitte les autres repas prévus ; un autre membre qui perd son repas en est averti.';

create function public.lit_les_parts_prises(p_ids uuid[]) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household uuid;
begin
  select u.household_id into v_household from public.user_profile u where u.id = v_me for key share;
  if v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if coalesce(cardinality(p_ids), 0) not between 1 and 50 or array_position(p_ids, null) is not null
     or (select count(distinct i) from unnest(p_ids) as i) <> cardinality(p_ids) then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  -- Un avis d'un autre membre, d'un autre foyer ou inconnu se dit de la même façon.
  if (select count(*) from public.portion_taken_notice n where n.id = any(p_ids) and n.owner_id = v_me)
     <> cardinality(p_ids) then
    return jsonb_build_object('status', 'introuvable');
  end if;

  update public.portion_taken_notice n set read_at = public.maintenant()
   where n.id = any(p_ids) and n.read_at is null;
  return jsonb_build_object('status', 'ok', 'outcome', case when found then 'done' else 'already_done' end,
                            'week', public.semaine_etat());
end $$;
comment on function public.lit_les_parts_prises(uuid[]) is
  'D21 : la personne connectée lit ses avis de parts prises (« Sam a mangé ta part de gratin »).';

-- ── 4. Écrire un repas : la part mangée quitte les autres repas ─────────────
-- Le corps de 0288, et l'appel à `private.prend_la_part_des_autres` sur la part mangée.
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
      -- D21 : la part mangée quitte les autres repas prévus qui la portaient encore (réservée deux fois) ; un autre
      -- membre en est averti.
      if v_portion is not null then
        perform private.prend_la_part_des_autres(v_portion, p_for, v_slot_id, v_now);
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
  'Le corps de note_un_repas pour un membre du foyer de qui note (A-2), avec le devenir de la part prévue (D20) et les '
  'parts prises aux autres repas (D21).';

-- ── 5. Les droits ───────────────────────────────────────────────────────────
revoke all on function public.marque_un_jour(date, boolean), public.lit_les_parts_prises(uuid[]),
  private.jours_a_renseigner(uuid, timestamptz), private.prend_la_part_des_autres(uuid, uuid, uuid, timestamptz),
  private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.marque_un_jour(date, boolean), public.lit_les_parts_prises(uuid[]) to authenticated;
