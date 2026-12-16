-- ═══════════════════════════════════════════════════════════════════════════
-- 0952 · ANNULER UN GESTE REND À LA PART SON REPAS ENCORE LIBRE (spec Semaine et Frigo § 10 ; verif-monde-semaine :
--        « Jeter » puis « Annuler », le vendredi soir de Sam restait vide)
--
-- « Annuler » après « Jeter », « Je les sors » ou « Congeler » rend à chaque part son état d'avant (0283) ; la spec
-- demande aussi ses liens d'avant : le repas où elle était prévue, **si ce repas est encore libre** ; sinon la part
-- revient libre, et l'écran le dit. 0283 laissait la part libre dans tous les cas.
--
--  1. `private.avant_des_parts` lit aussi, pour chaque part, les repas prévus qui la portent (personne, jour, repas de
--     la base) ; les trois gestes l'appellent avant de lâcher les cases. `private.note_les_parts` les range dans
--     `portion_gesture_item.meals`, à part de `before` : l'export de la personne (0283 § 7) donne `before` tel quel,
--     et ces repas sont aussi ceux des autres.
--  2. `private.sort_les_parts` (le corps de 0752) note les parts après avoir lâché les cases : lâcher une case touche
--     la part (sa réservation) et changeait sa version après la note, si bien qu'une sortie qui vidait un repas ne
--     s'annulait plus du tout (`not_restored`).
--  3. `private.annule_un_geste_core` : après le verrou du geste, les repas notés, dans l'ordre de 0272 (le repas par
--     `private.verrouille_le_repas`, trié par personne, jour et repas ; puis les parts par leur mise à jour ; puis les
--     cases). Chaque part rendue reprend chaque repas noté qui ne la porte plus (« Je les sors » ne lâche que les
--     derniers) et qui est encore libre, au sens de « rien de prévu » de `private.repas_effectifs` : pas de case, ou
--     une case prévue sans part, sans « je ne mange pas là » et sans autre chose de prévu. La case partie entre-temps
--     renaît. Les autres repas, pris depuis, sont les `lost_meals` de la réponse (jour, repas de l'API, personne ; le
--     déjeuner et le dîner seulement, comme `released_meals`), gardés sur le geste : rejouée, l'annulation rend la
--     même réponse.
--
-- NUMÉRO : tranche 0950-0959.
-- COMPATIBLE avec l'appli en ligne : un champ de plus dans la réponse d'une annulation, que le schéma annonce dans la
--   même livraison ; un geste noté avant 0952 n'a pas de repas : sa part revient libre, comme avant.
-- RETOUR ARRIÈRE : `create or replace` de `private.avant_des_parts`, `private.note_les_parts` et
--   `private.annule_un_geste_core` (0283), de `private.sort_les_parts` (0752) ;
--   `alter table public.portion_gesture drop column lost_meals` ;
--   `alter table public.portion_gesture_item drop column meals`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.portion_gesture_item add column meals jsonb not null default '[]';
comment on column public.portion_gesture_item.meals is
  'Les repas prévus qui portaient la part avant le geste : [{person_id, day, meal}], meal tel que la base le nomme.';
alter table public.portion_gesture add column lost_meals jsonb;
comment on column public.portion_gesture.lost_meals is
  'Les repas que le geste avait vidés et que son annulation n''a pas rendus à leur part, pris depuis ; nul tant que le geste n''est pas annulé.';

create or replace function private.avant_des_parts(p_ids uuid[]) returns jsonb
language sql stable set search_path = public, pg_temp as $$
  select jsonb_object_agg(p.id, jsonb_build_object(
           'location', p.location, 'state', p.state, 'frozen_at', p.frozen_at, 'taken_out_on', p.taken_out_on,
           'due_on', p.due_on, 'expires_at', p.expires_at,
           'meals', (select coalesce(jsonb_agg(jsonb_build_object('person_id', s.user_profile_id, 'day', s.day,
                                                                 'meal', s.meal)
                                               order by s.day, s.meal, s.user_profile_id), '[]')
                       from public.meal_slot s
                      where s.household_id = p.household_id and s.portion_id = p.id and s.state = 'prevu')))
    from public.portion p
   where p.id = any(p_ids)
$$;

create or replace function private.note_les_parts(p_gesture uuid, p_ids uuid[], p_before jsonb) returns void
language sql volatile set search_path = public, pg_temp as $$
  insert into public.portion_gesture_item (gesture_id, portion_id, before, meals, version_after)
  select p_gesture, p.id, (p_before -> p.id::text) - 'meals', p_before -> p.id::text -> 'meals', p.version
    from public.portion p
   where p.id = any(p_ids)
$$;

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
    -- Le jour de sa nouvelle date, la part est déjà à jeter (`refus_de_sortir`) : ce repas et les suivants la lâchent.
    select private.lache_les_cases(p_household, v_ids, v_today + g.sortie)
      into v_released
      from private.durees_de_garde() g;
    -- Après les cases, qui touchent la version de la part : l'annulation la retrouve telle que la note la dit.
    perform private.note_les_parts(p_gesture, v_ids, v_before);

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

create or replace function private.annule_un_geste_core(p_household uuid, p_gesture uuid, p_now timestamptz)
returns jsonb language plpgsql set search_path = public, pg_temp as $$
declare
  v_gesture public.portion_gesture;
  -- Les repas notés avant le geste, un par part : `[{portion_id, person_id, day, meal}]`.
  v_meals jsonb;
begin
  perform 1 from public.portion_gesture g where g.id = p_gesture and g.household_id = p_household;
  if not found then
    return jsonb_build_object('status', 'reglement_introuvable');
  end if;

  -- Le verrou du geste sérialise deux annulations : la seconde relit `undone_at` posé par la première.
  select * into v_gesture from public.portion_gesture g where g.id = p_gesture for update;

  if v_gesture.undone_at is null then
    if p_now > v_gesture.created_at + private.fenetre_annuler_un_geste() then
      return jsonb_build_object('status', 'annulation_trop_tard');
    end if;

    select coalesce(jsonb_agg(m || jsonb_build_object('portion_id', i.portion_id)), '[]') into v_meals
      from public.portion_gesture_item i
     cross join jsonb_array_elements(i.meals) m
     where i.gesture_id = p_gesture;
    perform private.verrouille_le_repas(r.person_id, r.day, r.meal)
       from (select distinct r.person_id, r.day, r.meal
               from jsonb_to_recordset(v_meals) as r (portion_id uuid, person_id uuid, day date, meal text)) r
      order by r.person_id, r.day, r.meal;

    perform set_config('popote.geste', 'annule', true);
    with rendues as (
      update public.portion p
         set location = i.before ->> 'location', state = i.before ->> 'state',
             frozen_at = (i.before ->> 'frozen_at')::timestamptz, taken_out_on = (i.before ->> 'taken_out_on')::date,
             due_on = (i.before ->> 'due_on')::date, expires_at = (i.before ->> 'expires_at')::timestamptz
        from public.portion_gesture_item i
       where i.gesture_id = p_gesture and p.id = i.portion_id and p.version = i.version_after
      returning p.id
    )
    update public.portion_gesture_item i set restored = i.portion_id in (select r.id from rendues r)
     where i.gesture_id = p_gesture;
    perform set_config('popote.geste', '', true);

    -- Restent les repas des parts rendues qui ne les portent plus (« Je les sors » n'a pas lâché les autres).
    select coalesce(jsonb_agg(to_jsonb(r)), '[]') into v_meals
      from jsonb_to_recordset(v_meals) as r (portion_id uuid, person_id uuid, day date, meal text)
     where exists (select 1 from public.portion_gesture_item i
                    where i.gesture_id = p_gesture and i.portion_id = r.portion_id and i.restored)
       and not exists (select 1 from public.meal_slot s
                        where s.household_id = p_household and s.user_profile_id = r.person_id and s.day = r.day
                          and s.meal = r.meal and s.portion_id = r.portion_id and s.state = 'prevu');
    perform 1
       from public.meal_slot s
       join jsonb_to_recordset(v_meals) as r (portion_id uuid, person_id uuid, day date, meal text)
         on s.user_profile_id = r.person_id and s.day = r.day and s.meal = r.meal
      where s.household_id = p_household
      order by s.id
        for update of s;

    with repas as (
      select * from jsonb_to_recordset(v_meals) as r (portion_id uuid, person_id uuid, day date, meal text)
    ), libres as (
      select r.*, s.id as slot_id
        from repas r
        left join public.meal_slot s
          on s.household_id = p_household and s.user_profile_id = r.person_id and s.day = r.day and s.meal = r.meal
       where s.id is null
          or (s.state = 'prevu' and s.portion_id is null and not s.away
              and not exists (select 1 from public.meal_extra e where e.meal_slot_id = s.id and e.planifie))
    ), rattachees as (
      update public.meal_slot s set portion_id = l.portion_id
        from libres l
       where s.id = l.slot_id
    ), nees as (
      insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, set_by)
      select p_household, l.person_id, l.day, l.meal, 'prevu', l.portion_id, v_gesture.person_id
        from libres l
       where l.slot_id is null
    )
    update public.portion_gesture g
       set undone_at = p_now,
           lost_meals = (select coalesce(jsonb_agg(jsonb_build_object('day', r.day, 'meal', private.repas_de_l_api(r.meal),
                                                                      'person_id', r.person_id)
                                                   order by r.day, r.meal = 'diner', r.person_id), '[]')
                           from repas r
                          where r.meal in ('dejeuner', 'diner')
                            and not exists (select 1 from libres l
                                             where l.person_id = r.person_id and l.day = r.day and l.meal = r.meal))
     where g.id = p_gesture;
  end if;

  return (select jsonb_build_object(
                   'status', 'ok',
                   'restored', coalesce(jsonb_agg(i.portion_id order by i.portion_id) filter (where i.restored), '[]'),
                   'not_restored', coalesce(jsonb_agg(i.portion_id order by i.portion_id) filter (where not i.restored),
                                            '[]'),
                   'lost_meals', coalesce((select g.lost_meals from public.portion_gesture g where g.id = p_gesture),
                                          '[]'))
            from public.portion_gesture_item i
           where i.gesture_id = p_gesture);
end $$;

revoke all on function private.avant_des_parts(uuid[]), private.note_les_parts(uuid, uuid[], jsonb),
  private.sort_les_parts(uuid, uuid, uuid, uuid, jsonb, timestamptz), private.annule_un_geste_core(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
