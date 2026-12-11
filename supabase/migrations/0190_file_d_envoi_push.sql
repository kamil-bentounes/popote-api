-- ═══════════════════════════════════════════════════════════════════════════
-- 0190 · LA FILE D'ENVOI PUSH : TABLES, MISE EN FILE, ESSAI ET QUOTA (plan des notifications push, N3a)
--
-- Une ligne par abonné et par notification, écrite DANS la transaction de l'effet (une annulation n'en laisse aucune). La table ne porte AUCUN
-- contenu : un type (`kind`) et une clé de dédoublonnage ; le texte est rédigé par le code à l'envoi. La prise, le classement et la purge
-- viennent avec N3b.
--
-- COMPATIBLE avec l'appli en ligne : objets neufs ; `private.efface_les_donnees_push` est redéfinie (mêmes signature et droits).
--
-- Retour arrière (sans perte à garder) :
--   drop function public.met_en_file_une_notification(text, uuid, text, timestamptz, integer),
--     public.met_en_file_mon_essai_push(uuid), private.push_deja_du_jour(uuid, text), private.cle_du_jour(timestamptz),
--     private.met_en_file_push(text, uuid, text, timestamptz, integer, uuid);
--   drop table public.push_essai, public.push_outbox;
--   (puis redéfinir private.efface_les_donnees_push comme en 0180)
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create table public.push_outbox (
  id uuid primary key default gen_random_uuid(),
  subscription_id uuid not null,
  person_id uuid not null,
  -- L'abonné ET la personne vont ensemble : une faute d'une fonction `security definer` ne peut pas appliquer les réglages de A à l'adresse de B.
  foreign key (subscription_id, person_id) references public.push_subscription (id, person_id) on delete cascade,
  kind text not null check (kind ~ '^[a-z][a-z0-9_]{2,40}$'),
  dedupe_key text check (dedupe_key is null or length(dedupe_key) between 1 and 80),
  state text not null default 'queued' check (state in ('queued', 'sending', 'sent', 'abandoned', 'dropped')),
  send_at timestamptz not null default now(),
  deadline_at timestamptz not null,
  attempts smallint not null default 0,
  next_attempt_at timestamptz not null default now(),
  claimed_until timestamptz,
  provider_status smallint,
  created_at timestamptz not null default now(),
  sent_at timestamptz,
  check (deadline_at > send_at)
);
create unique index push_outbox_dedupe on public.push_outbox (subscription_id, kind, dedupe_key) where dedupe_key is not null;
create index push_outbox_due on public.push_outbox (next_attempt_at) where state in ('queued', 'sending');
create index push_outbox_person_kind on public.push_outbox (person_id, kind, created_at desc);
alter table public.push_outbox enable row level security;
alter table public.push_outbox force row level security;
revoke all on public.push_outbox from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Appelée DANS la transaction de l'effet, par une fonction `security definer` (jamais par une API). Une ligne par abonné actif.
create function private.met_en_file_push(
  p_kind text, p_person uuid, p_dedupe_key text, p_send_at timestamptz, p_ttl_s integer, p_subscription uuid default null)
returns integer language plpgsql volatile security definer set search_path = '' as $$
declare v_n integer;
begin
  if p_ttl_s is null or p_ttl_s not between 60 and 86400 then
    raise exception 'ttl_s hors bornes' using errcode = 'invalid_parameter_value';
  end if;
  if p_person is null or p_kind is null or p_send_at is null
     or p_send_at + pg_catalog.make_interval(secs => p_ttl_s) <= pg_catalog.now()
     or p_send_at > pg_catalog.now() + interval '7 days' then
    raise exception 'personne, type ou instant d''envoi invalide' using errcode = 'invalid_parameter_value';
  end if;
  -- `for key share` : une fermeture de session qui arrive en même temps attend la fin de la mise en file, et une ligne retirée entre-temps est
  -- sautée ; sans lui l'insertion échouerait sur la clé étrangère et annulerait l'effet appelant.
  insert into public.push_outbox (subscription_id, person_id, kind, dedupe_key, send_at, next_attempt_at, deadline_at)
  select ps.id, p_person, p_kind, p_dedupe_key, p_send_at, p_send_at, p_send_at + pg_catalog.make_interval(secs => p_ttl_s)
    from public.push_subscription ps
    join public.login_session s on s.id = ps.session_id
   where ps.person_id = p_person
     and (p_subscription is null or ps.id = p_subscription)
     and s.revoked_at is null and s.expires_at > pg_catalog.now() and s.absolute_expires_at > pg_catalog.now()
   for key share of ps
  on conflict do nothing;
  get diagnostics v_n = row_count;
  return v_n;
end $$;

-- « Déjà fait aujourd'hui » vaut dès qu'UN abonné a sa ligne : un appareil abonné plus tard dans la journée n'a pas le rappel du jour.
-- « Une notification par jour au plus » : la CLÉ DE DÉDOUBLONNAGE d'un jour de Paris, et « déjà mise en file aujourd'hui ? » pour qu'un appelant
-- (« rappeler l'autre ») puisse répondre « c'est déjà fait ». Jamais `current_date` : le fuseau du serveur n'est pas celui de Paris. L'instant se
-- passe en paramètre pour pouvoir éprouver les changements d'heure.
create function private.cle_du_jour(p_instant timestamptz default pg_catalog.now()) returns text
language sql stable set search_path = '' as $$
  select 'jour:' || pg_catalog.to_char(p_instant at time zone 'Europe/Paris', 'YYYY-MM-DD');
$$;
create function private.push_deja_du_jour(p_person uuid, p_kind text) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.push_outbox o
                  where o.person_id = p_person and o.kind = p_kind and o.dedupe_key = private.cle_du_jour());
$$;
revoke all on function private.met_en_file_push(text, uuid, text, timestamptz, integer, uuid),
  private.cle_du_jour(timestamptz), private.push_deja_du_jour(uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Le quota de l'essai vit ICI, pas dans `push_outbox` : supprimer l'abonnement efface ses lignes en cascade, et sans cette table on
-- pourrait faire cinq essais, se désabonner, se réabonner et recommencer. Pas de clé étrangère vers l'abonnement ; effacée avec le compte.
create table public.push_essai (
  person_id uuid not null references auth.users (id) on delete cascade,
  essaye_le timestamptz not null default now()
);
create index push_essai_person on public.push_essai (person_id, essaye_le desc);
alter table public.push_essai enable row level security;
alter table public.push_essai force row level security;
revoke all on public.push_essai from public, anon, authenticated, service_role, popote_api, popote_internal;

-- L'essai : cadré sur la personne du contexte, 5 par heure (fenêtre glissante). Rend aussi les secondes avant la prochaine place.
create function public.met_en_file_mon_essai_push(p_subscription uuid) returns table (etat text, retry_after_s integer)
language plpgsql volatile security definer set search_path = '' as $$
declare v_person uuid := auth.uid(); v_n integer; v_plus_ancien timestamptz;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  perform private.verrouille_la_personne(v_person);
  if not exists (select 1 from public.push_subscription where id = p_subscription and person_id = v_person) then
    return query select 'introuvable'::text, null::integer; return;
  end if;
  select count(*), min(essaye_le) into v_n, v_plus_ancien from public.push_essai
   where person_id = v_person and essaye_le > pg_catalog.now() - interval '1 hour';
  if v_n >= 5 then
    return query select 'quota'::text,
      greatest(1, ceil(extract(epoch from (v_plus_ancien + interval '1 hour' - pg_catalog.now())))::integer); return;
  end if;
  -- Le quota ne se consomme que si une ligne est VRAIMENT mise en file (session de l'abonnement échue : rien n'est écrit, rien n'est compté).
  if private.met_en_file_push('test', v_person, null, pg_catalog.now(), 300, p_subscription) = 0 then
    return query select 'introuvable'::text, null::integer; return;
  end if;
  insert into public.push_essai (person_id) values (v_person);
  return query select 'ok'::text, null::integer;
end $$;
revoke all on function public.met_en_file_mon_essai_push(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.met_en_file_mon_essai_push(uuid) to authenticated;

-- Étroite et réservée à `popote_api` : pour un effet qui s'exécute LUI-MÊME sous `popote_api` (route interne, passe quotidienne), dans la même
-- transaction. Un effet de PERSONNE (rôle `authenticated`) ne peut pas l'appeler : il s'écrit en SQL (une fonction `security definer` qui
-- appelle `private.met_en_file_push`, donc la même transaction par construction). `private.met_en_file_push` reste fermée aux rôles d'API.
create function public.met_en_file_une_notification(p_kind text, p_person uuid, p_dedupe_key text, p_send_at timestamptz, p_ttl_s integer)
returns integer language sql volatile security definer set search_path = '' as $$
  select private.met_en_file_push(p_kind, p_person, p_dedupe_key, p_send_at, p_ttl_s, null);
$$;
revoke all on function public.met_en_file_une_notification(text, uuid, text, timestamptz, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.met_en_file_une_notification(text, uuid, text, timestamptz, integer) to popote_api;

-- Le crochet d'effacement connaît maintenant `push_essai` (les lignes de la file partent par la cascade des abonnements).
create or replace function private.efface_les_donnees_push(p_person uuid) returns void
language sql volatile security definer set search_path = '' as $$
  delete from public.push_setting where person_id = p_person;
  delete from public.push_essai where person_id = p_person;
$$;
