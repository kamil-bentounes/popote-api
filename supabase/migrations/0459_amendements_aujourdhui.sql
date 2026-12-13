-- ═══════════════════════════════════════════════════════════════════════════
-- 0459 · « AUJOURD'HUI » LIT LES RÈGLES DE LA SEMAINE ET DU FRIGO (plan Semaine et Frigo, W17, MS11 ; amendements A-4 à
-- A-6 ; critères 51 et 59)
--
-- L'écran gardait ses règles provisoires (C5) ; il lit désormais la seule définition de chaque règle :
--  - `private.etat_monde_frigo` rend `private.etat_du_frigo`, la porte du frigo (une part du frigo ou du congélateur
--    périmée est à jeter ; `to_take_out` compte toutes les parts dues) ; `private.chose_a_faire` rend
--    `private.chose_a_faire_du_foyer` (`ask_eaten`, `discard`, `take_out`, `ask_fate`) ;
--  - `private.etat_monde_semaine`, `private.etat_monde_cuisine` et le `meal_row` de `public.aujourdhui_etat` lisent
--    `private.repas_effectifs` : « Resto » et « pas là » comptent comme prévus, une part à jeter ne prévoit plus un repas
--    à venir. `meal_row.state` gagne `away` et `other_planned` (avec `label`) ; `worlds.week.next[]` gagne `kind`.
--  - `public.regle_une_chose(p_kind, p_portions, p_confirmed_not_eaten, p_today_day, p_today_meal)` règle la chose par
--    les gestes du frigo (0283, 0284) : « Jeté » comme « Je les sors » rendent un règlement, que
--    `public.annule_un_reglement` annule 30 s (`private.annule_un_geste_core`).
--
-- COMPATIBLE avec l'API en ligne (#828) : ses schémas lisent déjà les formes neuves. L'ancienne `regle_une_chose` à
-- quatre paramètres et `annule_un_jete` restent jusqu'à la migration suivante, qui les retire une fois l'API passée aux
-- nouvelles ; elles lisent le même morceau d'écran. L'ancienne appli n'appelle aucune de ces fonctions.
--
-- Retour arrière : `drop function public.annule_un_reglement(uuid, date, text),
--   public.regle_une_chose(text, uuid[], boolean, date, text);`, puis rejouer `private.etat_monde_semaine`,
--   `private.etat_monde_frigo`, `private.chose_a_faire` de 0232, `private.etat_monde_cuisine` de 0233 et
--   `public.aujourdhui_etat` de 0303 (§ 7).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. La tuile Frigo et la chose à faire : celles du frigo ─────────────────────────────────────────────────
create or replace function private.etat_monde_frigo(p_person uuid, p_household uuid, p_now timestamptz, p_day date,
                                                    p_meal text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  select private.etat_du_frigo(p_household, p_now)
$$;

create or replace function private.chose_a_faire(p_person uuid, p_household uuid, p_now timestamptz, p_day date,
                                                 p_meal text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  select private.chose_a_faire_du_foyer(p_household, p_now)
$$;

-- ── 2. La tuile Semaine ─────────────────────────────────────────────────────────────────────────────────────
-- Les deux premiers repas prévus du foyer strictement après celui du moment, jusqu'à sa dernière case et au plus
-- quatre semaines (une case posée loin ne fait pas lire des mois de repas vides). À un repas, ce que le plus de membres
-- font : un plat (une recette fait un plat, sinon le libellé), un « Resto », ou « pas là » ; à égalité, un plat passe
-- devant « Resto », qui passe devant « pas là », puis le libellé.
create or replace function private.etat_monde_semaine(p_person uuid, p_household uuid, p_now timestamptz, p_day date,
                                                      p_meal text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with prevus as (
    select private.moment_du_repas(r.day, r.meal) as moment, r.day, r.meal, coalesce(r.plan_kind, 'away') as kind,
           case r.plan_kind when 'portion' then coalesce('recette:' || p.recipe_id, 'libelle:' || p.label)
                            else r.other_label end as cle,
           coalesce(p.label, r.other_label) as label
      from private.repas_effectifs(p_household, p_day,
                                   (select greatest(p_day, least(max(s.day), p_day + 27))
                                      from public.meal_slot s where s.household_id = p_household), p_now) r
      left join public.portion p on p.id = r.portion_id
     where r.state in ('planned', 'away')
       and private.moment_du_repas(r.day, r.meal) > private.moment_du_repas(p_day, p_meal)
  ), groupes as (
    select moment, day, meal, kind, cle, min(label) as label, count(*) as people
      from prevus
     group by moment, day, meal, kind, cle
  ), prochains as (
    select distinct on (moment) moment, day, meal, kind, label
      from groupes
     order by moment, people desc, array_position(array['portion', 'other', 'away'], kind), label, cle
     limit 2
  )
  select coalesce(
    (select jsonb_build_object('state', 'upcoming', 'next', jsonb_agg(jsonb_build_object(
               'day', day, 'meal', private.repas_de_l_api(meal), 'kind', kind,
               'short_name', case kind when 'portion' then private.nom_court(label) else label end) order by moment))
       from prochains
     having count(*) > 0),
    jsonb_build_object('state', 'nothing_planned'))
$$;

-- ── 3. La tuile Cuisiner : « rien de prévu » au sens de la semaine ──────────────────────────────────────────
-- Corps de 0233 ; seule ma case du repas se lit par `repas_effectifs`.
create or replace function private.etat_monde_cuisine(p_person uuid, p_household uuid, p_now timestamptz, p_day date,
                                                      p_meal text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with etat as (
    select case
             when exists (select 1 from public.cycle c
                           where c.household_id = p_household
                             and c.state = any (private.etats_de_session_en_cours())) then 'in_progress'
             when (select r.state from private.repas_effectifs(p_household, p_day, p_day, p_now) r
                    where r.person_id = p_person and r.meal = p_meal) = 'nothing_planned'
              and private.etat_monde_semaine(p_person, p_household, p_now, p_day, p_meal) ->> 'state' = 'nothing_planned'
               then 'suggest'
             else 'new_session'
           end as state
  ), habitude as (
    select coalesce(
             (select extract(isodow from c.cook_at at time zone 'Europe/Paris')::int
                from public.cycle c
               where c.household_id = p_household and c.cook_at is not null
               order by c.cook_at desc
               limit 1),
             7) as isodow
  )
  select jsonb_build_object('state', e.state, 'highlight', e.state = 'suggest',
                            'suggested_day', p_day + (h.isodow - extract(isodow from p_day)::int + 7) % 7)
    from etat e, habitude h
$$;

revoke all on function private.etat_monde_frigo(uuid, uuid, timestamptz, date, text),
  private.chose_a_faire(uuid, uuid, timestamptz, date, text),
  private.etat_monde_semaine(uuid, uuid, timestamptz, date, text),
  private.etat_monde_cuisine(uuid, uuid, timestamptz, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 4. P1 : `meal_row` lit la case comme la semaine (A-6) ───────────────────────────────────────────────────
-- Corps de 0303 (§ 7) ; seule `ma_case` change. Un repas noté « rien » reste `nothing_planned` : `last_entry` le dit.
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
                     'other_ate_planned', (select jsonb_build_object('first_name', a.display_name) from l_autre a))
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

-- ── 5. P2 : régler la chose par les gestes du frigo (A-4) ───────────────────────────────────────────────────
-- Les parts envoyées (1 à 50, sans doublon) sont relues sous les verrous des gestes (repas, parts, cases) ; celles qui
-- ne sont plus à régler, d'un autre foyer ou inconnues sont sautées (`skipped`), avec la même réponse (aucun oracle
-- d'existence). « Jeté » (`discard`) prend une part à jeter, sauf une part encore liée à son repas passé (B2) tant que la
-- personne n'a pas répondu qu'elle ne l'a pas mangée (`p_confirmed_not_eaten`) ; « Je les sors » (`take_out`) prend une
-- part que `refus_de_sortir` laisse sortir. Une chose porte un plat : des parts du foyer de deux plats sont refusées
-- (`plusieurs_plats`), avant toute écriture. Le geste, d'identifiant neuf, est le règlement à annuler.
create function public.regle_une_chose(p_kind text, p_portions uuid[], p_confirmed_not_eaten boolean, p_today_day date,
                                       p_today_meal text)
returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_asked constant int := coalesce(cardinality(p_portions), 0);
  v_dishes uuid[];
  v_parts jsonb;
  v_gesture jsonb;
  v_resolved int := 0;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_kind is null or p_kind not in ('discard', 'take_out') or p_confirmed_not_eaten is null then
    raise exception 'chose_invalide' using errcode = '22023';
  end if;
  -- `count(distinct)` ne compte ni les doublons ni les nuls : l'un ou l'autre rend le compte plus court.
  if v_asked not between 1 and 50 or (select count(distinct x) from unnest(p_portions) as x) <> v_asked then
    raise exception 'parts_invalides' using errcode = '22023';
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;

  perform private.verrouille_les_parts(v_household, p_portions);
  select array_agg(distinct p.dish_id) into v_dishes
    from public.portion p
   where p.id = any(p_portions) and p.household_id = v_household;
  if cardinality(v_dishes) > 1 then
    return jsonb_build_object('status', 'plusieurs_plats');
  end if;

  -- Relues sous les verrous : l'autre membre a peut-être jeté, mangé ou sorti la part pendant qu'on l'attendait.
  select jsonb_agg(jsonb_build_object('portion_id', p.id, 'version', p.version) order by p.id) into v_parts
    from public.portion p
   where p.id = any(p_portions) and p.household_id = v_household
     and case p_kind
           when 'discard' then
             p.state in ('au_frais', 'decongelee') and p.due_on <= v_today
             and (p_confirmed_not_eaten
                  or not exists (select 1 from private.parts_a_jeter_liees(v_household, v_now) l
                                  where l.portion_id = p.id))
           else private.refus_de_sortir(p.location, p.state, p.due_on, v_today) is null
         end;

  if v_parts is not null then
    v_gesture := case p_kind
      when 'discard' then private.jette_les_parts(v_person, v_household, gen_random_uuid(), v_dishes[1], v_parts, v_now)
      else private.sort_les_parts(v_person, v_household, gen_random_uuid(), v_dishes[1], v_parts, v_now)
    end;
    -- Les parts viennent d'être relues sous les mêmes verrous : un refus du geste serait un défaut, jamais un cas.
    if v_gesture ->> 'status' <> 'ok' then
      raise exception 'geste_refuse: %', v_gesture ->> 'status';
    end if;
    v_resolved := jsonb_array_length(v_parts);
  end if;

  return jsonb_build_object(
    'status', 'ok', 'resolved', v_resolved, 'skipped', v_asked - v_resolved,
    'outcome', case when v_resolved = 0 then 'already_done' when v_resolved < v_asked then 'partly_done' else 'done' end,
    'resolution_id', v_gesture -> 'gesture_id', 'undo_until', v_gesture -> 'undo_until',
    'today', private.morceau_des_choses(v_person, v_household, v_now, p_today_day, p_today_meal));
end $$;

revoke all on function public.regle_une_chose(text, uuid[], boolean, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.regle_une_chose(text, uuid[], boolean, date, text) to authenticated;

-- ── 6. P2 bis : annuler un règlement, « Jeté » comme « Je les sors » ────────────────────────────────────────
-- `private.annule_un_geste_core` décide (30 s à l'heure de la base, une part rendue seulement si rien ne l'a changée
-- depuis). Le geste est pris d'abord, dans l'ordre du cœur : une seconde annulation l'attend, puis se sait rejouée.
create function public.annule_un_reglement(p_resolution uuid, p_today_day date, p_today_meal text)
returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_replay boolean;
  v_result jsonb;
  v_restored int;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;

  select g.undone_at is not null into v_replay
    from public.portion_gesture g
   where g.id = p_resolution and g.household_id = v_household
     for update;
  v_result := private.annule_un_geste_core(v_household, p_resolution, v_now);
  case v_result ->> 'status'
    when 'reglement_introuvable' then
      return v_result;
    when 'annulation_trop_tard' then
      return v_result || jsonb_build_object(
        'today', private.morceau_des_choses(v_person, v_household, v_now, p_today_day, p_today_meal));
    else
      v_restored := jsonb_array_length(v_result -> 'restored');
  end case;

  return jsonb_build_object(
    'status', 'ok', 'restored', v_restored,
    'outcome', case when not v_replay and v_restored > 0 then 'done' else 'already_done' end,
    'today', private.morceau_des_choses(v_person, v_household, v_now, p_today_day, p_today_meal));
end $$;

revoke all on function public.annule_un_reglement(uuid, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.annule_un_reglement(uuid, date, text) to authenticated;
