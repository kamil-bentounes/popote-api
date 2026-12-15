-- ═══════════════════════════════════════════════════════════════════════════
-- 0752 · UN PLAT DU STOCK NOTÉ, UNE PART SORTIE TROP TÔT, CE QUE LE FOYER A DIT (défauts ES-63, ES-66 et « Ce que
-- Popote retient »)
--
-- 1. `public.aujourdhui_etat` (le corps de 0671) : un plat du stock noté par « Qu'as-tu mangé ? » à la place du plat
--    prévu, ou sans rien de prévu, passe la ligne à « Autre chose noté » (spec Aujourd'hui § 5.5), avec le plat et sa
--    part. La case seule ne le dit pas : elle est `mange` dans les deux cas ; la saisie vivante qui a posé la part le
--    dit (sa part n'est pas celle que la case portait avant). Sans saisie (l'ancienne appli), la ligne reste `eaten`.
-- 2. `private.sort_les_parts` (le corps de 0284) : sortie, une part est à manger avant `aujourd'hui + 2` ; un repas
--    prévu ce jour-là ou après ne peut plus la porter (spec Semaine et Frigo § 5.2). Il la lâche et le geste le dit
--    (`released_meals`, comme « Jeter ») ; la part, libre, reçoit alors l'offre d'un repas de demain.
--    `private.lache_les_cases(foyer, parts, à partir du)` ; celle de 0283 lâche tout, à partir de `-infinity`.
-- 3. « Ce que Popote retient » lit, oublie et rend aussi ce que le foyer a dit (0266) : `unit_weight` gagne le poids
--    d'une pièce dit (`household_declared_weight`, unité « pièce ») et le poids d'un contenant dit
--    (`household_container_weight`, sous le mot que `domain/recipes` reconnaît) ; le rang 30, réservé à un genre
--    `container_weight`, reste libre. Le genre `ingredient_word` (rang 20, `household_term_food`) : l'aliment d'un mot.
--    L'instantané d'un poids dit porte sa `source` ; sans `source`, c'est un poids appris (celui de 0294). Rendre une
--    ligne que le foyer a redite entre-temps rend `deja_reappris`, un aliment disparu `source_disparue`.
--
-- COMPATIBLE avec l'appli en ligne : mêmes signatures et mêmes clés, `released_meals` en plus dans la réponse de
-- « Sortir » ; l'ancienne appli ne lit ni `aujourdhui_etat`, ni « Ce que Popote retient », et ne sort pas les parts par
-- `sort_des_parts`. Les oublis en cours (10 s) de 0294 se rendent toujours : leur instantané n'a pas de `source`.
--
-- RETOUR ARRIÈRE :
--   rejouer `public.aujourdhui_etat` de 0671, `private.sort_les_parts` de 0284, `private.lache_les_cases(uuid, uuid[])`
--   de 0283 et les trois fonctions `private.retenu_*_unit_weight` de 0294 (avec leurs `revoke`) ;
--   `delete from private.retenu_oubli where genre = 'ingredient_word';
--    delete from private.retenu_genre where genre = 'ingredient_word';
--    drop function private.retenu_lit_ingredient_word(uuid, uuid, text, integer),
--      private.retenu_oublie_ingredient_word(uuid, uuid, uuid), private.retenu_restaure_ingredient_word(uuid, uuid, jsonb),
--      private.lache_les_cases(uuid, uuid[], date);`
--   Un repas lâché par une sortie reste vide ; un poids ou un mot oublié entre-temps reste oublié.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. « Autre chose noté » pour un plat du stock ──────────────────────────────────────────────────────────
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
               -- Une saisie vivante a posé une autre part que celle que la case portait : un plat du stock.
               when r.state = 'eaten' and exists (
                      select 1
                        from public.meal_entry e
                       where e.person_id = v_person and e.household_id = v_household and e.day = p_day
                         and e.meal = p_meal and e.kind = 'meal' and e.finalisee and e.cancelled_at is null
                         and e.portion_id = r.portion_id and e.prev_portion_id is distinct from e.portion_id)
                 then 'other_noted'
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
       where c.state in ('planned', 'eaten', 'other_noted')
      union all
      select null, null, x.label, null
        from ma_case c
        cross join lateral (select e.label
                              from public.meal_extra e
                             where e.meal_slot_id = c.slot_id
                             order by e.created_at, e.id
                             limit 1) x
       where c.state = 'other_noted' and c.portion_id is null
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

-- ── 2. Sortir lâche les repas prévus après la nouvelle date ─────────────────────────────────────────────────
-- Les cases `prevu` qui portaient les parts, à partir du jour donné, les lâchent ; rend les repas de l'API lâchés (un
-- petit-déjeuner ou une collation de l'ancienne appli lâche aussi la part, sans être un repas de l'API).
create function private.lache_les_cases(p_household uuid, p_ids uuid[], p_from date) returns jsonb
language sql volatile set search_path = public, pg_temp as $$
  with lachees as (
    update public.meal_slot s set portion_id = null
     where s.household_id = p_household and s.portion_id = any(p_ids) and s.state = 'prevu' and s.day >= p_from
    returning s.user_profile_id, s.day, s.meal
  )
  select coalesce(jsonb_agg(jsonb_build_object('day', l.day, 'meal', private.repas_de_l_api(l.meal),
                                               'person_id', l.user_profile_id)
                            order by l.day, l.meal = 'diner', l.user_profile_id), '[]')
    from lachees l
   where l.meal in ('dejeuner', 'diner')
$$;

create or replace function private.lache_les_cases(p_household uuid, p_ids uuid[]) returns jsonb
language sql volatile set search_path = public, pg_temp as $$
  select private.lache_les_cases(p_household, p_ids, '-infinity'::date)
$$;

revoke all on function private.lache_les_cases(uuid, uuid[], date), private.lache_les_cases(uuid, uuid[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function private.sort_les_parts(p_person uuid, p_household uuid, p_gesture uuid, p_dish uuid,
                                                  p_parts jsonb, p_now timestamptz) returns jsonb
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_ids constant uuid[] := private.identifiants_du_geste(p_parts);
  v_today constant date := private.jour_de_paris(p_now);
  v_replay jsonb;
  v_ineligible jsonb;
  v_before jsonb;
  v_released jsonb;
  v_refusal jsonb;
begin
  if p_gesture is null or p_dish is null or v_ids is null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;

  begin
    v_replay := private.ouvre_un_geste(p_person, p_household, p_gesture, 'take_out',
                                       private.empreinte_d_envoi(jsonb_build_object('dish', p_dish, 'parts', p_parts)), p_now);
    if v_replay is not null then
      return v_replay || case when v_replay ->> 'status' = 'ok' then '{"offers": [], "released_meals": []}'::jsonb
                              else '{}' end;
    end if;

    if not exists (select 1 from public.portion p where p.household_id = p_household and p.dish_id = p_dish) then
      v_refusal := jsonb_build_object('status', 'introuvable');
      raise exception 'introuvable' using errcode = 'PR001';
    end if;

    perform private.verrouille_les_parts(p_household, v_ids);
    if private.parts_ont_change(p_household, p_dish, p_parts) then
      v_refusal := jsonb_build_object('status', 'parts_changees');
      raise exception 'parts_changees' using errcode = 'PR001';
    end if;
    select jsonb_agg(jsonb_build_object('portion_id', p.id, 'reason', r.reason) order by p.id)
      into v_ineligible
      from public.portion p
     cross join lateral (select private.refus_de_sortir(p.location, p.state, p.due_on, v_today) as reason) r
     where p.id = any(v_ids) and r.reason is not null;
    if v_ineligible is not null then
      v_refusal := jsonb_build_object('status', 'part_non_eligible', 'parts', v_ineligible);
      raise exception 'part_non_eligible' using errcode = 'PR001';
    end if;

    v_before := private.avant_des_parts(v_ids);
    update public.portion p
       set location = 'frigo', state = 'decongelee', taken_out_on = v_today, due_on = v_today + g.sortie
      from private.durees_de_garde() g
     where p.id = any(v_ids);
    perform private.note_les_parts(p_gesture, v_ids, v_before);
    -- Le jour de sa nouvelle date, la part est déjà à jeter (`refus_de_sortir`) : ce repas et les suivants la lâchent.
    select private.lache_les_cases(p_household, v_ids, v_today + g.sortie)
      into v_released
      from private.durees_de_garde() g;

    return jsonb_build_object('status', 'ok', 'outcome', 'done', 'gesture_id', p_gesture,
                              'undo_until', p_now + private.fenetre_annuler_un_geste(),
                              'offers', private.offres_de_repas(p_person, p_household, v_ids, p_now),
                              'released_meals', v_released);
  -- `PR001` : un refus de cette fonction, dit dans `v_refusal` ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    null;
  end;
  return v_refusal;
end $$;
revoke all on function private.sort_les_parts(uuid, uuid, uuid, uuid, jsonb, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Ce que le foyer a dit : le poids d'une pièce ou d'un contenant ───────────────────────────────────────
-- Trois sources, chacune avec son identifiant stable : le poids appris garde celui de 0294.
create or replace function private.retenu_lit_unit_weight(p_person uuid, p_household uuid, p_after text,
                                                          p_limit integer)
returns table (id uuid, sort_key text, item jsonb)
language sql stable set search_path = '' as $$
  select l.id, l.sort_key, l.item
  from (
    select k.id,
           pg_catalog.left(pg_catalog.lower(f.name), 100) || '/' || pg_catalog.left(u.unit_label, 40) || '/' || k.id::text
             as sort_key,
           pg_catalog.jsonb_build_object(
             'food_id', u.food_id, 'food_name', f.name, 'unit', u.unit_label, 'grams', u.grams,
             'kind', case when private.unite_est_un_contenant(u.unit_label) then 'container' else 'piece' end,
             'in_use', u.actif) as item
    from public.household_unit_weight u
    join public.food f on f.id = u.food_id
    cross join lateral (
      select pg_catalog.md5(u.household_id::text || '/' || u.food_id::text || '/' || u.unit_label)::uuid as id) k
    where u.household_id = p_household
    union all
    -- Un poids dit passe avant le poids appris (`private.poids_de_piece`) : les recettes s'en servent.
    select k.id, pg_catalog.left(pg_catalog.lower(f.name), 100) || '/pièce/' || k.id::text,
           pg_catalog.jsonb_build_object(
             'food_id', d.food_id, 'food_name', f.name, 'unit', 'pièce', 'grams', d.grams, 'kind', 'piece',
             'in_use', true)
    from public.household_declared_weight d
    join public.food f on f.id = d.food_id
    cross join lateral (
      select pg_catalog.md5('declared_weight/' || d.household_id::text || '/' || d.food_id::text)::uuid as id) k
    where d.household_id = p_household
    union all
    select k.id, pg_catalog.left(pg_catalog.lower(f.name), 100) || '/' || k.unit || '/' || k.id::text,
           pg_catalog.jsonb_build_object(
             'food_id', c.food_id, 'food_name', f.name, 'unit', k.unit, 'grams', c.grams, 'kind', 'container',
             'in_use', true)
    from public.household_container_weight c
    join public.food f on f.id = c.food_id
    cross join lateral (
      select pg_catalog.md5('container_weight/' || c.household_id::text || '/' || c.food_id::text || '/'
                            || c.container)::uuid as id,
             -- Le mot d'une ligne de recette que `domain/recipes/quantity.py` rattache à ce contenant.
             case c.container
               when 'pot' then 'pot' when 'box' then 'boîte' when 'can' then 'conserve' when 'bag' then 'sachet'
               when 'pack' then 'paquet' when 'bottle' then 'bouteille' when 'jar' then 'bocal'
             end as unit) k
    where c.household_id = p_household
  ) l
  where p_after is null or l.sort_key > p_after
  order by l.sort_key
  limit p_limit
$$;

-- Le poids appris : la ligne d'abord (son instantané), puis les pesées de la clé en une instruction (0294). Un poids
-- dit : sa ligne, sous sa `source`.
create or replace function private.retenu_oublie_unit_weight(p_person uuid, p_household uuid, p_item uuid)
returns jsonb
language plpgsql volatile set search_path = '' as $$
declare
  v_food uuid;
  v_unit text;
  v_weight jsonb;
  v_weighings jsonb;
  v_said jsonb;
begin
  select u.food_id, u.unit_label into v_food, v_unit
  from public.household_unit_weight u
  where u.household_id = p_household
    and pg_catalog.md5(u.household_id::text || '/' || u.food_id::text || '/' || u.unit_label)::uuid = p_item;
  if found then
    delete from public.household_unit_weight u
    where u.household_id = p_household and u.food_id = v_food and u.unit_label = v_unit
    returning pg_catalog.to_jsonb(u) into v_weight;
    with oubliees as (
      delete from public.weighing w
      where w.household_id = p_household and w.food_id = v_food and w.unit_observed = v_unit
      returning w.*
    )
    select pg_catalog.jsonb_agg(pg_catalog.to_jsonb(o) order by o.id) into v_weighings from oubliees o;
    return pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object(
      'food_id', v_food, 'unit', v_unit, 'weight', v_weight,
      'weighings', coalesce(v_weighings, '[]'::jsonb)));
  end if;

  delete from public.household_declared_weight d
  where d.household_id = p_household
    and pg_catalog.md5('declared_weight/' || d.household_id::text || '/' || d.food_id::text)::uuid = p_item
  returning pg_catalog.jsonb_build_object('source', 'declared', 'row', pg_catalog.to_jsonb(d)) into v_said;
  if v_said is null then
    delete from public.household_container_weight c
    where c.household_id = p_household
      and pg_catalog.md5('container_weight/' || c.household_id::text || '/' || c.food_id::text || '/'
                         || c.container)::uuid = p_item
    returning pg_catalog.jsonb_build_object('source', 'container', 'row', pg_catalog.to_jsonb(c)) into v_said;
  end if;
  return case when v_said is not null then pg_catalog.jsonb_build_array(v_said) end;
end $$;

-- Tout ou rien : un aliment disparu (`source_disparue`) ou une ligne que le foyer a redite ou repesée entre-temps
-- (`deja_reappris`) ne remet rien. Le verrou partagé de l'aliment le garde jusqu'à la fin ; un membre qui redit la
-- même ligne pendant l'annulation la fait refuser (`unique_violation`) plutôt qu'écraser.
create or replace function private.retenu_restaure_unit_weight(p_person uuid, p_household uuid, p_payload jsonb)
returns text
language plpgsql volatile set search_path = '' as $$
declare
  v_element jsonb;
  v_row jsonb;
  v_said_again boolean;
begin
  for v_element in select e.value from pg_catalog.jsonb_array_elements(p_payload) e loop
    v_row := coalesce(v_element -> 'row', v_element);
    perform 1 from public.food f where f.id = (v_row ->> 'food_id')::uuid for key share;
    if not found then
      return 'source_disparue';
    end if;
    v_said_again := case v_element ->> 'source'
      when 'declared' then exists (
        select 1 from public.household_declared_weight d
         where d.household_id = p_household and d.food_id = (v_row ->> 'food_id')::uuid)
      when 'container' then exists (
        select 1 from public.household_container_weight c
         where c.household_id = p_household and c.food_id = (v_row ->> 'food_id')::uuid
           and c.container = v_row ->> 'container')
      else exists (
        select 1 from public.household_unit_weight u
         where u.household_id = p_household and u.food_id = (v_row ->> 'food_id')::uuid
           and u.unit_label = v_row ->> 'unit')
        or exists (
        select 1 from public.weighing w
         where w.household_id = p_household and w.food_id = (v_row ->> 'food_id')::uuid
           and w.unit_observed = v_row ->> 'unit')
    end;
    if v_said_again then
      return 'deja_reappris';
    end if;
  end loop;

  begin
    for v_element in select e.value from pg_catalog.jsonb_array_elements(p_payload) e loop
      case v_element ->> 'source'
        when 'declared' then
          insert into public.household_declared_weight (household_id, food_id, grams, updated_at)
          select p_household, d.food_id, d.grams, d.updated_at
          from pg_catalog.jsonb_populate_record(null::public.household_declared_weight, v_element -> 'row') d;
        when 'container' then
          insert into public.household_container_weight (household_id, food_id, container, grams, updated_at)
          select p_household, c.food_id, c.container, c.grams, c.updated_at
          from pg_catalog.jsonb_populate_record(null::public.household_container_weight, v_element -> 'row') c;
        else
          -- Les pesées reviennent (le déclencheur recalcule la ligne), puis la ligne telle qu'elle était : celle que
          -- l'ancienne appli a écrite sans pesée revient aussi. Une recette ou un cycle disparus depuis ne retiennent
          -- pas la pesée.
          insert into public.weighing
            (id, household_id, food_id, recipe_ingredient_id, cycle_id, qty_observed, unit_observed, grams, at)
          select w.id, p_household, w.food_id,
                 (select ri.id from public.recipe_ingredient ri where ri.id = w.recipe_ingredient_id),
                 (select c.id from public.cycle c where c.id = w.cycle_id and c.household_id = p_household),
                 w.qty_observed, w.unit_observed, w.grams, w.at
          from pg_catalog.jsonb_populate_recordset(null::public.weighing, v_element -> 'weighings') w;
          -- Sans ligne : l'ancienne appli l'a supprimée pendant l'oubli ; les pesées suffisent.
          if pg_catalog.jsonb_typeof(v_element -> 'weight') = 'object' then
            insert into public.household_unit_weight
              (household_id, food_id, unit_label, grams, observations, seuil, actif, updated_at)
            select p_household, u.food_id, u.unit_label, u.grams, u.observations, u.seuil, u.actif, u.updated_at
            from pg_catalog.jsonb_populate_record(null::public.household_unit_weight, v_element -> 'weight') u
            on conflict (household_id, food_id, unit_label) do update set
              grams = excluded.grams, observations = excluded.observations, seuil = excluded.seuil,
              actif = excluded.actif;
          end if;
      end case;
    end loop;
  exception when unique_violation then
    return 'deja_reappris';
  end;
  return 'ok';
end $$;

revoke all on function private.retenu_lit_unit_weight(uuid, uuid, text, integer),
  private.retenu_oublie_unit_weight(uuid, uuid, uuid), private.retenu_restaure_unit_weight(uuid, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 4. Ce que le foyer a dit : l'aliment d'un mot (`ingredient_word`) ───────────────────────────────────────
create function private.retenu_lit_ingredient_word(p_person uuid, p_household uuid, p_after text, p_limit integer)
returns table (id uuid, sort_key text, item jsonb)
language sql stable set search_path = '' as $$
  select l.id, l.sort_key, l.item
  from (
    select k.id, pg_catalog.left(t.term, 100) || '/' || k.id::text as sort_key,
           pg_catalog.jsonb_build_object('term', t.term, 'food_id', t.food_id, 'food_name', f.name) as item
    from public.household_term_food t
    join public.food f on f.id = t.food_id
    cross join lateral (
      select pg_catalog.md5('ingredient_word/' || t.household_id::text || '/' || t.term)::uuid as id) k
    where t.household_id = p_household
  ) l
  where p_after is null or l.sort_key > p_after
  order by l.sort_key
  limit p_limit
$$;

create function private.retenu_oublie_ingredient_word(p_person uuid, p_household uuid, p_item uuid)
returns jsonb
language plpgsql volatile set search_path = '' as $$
declare
  v_row jsonb;
begin
  delete from public.household_term_food t
  where t.household_id = p_household
    and pg_catalog.md5('ingredient_word/' || t.household_id::text || '/' || t.term)::uuid = p_item
  returning pg_catalog.to_jsonb(t) into v_row;
  return case when v_row is not null then pg_catalog.jsonb_build_array(v_row) end;
end $$;

-- Comme un poids dit : l'aliment gardé jusqu'à la fin, un mot redit entre-temps l'emporte.
create function private.retenu_restaure_ingredient_word(p_person uuid, p_household uuid, p_payload jsonb)
returns text
language plpgsql volatile set search_path = '' as $$
declare
  v_row jsonb;
begin
  for v_row in select e.value from pg_catalog.jsonb_array_elements(p_payload) e loop
    perform 1 from public.food f where f.id = (v_row ->> 'food_id')::uuid for key share;
    if not found then
      return 'source_disparue';
    end if;
    if exists (select 1 from public.household_term_food t
                where t.household_id = p_household and t.term = v_row ->> 'term') then
      return 'deja_reappris';
    end if;
  end loop;
  begin
    insert into public.household_term_food (household_id, term, food_id, updated_at)
    select p_household, t.term, t.food_id, t.updated_at
    from pg_catalog.jsonb_populate_recordset(null::public.household_term_food, p_payload) t;
  exception when unique_violation then
    return 'deja_reappris';
  end;
  return 'ok';
end $$;

revoke all on function private.retenu_lit_ingredient_word(uuid, uuid, text, integer),
  private.retenu_oublie_ingredient_word(uuid, uuid, uuid), private.retenu_restaure_ingredient_word(uuid, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

select private.declare_un_genre_retenu('ingredient_word', false, 20, 'foyer');
