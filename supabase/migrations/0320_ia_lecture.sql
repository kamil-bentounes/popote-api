-- ═══════════════════════════════════════════════════════════════════════════
-- 0320 · CE QUE L'ASSISTANT LIT : LA JOURNÉE, LA SEMAINE, LE CONTEXTE (socle 0.5 IA, I5a)
--
-- Trois lectures que les outils de l'assistant appelleront sous la session de la personne (`base.personne`) :
--  - `public.ia_lit_ma_journee(jour)` : ses repas du jour, ses extras, ses totaux et ses objectifs ;
--  - `public.ia_lit_la_semaine(depuis)` : sept jours de ses repas, et les plats prévus du foyer avec le nombre de mangeurs ;
--  - `public.ia_lit_contexte()` : la journée d'aujourd'hui et les plats du frigo qui périment, lue à chaque tour.
--
-- Une projection par personne, imposée ici : aucun paramètre de personne, la personne est `auth.uid()`. La RLS de
-- `meal_slot`, `meal_extra` et `nutrition_target` est au foyer : le filtre `user_profile_id = auth.uid()` écrit dans
-- chaque requête est la seule chose qui garde la journée de l'autre membre. De l'autre, seuls ses plats PRÉVUS passent
-- (la semaine est partagée) : jamais ses repas notés, ses extras, ses objectifs ni son jour « pas noté ». Le foyer
-- courant est filtré aussi : un repas d'un ancien foyer ne remonte pas. `security invoker` : la RLS joue en plus.
--
-- Le JSON ne porte ni prénom, ni nom de foyer, ni identifiant (le code pose ses alias), ni montant ; les listes et les
-- libellés sont bornés, et un total dit ce qu'une liste tronquée laisse de côté. Un libellé est une donnée : il sort tel
-- quel, et c'est au code de le délimiter.
--
-- Projection provisoire : les totaux suivent la règle R10 de `private.journee_de` (0231) à l'identique, recopiée parce
-- que cette fonction est fermée à `authenticated`. I5c remplacera ces corps (`create or replace`, ajouts seulement) par
-- un appel aux projections du plan voisin.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves que rien n'appelle encore.
--
-- RETOUR ARRIÈRE :
--   drop function public.ia_lit_contexte(), public.ia_lit_la_semaine(date), public.ia_lit_ma_journee(date),
--     private.ia_jour_lisible(date), private.ia_nom_du_repas(text);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.ia_nom_du_repas(p_meal text) returns text
language sql immutable parallel safe set search_path = pg_catalog as $$
  select case p_meal when 'petit_dejeuner' then 'breakfast' when 'dejeuner' then 'lunch'
                     when 'diner' then 'dinner' when 'collation' then 'snack' end
$$;

-- Le jour demandé, aujourd'hui sans jour donné ; un an de part et d'autre, comme la série (0231) : au-delà, un modèle
-- qui se trompe d'année lirait des journées vides et conclurait à tort.
create function private.ia_jour_lisible(p_day date) returns date
language plpgsql stable set search_path = public, pg_temp as $$
declare
  jour date := coalesce(p_day, public.aujourdhui());
begin
  if jour not between public.aujourdhui() - 366 and public.aujourdhui() + 366 then
    raise exception using errcode = '22023', message = 'ia_jour_hors_de_portee';
  end if;
  return jour;
end $$;

create function public.ia_lit_ma_journee(p_day date default null)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with jour as (
    select private.ia_jour_lisible(p_day) as day
  ), cases as (
    select s.id, s.meal, s.state, s.away, s.portion_id
      from public.meal_slot s, jour j
     where s.user_profile_id = auth.uid() and s.household_id = public.current_household() and s.day = j.day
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
      from public.nutrition_target t
     where t.user_profile_id = auth.uid() and t.household_id = public.current_household()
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
           'not_noted', exists (select 1 from public.day_not_noted d where d.person_id = auth.uid() and d.day = j.day),
           'energy', round(s.kcal)::int,
           'protein', round(s.protein_g)::int,
           'goals', jsonb_build_object(
             'set', coalesce(o.kcal > 0, false),
             'energy', case when o.kcal > 0 then round(o.kcal)::int end,
             'protein', case when o.kcal > 0 then round(o.protein_g)::int end),
           'meals', coalesce((select jsonb_agg(r.repas order by r.rang) from repas r), '[]'::jsonb))
    from jour j cross join somme s left join objectif o on true
$$;

create function public.ia_lit_la_semaine(p_from date default null)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with debut as (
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
      left join public.portion p on p.id = s.portion_id
     where s.user_profile_id = auth.uid() and s.household_id = public.current_household()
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
    from jours j
$$;

-- Les plats du frigo qui se mangent encore aujourd'hui ou demain (`days_left` : les jours qui restent, aujourd'hui
-- compris, comme l'urgence de 0272) ; une part à jeter n'y est plus, une part au congélateur pas encore.
create function public.ia_lit_contexte()
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with plats as (
    select min(p.label) as label, count(*)::int as portions, p.state = 'decongelee' as taken_out,
           p.due_on - public.aujourdhui() as days_left
      from public.portion p
     where p.household_id = public.current_household() and p.location = 'frigo'
       and p.state in ('au_frais', 'decongelee')
       and p.due_on - public.aujourdhui() between 1 and 2
     group by p.dish_id, p.due_on, p.state
  )
  select jsonb_build_object(
           'today', public.ia_lit_ma_journee(),
           'expiring', coalesce((select jsonb_agg(jsonb_build_object('dish', left(b.label, 80), 'portions', b.portions,
                                                                     'taken_out', b.taken_out, 'days_left', b.days_left)
                                                  order by b.days_left, b.portions desc, b.label)
                                   from (select * from plats order by days_left, portions desc, label limit 5) b),
                                '[]'::jsonb),
           'expiring_total', (select count(*)::int from plats))
$$;

revoke all on function private.ia_nom_du_repas(text), private.ia_jour_lisible(date), public.ia_lit_ma_journee(date),
  public.ia_lit_la_semaine(date), public.ia_lit_contexte()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_nom_du_repas(text), private.ia_jour_lisible(date), public.ia_lit_ma_journee(date),
  public.ia_lit_la_semaine(date), public.ia_lit_contexte()
  to authenticated;
