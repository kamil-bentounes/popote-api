-- ═══════════════════════════════════════════════════════════════════════════
-- 0158 · LA MISE EN PLACE DU BUDGET : LE PLAN, LES PLACES, LES REVENUS ET L'ACCORD (voie Cœur C2b, première partie)
--
-- Six fonctions `security definer` écrivent `budget_plan` et `budget_seat` (les charges viennent avec la migration suivante) :
--   `budget_demarre`, `budget_pose_une_place`, `budget_lie_mon_siege`, `budget_pose_un_revenu`, `budget_avance_le_brouillon`, `budget_accepte`.
-- Chacune lit `auth.uid()` et `current_household()` dans son corps (jamais en argument), prend `public.verrou_du_foyer` AVANT toute écriture
-- (ordre des verrous : foyer, puis lignes), contrôle elle-même qui peut écrire et rend un STATUT : un refus est un résultat, jamais une
-- exception. Les déclencheurs de 0157 restent le filet.
--
-- Le réglage de transaction `popote.budget_accord` n'est posé que le temps d'une écriture d'accord, puis remis à vide : un second appel de
-- la même transaction n'en hérite pas.
--
-- Avant la validation du budget (C4), seul un plan `drafting` s'écrit : un changement du plan posé sera une proposition (C4).
--
-- DROITS : `authenticated` seul exécute les fonctions publiques ; les aides de `private` ne sont exécutables par aucun rôle.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves.
-- RETOUR ARRIÈRE : `drop function` des six fonctions `public.budget_*` puis des deux aides `private.budget_*`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Pose ou retire le réglage qui autorise l'écriture des accords, des places et de l'auteur du plan.
create function private.budget_accord(p_actif boolean) returns void
language sql set search_path = '' as $$
  select pg_catalog.set_config('popote.budget_accord', case when p_actif then 'on' else '' end, true) $$;

-- Lie chaque membre du foyer qui n'a pas de place à une place libre, ou en crée une (deux au plus). Quand le plan est en pause et que
-- le second membre arrive, il redevient un brouillon : revenus et partage à reposer, par celui qui reste (il en est l'auteur).
create function private.budget_lie_les_membres(p_foyer uuid, p_appelant uuid) returns void
language plpgsql set search_path = '' as $$
declare
  v_membre uuid;
  v_place uuid;
  v_rang smallint;
  v_present uuid := (select person_id from public.budget_seat where household_id = p_foyer and person_id is not null order by slot limit 1);
  v_pause constant boolean := (select state from public.budget_plan where household_id = p_foyer) = 'paused';
  v_avant constant text := coalesce(current_setting('popote.budget_accord', true), '');
  v_lie boolean := false;
begin
  perform private.budget_accord(true);
  for v_membre in
    select p.id from public.user_profile p
     where p.household_id = p_foyer and not exists (select 1 from public.budget_seat s where s.person_id = p.id)
     order by p.created_at, p.id
  loop
    select id into v_place from public.budget_seat where household_id = p_foyer and person_id is null order by slot limit 1;
    if v_place is not null then
      -- En pause, le revenu de la personne partie ne passe pas au nouvel arrivant.
      update public.budget_seat set person_id = v_membre, income_cents = case when v_pause then null else income_cents end
       where id = v_place;
    else
      select min(r) into v_rang from unnest(array[1, 2]::smallint[]) as r
       where not exists (select 1 from public.budget_seat s where s.household_id = p_foyer and s.slot = r);
      exit when v_rang is null;
      insert into public.budget_seat (household_id, slot, person_id) values (p_foyer, v_rang, v_membre);
    end if;
    v_lie := true;
  end loop;
  if v_lie and v_pause and (select count(*) from public.budget_seat where household_id = p_foyer and person_id is not null) = 2 then
    update public.budget_seat set income_confirmed_at = null, share_accepted_at = null, share_bps = null where household_id = p_foyer;
    update public.budget_plan
       set state = 'drafting', share_rule = null, draft_step = 'incomes', author_id = coalesce(v_present, p_appelant),
           version = version + 1
     where household_id = p_foyer;
  end if;
  -- L'auteur parti laisse le plan sans auteur : le membre qui reste le devient.
  update public.budget_plan set author_id = coalesce(v_present, p_appelant)
   where household_id = p_foyer and author_id is null
     and exists (select 1 from public.user_profile where id = coalesce(v_present, p_appelant) and household_id = p_foyer);
  perform pg_catalog.set_config('popote.budget_accord', v_avant, true);
end $$;

-- Crée le plan du foyer et lie ses membres à leurs places. Idempotente.
create function public.budget_demarre() returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  insert into public.budget_plan (household_id, author_id) values (v_foyer, v_personne) on conflict (household_id) do nothing;
  perform private.budget_lie_les_membres(v_foyer, v_personne);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  return jsonb_build_object('status', 'ok', 'state', v_plan.state, 'plan_version', v_plan.version);
end $$;

-- Nomme la place de l'autre, qui n'a pas encore rejoint le foyer. Le prénom est filtré par la route avant l'appel ; ici : ni blanc, ni
-- plus de 30 caractères, ni caractère de contrôle. Idempotente par l'identifiant de la place.
create function public.budget_pose_une_place(p_id uuid, p_display_name text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_nom constant text := btrim(p_display_name);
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
  if v_nom is null or v_nom !~ '\S' or char_length(v_nom) > 30 or v_nom ~ '[[:cntrl:]]' then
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

-- Lie les membres du foyer qui n'ont pas de place (idempotente) : celui qui reste lie le nouveau venu. Rend la place de l'appelant.
create function public.budget_lie_mon_siege() returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_place uuid;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  perform private.budget_lie_les_membres(v_foyer, v_personne);
  select id into v_place from public.budget_seat where person_id = v_personne and household_id = v_foyer;
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  return jsonb_build_object('status', case when v_place is null then 'aucune_place' else 'ok' end,
                            'seat_id', v_place, 'state', v_plan.state, 'plan_version', v_plan.version);
end $$;

-- Pose le revenu d'une place : sa personne toujours ; l'auteur du plan pour l'autre, tant qu'elle n'a rien confirmé.
create function public.budget_pose_un_revenu(p_seat uuid, p_amount_cents bigint, p_version int) returns jsonb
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
  select * into v_place from public.budget_seat where id = p_seat and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'place_inconnue');
  end if;
  if v_plan.state <> 'drafting' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  if p_version is null or v_plan.version <> p_version then
    return jsonb_build_object('status', 'plan_perime', 'plan_version', v_plan.version);
  end if;
  if p_amount_cents is null or p_amount_cents not between 0 and 9999900 then
    return jsonb_build_object('status', 'revenu_invalide');
  end if;
  if not private.budget_peut_dire_le_revenu(v_foyer, v_place.person_id, v_place.income_confirmed_at, v_personne) then
    return jsonb_build_object('status', 'revenu_de_l_autre');
  end if;
  update public.budget_seat set income_cents = p_amount_cents where id = p_seat;
  select version into v_plan.version from public.budget_plan where household_id = v_foyer;
  return jsonb_build_object('status', 'ok', 'plan_version', v_plan.version);
end $$;

-- Avance l'étape et le thème du brouillon (fusion : une clé absente ne change rien, une clé nulle efface).
create function public.budget_avance_le_brouillon(p_version int, p_changes jsonb) returns jsonb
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
  if v_plan.state <> 'drafting' then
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

-- « D'accord » de l'autre, la première fois seulement : son revenu et sa part. Rejouée, elle ne change rien. Quand l'autre place a déjà
-- accepté, le début des virements est le 1er du mois qui suit (jamais reculé).
create function public.budget_accepte(p_plan_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_place public.budget_seat;
  v_debut date;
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
    v_debut := (date_trunc('month', public.maintenant() at time zone 'Europe/Paris') + interval '1 month')::date;
    update public.budget_plan set transfers_from = greatest(coalesce(transfers_from, v_debut), v_debut) where household_id = v_foyer;
  end if;
  update public.budget_plan set accepted_version = p_plan_version where household_id = v_foyer
     and coalesce(accepted_version, 0) <= p_plan_version;
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  return jsonb_build_object('status', 'ok', 'already_accepted', false, 'transfers_from', v_plan.transfers_from);
end $$;

revoke all on function private.budget_accord(boolean), private.budget_lie_les_membres(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_demarre(), public.budget_pose_une_place(uuid, text), public.budget_lie_mon_siege(),
  public.budget_pose_un_revenu(uuid, bigint, int), public.budget_avance_le_brouillon(int, jsonb), public.budget_accepte(int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_demarre(), public.budget_pose_une_place(uuid, text), public.budget_lie_mon_siege(),
  public.budget_pose_un_revenu(uuid, bigint, int), public.budget_avance_le_brouillon(int, jsonb), public.budget_accepte(int)
  to authenticated;
