-- ═══════════════════════════════════════════════════════════════════════════
-- 0302 · LES OBJECTIFS ET LA JOURNÉE DE L'AUTRE MEMBRE, EN LECTURE SEULE (plan Foyer et réglages, G2, GM1 ; critère 41)
--
-- Sam voit l'objectif courant de Léa, celui en attente et ses deux jauges du jour, sans rien pouvoir écrire.
-- Les lecteurs de la personne (`objectif_de`, `journee_de`, 0301) gardent leur interdit de lire l'autre : ceux de
-- l'autre sont des fonctions distinctes, qui exigent le même foyer et un autre que soi. Pour qu'ils calculent la
-- même chose, le calcul passe dans trois fonctions sans garde, que seules les fonctions gardées appellent :
--  - `private.objectif_en_vigueur(personne, foyer, jour)` : la ligne en vigueur au plus tard ce jour-là ;
--  - `private.objectif_en_attente(personne, foyer, jour)` : la plus récente qui prend effet après ce jour ;
--  - `private.journee_calculee(personne, foyer, jour)` : la journée de 0231, jugée contre l'objectif du jour.
-- `objectif_de`, `journee_de` et `mes_objectifs` les prennent, à résultat égal ; `objectif_de_membre`,
-- `journee_du_membre` et `public.objectifs_de_l_autre` sont neuves. Aucune n'écrit ni ne verrouille.
--
-- COMPATIBLE avec l'appli en ligne : lectures neuves ; les fonctions redéfinies rendent la même chose.
--
-- RETOUR ARRIÈRE :
--   redéfinir `private.objectif_de(uuid, date)`, `private.journee_de(uuid, date)` et `public.mes_objectifs()`
--   avec les corps de 0301 ;
--   drop function public.objectifs_de_l_autre(uuid), private.journee_du_membre(uuid, date),
--     private.objectif_de_membre(uuid, date), private.est_l_autre_membre(uuid),
--     private.journee_calculee(uuid, uuid, date), private.objectif_en_attente(uuid, uuid, date),
--     private.objectif_en_vigueur(uuid, uuid, date).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les calculs, sans garde : chaque appelant borne la personne et le foyer avant de les appeler ─────────
create function private.objectif_en_vigueur(p_person uuid, p_household uuid, p_day date)
returns table (id uuid, energy_kcal numeric, protein_g numeric, valid_from timestamptz)
language sql stable security invoker set search_path = '' as $$
  select t.id, t.kcal, t.protein_g, t.valid_from
    from public.nutrition_target t
   where t.user_profile_id = p_person
     and t.household_id = p_household
     and t.valid_from < ((p_day + 1)::timestamp at time zone 'Europe/Paris')
   order by t.valid_from desc, t.id desc
   limit 1
$$;

create function private.objectif_en_attente(p_person uuid, p_household uuid, p_day date)
returns table (id uuid, energy_kcal numeric, protein_g numeric, valid_from timestamptz)
language sql stable security invoker set search_path = '' as $$
  select t.id, t.kcal, t.protein_g, t.valid_from
    from public.nutrition_target t
   where t.user_profile_id = p_person
     and t.household_id = p_household
     and t.valid_from >= ((p_day + 1)::timestamp at time zone 'Europe/Paris')
   order by t.valid_from desc, t.id desc
   limit 1
$$;

create function private.journee_calculee(p_person uuid, p_household uuid, p_day date)
returns table (energy int, protein int, energy_exact numeric, protein_exact numeric,
               goals_set boolean, energy_goal int, protein_goal int)
language sql stable security invoker set search_path = '' as $$
  with cases as (
    select s.id, s.state, s.portion_id
      from public.meal_slot s
     where s.user_profile_id = p_person and s.day = p_day and s.household_id = p_household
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
  )
  select round(s.kcal)::int, round(s.protein_g)::int, s.kcal, s.protein_g,
         coalesce(o.energy_kcal > 0, false),
         case when o.energy_kcal > 0 then round(o.energy_kcal)::int end,
         case when o.energy_kcal > 0 then round(o.protein_g)::int end
    from somme s left join private.objectif_en_vigueur(p_person, p_household, p_day) o on true
$$;

-- ── 2. La garde de l'autre : du foyer courant, et pas soi ───────────────────────────────────────────────────
create function private.est_l_autre_membre(p_member uuid)
returns boolean
language sql stable security invoker set search_path = '' as $$
  select p_member is distinct from auth.uid()
     and exists (select 1 from public.user_profile p
                  where p.id = p_member and p.household_id = public.current_household())
$$;

-- ── 3. Les lecteurs de la personne, à résultat égal (0301) ──────────────────────────────────────────────────
create or replace function private.objectif_de(p_person uuid, p_day date)
returns table (id uuid, energy_kcal numeric, protein_g numeric, valid_from timestamptz)
language sql stable security invoker set search_path = '' as $$
  select o.* from private.objectif_en_vigueur(p_person, public.current_household(), p_day) o
   where p_person = auth.uid()
$$;

create or replace function private.journee_de(p_person uuid, p_day date)
returns table (energy int, protein int, energy_exact numeric, protein_exact numeric,
               goals_set boolean, energy_goal int, protein_goal int)
language sql stable security invoker set search_path = public, pg_temp as $$
  select j.* from private.journee_calculee(p_person, public.current_household(), p_day) j
   where p_person = auth.uid()
$$;

create or replace function public.mes_objectifs()
returns table (current_energy_kcal int, current_protein_g int, current_from date,
               pending_energy_kcal int, pending_protein_g int, pending_from date,
               first_time boolean, effective_from_next date, version text)
language sql stable security definer set search_path = '' as $$
  with moi as (
    select auth.uid() as id, public.current_household() as household, public.maintenant() as maintenant
  ), courant as (
    select o.* from moi, private.objectif_de(moi.id, private.jour_de_paris(moi.maintenant)) o
  ), en_attente as (
    select o.* from moi, private.objectif_en_attente(moi.id, moi.household, private.jour_de_paris(moi.maintenant)) o
  ), deja as (
    select exists (select 1 from moi join public.nutrition_target t
                     on t.user_profile_id = moi.id and t.household_id = moi.household) as oui
  )
  select round(c.energy_kcal)::int, round(c.protein_g)::int, private.jour_de_paris(c.valid_from),
         round(p.energy_kcal)::int, round(p.protein_g)::int, private.jour_de_paris(p.valid_from),
         not d.oui, private.jour_d_effet(moi.maintenant, not d.oui),
         md5(jsonb_build_array(c.id, c.valid_from, c.energy_kcal, c.protein_g,
                               p.id, p.valid_from, p.energy_kcal, p.protein_g)::text)
    from moi cross join deja d
    left join courant c on true
    left join en_attente p on true
   where moi.household is not null
$$;

-- ── 4. Les lecteurs de l'autre membre ───────────────────────────────────────────────────────────────────────
create function private.objectif_de_membre(p_member uuid, p_day date)
returns table (id uuid, energy_kcal numeric, protein_g numeric, valid_from timestamptz)
language sql stable security invoker set search_path = '' as $$
  select o.* from private.objectif_en_vigueur(p_member, public.current_household(), p_day) o
   where private.est_l_autre_membre(p_member)
$$;

create function private.journee_du_membre(p_member uuid, p_day date)
returns table (energy int, protein int, energy_exact numeric, protein_exact numeric,
               goals_set boolean, energy_goal int, protein_goal int)
language sql stable security invoker set search_path = '' as $$
  select j.* from private.journee_calculee(p_member, public.current_household(), p_day) j
   where private.est_l_autre_membre(p_member)
$$;

-- Aucune ligne si le membre n'est pas l'autre du foyer courant (la route rend 404) ; sinon une ligne, même vide :
-- la journée du membre, gardée et toujours d'une ligne pour l'autre, porte le résultat.
create function public.objectifs_de_l_autre(p_member uuid)
returns table (day date, current_energy_kcal int, current_protein_g int, current_from date,
               pending_energy_kcal int, pending_protein_g int, pending_from date,
               today_energy int, today_protein int)
language sql stable security definer set search_path = '' as $$
  with aujourdhui as (
    select private.jour_de_paris(public.maintenant()) as jour, public.current_household() as household
  )
  select a.jour, round(c.energy_kcal)::int, round(c.protein_g)::int, private.jour_de_paris(c.valid_from),
         round(p.energy_kcal)::int, round(p.protein_g)::int, private.jour_de_paris(p.valid_from),
         j.energy, j.protein
    from aujourdhui a
    cross join private.journee_du_membre(p_member, a.jour) j
    left join private.objectif_de_membre(p_member, a.jour) c on true
    left join private.objectif_en_attente(p_member, a.household, a.jour) p on true
$$;

revoke all on function private.objectif_en_vigueur(uuid, uuid, date), private.objectif_en_attente(uuid, uuid, date),
  private.journee_calculee(uuid, uuid, date), private.est_l_autre_membre(uuid),
  private.objectif_de_membre(uuid, date), private.journee_du_membre(uuid, date), public.objectifs_de_l_autre(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.objectifs_de_l_autre(uuid) to authenticated;
