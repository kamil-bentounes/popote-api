-- ═══════════════════════════════════════════════════════════════════════════
-- 0896 · LA RELANCE DES JOURNÉES COMMENCE À L'ARRIVÉE, PAS AU BUDGET (vérification finale, verif-parcours tour 4)
--
-- Une invitée arrivée le 16 décembre n'était jamais relancée sur ses journées vides avant le 1er janvier, alors que sa
-- Semaine disait bien « pas noté » (0602). Les deux conditions de la relance « Jour à renseigner », les jours vides
-- (`private.jours_vides`, 0298) et les jours à renseigner (`private.jours_a_renseigner`, 0289), bornaient aussi les
-- jours par `entre_le`, le premier mois que le Budget compte (0049), qui vaut le 1er du mois suivant pour un invité.
-- Seule la création du profil, l'arrivée au foyer, les borne désormais, comme 0602 l'a fait pour
-- `private.repas_effectifs`. Pour les jours vides, le jour de l'arrivée à Paris suffit : le soir finit à minuit
-- (`private.fin_du_repas`, 0272), ce jour-là a donc toujours un repas qui finit après elle.
--
-- Redéfinies à signature égale, corps de 0298 et 0289 sans la borne `entre_le` (et, pour les jours à renseigner, sans
-- la borne au jour de création, que `needs_noting` tient déjà à l'instant près).
--
-- DROITS : inchangés, rappelés ci-dessous (`private.*` à personne).
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; seuls des jours d'avant le premier mois du Budget d'un invité
-- deviennent vides ou à renseigner.
-- RETOUR ARRIÈRE : `create or replace` des deux fonctions avec leur définition de 0298 et de 0289.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.jours_vides(p_person uuid, p_today date) returns setof date
language sql stable security definer set search_path = '' as $$
  select j.jour
    from public.user_profile p
   cross join pg_catalog.generate_series(1, 7) as n
   cross join lateral (select p_today - n as jour) as j
   where p.id = p_person
     and j.jour >= (p.created_at at time zone 'Europe/Paris')::date
     and not exists (
           select 1 from public.meal_slot s
            where s.household_id = p.household_id and s.user_profile_id = p.id and s.day = j.jour
              and (s.state in ('mange', 'saute') or s.catchup_skipped
                   or exists (select 1 from public.meal_extra e where e.meal_slot_id = s.id and not e.planifie)))
     and not exists (select 1 from public.day_not_noted d where d.person_id = p.id and d.day = j.jour)
   order by j.jour;
$$;

-- `private.repas_a_rattraper` ne rend que des repas finis après l'arrivée, à l'instant près (0602) : aucune autre borne.
create or replace function private.jours_a_renseigner(p_person uuid, p_now timestamptz) returns setof date
language sql stable set search_path = public, pg_temp as $$
  select distinct r.day
    from private.repas_a_rattraper(p_person, p_now) r
   where r.day < private.jour_de_paris(p_now)
   order by r.day
$$;

revoke all on function private.jours_vides(uuid, date), private.jours_a_renseigner(uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
