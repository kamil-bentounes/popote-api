-- ═══════════════════════════════════════════════════════════════════════════
-- 0303 · LE NOM DU FOYER ET LA COULEUR DE CHACUN (plan Foyer et réglages, G5, migration GM3 ; amendement A-A1)
--
-- Le nom : `household.custom_name`, nul tant que le foyer n'en a pas choisi (l'écran dit alors « Sam et Léa »). Sa
-- forme est le domaine `public.nom_de_foyer` (1 à 40 caractères, sans espace autour, sans caractère de contrôle,
-- bidi ou invisible, sans lien) : la colonne et le déclencheur appliquent la même règle. `name_version` change avec
-- le nom et lui seul, par le déclencheur (ce qu'un client y écrit est ignoré) ; `public.renomme_le_foyer` s'en sert
-- pour refuser un renommage fait sur une version périmée. L'ancienne appli lit et écrit `name` : il suit le nom choisi,
-- et un `name` écrit par elle devient le nom choisi s'il en a la forme (sinon il n'y en a plus).
--
-- La couleur : `user_profile.color_slot`, de 1 à 6, unique dans le foyer. Le seul déclencheur `before insert` de
-- `user_profile` (0182, 0186) et celui du changement de foyer posent le premier numéro libre, sous le verrou du foyer
-- qu'ils tiennent déjà. Seule `public.regle_la_couleur` la change ensuite (chacun la sienne ou celle de l'autre) : une
-- garde `security invoker` refuse `42501` à `authenticated` et `anon`, qui ont `update` sur la table. P1
-- (`aujourdhui_etat`) rend la couleur choisie au lieu du rang d'ancienneté (A-A1) : le type reste un entier.
--
-- COMPATIBLE avec l'appli en ligne : deux colonnes nulles et une colonne à défaut ; `name` garde son sens ; un
-- profil inséré sans couleur en reçoit une ; la couleur de P1 reste un entier de 1 à 6.
--
-- RETOUR ARRIÈRE :
--   redéfinir public.aujourdhui_etat(date, text) avec le corps de 0233, private.tg_profil_avant_insertion() avec
--     celui de 0186, private.tg_profil_avant_deplacement() avec celui de 0182 ;
--   drop trigger user_profile_couleur_garde on public.user_profile; drop trigger household_version on public.household;
--   drop function public.regle_la_couleur(uuid, integer), public.renomme_le_foyer(text, integer),
--     private.tg_couleur_garde(), private.premiere_couleur_libre(uuid, uuid), private.tg_household_version();
--   drop index public.user_profile_couleur_unique; alter table public.user_profile drop column color_slot;
--   alter table public.household drop column custom_name, drop column name_version; drop domain public.nom_de_foyer;
--   (`name` garde le dernier nom choisi : l'ancienne appli le lit).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le nom et sa version ─────────────────────────────────────────────────
-- Pas de lien (spec § 8, critère 50) : le nom s'affiche chez l'autre et dans ses notifications.
create domain public.nom_de_foyer as text constraint nom_de_foyer_forme check (
  char_length(value) between 1 and 40
  and value = btrim(value)
  and value !~ '[\u0001-\u001f\u007f-\u009f\u00ad\u061c\u2060\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]'
  and value !~* '(https?:|www\.|://)');

alter table public.household
  add column custom_name public.nom_de_foyer,
  add column name_version integer not null default 1;

create function private.tg_household_version()
returns trigger
language plpgsql
security invoker
set search_path = pg_catalog
as $$
declare
  v_written_name constant text := btrim(new.name);
begin
  if new.name is distinct from old.name and new.custom_name is not distinct from old.custom_name then
    new.custom_name := case when pg_input_is_valid(v_written_name, 'public.nom_de_foyer') then v_written_name end;
  end if;
  new.name_version := case when new.custom_name is distinct from old.custom_name
                           then old.name_version + 1 else old.name_version end;
  new.name := coalesce(new.custom_name, new.name);
  return new;
end;
$$;
revoke all on function private.tg_household_version()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger household_version before update on public.household
  for each row execute function private.tg_household_version();

-- ── 2. La couleur, le remplissage par ancienneté, l'unicité ─────────────────
alter table public.user_profile
  add column color_slot smallint constraint user_profile_color_slot_plage check (color_slot between 1 and 6);

update public.user_profile p
   set color_slot = r.rang
  from (select id, row_number() over (partition by household_id order by created_at, id) as rang
          from public.user_profile) r
 where r.id = p.id and p.color_slot is null and r.rang <= 6;

create unique index user_profile_couleur_unique on public.user_profile (household_id, color_slot);

-- ── 3. La couleur à l'arrivée et au changement de foyer ─────────────────────
-- Nul quand les six sont prises : un foyer a deux places (`private.places_du_foyer`).
create function private.premiere_couleur_libre(p_household uuid, p_person uuid)
returns smallint
language sql
stable
security invoker
set search_path = ''
as $$
  select min(c)::smallint
    from pg_catalog.generate_series(1, 6) c
   where not exists (select 1 from public.user_profile u
                      where u.household_id = p_household and u.id <> p_person and u.color_slot = c)
$$;
revoke all on function private.premiere_couleur_libre(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Corps de 0186, plus la couleur posée sous le verrou du foyer, quoi qu'on ait écrit.
create or replace function private.tg_profil_avant_insertion()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  perform public.verrou_du_foyer(new.household_id);
  perform private.verrouille_la_personne(new.id);
  if exists (select 1 from public.compte_a_supprimer s where s.person_id = new.id) then
    raise exception 'Ce compte est en cours de suppression.' using errcode = '55000';
  end if;
  delete from public.account_departure d where d.person_id = new.id;
  update public.mail_outbox m
     set state = 'dropped', params = '{}', claimed_until = null, claim = null
   where m.person_id = new.id and m.kind = 'rappel_d_effacement' and m.state in ('queued', 'sending');
  new.role := case
    when exists (select 1 from public.user_profile p where p.household_id = new.household_id) then 'member'
    else 'owner'
  end;
  new.color_slot := private.premiere_couleur_libre(new.household_id, new.id);
  return new;
end;
$$;
revoke all on function private.tg_profil_avant_insertion()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Corps de 0182, plus la couleur : celle de l'ancien foyer peut être prise dans le nouveau.
create or replace function private.tg_profil_avant_deplacement()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  perform public.verrou_du_foyer(least(old.household_id, new.household_id));
  perform public.verrou_du_foyer(greatest(old.household_id, new.household_id));
  perform private.verrouille_la_personne(new.id);
  new.role := case
    when exists (select 1 from public.user_profile p where p.household_id = new.household_id and p.id <> new.id)
      then 'member'
    else 'owner'
  end;
  new.color_slot := private.premiere_couleur_libre(new.household_id, new.id);
  return new;
end;
$$;
revoke all on function private.tg_profil_avant_deplacement()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 4. La garde : la couleur ne se change que par `regle_la_couleur` ────────
-- `security invoker` : en `definer`, `current_user` serait le propriétaire et la garde ne refuserait jamais.
create function private.tg_couleur_garde()
returns trigger
language plpgsql
security invoker
set search_path = pg_catalog
as $$
begin
  if current_user in ('authenticated', 'anon') then
    raise exception 'La couleur ne se change que par regle_la_couleur.' using errcode = '42501';
  end if;
  return new;
end;
$$;
revoke all on function private.tg_couleur_garde()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger user_profile_couleur_garde before update of color_slot on public.user_profile
  for each row when (new.color_slot is distinct from old.color_slot)
  execute function private.tg_couleur_garde();

-- ── 5. Renommer le foyer ────────────────────────────────────────────────────
-- `p_name` nul efface le nom. Rend le nom et la version en vigueur, sauf pour `nom_invalide` et `aucun_foyer`.
create function public.renomme_le_foyer(p_name text, p_version integer)
returns table (o_status text, o_name text, o_version integer)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_household constant uuid := public.current_household();
  v_current_version integer;
begin
  if v_household is null then
    return query select 'aucun_foyer'::text, null::text, null::integer;
    return;
  end if;
  if p_name is not null and not pg_catalog.pg_input_is_valid(p_name, 'public.nom_de_foyer') then
    return query select 'nom_invalide'::text, null::text, null::integer;
    return;
  end if;
  perform public.verrou_du_foyer(v_household);
  select h.name_version into v_current_version from public.household h where h.id = v_household for update;
  if v_current_version = p_version then
    update public.household h set custom_name = p_name where h.id = v_household;
    o_status := 'ok';
  else
    o_status := 'version_perimee';
  end if;
  return query select o_status, h.custom_name::text, h.name_version from public.household h where h.id = v_household;
end;
$$;
revoke all on function public.renomme_le_foyer(text, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.renomme_le_foyer(text, integer) to authenticated;

-- ── 6. Choisir une couleur ──────────────────────────────────────────────────
-- Pas d'échange direct : la couleur de l'autre est prise. Rend la grille du foyer, sauf pour un refus d'entrée.
create function public.regle_la_couleur(p_member uuid, p_color integer)
returns table (o_status text, o_colors jsonb)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_household constant uuid := public.current_household();
  v_current_color smallint;
begin
  -- Un nul libérerait la couleur.
  if p_color is null or p_color not between 1 and 6 then
    return query select 'couleur_invalide'::text, null::jsonb;
    return;
  end if;
  if v_household is null then
    return query select 'aucun_foyer'::text, null::jsonb;
    return;
  end if;
  perform public.verrou_du_foyer(v_household);
  perform 1 from public.user_profile u where u.household_id = v_household order by u.id for update;
  select u.color_slot into v_current_color from public.user_profile u
   where u.id = p_member and u.household_id = v_household;
  if not found then
    return query select 'membre_introuvable'::text, null::jsonb;
    return;
  end if;
  if v_current_color = p_color then
    o_status := 'already_done';
  elsif exists (select 1 from public.user_profile u where u.household_id = v_household and u.color_slot = p_color) then
    o_status := 'couleur_prise';
  else
    update public.user_profile u set color_slot = p_color where u.id = p_member;
    o_status := 'ok';
  end if;
  return query
    select o_status, pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('member_id', u.id, 'color_slot', u.color_slot)
                                          order by u.id)
      from public.user_profile u
     where u.household_id = v_household;
end;
$$;
revoke all on function public.regle_la_couleur(uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.regle_la_couleur(uuid, integer) to authenticated;

-- ── 7. P1 rend la couleur choisie (A-A1) ────────────────────────────────────
-- Corps de 0233 ; seule la couleur de `person` change : `membres` lit `color_slot`, le rang ne sert plus qu'à l'ordre.
create or replace function public.aujourdhui_etat(p_day date, p_meal text) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  p_now constant timestamptz := public.maintenant();
begin
  if p_day is null or not coalesce(p_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;
  if v_person is null or v_household is null then
    return null;
  end if;
  return (
    with membres as (
      select m.id, m.display_name, m.color_slot, row_number() over (order by m.created_at, m.id) as rang
        from public.user_profile m
       where m.household_id = v_household
    ), ma_case as (
      select * from private.case_du_repas(v_person, v_household, p_day, p_meal)
    ), mon_plat as (
      select p.id as portion_id, p.recipe_id, p.label, r.id as image_id
        from ma_case c
        join public.portion p on p.id = c.portion_id
        left join public.recipe r on r.id = p.recipe_id and r.image_url is not null
       where c.state in ('planned', 'eaten')
      union all
      select null, null, x.label, null
        from ma_case c
        cross join lateral (select e.label
                              from public.meal_extra e
                             where e.meal_slot_id = c.slot_id
                             order by e.created_at, e.id
                             limit 1) x
       where c.state = 'other_noted'
    ), derniere_saisie as (
      select e.id, e.version, e.kind,
             exists (select 1 from public.meal_entry_line l where l.entry_id = e.id and l.estimated) as estimated
        from public.meal_entry e
       where e.person_id = v_person and e.household_id = v_household and e.day = p_day and e.meal = p_meal
         and e.finalisee and e.cancelled_at is null
       order by e.created_at desc, e.id desc
       limit 1
    ), l_autre as (
      -- Seulement quand mon plat est prévu : l'autre a mangé, à ce repas, la même recette, ou sans recette le même
      -- libellé. Ma case, prévue, n'est pas mangée : elle n'entre pas.
      select m.display_name
        from ma_case c
        join mon_plat mp on true
        join public.meal_slot o
          on o.household_id = v_household and o.day = p_day and o.meal = p_meal and o.state = 'mange'
        join public.portion op on op.id = o.portion_id
        join membres m on m.id = o.user_profile_id
       where c.state = 'planned'
         and (op.recipe_id = mp.recipe_id
              or (mp.recipe_id is null and op.recipe_id is null and op.label = mp.label))
       order by m.rang
       limit 1
    )
    select jsonb_build_object(
      'person', (select jsonb_build_object('first_name', m.display_name, 'color_slot', m.color_slot)
                   from membres m where m.id = v_person),
      'streak', (select jsonb_build_object('days', s.days, 'counts_today', s.counts_today)
                   from private.serie_de(v_person, p_day) s),
      'meal_row', (select jsonb_build_object(
                     'state', c.state,
                     'dish', (select jsonb_build_object('name', mp.label, 'short_name', private.nom_court(mp.label),
                                                        'image_id', mp.image_id, 'portion_id', mp.portion_id)
                                from mon_plat mp),
                     'last_entry', (select jsonb_build_object('id', d.id, 'version', d.version, 'kind', d.kind,
                                                              'estimated', d.estimated)
                                      from derniere_saisie d),
                     'other_ate_planned', (select jsonb_build_object('first_name', a.display_name) from l_autre a))
                     from ma_case c),
      'journey', (select jsonb_build_object(
                    'goals_set', j.goals_set,
                    'energy', jsonb_build_object('value', j.energy, 'goal', j.energy_goal),
                    'protein', jsonb_build_object('value', j.protein, 'goal', j.protein_goal))
                    from private.journee_de(v_person, p_day) j),
      'chore', private.chose_a_faire(v_person, v_household, p_now, p_day, p_meal),
      'worlds', jsonb_build_object(
        'week', private.etat_monde_semaine(v_person, v_household, p_now, p_day, p_meal),
        'fridge', private.etat_monde_frigo(v_person, v_household, p_now, p_day, p_meal),
        'budget', private.etat_monde_budget(v_person, v_household, p_now, p_day, p_meal),
        'kitchen', private.etat_monde_cuisine(v_person, v_household, p_now, p_day, p_meal)),
      'popote', (select jsonb_build_object('available', d.available, 'back_at', d.back_at)
                   from private.popote_disponible(v_household, p_now) d))
  );
end $$;
revoke all on function public.aujourdhui_etat(date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.aujourdhui_etat(date, text) to authenticated;
