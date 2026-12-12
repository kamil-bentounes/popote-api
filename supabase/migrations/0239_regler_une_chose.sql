-- ═══════════════════════════════════════════════════════════════════════════
-- 0239 · RÉGLER UNE CHOSE À FAIRE, ANNULER UN « JETÉ » (parcours « Aujourd'hui », A9 ; contrats P2 et P2 bis)
--
-- `public.regle_une_chose(genre, parts, jour et repas de l'écran)` règle la chose que `private.chose_a_faire` (0232)
-- propose, sur les parts envoyées (1 à 50, sans doublon) :
--  - `discard_thawed` (« Jeté ») : une part décongelée et échue, selon le seuil de `private.seuils_du_frigo()`, passe
--    à `jetee` ; comme `ecarte_des_parts` (0122), les cases `prevu` du foyer qui la réclamaient la lâchent d'abord
--    (`portion_id := null`), celles de l'autre membre comprises : la seule écriture sur sa case, la part n'existant plus ;
--  - `take_out` (« Je les sors ») : une part au congélateur, `au_frais`, passe au frigo, décongelée ; son échéance
--    (24 h) est posée par `tg_portion_peremption`, à l'horloge de la base.
-- Chaque part est relue sous verrou : une part déjà réglée (par l'autre membre), qui ne l'est pas encore, d'un autre
-- foyer ou inconnue est ignorée et comptée dans `skipped`, avec la même réponse (aucun oracle d'existence).
--
-- Un « Jeté » qui a jeté au moins une part s'écrit dans `chore_resolution`, avec ses parts : `annule_un_jete` les rend
-- pendant 30 s (`undo_until`, l'instant de la base). Chaque part encore jetée redevient décongelée, son échéance
-- inchangée : toujours échue, la chose revient en tête. Une part qui a quitté `jetee` depuis, par quelque chemin que
-- ce soit, sort du « Jeté » (`private.oublie_le_jete`) : il ne la rendra plus, même jetée de nouveau ailleurs. Les
-- cases libérées ne reprennent pas la part (limite écrite du contrat : le repas redemande une barquette).
-- Le journal des parts note la remise `remise`, comme pour une part mangée : une annulation n'est pas une
-- décongélation, et le jour de décongélation que la chose affiche reste le bon.
--
-- Refus de l'annulation : `reglement_introuvable` (inconnu ou d'un autre foyer : la même réponse) ;
-- `annulation_trop_tard` après `undo_until`, avec le morceau de l'écran relu. Déjà annulé : la même réponse, sans
-- effet (`replay`).
--
-- Verrous, dans l'ordre de `choisir_un_repas` et de `note_un_repas` : les parts par identifiant, puis les cases par
-- identifiant ; l'annulation prend les parts du « Jeté » par identifiant, puis le « Jeté ».
--
-- COMPATIBLE avec l'appli en ligne : deux tables neuves, fermées, des fonctions que rien n'appelle encore ; l'ancienne
-- appli qui « dé-jette » une part écrit `remise` au journal au lieu de `decongelee`.
--
-- RETOUR ARRIÈRE : `drop function public.annule_un_jete(uuid, date, text),
-- public.regle_une_chose(text, uuid[], date, text), private.morceau_des_choses(uuid, uuid, timestamptz, date, text);`,
-- `drop trigger portion_quitte_jetee on public.portion; drop function private.oublie_le_jete();`, rejouer
-- `public.tg_portion_journal` de 0129, puis `drop table public.chore_resolution_portion, public.chore_resolution;`.
-- Les parts jetées restent jetées, les parts sorties restent au frigo.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Les « Jeté », fermés au client : seules les deux fonctions les lisent et les écrivent ──────────────────
create table public.chore_resolution (
  id           uuid primary key default gen_random_uuid(),
  household_id uuid not null references public.household (id) on delete cascade,
  created_at   timestamptz not null,
  undo_until   timestamptz not null,
  cancelled_at timestamptz,
  restored     int check (restored >= 0),
  check ((cancelled_at is null) = (restored is null))
);
create index chore_resolution_foyer on public.chore_resolution (household_id);

-- Les parts qu'un « Jeté » a jetées et qu'il peut encore rendre : une part n'appartient qu'au dernier.
create table public.chore_resolution_portion (
  portion_id    uuid primary key references public.portion (id) on delete cascade,
  resolution_id uuid not null references public.chore_resolution (id) on delete cascade
);
create index chore_resolution_portion_reglement on public.chore_resolution_portion (resolution_id);

alter table public.chore_resolution enable row level security;
alter table public.chore_resolution force row level security;
alter table public.chore_resolution_portion enable row level security;
alter table public.chore_resolution_portion force row level security;

revoke all on table public.chore_resolution, public.chore_resolution_portion
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. Une part qui n'est plus jetée sort de son « Jeté » ──────────────────────────────────────────────────
-- Sans `of state` : `tg_portion_peremption` change l'état d'une part sortie du congélateur sans qu'on l'écrive.
create function private.oublie_le_jete() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  delete from public.chore_resolution_portion where portion_id = new.id;
  return null;
end $$;

create trigger portion_quitte_jetee after update on public.portion
  for each row when (old.state = 'jetee' and new.state <> 'jetee')
  execute function private.oublie_le_jete();

revoke all on function private.oublie_le_jete()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Le journal : « dé-jeter » une part est une remise, comme « dé-manger » ──────────────────────────────
-- Comme 0129 ; en plus : une part `jetee` qui redevient `au_frais` ou `decongelee` est une remise.
create or replace function public.tg_portion_journal()
returns trigger language plpgsql security definer set search_path = public as $$
declare k text;
begin
  if tg_op = 'INSERT' then
    k := 'dressee';
  elsif new.state is distinct from old.state then
    k := case
           when old.state in ('mangee', 'jetee') and new.state in ('au_frais', 'decongelee') then 'remise'
           when new.state = 'mangee' then 'mangee'
           when new.state = 'jetee' then 'jetee'
           when new.state = 'decongelee' then 'decongelee'
           else null end;
  elsif new.location is distinct from old.location then
    k := case when new.location = 'congelateur' then 'congelee' else 'decongelee' end;
  end if;

  if k is null then return null; end if;
  insert into public.portion_event (portion_id, household_id, kind, by_user_id)
  values (new.id, new.household_id, k, auth.uid());
  return null;
end $$;

-- ── 4. Ce que les deux fonctions rendent de l'écran : les clés de P1 qu'une chose réglée change ───────────
create function private.morceau_des_choses(p_person uuid, p_household uuid, p_now timestamptz, p_day date, p_meal text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  select jsonb_build_object(
           'chore', private.chose_a_faire(p_person, p_household, p_now, p_day, p_meal),
           'worlds', jsonb_build_object('fridge', private.etat_monde_frigo(p_person, p_household, p_now, p_day, p_meal)))
$$;

revoke all on function private.morceau_des_choses(uuid, uuid, timestamptz, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 5. Régler une chose ─────────────────────────────────────────────────────────────────────────────────────
create function public.regle_une_chose(p_kind text, p_portions uuid[], p_today_day date, p_today_meal text)
returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_asked constant int := coalesce(cardinality(p_portions), 0);
  v_resolved uuid[];
  v_count int;
  v_resolution public.chore_resolution;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_kind is null or p_kind not in ('discard_thawed', 'take_out') then
    raise exception 'chose_invalide' using errcode = '22023';
  end if;
  -- `count(distinct)` ne compte ni les doublons ni les nuls : l'un ou l'autre rend le compte plus court.
  if v_asked not between 1 and 50 or (select count(distinct x) from unnest(p_portions) as x) <> v_asked then
    raise exception 'parts_invalides' using errcode = '22023';
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;

  perform 1 from public.portion p
   where p.id = any(p_portions) and p.household_id = v_household
   order by p.id
     for update;

  -- Relues sous le verrou : l'autre membre a peut-être jeté, mangé ou sorti la part pendant qu'on l'attendait.
  if p_kind = 'discard_thawed' then
    select array_agg(p.id order by p.id) into v_resolved
      from public.portion p
     cross join private.seuils_du_frigo() s
     where p.id = any(p_portions) and p.household_id = v_household and p.state = 'decongelee'
       and p.expires_at + s.jeter_si_decongelee_depuis_plus_de <= v_now;

    perform 1 from public.meal_slot c
     where c.portion_id = any(v_resolved) and c.household_id = v_household and c.state = 'prevu'
     order by c.id
       for update;
    update public.meal_slot c set portion_id = null
     where c.portion_id = any(v_resolved) and c.household_id = v_household and c.state = 'prevu';
    update public.portion p set state = 'jetee' where p.id = any(v_resolved);

    if v_resolved is not null then
      insert into public.chore_resolution (household_id, created_at, undo_until)
      values (v_household, v_now, v_now + interval '30 seconds')
      returning * into v_resolution;
      insert into public.chore_resolution_portion (portion_id, resolution_id)
      select x, v_resolution.id from unnest(v_resolved) as x;
    end if;
  else
    with sorties as (
      update public.portion p set location = 'frigo', frozen_at = null, state = 'decongelee'
       where p.id = any(p_portions) and p.household_id = v_household
         and p.location = 'congelateur' and p.state = 'au_frais'
      returning p.id
    )
    select array_agg(id) into v_resolved from sorties;
  end if;

  v_count := coalesce(cardinality(v_resolved), 0);
  return jsonb_build_object(
    'status', 'ok', 'resolved', v_count, 'skipped', v_asked - v_count,
    'outcome', case when v_count = 0 then 'already_done' when v_count < v_asked then 'partly_done' else 'done' end,
    'resolution_id', v_resolution.id, 'undo_until', v_resolution.undo_until,
    'today', private.morceau_des_choses(v_person, v_household, v_now, p_today_day, p_today_meal));
end $$;

revoke all on function public.regle_une_chose(text, uuid[], date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.regle_une_chose(text, uuid[], date, text) to authenticated;

-- ── 6. Annuler un « Jeté » ──────────────────────────────────────────────────────────────────────────────────
create function public.annule_un_jete(p_resolution uuid, p_today_day date, p_today_meal text)
returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_resolution public.chore_resolution;
  v_replay boolean := false;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;
  perform 1 from public.chore_resolution r where r.id = p_resolution and r.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'reglement_introuvable');
  end if;

  perform 1 from public.portion p
    join public.chore_resolution_portion l on l.portion_id = p.id
   where l.resolution_id = p_resolution
   order by p.id
     for update of p;
  -- Relu sous le verrou : l'autre téléphone l'a peut-être annulé pendant qu'on attendait.
  select * into v_resolution from public.chore_resolution r where r.id = p_resolution for update;

  if v_resolution.cancelled_at is not null then
    v_replay := true;
  elsif v_now > v_resolution.undo_until then
    return jsonb_build_object(
      'status', 'annulation_trop_tard',
      'today', private.morceau_des_choses(v_person, v_household, v_now, p_today_day, p_today_meal));
  else
    with rendues as (
      update public.portion p set state = 'decongelee'
        from public.chore_resolution_portion l
       where l.resolution_id = p_resolution and p.id = l.portion_id and p.state = 'jetee'
      returning p.id
    )
    update public.chore_resolution r set cancelled_at = v_now, restored = (select count(*) from rendues)
     where r.id = p_resolution
    returning * into v_resolution;
  end if;

  return jsonb_build_object(
    'status', 'ok', 'replay', v_replay, 'restored', v_resolution.restored,
    'outcome', case when not v_replay and v_resolution.restored > 0 then 'done' else 'already_done' end,
    'today', private.morceau_des_choses(v_person, v_household, v_now, p_today_day, p_today_meal));
end $$;

revoke all on function public.annule_un_jete(uuid, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.annule_un_jete(uuid, date, text) to authenticated;
