-- ═══════════════════════════════════════════════════════════════════════════
-- 0730 · LA SEMAINE DE L'ASSISTANT DIT QUI MANGE QUOI (défaut bloquant du 14/12, « qu'est-ce qu'on mange cette semaine ? »)
--
-- `public.ia_lit_la_semaine` rendait les plats prévus du foyer avec le seul nombre de mangeurs : l'assistant prêtait à
-- la personne le plat de l'autre membre. Chaque plat du foyer dit maintenant qui le mange (`who`), par rapport à la
-- personne connectée, jamais par un identifiant : `moi`, `l_autre` ou `nous_deux`.
--
-- Un repas prévu sans part, « autre chose » (« Restaurant avec des amis »), se lit comme la semaine le montre
-- (`private.repas_effectifs`, 0273) : par son premier extra planifié. Il paraît dans les repas de la personne lue et
-- dans les plats du foyer, comme sa carte dans l'écran Semaine, que les deux membres voient. Le reste de l'autre
-- membre (ses repas notés, leurs extras) ne change pas : il ne se lit qu'avec `qui = l_autre` (0471).
--
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes clés ; `who` s'ajoute aux plats du foyer, que l'appli en
-- ligne ne projette pas (`lecture.py` choisit ses champs).
--
-- RETOUR ARRIÈRE : rejouer le `create or replace` de `public.ia_lit_la_semaine(date, text)` de 0471 (son corps
-- seulement), puis les `revoke` et `grant` ci-dessous.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.ia_lit_la_semaine(p_from date default null, p_qui text default 'moi')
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
  ), cases as (
    -- Ce qu'une case prévoit : sa part, sinon son premier extra planifié (« autre chose »), comme 0273.
    select s.user_profile_id as person, s.day, s.meal, s.state, s.away, s.portion_id, p.recipe_id,
           coalesce(p.label, prevu.label) as label
      from public.meal_slot s
      cross join debut d
      left join public.portion p on p.id = s.portion_id
      left join lateral (select e.label from public.meal_extra e
                          where e.meal_slot_id = s.id and e.planifie
                          order by e.created_at, e.id
                          limit 1) prevu on s.portion_id is null
     where s.household_id = public.current_household()
       and s.day between d.day and d.day + 6
  ), miens as (
    select c.day, array_position(array['petit_dejeuner', 'dejeuner', 'diner', 'collation'], c.meal) as rang,
           jsonb_build_object(
             'meal', private.ia_nom_du_repas(c.meal),
             'state', case when c.away then 'away' when c.state = 'prevu' then 'planned'
                           when c.state = 'mange' then 'eaten' else 'skipped' end,
             'dish', left(c.label, 80)) as repas
      from cases c
      cross join lue l
     where c.person = l.person
  ), plats as (
    -- Les cases prévues du foyer qui portent un plat ou « autre chose », groupées par plat comme la tuile Semaine
    -- (0232) ; qui les mange se dit par rapport à la personne connectée, quelle que soit la personne lue. Une part
    -- prévue passe avant « pas là », et « pas là » avant « autre chose », comme 0273.
    select c.day, c.meal,
           case when c.portion_id is null then 'autre:' || c.label
                else coalesce('recette:' || c.recipe_id, 'libelle:' || c.label) end as dish,
           min(c.label) as label, count(distinct c.person)::int as people,
           case when bool_and(c.person = auth.uid()) then 'moi'
                when bool_or(c.person = auth.uid()) then 'nous_deux'
                else 'l_autre' end as who
      from cases c
     where c.state = 'prevu' and c.label is not null and (c.portion_id is not null or not c.away)
     group by c.day, c.meal, dish
  ), plats_bornes as (
    select day, array_position(array['petit_dejeuner', 'dejeuner', 'diner', 'collation'], meal) as rang_du_repas,
           row_number() over (partition by day, meal order by people desc, label, dish) as rang,
           jsonb_build_object('meal', private.ia_nom_du_repas(meal), 'dish', left(label, 80), 'people', people,
                              'who', who) as plat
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

revoke all on function public.ia_lit_la_semaine(date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_lit_la_semaine(date, text) to authenticated;
