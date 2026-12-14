-- ═══════════════════════════════════════════════════════════════════════════
-- 0603 · UNE PART PLACÉE À LA MAIN N'EST PLUS NEUVE (plan Semaine et Frigo, W7b ; finitions API, point 10)
--
-- La bulle `fresh_portions` (« 2 parts toutes fraîches ! Je les place dans ta semaine ? ») et `fresh` de
-- `public.semaine_etat()` (0274) comptaient toute part vivante créée depuis la dernière réponse au placement, même
-- posée depuis à la main sur un repas : la bulle proposait de placer des parts déjà placées. Une part neuve est
-- désormais aussi libre, comme pour la bulle 3 et le placement (`private.parts_reservees` : réservée par un repas
-- prévu ou en attente de devenir). Toutes placées : la bulle passe à la suivante, `fresh` rend zéro et un curseur nul ;
-- une part rendue libre (son repas vidé) redevient neuve tant que le placement n'a pas répondu.
--
-- Le curseur de `private.donnees_de_placement` (0278) reste celui de toutes les parts neuves : y répondre couvre aussi
-- celles déjà placées, qui n'ont plus à revenir.
--
-- Redéfinie à signature égale : `public.semaine_etat()` (0274), un filtre de plus dans la CTE `neuves`.
--
-- DROITS : inchangés, rappelés ci-dessous (seul `authenticated` l'exécute).
-- COMPATIBLE avec l'appli en ligne : même forme ; la bulle et `fresh.count` ne comptent plus les parts placées.
-- RETOUR ARRIÈRE : `create or replace` de `public.semaine_etat()` avec sa définition de 0274.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.semaine_etat() returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
begin
  if v_person is null or v_household is null then
    return null;
  end if;
  return (
    with membres as (
      select m.id, m.display_name, row_number() over (order by m.created_at, m.id) as rang
        from public.user_profile m
       where m.household_id = v_household
    ), effectifs as (
      select r.*, m.rang, p.dish_id, p.label as dish_label, p.for_user_id, p.location, p.state as portion_state,
             p.due_on, img.id as image_id, note.label as noted_label
        from private.repas_effectifs(v_household, v_today - 7, v_today + 6, v_now) r
        join membres m on m.id = r.person_id
        left join public.portion p on p.id = r.portion_id
        left join public.recipe img on img.id = p.recipe_id and img.image_url is not null
        -- « autre chose » mangé : ce qui a été noté passe avant le mot prévu (« Resto »)
        left join lateral (select e.label from public.meal_extra e
                            where r.state = 'eaten_other' and e.meal_slot_id = r.slot_id
                            order by e.planifie, e.created_at, e.id
                            limit 1) note on true
    ), repas as (
      select e.*,
             case when e.portion_id is not null then jsonb_build_object(
                    'kind', 'portion',
                    'dish', jsonb_build_object('dish_id', e.dish_id, 'short_name', private.nom_court(e.dish_label),
                                               'image_id', e.image_id),
                    'portion_id', e.portion_id, 'for_person_id', e.for_user_id, 'label', e.dish_label)
                  when coalesce(e.other_label, e.noted_label) is not null then jsonb_build_object(
                    'kind', 'other', 'label', coalesce(e.other_label, e.noted_label))
             end as plan,
             case when e.state in ('eaten', 'eaten_other') then jsonb_build_object('code', 'eaten')
                  when e.portion_id is null then null
                  when e.location = 'congelateur' and e.portion_state = 'au_frais' then
                    case when e.day > v_today then jsonb_build_object('code', 'to_take_out', 'day', e.day - 1)
                         else jsonb_build_object('code', 'still_frozen') end
                  when e.day = v_today and not e.passed and e.due_on = v_today + 1 then jsonb_build_object('code', 'eat_today')
                  when e.portion_state = 'decongelee' then jsonb_build_object('code', 'taken_out')
             end as card_label
        from effectifs e
    ), cartes as (
      select r.day, r.meal, min(r.rang) as rang, r.plan ->> 'kind' as kind,
             case r.plan ->> 'kind'
               when 'portion' then jsonb_build_object(
                 'person_ids', jsonb_agg(r.person_id order by r.rang), 'kind', 'portion', 'dish_id', r.dish_id,
                 'from_other', coalesce(jsonb_agg(r.person_id order by r.rang)
                                          filter (where r.for_user_id <> r.person_id), '[]'),
                 'label', r.card_label)
               else jsonb_build_object(
                 'person_ids', jsonb_agg(r.person_id order by r.rang), 'kind', 'other', 'text', min(r.plan ->> 'label'),
                 'label', r.card_label)
             end as carte
        from repas r
       where r.plan is not null
       -- un plat par son identifiant (ses parts peuvent avoir été renommées), autre chose par son texte
       group by r.day, r.meal, r.plan ->> 'kind', r.dish_id, case when r.dish_id is null then r.plan ->> 'label' end,
                r.card_label
    ), reservees as (
      select r.portion_id from private.parts_reservees(v_household, v_now) r
    ), libres as (
      select p.*
        from public.portion p
       where p.household_id = v_household
         and p.state in ('au_frais', 'decongelee') and p.due_on > v_today
         and not exists (select 1 from reservees r where r.portion_id = p.id)
    ), neuves as (
      select count(*) as nombre, max(p.created_at) as curseur
        from public.portion p
       where p.household_id = v_household
         and p.state in ('au_frais', 'decongelee') and p.due_on > v_today
         and p.created_at > coalesce((select s.answered_at from public.placement_state s
                                       where s.household_id = v_household), '-infinity')
         and not exists (select 1 from reservees r where r.portion_id = p.id)
    ), prises as (
      select n.*
        from public.portion_taken_notice n
        join repas r on r.person_id = n.owner_id and r.day = n.day and r.meal = n.meal and r.state = 'nothing_planned'
       where n.owner_id = v_person and n.household_id = v_household and n.read_at is null
    ), derniere_prise as (
      select * from prises order by created_at desc, id desc limit 1
    ), mes_repas as (
      select r.day, r.meal, r.state, r.plan, r.passed from repas r where r.person_id = v_person
    ), prochain as (
      select jsonb_build_object('day', r.day, 'meal', private.repas_de_l_api(r.meal), 'plan', r.plan) as repas
        from mes_repas r
       where r.state = 'planned' and not r.passed
       order by r.day, r.meal = 'diner'
       limit 1
    ), premier_vide as (
      select v.day, v.meal from private.repas_vides(v_person, v_today, 7, v_now) v order by v.day, v.meal = 'diner' limit 1
    )
    select jsonb_build_object(
      'today', v_today,
      'server_now', v_now,
      'me', v_person,
      'people', (select jsonb_agg(jsonb_build_object('person_id', m.id, 'first_name', m.display_name, 'color_slot', m.rang)
                                  order by m.rang)
                   from membres m),
      'days', (select jsonb_agg(jsonb_build_object(
                        'day', j.day,
                        'editable', j.day >= v_today - 7,
                        'marked', exists (select 1 from public.day_not_noted d where d.person_id = v_person and d.day = j.day),
                        'meals', (select jsonb_agg(jsonb_build_object(
                                           'meal', private.repas_de_l_api(m.meal),
                                           'passed', private.fin_du_repas(j.day, m.meal) <= v_now,
                                           'slots', (select jsonb_agg(jsonb_build_object(
                                                              'person_id', r.person_id, 'version', r.version, 'state', r.state,
                                                              'needs_noting', r.needs_noting, 'plan', r.plan,
                                                              'set_by', r.set_by, 'skipped', r.skipped)
                                                            order by r.rang)
                                                       from repas r where r.day = j.day and r.meal = m.meal),
                                           'cards', coalesce((select jsonb_agg(k.carte order by k.rang, k.kind = 'other')
                                                                from cartes k where k.day = j.day and k.meal = m.meal),
                                                             '[]'))
                                         order by m.meal = 'diner')
                                    from (values ('dejeuner'), ('diner')) as m (meal)))
                      order by j.day)
                 from (select v_today + n as day from generate_series(-7, 6) as n) j),
      'bubble', coalesce(
        (select jsonb_build_object(
                  'kind', 'part_taken',
                  'taker_first_name', (select m.display_name from membres m where m.id = d.taken_by),
                  'dish_short_name', (select private.nom_court(p.label) from public.portion p
                                       where p.household_id = v_household and p.dish_id = d.dish_id
                                       order by p.created_at, p.id limit 1),
                  'lost_meals', (select jsonb_agg(jsonb_build_object('day', n.day, 'meal', private.repas_de_l_api(n.meal))
                                                  order by n.day, n.meal = 'diner', n.created_at, n.id)
                                   from prises n),
                  'ids', (select jsonb_agg(n.id order by n.day, n.meal = 'diner', n.created_at, n.id) from prises n),
                  'replacement', (select jsonb_build_object('dish_id', l.dish_id, 'short_name', private.nom_court(l.label),
                                                            'portion_id', l.id, 'portion_version', l.version)
                                    from libres l
                                   where l.due_on > greatest(v_today, (select min(n.day) from prises n))
                                   order by l.dish_id = d.dish_id desc, l.location = 'frigo' desc, l.due_on, l.created_at, l.id
                                   limit 1))
           from derniere_prise d),
        (select jsonb_build_object('kind', 'fresh_portions', 'count', n.nombre) from neuves n where n.nombre > 0),
        (select jsonb_build_object(
                  'kind', 'unplaced_portions', 'dish_id', l.dish_id,
                  'dish_short_name', private.nom_court((array_agg(l.label order by l.created_at, l.id))[1]),
                  'count', count(*), 'due_on', min(l.due_on),
                  'freezable', case when bool_or(l.state = 'decongelee') then 'no'
                                    else private.congelabilite_du_plat((array_agg(l.recipe_id order by l.created_at, l.id))[1],
                                                                       min(l.cooked_on), v_today) end)
           from libres l
          where l.location = 'frigo' and l.due_on - 1 < v_today + 6
          group by l.dish_id
          order by min(l.due_on), count(*) desc, min(l.label), l.dish_id
          limit 1),
        (select jsonb_build_object('kind', 'uncaught_meals', 'count', count(*), 'oldest_day', min(a.day),
                                   'newest_day', max(a.day))
           from private.repas_a_rattraper(v_person, v_now) a
         having count(*) > 0),
        (select jsonb_build_object('kind', 'empty_meal_ahead', 'next_planned', (select p.repas from prochain p),
                                   'empty', jsonb_build_object('day', v.day, 'meal', private.repas_de_l_api(v.meal)))
           from premier_vide v
          where v.day <= v_today + 1),
        jsonb_build_object(
          'kind', 'all_set',
          'next', (select p.repas from prochain p),
          'covered_until', (select jsonb_build_object('day', r.day, 'meal', private.repas_de_l_api(r.meal))
                              from mes_repas r
                              left join premier_vide v on true
                             where r.state <> 'nothing_planned' and not r.passed
                               and (v.day is null or (r.day, r.meal = 'diner') < (v.day, v.meal = 'diner'))
                             order by r.day desc, r.meal = 'diner' desc
                             limit 1))),
      'fresh', (select jsonb_build_object('count', n.nombre, 'cursor', n.curseur) from neuves n))
  );
end $$;

revoke all on function public.semaine_etat() from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.semaine_etat() to authenticated;
