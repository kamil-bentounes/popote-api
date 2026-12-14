-- ═══════════════════════════════════════════════════════════════════════════
-- 0582 · LES LECTURES DE L'ASSISTANT SUR LES PROJECTIONS DE LA PERSONNE (plan socle 0.5 IA, I5c, règle X3)
--
-- Une seule vérité pour la journée et les habitudes : celle de l'écran « Aujourd'hui ».
--
-- 1. `private.ia_journee_lue(jour, qui)` : les totaux et les objectifs d'un jour, ceux de `private.journee_de` pour
--    `moi`, ceux de `private.journee_du_membre` pour `l_autre`. La personne lue vient de `private.ia_personne_lue`
--    (la session ou l'autre membre du foyer courant, jamais un identifiant donné), le jour de `private.ia_jour_lisible`.
--    `security definer`, parce que les deux projections ne sont ouvertes à aucun rôle ; elle n'en rend que ce que les
--    lectures de l'assistant disaient déjà, et sous les gardes de chacune.
-- 2. `public.ia_lit_ma_journee(jour, qui)` prend ses totaux et ses objectifs de cette enveloppe. Le calcul qu'elle
--    portait est supprimé, et avec lui un écart : elle prenait le dernier objectif écrit, quand l'écran juge un jour
--    contre l'objectif qui y valait (0302). Ses repas se lisent encore de `meal_slot` et `meal_extra` : le plan voisin
--    n'a pas de projection qui liste les repas d'un jour. `ia_lit_contexte` lit sa journée par elle.
-- 3. `public.ia_lit_contexte()` gagne `habits`, les habitudes de la personne seule (jamais celles de l'autre membre ;
--    la RLS de `habit` le veut aussi) : 20 au plus, les plus reprises d'abord, chacune avec ses lignes dans l'ordre
--    (l'aliment, la quantité habituelle, son unité ; `g` pour une ligne au gramme), et `habits_total`. Les noms sont
--    déjà bornés par les contraintes de `habit` et `habit_item` (0241) ; le code les délimite comme données.
--
-- DROITS : les trois fonctions, `authenticated` seul, redits pour chacune.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes clés (deux clés neuves dans le contexte, que le code
-- d'avant ignore) ; seuls les objectifs d'un jour passé ou à venir changent, pour ceux qui valaient ce jour-là.
-- RETOUR ARRIÈRE :
--   rejouer `public.ia_lit_ma_journee(date, text)` de 0471 et `public.ia_lit_contexte()` de 0329 (`create or replace`,
--   avec leurs `revoke` et `grant`) ;
--   drop function private.ia_journee_lue(date, text);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.ia_journee_lue(p_day date, p_qui text)
returns table (energy integer, protein integer, goals_set boolean, energy_goal integer, protein_goal integer)
language plpgsql stable security definer set search_path = '' as $$
declare
  personne constant uuid := private.ia_personne_lue(p_qui);
  jour constant date := private.ia_jour_lisible(p_day);
begin
  if p_qui = 'moi' then
    return query select j.energy, j.protein, j.goals_set, j.energy_goal, j.protein_goal
                   from private.journee_de(personne, jour) j;
  else
    return query select j.energy, j.protein, j.goals_set, j.energy_goal, j.protein_goal
                   from private.journee_du_membre(personne, jour) j;
  end if;
end $$;

create or replace function public.ia_lit_ma_journee(p_day date default null, p_qui text default 'moi')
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
  select jsonb_build_object(
           'day', j.day,
           'not_noted', case when l.person = auth.uid()
                             then exists (select 1 from public.day_not_noted d where d.person_id = l.person and d.day = j.day)
                        end,
           'energy', t.energy,
           'protein', t.protein,
           'goals', jsonb_build_object('set', t.goals_set, 'energy', t.energy_goal, 'protein', t.protein_goal),
           'meals', coalesce((select jsonb_agg(r.repas order by r.rang) from repas r), '[]'::jsonb))
    from lue l cross join jour j cross join private.ia_journee_lue(j.day, p_qui) t
$$;

-- 0329, plus `habits` et `habits_total`.
create or replace function public.ia_lit_contexte()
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
  ),
  faits as (
    select f.categorie, left(d.name, 80) as food, f.valeur,
           case when f.person_id is null then 'household' else 'mine' end as scope, f.modifie_le, f.id
      from public.ia_fait f
      left join public.food d on d.id = f.food_id
     where f.household_id = public.current_household() and (f.person_id is null or f.person_id = auth.uid())
  ),
  habitudes as (
    select h.id, h.name, h.times_used
      from public.habit h
     where h.person_id = auth.uid() and h.household_id = public.current_household()
  )
  select jsonb_build_object(
           'today', public.ia_lit_ma_journee(),
           'expiring', coalesce((select jsonb_agg(jsonb_build_object('dish', left(b.label, 80), 'portions', b.portions,
                                                                     'taken_out', b.taken_out, 'days_left', b.days_left)
                                                  order by b.days_left, b.portions desc, b.label)
                                   from (select * from plats order by days_left, portions desc, label limit 5) b),
                                '[]'::jsonb),
           'expiring_total', (select count(*)::int from plats),
           'facts', coalesce((select jsonb_agg(jsonb_build_object('category', r.categorie, 'food', r.food,
                                                                  'value', r.valeur, 'scope', r.scope)
                                               order by r.modifie_le desc, r.id)
                                from (select * from faits order by modifie_le desc, id limit 10) r),
                             '[]'::jsonb),
           'facts_total', (select count(*)::int from faits),
           'allergies', to_jsonb(private.ia_allergies_du_contexte()),
           'habits', coalesce((select jsonb_agg(jsonb_build_object(
                                        'name', b.name,
                                        'items', coalesce((select jsonb_agg(jsonb_build_object(
                                                           'food', i.name, 'quantity', i.usual_quantity::int,
                                                           'unit', case i.mode when 'gram' then 'g' else i.unit_label end)
                                                         order by i.position)
                                                    from public.habit_item i where i.habit_id = b.id), '[]'::jsonb))
                                      order by b.times_used desc, b.name, b.id)
                                 from (select * from habitudes order by times_used desc, name, id limit 20) b),
                              '[]'::jsonb),
           'habits_total', (select count(*)::int from habitudes))
$$;

revoke all on function private.ia_journee_lue(date, text), public.ia_lit_ma_journee(date, text),
  public.ia_lit_contexte()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_journee_lue(date, text), public.ia_lit_ma_journee(date, text),
  public.ia_lit_contexte()
  to authenticated;
