-- ═══════════════════════════════════════════════════════════════════════════
-- 0179 · LES ABONNEMENTS PUSH (plan des notifications push, N1a)
--
-- Un abonnement est la clé d'un appareil : adresse du service de push + deux clés de chiffrement. Ce sont des SECRETS de la
-- personne : aucun droit de table, RLS forcée, lus par les fonctions d'envoi seulement (M2b). Rattaché à une SESSION : il disparaît avec
-- elle (cascade) et dès qu'elle est fermée (déclencheur : tous les chemins de fermeture posent `revoked_at`).
--
-- COMPATIBLE avec l'appli en ligne : objets neufs ; le déclencheur ne touche que push_subscription et ne se déclenche que sur
-- `revoked_at` posé, que l'appli en ligne n'écrit pas.
--
-- Retour arrière (sans perte à garder) :
--   drop trigger login_session_ferme on public.login_session;
--   drop function private.retire_les_abonnements_de_la_session();
--   drop function public.enregistre_mon_abonnement_push(text, text, text, uuid), public.mes_abonnements_push(integer, timestamptz, uuid),
--     public.retire_mon_abonnement_push(uuid);
--   drop table public.push_subscription;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create table public.push_subscription (
  id uuid primary key default gen_random_uuid(),
  person_id uuid not null references auth.users (id) on delete cascade,
  session_id uuid not null references public.login_session (id) on delete cascade,
  endpoint text not null check (length(endpoint) between 20 and 2048 and endpoint ~ '^https://[^/@[:space:]]+/'),
  endpoint_sha256 bytea not null unique check (length(endpoint_sha256) = 32),
  p256dh text not null check (p256dh ~ '^[A-Za-z0-9_-]{87}$'),
  auth text not null check (auth ~ '^[A-Za-z0-9_-]{22}$'),
  created_at timestamptz not null default now(),
  unique (id, person_id),
  unique (session_id)  -- UN abonnement par session (un navigateur) : l'écran sait ce qu'est « cet appareil »
);
create index push_subscription_person_idx on public.push_subscription (person_id, created_at desc, id desc);
alter table public.push_subscription enable row level security;
alter table public.push_subscription force row level security;
revoke all on public.push_subscription from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Toute fermeture de session (déconnexion, appareil fermé, départ, suppression) pose `revoked_at` : un seul point les couvre.
create function private.retire_les_abonnements_de_la_session() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  delete from public.push_subscription where session_id = new.id;
  return null;
end $$;
revoke all on function private.retire_les_abonnements_de_la_session() from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger login_session_ferme
  after update of revoked_at on public.login_session
  for each row when (old.revoked_at is null and new.revoked_at is not null)
  execute function private.retire_les_abonnements_de_la_session();

create function public.enregistre_mon_abonnement_push(p_endpoint text, p_p256dh text, p_auth text, p_session uuid)
returns table (id uuid, etat text)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
  v_hash bytea := extensions.digest(convert_to(p_endpoint, 'utf8'), 'sha256');
  v_autre public.push_subscription%rowtype;
  v_existe boolean;
  v_n integer;
  v_remplace boolean;
  v_id uuid;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  -- 1. Le verrou de l'ADRESSE d'abord : deux inscriptions de la même adresse (première inscription comprise) se suivent, et personne ne
  --    change le propriétaire de cette adresse entre la lecture et les verrous de personnes (toute écriture de cette ligne passe ici).
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('push_endpoint'), pg_catalog.hashtext(pg_catalog.encode(v_hash, 'hex')));
  select * into v_autre from public.push_subscription ps where ps.endpoint_sha256 = v_hash;
  v_existe := found;  -- copié tout de suite : un `perform` ajouté plus loin ne doit pas le changer
  -- 2. Puis les personnes, dans l'ordre des UUID (jamais une seule des deux, jamais d'interblocage).
  if v_existe and v_autre.person_id <> v_person then
    perform private.verrouille_la_personne(least(v_person, v_autre.person_id));
    perform private.verrouille_la_personne(greatest(v_person, v_autre.person_id));
  else
    perform private.verrouille_la_personne(v_person);
  end if;
  -- `for no key update` : une fermeture de session qui arrive en même temps attend la fin de l'enregistrement, et son déclencheur retire alors
  -- la ligne ; sans lui l'abonnement resterait attaché à une session fermée.
  perform 1 from public.login_session s where s.id = p_session and s.person_id = v_person
     and s.revoked_at is null and s.expires_at > pg_catalog.now() and s.absolute_expires_at > pg_catalog.now()
   for no key update;
  if not found then
    return query select null::uuid, 'session_inconnue'::text;
    return;
  end if;
  -- 3. Preuve de possession : le MÊME triplet (adresse, p256dh, auth). Sans lui, personne ne reprend l'abonnement d'un autre.
  if v_existe and v_autre.person_id <> v_person and (v_autre.p256dh is distinct from p_p256dh or v_autre.auth is distinct from p_auth) then
    return query select null::uuid, 'conflit'::text;
    return;
  end if;
  -- 4. Le quota se contrôle SANS AUCUNE MUTATION, avant toute suppression. Un TRANSFERT entre personnes exige de la place (< 5) sans compter
  --    qu'on libère l'abonnement de la session ; une adresse LIBRE peut remplacer l'abonnement de CETTE session (même appareil, autre adresse).
  select count(*), bool_or(ps.session_id = p_session and ps.endpoint_sha256 <> v_hash) into v_n, v_remplace
    from public.push_subscription ps where ps.person_id = v_person;
  v_remplace := coalesce(v_remplace, false);
  if v_existe and v_autre.person_id <> v_person then
    if v_n >= 5 then return query select null::uuid, 'limite'::text; return; end if;
  elsif not v_existe then
    if v_n - (case when v_remplace then 1 else 0 end) >= 5 then return query select null::uuid, 'limite'::text; return; end if;
  end if;
  -- 5. Les mutations, dans cet ordre : le précédent de la session (autre adresse), puis l'ancien propriétaire de l'adresse.
  delete from public.push_subscription ps where ps.session_id = p_session and ps.endpoint_sha256 <> v_hash;
  if v_existe and v_autre.person_id <> v_person then
    delete from public.push_subscription ps where ps.id = v_autre.id;  -- l'appareil change de main : ses envois en attente partent avec la ligne
  end if;
  if v_existe and v_autre.person_id = v_person then
    update public.push_subscription ps set session_id = p_session, p256dh = p_p256dh, auth = p_auth
     where ps.id = v_autre.id returning ps.id into v_id;
  end if;
  -- Nouvelle adresse, ou adresse retirée entre la lecture et les verrous : on l'inscrit.
  if v_id is null then
    insert into public.push_subscription as ps (person_id, session_id, endpoint, endpoint_sha256, p256dh, auth)
    values (v_person, p_session, p_endpoint, v_hash, p_p256dh, p_auth) returning ps.id into v_id;
  end if;
  return query select v_id, 'cree'::text;
end $$;

create function public.mes_abonnements_push(p_limit integer default 20, p_after_created timestamptz default null, p_after_id uuid default null)
returns table (id uuid, session_id uuid, created_at timestamptz, browser text, os text)
language plpgsql stable security definer set search_path = '' as $$
begin
  if auth.uid() is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_limit is null or p_limit < 1 or p_limit > 101 or (p_after_created is null) <> (p_after_id is null) then
    raise exception 'Page invalide : taille de 1 à 101, curseur complet ou absent.' using errcode = 'invalid_parameter_value';
  end if;
  return query
  select ps.id, ps.session_id, ps.created_at, s.browser, s.os
    from public.push_subscription ps join public.login_session s on s.id = ps.session_id
   where ps.person_id = auth.uid()
     and (p_after_created is null or (ps.created_at, ps.id) < (p_after_created, p_after_id))
   order by ps.created_at desc, ps.id desc
   limit p_limit;
end $$;

create function public.retire_mon_abonnement_push(p_id uuid) returns boolean
language plpgsql volatile security definer set search_path = '' as $$
declare v_n integer;
begin
  if auth.uid() is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  delete from public.push_subscription where id = p_id and person_id = auth.uid();
  get diagnostics v_n = row_count;
  return v_n = 1;
end $$;

-- Les trois fonctions de CE bloc, et elles seules.
revoke all on function public.enregistre_mon_abonnement_push(text, text, text, uuid),
  public.mes_abonnements_push(integer, timestamptz, uuid), public.retire_mon_abonnement_push(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.enregistre_mon_abonnement_push(text, text, text, uuid),
  public.mes_abonnements_push(integer, timestamptz, uuid), public.retire_mon_abonnement_push(uuid) to authenticated;
