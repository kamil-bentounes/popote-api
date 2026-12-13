-- ═══════════════════════════════════════════════════════════════════════════
-- 0301 · LES OBJECTIFS DATÉS EN JOURS DE PARIS (plan Foyer et réglages, G2, migration GM1 ; amendement A-A2, D1)
--
-- Un objectif changé vaut le lendemain (jour de Paris) ; le tout premier vaut dès aujourd'hui ; un second changement
-- le même jour remplace le premier ; un jour d'avant le premier objectif n'est jugé contre rien. Chaque ligne de
-- `nutrition_target` écrite ici commence à minuit de Paris, jamais ambigu : les changements d'heure sont à 2 h et 3 h.
--  - `private.objectif_de(personne, jour)` est le seul lecteur de l'objectif d'un jour : la journée (`journee_de`,
--    l'écran « Aujourd'hui ») le prend, et tout lecteur à venir (jours jugés, tampons, IA) le prendra. Il ne rend
--    que l'objectif de `auth.uid()` dans son foyer : appelé en propriétaire, il ne lit jamais celui de l'autre ;
--  - `public.regle_mes_objectifs` écrit un changement sous le verrou de la personne, après avoir pris son
--    identifiant dans `goal_change` (le rejeu d'un appui rend `already_done`, même remplacé : sa ligne reste,
--    `replaced_by` dit par quoi) ; la date d'effet vient de la base (`public.maintenant()`), la personne la
--    confirme et apprend la bonne si minuit est passé entre l'aperçu et l'appui ;
--  - `public.mes_objectifs` rend l'objectif courant, celui en attente, la date d'effet d'un changement et une
--    version qui change avec l'un ou l'autre ;
--  - la vue `nutrition_target_courante` (ancienne appli) ne rend plus une ligne qui n'a pas encore pris effet.
-- Les deux fonctions publiques sont `security definer`, comme `aujourdhui_etat` (0233) : `private` reste fermé aux
-- clients ; elles se bornent à `auth.uid()` et à son foyer. `goal_change` n'a aucun droit : seule
-- `regle_mes_objectifs` l'écrit ; les deux exports de la personne la rendent. Elle part avec le compte, même quand
-- Auth est en panne (0290).
--
-- COMPATIBLE avec l'appli en ligne : l'ancienne appli n'écrit que des lignes datées de `now()`, qui valent tout de
-- suite pour la vue comme pour `objectif_de` ; la journée garde sa forme.
--
-- RETOUR ARRIÈRE :
--   create or replace view public.nutrition_target_courante with (security_invoker = true) as
--     select distinct on (user_profile_id) * from public.nutrition_target order by user_profile_id, valid_from desc, id desc;
--   redéfinir `private.journee_de(uuid, date)` avec le corps de 0231 ;
--   drop function public.mes_objectifs(), public.regle_mes_objectifs(uuid, integer, integer, date),
--     private.objectif_de(uuid, date), private.jour_d_effet(timestamptz, boolean), private.bornes_des_objectifs();
--   retirer la clé 'goal_changes' de `export_my_data`, la section 'goal_change' de `private.export_de_la_personne`
--     et son cas de `private.cle_d_export` (redéfinir les trois sans) ;
--   delete from private.efface_registre where tab = 'public.goal_change'::regclass; drop table public.goal_change;
--   (les lignes de `nutrition_target` datées de minuit restent : elles sont lisibles par l'ancienne appli).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les bornes et le jour d'effet (les mêmes que `popote_api.domain.goals`, un test les aligne) ──────────
create function private.bornes_des_objectifs()
returns table (goal text, minimum int, maximum int, step int)
language sql immutable parallel safe security invoker set search_path = pg_catalog as $$
  values ('energy_kcal', 1200, 4000, 50), ('protein_g', 40, 250, 5)
$$;

create function private.jour_d_effet(p_instant timestamptz, p_first_time boolean)
returns date
language sql immutable parallel safe security invoker set search_path = pg_catalog as $$
  select private.jour_de_paris(p_instant) + case when p_first_time then 0 else 1 end
$$;

-- ── 2. L'objectif d'un jour ─────────────────────────────────────────────────────────────────────────────────
-- La ligne la plus récente qui a pris effet au plus tard ce jour-là. Le filtre de personne et de foyer est
-- explicite : les appelants tournent en propriétaire, sans RLS.
create function private.objectif_de(p_person uuid, p_day date)
returns table (id uuid, energy_kcal numeric, protein_g numeric, valid_from timestamptz)
language sql stable security invoker set search_path = '' as $$
  select t.id, t.kcal, t.protein_g, t.valid_from
    from public.nutrition_target t
   where p_person = auth.uid()
     and t.user_profile_id = p_person
     and t.household_id = public.current_household()
     and t.valid_from < ((p_day + 1)::timestamp at time zone 'Europe/Paris')
   order by t.valid_from desc, t.id desc
   limit 1
$$;

revoke all on function private.bornes_des_objectifs(), private.jour_d_effet(timestamptz, boolean),
  private.objectif_de(uuid, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. La journée juge chaque jour contre l'objectif de ce jour (A-A2) ──────────────────────────────────────
-- Seul change le choix de l'objectif : c'était la dernière ligne, quel que soit le jour.
create or replace function private.journee_de(p_person uuid, p_day date)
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
    select o.energy_kcal as kcal, o.protein_g from private.objectif_de(p_person, p_day) o
  )
  select round(s.kcal)::int, round(s.protein_g)::int, s.kcal, s.protein_g,
         coalesce(o.kcal > 0, false),
         case when o.kcal > 0 then round(o.kcal)::int end,
         case when o.kcal > 0 then round(o.protein_g)::int end
    from somme s left join objectif o on true
   where p_person = auth.uid()
$$;

-- ── 4. La vue de l'ancienne appli : une ligne future n'est pas courante (D1) ────────────────────────────────
create or replace view public.nutrition_target_courante
with (security_invoker = true) as
  select distinct on (user_profile_id) *
    from public.nutrition_target
   where valid_from <= public.maintenant()
   order by user_profile_id, valid_from desc, id desc;

-- ── 5. Le journal des changements ───────────────────────────────────────────────────────────────────────────
-- Une ligne par appui accepté : son identifiant rend le rejeu sûr, même après qu'un autre l'a remplacé.
create table public.goal_change (
  id uuid primary key,
  person_id uuid not null references auth.users (id) on delete cascade,
  effective_on date not null,
  energy_kcal int not null,
  protein_g int not null,
  replaced_by uuid references public.goal_change (id),
  created_at timestamptz not null default now()
);
create index goal_change_person on public.goal_change (person_id, effective_on);
create index goal_change_replaced_by on public.goal_change (replaced_by);
comment on table public.goal_change is
  'Les changements d''objectif acceptés, par identifiant d''appui. Écrite par regle_mes_objectifs seule, rendue par'
  ' les exports de la personne.';
alter table public.goal_change enable row level security;
alter table public.goal_change force row level security;
revoke all on table public.goal_change from public, anon, authenticated, service_role, popote_api, popote_internal;
select private.inscrit_a_efface('public.goal_change', 'person_id');

-- Ses changements d'objectif sont ce qu'elle a écrit : ils sont dans ses deux exports (`export_my_data`, `security
-- definer`, et la copie du départ), clés par l'identifiant de l'appui.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text := $ajout$    ,
    'goal_changes', (select coalesce(jsonb_agg(jsonb_build_object('id', g.id, 'effective_on', g.effective_on,
                              'energy_kcal', g.energy_kcal, 'protein_g', g.protein_g, 'replaced_by', g.replaced_by,
                              'created_at', g.created_at) order by g.created_at, g.id), '[]'::jsonb)
                            from public.goal_change g where g.person_id = auth.uid())
$ajout$;
begin
  if v_corps not like '%goal_changes%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%goal_changes%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

do $migration$
declare
  v_corps text := pg_get_functiondef('private.export_de_la_personne(uuid)'::regprocedure);
  v_fin constant text := E'\n  )\n  select l.section, l.seq, l.payload from lignes l order by l.section, l.seq;';
  v_ajout constant text := $ajout$
    union all
    select 'goal_change', row_number() over (order by g.created_at, g.id),
           jsonb_build_object('id', g.id, 'effective_on', g.effective_on, 'energy_kcal', g.energy_kcal,
                              'protein_g', g.protein_g, 'replaced_by', g.replaced_by, 'created_at', g.created_at)
      from public.goal_change g where g.person_id = p_person$ajout$;
begin
  if v_corps not like '%''goal_change''%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%''goal_change''%' then
      raise exception 'export_de_la_personne : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

do $migration$
declare
  v_corps text := pg_get_functiondef('private.cle_d_export(text, jsonb)'::regprocedure);
  v_avant constant text := E'    when ''rappel_reglage'' then';
  v_ajout constant text := E'    when ''goal_change'' then p_payload ->> ''id''\n';
begin
  if v_corps not like '%''goal_change''%' then
    v_corps := replace(v_corps, v_avant, v_ajout || v_avant);
    if v_corps not like '%''goal_change''%' then
      raise exception 'cle_d_export : le cas des rappels n''a pas été reconnu';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── 6. Régler ses objectifs ─────────────────────────────────────────────────────────────────────────────────
create function public.regle_mes_objectifs(p_id uuid, p_energy int, p_protein int, p_effective_on date)
returns table (outcome text, effective_from date)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_me uuid := auth.uid();
  v_household uuid;
  v_now timestamptz;
  v_effective date;
  v_previous public.goal_change;
  v_last public.nutrition_target;
begin
  if v_me is null or p_id is null then
    raise exception 'Une personne et un identifiant de changement sont obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  -- Ordre des verrous : personne, puis lignes. Le profil se lit après : un départ concurrent est passé ou attend.
  perform private.verrouille_la_personne(v_me);
  v_household := public.current_household();
  if v_household is null then
    return query select 'aucun_foyer'::text, null::date;
    return;
  end if;

  select * into v_previous from public.goal_change g where g.id = p_id;
  if found then
    if v_previous.person_id = v_me and v_previous.energy_kcal = p_energy and v_previous.protein_g = p_protein
       and v_previous.effective_on = p_effective_on then
      return query select 'already_done'::text, v_previous.effective_on;
    else
      -- La même réponse que l'identifiant soit à soi ou à un autre : rien de l'autre ne fuit.
      return query select 'identifiant_deja_utilise'::text, null::date;
    end if;
    return;
  end if;

  if exists (
    select 1
      from private.bornes_des_objectifs() b
      join (values ('energy_kcal', p_energy), ('protein_g', p_protein)) as v (goal, value) on v.goal = b.goal
     where v.value is null or v.value not between b.minimum and b.maximum or (v.value - b.minimum) % b.step <> 0
  ) then
    return query select 'hors_bornes'::text, null::date;
    return;
  end if;

  -- L'instant est lu après le verrou : un appui qui l'a attendu par-delà minuit prend le jour d'après.
  v_now := public.maintenant();
  select * into v_last
    from public.nutrition_target t
   where t.user_profile_id = v_me and t.household_id = v_household
   order by t.valid_from desc, t.id desc
   limit 1;
  v_effective := private.jour_d_effet(v_now, v_last.id is null);
  if p_effective_on is distinct from v_effective then
    return query select 'date_d_effet_changee'::text, v_effective;
    return;
  end if;

  -- Un autre que soi peut avoir pris l'identifiant entre la lecture et ici : il ne passe pas deux fois.
  insert into public.goal_change (id, person_id, effective_on, energy_kcal, protein_g)
  values (p_id, v_me, v_effective, p_energy, p_protein)
  on conflict (id) do nothing;
  if not found then
    return query select 'identifiant_deja_utilise'::text, null::date;
    return;
  end if;
  update public.goal_change g set replaced_by = p_id
   where g.person_id = v_me and g.effective_on = v_effective and g.replaced_by is null and g.id <> p_id;

  -- Un seul changement en attente : toutes les lignes futures partent, celles de l'ancienne appli comprises.
  delete from public.nutrition_target t
   where t.user_profile_id = v_me and t.household_id = v_household and t.valid_from > v_now;
  -- Fibres, glucides et lipides ne se règlent pas ici : ils suivent la ligne d'avant.
  insert into public.nutrition_target (user_profile_id, kcal, protein_g, fiber_g, carb_g, fat_g, valid_from)
  values (v_me, p_energy, p_protein, coalesce(v_last.fiber_g, 0), coalesce(v_last.carb_g, 0),
          coalesce(v_last.fat_g, 0), v_effective::timestamp at time zone 'Europe/Paris');
  return query select 'ok'::text, v_effective;
end $$;

-- ── 7. Lire ses objectifs ───────────────────────────────────────────────────────────────────────────────────
-- Aucune ligne sans foyer. L'objectif courant est celui d'aujourd'hui ; celui en attente, la ligne la plus récente
-- qui prend effet après aujourd'hui. La version change avec l'une ou l'autre ligne.
create function public.mes_objectifs()
returns table (current_energy_kcal int, current_protein_g int, current_from date,
               pending_energy_kcal int, pending_protein_g int, pending_from date,
               first_time boolean, effective_from_next date, version text)
language sql stable security definer set search_path = '' as $$
  with moi as (
    select auth.uid() as id, public.current_household() as household, public.maintenant() as maintenant
  ), courant as (
    select o.* from moi, private.objectif_de(moi.id, private.jour_de_paris(moi.maintenant)) o
  ), en_attente as (
    select t.id, t.kcal, t.protein_g, t.valid_from
      from moi join public.nutrition_target t on t.user_profile_id = moi.id and t.household_id = moi.household
     where private.jour_de_paris(t.valid_from) > private.jour_de_paris(moi.maintenant)
     order by t.valid_from desc, t.id desc
     limit 1
  ), deja as (
    select exists (select 1 from moi join public.nutrition_target t
                     on t.user_profile_id = moi.id and t.household_id = moi.household) as oui
  )
  select round(c.energy_kcal)::int, round(c.protein_g)::int, private.jour_de_paris(c.valid_from),
         round(p.kcal)::int, round(p.protein_g)::int, private.jour_de_paris(p.valid_from),
         not d.oui, private.jour_d_effet(moi.maintenant, not d.oui),
         md5(jsonb_build_array(c.id, c.valid_from, c.energy_kcal, c.protein_g,
                               p.id, p.valid_from, p.kcal, p.protein_g)::text)
    from moi cross join deja d
    left join courant c on true
    left join en_attente p on true
   where moi.household is not null
$$;

revoke all on function public.regle_mes_objectifs(uuid, int, int, date), public.mes_objectifs()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.regle_mes_objectifs(uuid, int, int, date), public.mes_objectifs() to authenticated;
