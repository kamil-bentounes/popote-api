-- ═══════════════════════════════════════════════════════════════════════════
-- 0670 · LA FICHE D'UN PLAT NE DONNE PAS DE POIDS À UNE PART ACHETÉE SANS POIDS (essai, test total Semaine et Frigo)
--
-- Une part achetée sans poids garde `grams` à 1 (`weight_known` faux, 0270). Le jour, le repas et « manger en plus »
-- (0450, 0451, 0456) rendent alors un poids nul ; la fiche d'un plat (`public.plat_detail`, 0276) rendait ce 1, et
-- l'écran affichait « 1 g ». `private.parts_du_plat` rend désormais un poids nul quand il n'est pas connu.
-- `public.selection_de_parts` lit les mêmes parts sans lire leur poids : rien n'y change.
--
-- Redéfinie à signature égale : `private.parts_du_plat(uuid, uuid, timestamptz)` (0276), seule sa colonne `grams`.
--
-- DROITS : inchangés, rappelés ci-dessous (personne ne l'exécute directement : seules les fonctions de 0276).
-- COMPATIBLE avec l'appli en ligne : même forme ; `grams` peut être nul dans `GET /dishes/{id}`, et le schéma de
-- la réponse le permet dans la même livraison.
-- RETOUR ARRIÈRE : `create or replace` de `private.parts_du_plat` avec sa définition de 0276.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.parts_du_plat(p_household uuid, p_dish uuid, p_now timestamptz)
returns table (portion_id uuid, version int, for_person_id uuid, grams numeric, kcal numeric, protein_g numeric,
               place text, state text, due_on date, urgency jsonb, planned_on jsonb, planned_until timestamptz,
               allowed jsonb)
language sql stable set search_path = public, pg_temp as $$
  with jour as (
    select private.jour_de_paris(p_now) as today
  ), repas as (
    select distinct on (l.portion_id) l.portion_id, l.slot_id, l.person_id, l.day, l.meal
      from (select * from private.parts_reservees(p_household, p_now)
            union all
            select * from private.parts_a_jeter_liees(p_household, p_now)) l
     where l.slot_id is not null
     order by l.portion_id, private.fin_du_repas(l.day, l.meal)
  )
  select p.id, p.version, p.for_user_id, case when p.weight_known then p.grams end, p.kcal, p.protein_g,
         case p.location when 'congelateur' then 'freezer' else 'fridge' end,
         private.etat_de_la_part(p.location, p.state, p.due_on, j.today), p.due_on,
         private.urgence_de_la_part(p.location, p.state, p.due_on, j.today),
         case when r.slot_id is not null then
           jsonb_build_object('day', r.day, 'meal', private.repas_de_l_api(r.meal), 'person_id', r.person_id,
                              'slot_version', s.version) end,
         private.fin_du_repas(r.day, r.meal),
         jsonb_build_object(
           'eat', b.bonne,
           'freeze', case when f.refus is null then private.congelabilite_du_plat(p.recipe_id, p.cooked_on, j.today)
                          else 'no' end,
           'take_out', p.location = 'congelateur' and p.state = 'au_frais' and p.due_on >= j.today + 2,
           'discard', true,
           'correct', b.bonne,
           'remove', b.bonne,
           'ate_expired', not b.bonne)
    from jour j
    join public.portion p
      on p.household_id = p_household and p.dish_id = p_dish and p.state in ('au_frais', 'decongelee')
   cross join lateral (select p.due_on > j.today as bonne) b
   cross join lateral (select private.refus_de_congeler(p.location, p.state, p.due_on, p.recipe_id, p.cooked_on,
                                                        j.today) as refus) f
    left join repas r on r.portion_id = p.id
    left join public.meal_slot s on s.id = r.slot_id
$$;

revoke all on function private.parts_du_plat(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
