-- ═══════════════════════════════════════════════════════════════════════════
-- 0231 · LA JOURNÉE, LA SÉRIE ET LE MOMENT D'UN REPAS (parcours « Aujourd'hui », A4)
--
-- Trois lectures que l'écran « Aujourd'hui » composera (A5) :
--  - `private.journee_de` : ce que la personne a consommé ce jour-là, selon la règle de l'ancienne appli (R10,
--    `bilanDuJour`) à l'identique : sur SES cases, la barquette si la case est `mange`, plus les extras notés
--    (`planifie` faux) ou ceux d'une case `mange` ; arrondi une seule fois, à la fin ; ses objectifs courants ;
--  - `private.serie_de` : les jours d'affilée, jusqu'à aujourd'hui, où la personne a au moins une case `mange` ; si
--    aujourd'hui n'en a pas encore, la série compte jusqu'à hier. Lecture bornée à 366 jours (l'index partiel de 0230) ;
--  - `private.moment_du_repas` : l'heure d'un repas à Paris (déjeuner 12 h, dîner 19 h ; R3), pour savoir quand
--    sortir une part du congélateur.
--
-- Données de santé : la journée et la série ne rendent RIEN pour une autre personne que `auth.uid()`, ni sans
-- personne connectée. Le filtre est écrit dans la fonction et pas laissé à la RLS : la composition les appellera en
-- propriétaire, qui passe outre la RLS, et la RLS de ces tables est au foyer, pas à la personne. Le foyer courant est
-- filtré aussi, comme la RLS le fait pour l'ancienne appli : un repas mangé dans un ancien foyer ne remonte pas.
-- `security invoker` : un client qui les atteindrait resterait sous sa RLS. Seul le propriétaire les exécute.
--
-- COMPATIBLE avec l'appli en ligne : trois fonctions neuves que rien n'appelle encore.
--
-- RETOUR ARRIÈRE :
--   drop function private.journee_de(uuid, date), private.serie_de(uuid, date), private.moment_du_repas(date, text);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.journee_de(p_person uuid, p_day date)
returns table (energy int, protein int, energy_exact numeric, protein_exact numeric,
               goals_set boolean, energy_goal int, protein_goal int)
language sql stable security invoker set search_path = public, pg_temp as $$
  with cases as (
    select s.id, s.state, s.portion_id
      from public.meal_slot s
     where s.user_profile_id = p_person and s.day = p_day and s.household_id = public.current_household()
  ), consomme as (
    select p.kcal, p.protein_g
      from cases c join public.portion p on p.id = c.portion_id
     where c.state = 'mange'
    union all
    select e.kcal, e.protein_g
      from cases c join public.meal_extra e on e.meal_slot_id = c.id
     where not e.planifie or c.state = 'mange'
  ), somme as (
    select coalesce(sum(kcal), 0) as kcal, coalesce(sum(protein_g), 0) as protein_g from consomme
  ), objectif as (
    -- La vue `nutrition_target_courante` choisit la dernière ligne AVANT tout filtre : sous la RLS du client, parmi
    -- celles de son foyer ; en propriétaire, parmi toutes. On refait donc son choix ici, foyer filtré d'abord.
    select t.kcal, t.protein_g
      from public.nutrition_target t
     where t.user_profile_id = p_person and t.household_id = public.current_household()
     order by t.valid_from desc, t.id desc
     limit 1
  )
  select round(s.kcal)::int, round(s.protein_g)::int, s.kcal, s.protein_g,
         coalesce(o.kcal > 0, false),
         case when o.kcal > 0 then round(o.kcal)::int end,
         case when o.kcal > 0 then round(o.protein_g)::int end
    from somme s left join objectif o on true
   where p_person = auth.uid()
$$;

create function private.serie_de(p_person uuid, p_day date)
returns table (days int, counts_today boolean)
language sql stable security invoker set search_path = public, pg_temp as $$
  with jours as (
    select distinct s.day
      from public.meal_slot s
     where s.user_profile_id = p_person and s.state = 'mange' and s.day between p_day - 365 and p_day
       and s.household_id = public.current_household()
  ), ancre as (
    select case when exists (select 1 from jours where day = p_day) then p_day else p_day - 1 end as fin
  ), suite as (
    -- Les îlots : en descendant depuis l'ancre, le rang d'un jour égale son écart tant qu'aucun jour ne manque.
    select (select fin from ancre) - j.day as ecart,
           row_number() over (order by j.day desc) - 1 as rang
      from jours j
     where j.day <= (select fin from ancre)
  )
  select (select count(*)::int from suite where ecart = rang),
         exists (select 1 from jours where day = p_day)
   where p_person = auth.uid()
$$;

-- Le petit-déjeuner et la collation n'ont pas d'heure : l'écran ne connaît que le déjeuner et le dîner (null).
create function private.moment_du_repas(p_day date, p_meal text)
returns timestamptz
language sql immutable parallel safe security invoker set search_path = pg_catalog as $$
  select (p_day + case p_meal when 'dejeuner' then time '12:00' when 'diner' then time '19:00' end)
         at time zone 'Europe/Paris'
$$;

revoke all on function private.journee_de(uuid, date), private.serie_de(uuid, date), private.moment_du_repas(date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
