-- ═══════════════════════════════════════════════════════════════════════════
-- 0162 · LE PARTAGE ET LA VALIDATION DU BUDGET (voie Cœur C4a, migration C-M3 ; spec Budget § 4, § 5.3, § 5.4, § 12.1)
--
-- Cinq choses :
--   1. `budget_plan_baseline` : le dernier plan accepté (instantané des revenus, des charges à deux et de la règle). Les virements en
--      viennent (C4b). Écrite à la validation, puis à chaque « D'accord ».
--   2. Le partage : `budget_options_de_partage` (les trois règles, leurs parts et l'effort de chacun, calculés par le serveur) et
--      `budget_choisit_le_partage` (la règle du brouillon).
--   3. La validation : `budget_valide_le_budget` pose le plan, fige `tracking_from`, calcule `transfers_from`, écrit la baseline et le
--      « D'accord » de celui qui pose. Elle refuse un budget incomplet et rend la liste de ce qui manque.
--   4. `budget_accepte` (0158) écrit aussi la baseline : « D'accord » de l'autre, la première fois.
--   5. Quatre corrections de la mise en place : le filtre du prénom en base, la clé naturelle d'une charge sans pastille qui suit son
--      renommage, le revenu d'une place effacé quand sa personne disparaît (hors pause comprise), et l'étape du brouillon qui s'écrit
--      aussi une fois le budget posé.
--
-- Le crochet `private.budget_extrait_les_regles` est un stub : les opérations de l'historique n'existent pas encore (C6).
--
-- DROITS : `select` à `authenticated` sur la table ; les fonctions publiques à `authenticated` seul ; celles de `private`, à personne.
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves ; les fonctions remplacées gardent leur signature.
-- RETOUR ARRIÈRE : `drop function` des fonctions neuves ci-dessous, `drop table public.budget_plan_baseline`, puis `create or replace`
-- de `budget_accepte(int)` (0158), `budget_pose_une_place(uuid, text)` (0158), `private.budget_garde_la_place()` (0157) et
-- `private.budget_garde_la_charge()` (0157), et `export_my_data()` (0157).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── La baseline : le dernier plan accepté ───────────────────────────────────────────────────────────────
create table public.budget_plan_baseline (
  household_id uuid primary key references public.household (id) on delete cascade,
  version      int not null check (version >= 1),
  snapshot     jsonb not null check (jsonb_typeof(snapshot) = 'object'),
  accepted_at  timestamptz not null
);

alter table public.budget_plan_baseline enable row level security;
alter table public.budget_plan_baseline force row level security;
create policy budget_plan_baseline_lecture on public.budget_plan_baseline for select to authenticated
  using (household_id = (select public.current_household()));
revoke all on table public.budget_plan_baseline from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_plan_baseline to authenticated;

-- ── Les corrections de la mise en place ─────────────────────────────────────────────────────────────────
-- Le prénom : la route le filtre précisément ; la base garde un filet contre ce qui s'afficherait vide ou imiterait autre chose.
-- Des lettres, des marques combinantes, des espaces, tirets et apostrophes ; 30 caractères au plus ; une lettre au moins ; ni chiffre,
-- ni caractère de contrôle ou invisible.
create function private.budget_prenom_valide(p_prenom text) returns boolean
language sql immutable set search_path = '' as $$
  select coalesce(
    char_length(v) between 1 and 30
    and v ~ '^[[:alpha:] ''’\-\u0300-\u036F\u0483-\u0489\u0591-\u05C7\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0900-\u0DFF\u0E31-\u0E3A\u0E47-\u0E4E\u1AB0-\u1AFF\u1DC0-\u1DFF\u20D0-\u20FF\u0EB1\u0EB4-\u0EBC\u0EC8-\u0ECD\u1000-\u109F\u17B6-\u17D3]+$'
    and v ~ '[[:alpha:]]'
    and v !~ '^[\u0300-\u036F]'
    and v !~ '[\u115F\u1160\u3164\uFFA0\u2800\u034F]'
    and normalize(v, nfkc) = v,
    false)
  from (select normalize(btrim(p_prenom), nfc) as v) as t $$;

create or replace function public.budget_pose_une_place(p_id uuid, p_display_name text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_nom constant text := normalize(btrim(p_display_name), nfc);
  v_place public.budget_seat;
  v_rang smallint;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  if not exists (select 1 from public.budget_plan where household_id = v_foyer) then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if p_id is null then
    return jsonb_build_object('status', 'id_invalide');
  end if;
  if not private.budget_prenom_valide(v_nom) then
    return jsonb_build_object('status', 'prenom_invalide');
  end if;
  if (select count(*) from public.user_profile where household_id = v_foyer) >= 2 then
    return jsonb_build_object('status', 'foyer_complet');
  end if;
  if exists (select 1 from public.budget_seat where id = p_id and household_id <> v_foyer) then
    return jsonb_build_object('status', 'conflit_de_cle');
  end if;
  select * into v_place from public.budget_seat where household_id = v_foyer and (id = p_id or person_id is null) order by (id = p_id) desc, slot limit 1;
  if not found then
    select min(r) into v_rang from unnest(array[1, 2]::smallint[]) as r
     where not exists (select 1 from public.budget_seat s where s.household_id = v_foyer and s.slot = r);
    if v_rang is null then
      return jsonb_build_object('status', 'foyer_complet');
    end if;
    insert into public.budget_seat (id, household_id, slot, display_name) values (p_id, v_foyer, v_rang, v_nom) returning * into v_place;
  elsif v_place.person_id is null and v_place.display_name is distinct from v_nom then
    update public.budget_seat set display_name = v_nom where id = v_place.id returning * into v_place;
  end if;
  return jsonb_build_object('status', 'ok', 'seat_id', v_place.id, 'slot', v_place.slot, 'linked', v_place.person_id is not null);
end $$;

-- La charge sans pastille : sa clé suit son nom. Tout le reste de son identité ne change jamais.
create or replace function private.budget_garde_la_charge() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.id is distinct from old.id or new.household_id is distinct from old.household_id
     or new.scope is distinct from old.scope or new.owner_seat_id is distinct from old.owner_seat_id then
    raise exception 'charge_immuable' using errcode = '23514';
  end if;
  if old.code is null and new.label is distinct from old.label then
    new.natural_key := 'l:' || public.nom_comparable(new.label);
  elsif new.natural_key is distinct from old.natural_key then
    raise exception 'charge_immuable' using errcode = '23514';
  end if;
  if new.version not in (old.version, old.version + 1) then
    raise exception 'charge_version_interdite' using errcode = '23514';
  end if;
  return new;
end $$;

-- La place qui perd sa personne (départ, suppression du compte, hors pause aussi) perd son revenu, son nom et ses accords.
create or replace function private.budget_garde_la_place() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_privilegie constant boolean := coalesce(current_setting('popote.budget_accord', true), '') = 'on';
  v_appelant constant uuid := auth.uid();
begin
  if new.person_id is not null and (tg_op = 'INSERT' or new.person_id is distinct from old.person_id) then
    if tg_op = 'UPDATE' and old.person_id is not null then
      raise exception 'place_deja_liee' using errcode = '23514';
    end if;
    if not exists (select 1 from public.user_profile where id = new.person_id and household_id = new.household_id) then
      raise exception 'personne_hors_du_foyer' using errcode = '23514';
    end if;
  end if;
  if tg_op = 'INSERT' then
    if not v_privilegie and (new.income_confirmed_at is not null or new.share_accepted_at is not null) then
      raise exception 'accord_reserve' using errcode = '23514';
    end if;
    return new;
  end if;
  if new.id is distinct from old.id or new.household_id is distinct from old.household_id or new.slot is distinct from old.slot then
    raise exception 'place_immuable' using errcode = '23514';
  end if;
  if old.person_id is not null and new.person_id is null then
    new.income_cents := null;
    new.income_confirmed_at := null;
    new.share_accepted_at := null;
    new.display_name := null;
    update public.budget_plan_baseline b
       set snapshot = jsonb_set(b.snapshot, '{seats}', (
             select coalesce(jsonb_agg(case when e ->> 'seat_id' = old.id::text then jsonb_set(e, '{income_cents}', 'null'::jsonb) else e end
                                       order by rang), '[]'::jsonb)
               from jsonb_array_elements(b.snapshot -> 'seats') with ordinality as t (e, rang)))
     where b.household_id = old.household_id;
    return new;
  end if;
  if new.person_id is distinct from old.person_id and not v_privilegie then
    new.income_confirmed_at := null;
    new.share_accepted_at := null;
  elsif not v_privilegie and (new.income_confirmed_at is distinct from old.income_confirmed_at
                              or new.share_accepted_at is distinct from old.share_accepted_at) then
    raise exception 'accord_reserve' using errcode = '23514';
  end if;
  if not v_privilegie and new.income_cents is distinct from old.income_cents then
    if not private.budget_peut_dire_le_revenu(old.household_id, old.person_id, old.income_confirmed_at, v_appelant) then
      raise exception 'revenu_de_l_autre' using errcode = '23514';
    end if;
  end if;
  return new;
end $$;

-- L'étape et le thème du brouillon s'écrivent aussi une fois le budget posé : la banque vient après la validation, et ils ne changent aucun
-- virement. Seul le plan en pause les refuse.
create or replace function public.budget_avance_le_brouillon(p_version int, p_changes jsonb) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_etape text;
  v_theme smallint;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if p_changes is null or jsonb_typeof(p_changes) <> 'object' or exists (
       select 1 from jsonb_object_keys(p_changes) as k where k not in ('draft_step', 'draft_theme')) then
    return jsonb_build_object('status', 'champ_inconnu');
  end if;
  if v_plan.state = 'paused' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  if p_version is null or v_plan.version <> p_version then
    return jsonb_build_object('status', 'plan_perime', 'plan_version', v_plan.version);
  end if;
  v_etape := case when p_changes ? 'draft_step' then p_changes ->> 'draft_step' else v_plan.draft_step end;
  if p_changes ? 'draft_theme' then
    if jsonb_typeof(p_changes -> 'draft_theme') = 'null' then
      v_theme := null;
    elsif jsonb_typeof(p_changes -> 'draft_theme') = 'number' and (p_changes ->> 'draft_theme') ~ '^[1-7]$' then
      v_theme := (p_changes ->> 'draft_theme')::smallint;
    else
      return jsonb_build_object('status', 'theme_invalide');
    end if;
  else
    v_theme := v_plan.draft_theme;
  end if;
  if v_etape is not null and v_etape not in ('incomes', 'charges', 'share', 'bank') then
    return jsonb_build_object('status', 'etape_invalide');
  end if;
  update public.budget_plan set draft_step = v_etape, draft_theme = v_theme where household_id = v_foyer;
  return jsonb_build_object('status', 'ok', 'plan_version', v_plan.version);
end $$;

-- ── Le plan, vu comme un instantané ─────────────────────────────────────────────────────────────────────
-- Les places par rang, les charges à deux et la règle : tout ce dont un virement dépend. La baseline et les mois gelés en gardent une copie.
create function private.budget_instantane(p_foyer uuid) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
    'share_rule', (select share_rule from public.budget_plan where household_id = p_foyer),
    'seats', coalesce((select jsonb_agg(jsonb_build_object('seat_id', s.id, 'slot', s.slot, 'income_cents', s.income_cents,
                                                           'share_bps', s.share_bps) order by s.slot)
                         from public.budget_seat s where s.household_id = p_foyer), '[]'::jsonb),
    'charges', coalesce((select jsonb_agg(jsonb_build_object('id', c.id, 'label', c.label, 'code', c.code, 'theme', c.theme,
                                                             'amount_cents', c.amount_cents, 'period', c.period, 'due_month', c.due_month,
                                                             'nature', c.nature, 'natural_key', c.natural_key, 'version', c.version)
                                          order by c.created_at, c.id)
                           from public.budget_charge c where c.household_id = p_foyer and c.scope = 'shared'), '[]'::jsonb)) $$;

-- Les poids d'une règle, un par place : les revenus, un pour chacun, ou les deux parts d'« Autre ».
create function private.budget_poids(p_regle text, p_revenus bigint[], p_bps bigint[]) returns bigint[]
language sql immutable set search_path = '' as $$
  select case p_regle
           when 'income' then p_revenus
           when 'half' then array_fill(1::bigint, array[cardinality(p_revenus)])
           when 'custom' then p_bps
         end $$;

-- Le crochet de l'extraction des règles de libellé de l'historique (C6) : rien à extraire tant que les opérations n'existent pas.
create function private.budget_extrait_les_regles(p_foyer uuid, p_depuis date) returns integer
language sql immutable set search_path = '' as $$
  select 0 $$;

-- ── Le partage ──────────────────────────────────────────────────────────────────────────────────────────
-- Les trois règles : la part de chaque place (à l'euro supérieur), leur somme, et la part du revenu qu'elle représente. « Selon les
-- revenus » n'est pas disponible quand les deux revenus valent 0. « Autre » n'est calculée que si `p_custom_bps` (la part de la première
-- place, 0 à 10 000) est donné ; la réponse le redit.
create function public.budget_options_de_partage(p_custom_bps int default null) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_places public.budget_seat[];
  v_revenus bigint[];
  v_total bigint;
  v_regles jsonb := '[]'::jsonb;
  v_regle text;
  v_poids bigint[];
  v_parts bigint[];
  v_disponible boolean;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if not exists (select 1 from public.budget_plan where household_id = v_foyer) then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if p_custom_bps is not null and p_custom_bps not between 0 and 10000 then
    return jsonb_build_object('status', 'parts_invalides');
  end if;
  v_places := array(select s from public.budget_seat s where s.household_id = v_foyer order by s.slot);
  v_revenus := array(select coalesce(p.income_cents, 0) from unnest(v_places) as p);
  v_total := coalesce((select sum(public.budget_mensualise(c.amount_cents, c.period)) from public.budget_charge c
                        where c.household_id = v_foyer and c.scope = 'shared'), 0);
  foreach v_regle in array array['income', 'half', 'custom'] loop
    if v_regle = 'custom' and (p_custom_bps is null or cardinality(v_places) <> 2) then
      continue;
    end if;
    v_disponible := case v_regle
                      when 'income' then coalesce((select sum(r) from unnest(v_revenus) as r), 0) > 0
                      else cardinality(v_places) > 0
                    end;
    v_parts := null;
    if v_disponible then
      v_poids := private.budget_poids(v_regle, v_revenus, array[p_custom_bps, 10000 - p_custom_bps]::bigint[]);
      v_parts := public.budget_repartit(v_total, v_poids, 'haut');
    end if;
    v_regles := v_regles || jsonb_build_object(
      'rule', v_regle,
      'available', v_disponible,
      'sum_cents', case when v_parts is null then null else (select sum(x) from unnest(v_parts) as x) end,
      'parts', case when v_parts is null then '[]'::jsonb else
        (select jsonb_agg(jsonb_build_object('seat_id', v_places[i].id, 'slot', v_places[i].slot, 'share_cents', v_parts[i],
                                              'effort_percent', public.budget_effort_percent(v_parts[i], v_revenus[i])) order by i)
           from generate_subscripts(v_parts, 1) as i) end);
  end loop;
  return jsonb_build_object('status', 'ok', 'total_cents', v_total, 'custom_bps', p_custom_bps, 'rules', v_regles);
end $$;

-- Choisit la règle du brouillon. Après la pose, changer la règle n'est plus un geste direct (C4d).
create function public.budget_choisit_le_partage(p_version int, p_rule text, p_custom_bps int default null) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_places public.budget_seat[];
  v_bps int[];
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if p_rule is null or p_rule not in ('income', 'half', 'custom') then
    return jsonb_build_object('status', 'regle_invalide');
  end if;
  if v_plan.state <> 'drafting' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  if p_version is null or v_plan.version <> p_version then
    return jsonb_build_object('status', 'plan_perime', 'plan_version', v_plan.version);
  end if;
  v_places := array(select s from public.budget_seat s where s.household_id = v_foyer order by s.slot);
  if cardinality(v_places) <> 2 then
    return jsonb_build_object('status', 'place_de_l_autre_manquante');
  end if;
  if p_rule = 'income' and coalesce(v_places[1].income_cents, 0) + coalesce(v_places[2].income_cents, 0) = 0 then
    return jsonb_build_object('status', 'regle_indisponible');
  end if;
  if p_rule = 'custom' then
    if p_custom_bps is null or p_custom_bps not between 0 and 10000 then
      return jsonb_build_object('status', 'parts_invalides');
    end if;
    v_bps := array[p_custom_bps, 10000 - p_custom_bps];
  else
    v_bps := array[null, null]::int[];
  end if;
  update public.budget_plan set share_rule = p_rule where household_id = v_foyer;
  update public.budget_seat set share_bps = v_bps[slot] where household_id = v_foyer and share_bps is distinct from v_bps[slot];
  select version into v_plan.version from public.budget_plan where household_id = v_foyer;
  return jsonb_build_object('status', 'ok', 'share_rule', p_rule, 'plan_version', v_plan.version);
end $$;

-- ── La validation ───────────────────────────────────────────────────────────────────────────────────────
-- Ce qui manque à un budget pour être posé, dans l'ordre de la spec ; vide quand il est complet.
create function private.budget_ce_qui_manque(p_foyer uuid) returns text[]
language plpgsql stable set search_path = '' as $$
declare
  v_regle constant text := (select share_rule from public.budget_plan where household_id = p_foyer);
  v_places constant public.budget_seat[] := array(select s from public.budget_seat s where s.household_id = p_foyer order by s.slot);
  v_manque text[] := '{}';
begin
  if cardinality(v_places) <> 2 then
    v_manque := array_append(v_manque, 'place_de_l_autre_manquante');
  end if;
  if exists (select 1 from unnest(v_places) as p where p.income_cents is null) then
    v_manque := array_append(v_manque, 'revenu_manquant');
  end if;
  if not exists (select 1 from public.budget_charge where household_id = p_foyer and scope = 'shared') then
    v_manque := array_append(v_manque, 'aucune_charge_a_deux');
  end if;
  if cardinality(v_places) = 2 then
    if v_regle is null then
      v_manque := array_append(v_manque, 'regle_manquante');
    elsif v_regle = 'income' and not exists (select 1 from unnest(v_places) as p where p.income_cents is null)
          and (select sum(p.income_cents) from unnest(v_places) as p) = 0 then
      v_manque := array_append(v_manque, 'revenus_nuls');
    elsif v_regle = 'custom' and exists (select 1 from unnest(v_places) as p where p.share_bps is null) then
      v_manque := array_append(v_manque, 'parts_manquantes');
    end if;
  end if;
  return v_manque;
end $$;

-- Pose le budget. `p_plan_version` est la version du récapitulatif affiché : une version périmée ne se valide pas. Rejouée avec la version
-- posée, elle ne change rien. Celui qui pose devient l'auteur du plan et donne son accord ; l'autre le donnera par « D'accord ».
-- `tracking_from` : le 1er du mois de la première pose, jamais changé ensuite ; `transfers_from` : le 1er du mois suivant.
create function public.budget_valide_le_budget(p_plan_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_place public.budget_seat;
  v_manque text[];
  v_mois date;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  v_mois := public.budget_mois_courant();
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  select * into v_place from public.budget_seat where person_id = v_personne and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_place');
  end if;
  if v_plan.state = 'paused' then
    return jsonb_build_object('status', 'plan_en_pause');
  end if;
  if v_plan.state = 'posed' then
    if p_plan_version is not distinct from v_plan.accepted_version then
      return jsonb_build_object('status', 'ok', 'replayed', true, 'plan_version', v_plan.accepted_version,
                                'tracking_from', v_plan.tracking_from, 'transfers_from', v_plan.transfers_from);
    end if;
    return jsonb_build_object('status', 'budget_deja_pose');
  end if;
  if p_plan_version is null or v_plan.version <> p_plan_version then
    return jsonb_build_object('status', 'plan_perime', 'plan_version', v_plan.version);
  end if;
  v_manque := private.budget_ce_qui_manque(v_foyer);
  if cardinality(v_manque) > 0 then
    return jsonb_build_object('status', 'plan_incomplet', 'reasons', to_jsonb(v_manque));
  end if;
  perform private.budget_accord(true);
  update public.budget_seat
     set income_confirmed_at = case when id = v_place.id then public.maintenant() end,
         share_accepted_at = case when id = v_place.id then public.maintenant() end
   where household_id = v_foyer;
  update public.budget_plan
     set state = 'posed', author_id = v_personne, posed_at = coalesce(posed_at, public.maintenant()),
         tracking_from = coalesce(tracking_from, v_mois), transfers_from = (v_mois + interval '1 month')::date,
         accepted_version = version
   where household_id = v_foyer returning * into v_plan;
  perform private.budget_accord(false);
  insert into public.budget_plan_baseline (household_id, version, snapshot, accepted_at)
  values (v_foyer, v_plan.version, private.budget_instantane(v_foyer), public.maintenant())
  on conflict (household_id) do update
    set version = excluded.version, snapshot = excluded.snapshot, accepted_at = excluded.accepted_at;
  perform private.budget_extrait_les_regles(v_foyer, v_plan.tracking_from);
  return jsonb_build_object('status', 'ok', 'replayed', false, 'plan_version', v_plan.version,
                            'tracking_from', v_plan.tracking_from, 'transfers_from', v_plan.transfers_from);
end $$;

-- Le début des virements ne recule jamais : l'accord de l'autre le repousse au 1er du mois qui suit. C4b y ajoute « tant que ce mois n'est
-- pas préparé ».
create function private.budget_decale_le_debut(p_foyer uuid, p_debut date) returns void
language sql set search_path = '' as $$
  update public.budget_plan set transfers_from = greatest(coalesce(transfers_from, p_debut), p_debut) where household_id = p_foyer $$;

-- « D'accord » de l'autre, la première fois seulement : son revenu et sa part. Rejouée, elle ne change rien. Elle écrit la baseline : le
-- budget accepté par les deux. Quand l'autre place a déjà accepté, le début des virements est le 1er du mois qui suit (jamais reculé).
create or replace function public.budget_accepte(p_plan_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_place public.budget_seat;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  select * into v_place from public.budget_seat where person_id = v_personne and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_place');
  end if;
  if v_place.income_confirmed_at is not null and v_place.share_accepted_at is not null then
    return jsonb_build_object('status', 'ok', 'already_accepted', true, 'transfers_from', v_plan.transfers_from);
  end if;
  if v_plan.state <> 'posed' then
    return jsonb_build_object('status', 'plan_non_pose', 'state', v_plan.state);
  end if;
  if p_plan_version is null or v_plan.version <> p_plan_version then
    return jsonb_build_object('status', 'plan_perime', 'plan_version', v_plan.version);
  end if;
  if v_plan.share_rule is null or exists (select 1 from public.budget_seat where household_id = v_foyer and income_cents is null) then
    return jsonb_build_object('status', 'plan_incomplet');
  end if;
  perform private.budget_accord(true);
  update public.budget_seat
     set income_confirmed_at = coalesce(income_confirmed_at, public.maintenant()),
         share_accepted_at = coalesce(share_accepted_at, public.maintenant())
   where id = v_place.id;
  perform private.budget_accord(false);
  if exists (select 1 from public.budget_seat where household_id = v_foyer and id <> v_place.id and share_accepted_at is not null) then
    perform private.budget_decale_le_debut(v_foyer, (public.budget_mois_courant() + interval '1 month')::date);
  end if;
  update public.budget_plan set accepted_version = p_plan_version where household_id = v_foyer
     and coalesce(accepted_version, 0) <= p_plan_version;
  insert into public.budget_plan_baseline (household_id, version, snapshot, accepted_at)
  values (v_foyer, p_plan_version, private.budget_instantane(v_foyer), public.maintenant())
  on conflict (household_id) do update
    set version = excluded.version, snapshot = excluded.snapshot, accepted_at = excluded.accepted_at;
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  return jsonb_build_object('status', 'ok', 'already_accepted', false, 'transfers_from', v_plan.transfers_from);
end $$;

-- Le 1er du mois de Paris : la fonction que les autres du Budget et le cron appellent.
create function public.budget_mois_courant() returns date
language sql stable set search_path = '' as $$
  select date_trunc('month', public.maintenant() at time zone 'Europe/Paris')::date $$;

-- ── L'export de la personne connaît la baseline ─────────────────────────────────────────────────────────
-- La définition de 0157, plus une clé : même `security definer`, mêmes droits.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text := E'    ,\n    \'budget_plan_baselines\', (select coalesce(jsonb_agg(to_jsonb(b)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_plan_baseline b, hh where b.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_plan_baselines%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_plan_baselines%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

revoke all on function private.budget_prenom_valide(text), private.budget_instantane(uuid), private.budget_poids(text, bigint[], bigint[]),
  private.budget_extrait_les_regles(uuid, date), private.budget_ce_qui_manque(uuid), private.budget_decale_le_debut(uuid, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_options_de_partage(int), public.budget_choisit_le_partage(int, text, int),
  public.budget_valide_le_budget(int), public.budget_mois_courant()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_options_de_partage(int), public.budget_choisit_le_partage(int, text, int),
  public.budget_valide_le_budget(int), public.budget_mois_courant()
  to authenticated;
revoke all on function public.budget_pose_une_place(uuid, text), public.budget_accepte(int), public.budget_avance_le_brouillon(int, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_pose_une_place(uuid, text), public.budget_accepte(int), public.budget_avance_le_brouillon(int, jsonb)
  to authenticated;
