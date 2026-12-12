-- ═══════════════════════════════════════════════════════════════════════════
-- 0275 · LA PORTE DU FRIGO ET LA CHOSE À FAIRE (plan Semaine et Frigo, W8a, MS4b1 ; spec § 4.4, § 4.6, § 8)
--
-- `etat_du_frigo` est le seul calcul du mot de la porte (S7) et de la tuile Frigo d'« Aujourd'hui » (qui l'appellera en
-- W17, A-5) ; `chose_a_faire_du_foyer` est la seule règle de la chose à faire (la bulle du frigo, et l'accueil en W17,
-- A-4). `refus_de_congeler` dit pourquoi une part ne va pas au congélateur, pour « Et ta part de… ? » et la fiche d'un plat.
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves, en lecture seule, fermées à tout rôle. La chose à faire est une
-- fonction NEUVE plutôt qu'un `create or replace` de `private.chose_a_faire` : celle-ci nourrit P1, dont les schémas ne
-- connaissent que `discard_thawed` et `take_out` ; W17 l'y branche avec les schémas d'A-4.
--
-- Retour arrière :
--   drop function private.chose_a_faire_du_foyer(uuid, timestamptz), private.etat_du_frigo(uuid, timestamptz),
--     private.refus_de_congeler(text, text, date, uuid, date, date);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- § 8 : le nombre compte les parts encore à manger (au frigo, sorties, au congélateur) ; une part à jeter n'est pas
-- comptée ; « à jeter » passe avant « à sortir ». `to_take_out` compte toutes les parts dues, tous plats (I10).
create function private.etat_du_frigo(p_household uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = public, pg_temp as $$
  with vivantes as (
    select p.dish_id, p.label, p.due_on <= private.jour_de_paris(p_now) as a_jeter
      from public.portion p
     where p.household_id = p_household and p.state in ('au_frais', 'decongelee')
  ), plats as (
    select dish_id, min(label) as label, count(*)::int as portions from vivantes where not a_jeter group by dish_id
  ), compte as (
    select coalesce((select sum(portions) from plats), 0)::int as portions,
           (select count(*) from plats)::int as dishes,
           (select count(*) from private.parts_a_sortir(p_household, p_now))::int as to_take_out,
           (select count(*) from vivantes where a_jeter)::int as to_discard
  )
  select jsonb_build_object(
    'state', case when c.portions = 0 and c.to_discard = 0 then 'empty'
                  when c.to_discard > 0 then 'to_discard'
                  when c.to_take_out > 0 then 'to_take_out'
                  else 'ok' end,
    'portions', c.portions, 'dishes', c.dishes, 'to_take_out', c.to_take_out, 'to_discard', c.to_discard,
    'single_dish', case when c.dishes = 1 then
                     (select jsonb_build_object('short_name', private.nom_court(p.label), 'portions', p.portions)
                        from plats p) end)
    from compte c
$$;

-- § 4.2 et D20 : une part va au congélateur si elle est bonne, n'y est pas, n'en est jamais sortie (une part décongelée
-- ne se recongèle pas), et si sa recette et sa cuisson (+ 2 jours) le permettent. Null : elle le peut (peut-être « à
-- vérifier » : `congelabilite_du_plat`). La recette passe avant la cuisson : « La recette ne se congèle pas » reste vrai.
create function private.refus_de_congeler(p_location text, p_state text, p_due_on date, p_recipe uuid,
  p_cooked_on date, p_today date) returns text
language sql stable set search_path = public, pg_temp as $$
  select case
    when p_state = 'mangee' then 'eaten'
    when p_state = 'jetee' then 'discarded'
    when p_due_on <= p_today then 'to_discard'
    when p_location = 'congelateur' then 'already_frozen'
    when p_state = 'decongelee' then 'taken_out'
    when private.recette_se_congele(p_recipe) = 'no' then 'not_freezable'
    when private.congelabilite_du_plat(p_recipe, p_cooked_on, p_today) = 'no' then 'freeze_too_late' end
$$;

-- § 8 : la chose la plus pressée du foyer, une seule, et un plat à la fois. Priorité 1 : « Tu l'as mangée mercredi
-- soir ? » (une part à jeter liée à son repas, B2, le repas le plus ancien d'abord), puis jeter (un plat et une origine à
-- la fois, pour que « décongelée depuis le 5 » reste vrai ; la date la plus ancienne d'abord ; une part liée n'a pas à
-- en être retirée, sa question passe avant) ; priorité 2 : « Sors… » (un plat et un repas à la fois) ; priorité 3 : « Et
-- ta part de lasagnes ? » (D20). L'ordre est total (rang, échéance, plat, première part) : deux membres voient la même.
-- Une chose porte 50 parts au plus, comme la chose à faire d'« Aujourd'hui » (`schemas/aujourdhui.py`).
create function private.chose_a_faire_du_foyer(p_household uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = public, pg_temp as $$
  with a_jeter as (
    select p.id, p.dish_id, p.label, p.due_on, p.taken_out_on,
           case when p.state = 'decongelee' then 'taken_out' when p.location = 'congelateur' then 'freezer'
                else 'fridge' end as origin
      from public.portion p
     where p.household_id = p_household and p.state in ('au_frais', 'decongelee')
       and p.due_on <= private.jour_de_paris(p_now)
  ), choses as (
    select 1 as rang, private.fin_du_repas(l.day, l.meal) as echeance, p.dish_id, p.label, array[p.id] as portion_ids,
           jsonb_build_object('kind', 'ask_eaten',
             'meal', jsonb_build_object('day', l.day, 'meal', private.repas_de_l_api(l.meal)),
             'person_id', l.person_id, 'slot_version', s.version) as detail
      from private.parts_a_jeter_liees(p_household, p_now) l
      join public.portion p on p.id = l.portion_id
      join public.meal_slot s on s.id = l.slot_id
    union all
    select 2, min(due_on)::timestamp at time zone 'Europe/Paris', dish_id, min(label),
           (array_agg(id order by due_on, id))[1:50],
           jsonb_build_object('kind', 'discard', 'origin', origin, 'due_on', min(due_on), 'taken_out_on', min(taken_out_on))
      from a_jeter
     group by dish_id, origin
    union all
    select 3, private.fin_du_repas(t.day, t.meal), t.dish_id, min(p.label), (array_agg(t.portion_id order by t.portion_id))[1:50],
           jsonb_build_object('kind', 'take_out', 'for', jsonb_build_object('day', t.day, 'meal', private.repas_de_l_api(t.meal)))
      from private.parts_a_sortir(p_household, p_now) t
      join public.portion p on p.id = t.portion_id
     group by t.day, t.meal, t.dish_id
    union all
    select 4, private.fin_du_repas(r.day, r.meal), p.dish_id, p.label, array[p.id],
           jsonb_build_object('kind', 'ask_fate', 'portion_version', p.version,
             'meal', jsonb_build_object('day', r.day, 'meal', private.repas_de_l_api(r.meal)), 'person_id', r.person_id,
             'noted', case s.state when 'mange' then 'eaten_other' when 'saute' then 'nothing_eaten' end,
             'freeze', case when f.refus is null
                            then private.congelabilite_du_plat(p.recipe_id, p.cooked_on, private.jour_de_paris(p_now))
                            else 'no' end,
             'freeze_refusal', f.refus)
      from private.parts_reservees(p_household, p_now) r
      join public.portion p on p.id = r.portion_id
      left join public.meal_slot s
        on s.household_id = p_household and s.user_profile_id = r.person_id and s.day = r.day and s.meal = r.meal
     cross join lateral (select private.refus_de_congeler(p.location, p.state, p.due_on, p.recipe_id, p.cooked_on,
                                                          private.jour_de_paris(p_now)) as refus) f
     where r.slot_id is null
  )
  select detail || jsonb_build_object('dish_id', dish_id, 'dish_short_name', private.nom_court(label),
                                      'portion_ids', to_jsonb(portion_ids))
    from choses
   order by rang, echeance, dish_id, portion_ids[1]
   limit 1
$$;

revoke all on function private.etat_du_frigo(uuid, timestamptz),
  private.refus_de_congeler(text, text, date, uuid, date, date), private.chose_a_faire_du_foyer(uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
