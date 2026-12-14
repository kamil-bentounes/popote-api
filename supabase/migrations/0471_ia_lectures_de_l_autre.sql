-- ═══════════════════════════════════════════════════════════════════════════
-- 0471 · CE QUE L'ASSISTANT LIT DE L'AUTRE MEMBRE DU FOYER (socle 0.5 IA, I22, décision n° 22)
--
-- `public.ia_lit_ma_journee` et `public.ia_lit_la_semaine` prennent `p_qui` : `moi` (par défaut, la lecture de 0320),
-- ou `l_autre`, l'autre membre du foyer courant. Une liste fermée, jamais un identifiant : la personne lue se déduit de
-- `auth.uid()` et de `public.current_household()` (`private.ia_personne_lue`), et tout le reste est refusé (22023).
--
-- Pour l'autre membre, ce que l'écran du foyer montre de lui : ses objectifs, ses jauges (les totaux R10), ses repas
-- notés et prévus avec leurs extras. Jamais son jour « pas noté » (nul, il reste à lui comme sa RLS le veut), ni ce que
-- ces lectures ne touchent pas : ses faits, son fil, ses signalements, son adresse. `security invoker` : la RLS du foyer
-- joue en plus.
--
-- Un argument de plus ferait une surcharge, et l'appel à un seul argument de l'appli en ligne deviendrait ambigu : les
-- deux fonctions sont recréées, avec leurs droits. Les corps sont ceux de 0320, `auth.uid()` remplacé par la personne
-- lue ; I5c les remplacera (`create or replace`, même signature).
--
-- COMPATIBLE avec l'appli en ligne : `ia_lit_ma_journee(jour)`, `ia_lit_la_semaine(depuis)` et `ia_lit_contexte()`
-- (qui appelle `ia_lit_ma_journee()`) rendent ce qu'elles rendaient, `p_qui` valant `moi`.
--
-- RETOUR ARRIÈRE :
--   drop function public.ia_lit_ma_journee(date, text), public.ia_lit_la_semaine(date, text),
--     private.ia_personne_lue(text);
--   puis rejouer les `create function` de `public.ia_lit_ma_journee(date)` et `public.ia_lit_la_semaine(date)` de 0320,
--   avec leurs `revoke` et `grant`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- `into strict` : un foyer de plus de deux personnes n'existe pas (les invitations le ferment) ; s'il existait, la
-- lecture échouerait plutôt que de choisir un des membres.
create function private.ia_personne_lue(p_qui text) returns uuid
language plpgsql stable security invoker set search_path = public, pg_temp as $$
declare
  personne uuid;
begin
  if p_qui = 'moi' then
    return auth.uid();
  elsif p_qui = 'l_autre' then
    select u.id into strict personne
      from public.user_profile u
     where u.household_id = public.current_household() and u.id <> auth.uid();
    return personne;
  end if;
  raise exception using errcode = '22023', message = 'ia_qui_invalide';
exception when no_data_found then
  raise exception using errcode = '22023', message = 'ia_pas_d_autre_membre';
end $$;

drop function public.ia_lit_ma_journee(date);
drop function public.ia_lit_la_semaine(date);

create function public.ia_lit_ma_journee(p_day date default null, p_qui text default 'moi')
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with lue as materialized (
    select private.ia_personne_lue(p_qui) as person
  ), jour as (
    select private.ia_jour_lisible(p_day) as day
  ), cases as (
    select s.id, s.meal, s.state, s.away, s.portion_id
      from public.meal_slot s, jour j, lue l
     where s.user_profile_id = l.person and s.household_id = public.current_household() and s.day = j.day
  ), consomme as (
    select p.kcal, p.protein_g
      from cases c join public.portion p on p.id = c.portion_id
     where c.state = 'mange'
    union all
    select e.kcal, e.protein_g
      from cases c join public.meal_extra e on e.meal_slot_id = c.id and e.household_id = public.current_household()
     where not e.planifie or c.state = 'mange'
  ), somme as (
    select coalesce(sum(kcal), 0) as kcal, coalesce(sum(protein_g), 0) as protein_g from consomme
  ), objectif as (
    select t.kcal, t.protein_g
      from public.nutrition_target t, lue l
     where t.user_profile_id = l.person and t.household_id = public.current_household()
     order by t.valid_from desc, t.id desc
     limit 1
  ), repas as (
    select array_position(array['petit_dejeuner', 'dejeuner', 'diner', 'collation'], c.meal) as rang,
           jsonb_build_object(
             'meal', private.ia_nom_du_repas(c.meal),
             'state', case when c.away then 'away' when c.state = 'prevu' then 'planned'
                           when c.state = 'mange' then 'eaten' else 'skipped' end,
             'dish', case when p.id is not null then jsonb_build_object(
                       'name', left(p.label, 80), 'energy', round(p.kcal)::int, 'protein', round(p.protein_g)::int) end,
             'extras', coalesce(x.extras, '[]'::jsonb),
             'extras_total', coalesce(n.total, 0)) as repas
      from cases c
      left join public.portion p on p.id = c.portion_id
      left join lateral (
        select jsonb_agg(jsonb_build_object('name', left(e.label, 80), 'energy', round(e.kcal)::int,
                                            'protein', round(e.protein_g)::int, 'planned', e.planifie)
                         order by e.created_at, e.id) as extras
          from (select * from public.meal_extra e
                 where e.meal_slot_id = c.id and e.household_id = public.current_household()
                 order by e.created_at, e.id limit 10) e
      ) x on true
      left join lateral (
        select count(*)::int as total from public.meal_extra e
         where e.meal_slot_id = c.id and e.household_id = public.current_household()
      ) n on true
  )
  -- Arrondi une seule fois, à la fin (R10).
  select jsonb_build_object(
           'day', j.day,
           'not_noted', case when l.person = auth.uid()
                             then exists (select 1 from public.day_not_noted d where d.person_id = l.person and d.day = j.day)
                        end,
           'energy', round(s.kcal)::int,
           'protein', round(s.protein_g)::int,
           'goals', jsonb_build_object(
             'set', coalesce(o.kcal > 0, false),
             'energy', case when o.kcal > 0 then round(o.kcal)::int end,
             'protein', case when o.kcal > 0 then round(o.protein_g)::int end),
           'meals', coalesce((select jsonb_agg(r.repas order by r.rang) from repas r), '[]'::jsonb))
    from lue l cross join jour j cross join somme s left join objectif o on true
$$;

-- `mine` : les repas de la personne lue ; `household` reste les plats prévus du foyer, quelle qu'elle soit.
create function public.ia_lit_la_semaine(p_from date default null, p_qui text default 'moi')
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  -- Matérialisée et jointe au résultat : sans repas à lire, une CTE seulement lue par `miens` ne serait pas
  -- évaluée, et `l_autre` sans autre membre rendrait une semaine vide au lieu de son refus.
  with lue as materialized (
    select private.ia_personne_lue(p_qui) as person
  ), debut as (
    select private.ia_jour_lisible(p_from) as day
  ), jours as (
    select d.day + i as day from debut d, generate_series(0, 6) i
  ), miens as (
    select s.day, array_position(array['petit_dejeuner', 'dejeuner', 'diner', 'collation'], s.meal) as rang,
           jsonb_build_object(
             'meal', private.ia_nom_du_repas(s.meal),
             'state', case when s.away then 'away' when s.state = 'prevu' then 'planned'
                           when s.state = 'mange' then 'eaten' else 'skipped' end,
             'dish', left(p.label, 80)) as repas
      from public.meal_slot s
      cross join debut d
      cross join lue l
      left join public.portion p on p.id = s.portion_id
     where s.user_profile_id = l.person and s.household_id = public.current_household()
       and s.day between d.day and d.day + 6
  ), plats as (
    -- Les cases prévues du foyer qui portent une barquette, groupées par plat comme la tuile Semaine (0232).
    select s.day, s.meal, coalesce('recette:' || p.recipe_id, 'libelle:' || p.label) as dish,
           min(p.label) as label, count(distinct s.user_profile_id)::int as people
      from public.meal_slot s
      cross join debut d
      join public.portion p on p.id = s.portion_id
     where s.household_id = public.current_household() and s.state = 'prevu'
       and s.day between d.day and d.day + 6
     group by s.day, s.meal, dish
  ), plats_bornes as (
    select day, array_position(array['petit_dejeuner', 'dejeuner', 'diner', 'collation'], meal) as rang_du_repas,
           row_number() over (partition by day, meal order by people desc, label, dish) as rang,
           jsonb_build_object('meal', private.ia_nom_du_repas(meal), 'dish', left(label, 80), 'people', people) as plat
      from plats
  )
  select jsonb_build_object(
           'from', (select day from debut),
           'days', jsonb_agg(jsonb_build_object(
             'day', j.day,
             'mine', coalesce((select jsonb_agg(m.repas order by m.rang) from miens m where m.day = j.day), '[]'::jsonb),
             'household', coalesce((select jsonb_agg(b.plat order by b.rang_du_repas, b.rang)
                                      from plats_bornes b where b.day = j.day and b.rang <= 5), '[]'::jsonb))
           order by j.day))
    from jours j cross join lue
$$;

revoke all on function private.ia_personne_lue(text), public.ia_lit_ma_journee(date, text),
  public.ia_lit_la_semaine(date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_personne_lue(text), public.ia_lit_ma_journee(date, text),
  public.ia_lit_la_semaine(date, text)
  to authenticated;
