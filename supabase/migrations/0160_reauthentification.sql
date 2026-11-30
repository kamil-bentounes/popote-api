-- ═══════════════════════════════════════════════════════════════════════════
-- 0160 · LA RÉAUTHENTIFICATION PAR CODE OU PAR CLÉ (0.4bis S11 ; spec § 4 « Gestes sensibles » ; NIST SP 800-63B-4 § 2.2.3)
--
-- Le geste sensible (ajouter ou retirer une clé) exige une preuve de moins de 5 minutes. Le mot de passe saisi de nouveau
-- n'existe plus : la preuve est un code reçu par mail ou une clé d'accès. Le numéro est 0160, pas 0153 : le plan est antérieur à S7c,
-- S8b, S9, S10 et au Budget.
--
--  - `login_code.purpose` (`login` ou `reauth`) et `session_id` : un code de réauthentification est LIÉ à la session qui l'a
--    demandé. L'index unique du code actif devient (clé de compte, but) : demander un code de réauthentification ne révoque
--    pas le code de connexion du propriétaire (un voleur de session sans la boîte ne peut donc pas l'en priver).
--    `demande_un_code` et `ouvre_une_session_par_code` ne voient plus que `purpose = 'login'` (un code de réauthentification
--    ne connecte pas), à signature égale.
--  - `demande_un_code_de_reauth` et `consomme_un_code_de_reauth` : par EMPREINTE du cookie (jamais l'identifiant de session), sous
--    le verrou de la personne. Consommer, marquer `reauth_at` de CETTE session et écrire `reauthentification_reussie` se font en
--    un seul appel : une erreur annule tout, le code reste valable. Un refus est un résultat (le compteur d'essais reste).
--  - `consomme_un_defi_de_reauth` et `marque_la_reauth_par_cle` : la réauthentification par clé. Le défi (`reauthentication`, lié à
--    la personne et à la session) se brûle sous le verrou ; la clé doit être celle de la personne de la session ; le compteur
--    et les indicateurs de sauvegarde se contrôlent comme à la connexion (0154).
--  - `cree_un_defi` accepte le but `reauthentication` (même signature) : la borne de dix clés ne vaut que pour l'enregistrement, et
--    une session garde cinq défis de réauthentification au plus (le plus ancien part avant l'insertion du suivant).
--  - `login_throttle.scope` accepte `code_reauth` : 3 demandes par 15 minutes et par compte, sans escalade, prises par
--    `demande_un_code_de_reauth` elle-même, APRÈS la déduplication de 60 s (un double clic n'use aucun créneau).
--
-- DROITS : `popote_api` seul exécute les quatre fonctions neuves ; `private` reste fermé à tous les rôles.
--
-- COMPATIBLE avec l'appli en ligne : colonnes à défaut, tables inchangées, deux CHECK élargis, une fonction publique redéfinie
-- sans changer sa signature ni son résultat (`demande_un_code`), une fonction privée de même (`ouvre_une_session_par_code`).
--
-- RETOUR ARRIÈRE (sans perte pour l'appli : un code se redemande, un défi se refait). Le SQL entre les deux repères s'exécute tel
-- quel, une fois les « -- » retirés, par un rôle qui contourne la RLS (rejoué sur la base locale) :
-- >>> retour arrière
--   drop function public.marque_la_reauth_par_cle(bytea, uuid, bigint, bigint, boolean, boolean, text);
--   drop function private.marque_la_reauth_par_cle(bytea, uuid, bigint, bigint, boolean, boolean, timestamptz, text);
--   drop function public.consomme_un_defi_de_reauth(bytea, bytea);
--   drop function private.consomme_un_defi_de_reauth(bytea, bytea, timestamptz);
--   drop function public.consomme_un_code_de_reauth(bytea, uuid, bytea, bytea, text);
--   drop function private.consomme_un_code_de_reauth(bytea, uuid, bytea, bytea, timestamptz, text);
--   drop function public.demande_un_code_de_reauth(bytea, uuid, bytea, bytea, text);
--   drop function private.demande_un_code_de_reauth(bytea, uuid, bytea, bytea, timestamptz, text);
--   delete from public.login_code where purpose = 'reauth';
--   delete from public.webauthn_challenge where purpose = 'reauthentication';
--   delete from public.login_throttle where scope = 'code_reauth';
--   drop index public.login_code_actif_par_but_idx;
--   create unique index login_code_actif_idx on public.login_code (account_key)
--     where used_at is null and revoked_at is null;
--   alter table public.login_code drop column session_id, drop column purpose;
--   alter table public.webauthn_challenge drop constraint webauthn_challenge_but_check, add constraint
--     webauthn_challenge_but_check check (
--       (purpose = 'registration' and person_id is not null and session_id is not null)
--       or (purpose = 'authentication' and person_id is null and session_id is null));
--   alter table public.login_throttle drop constraint login_throttle_scope_check, add constraint
--     login_throttle_scope_check check (scope in (
--       'account', 'ip', 'reset', 'invitation_ip', 'invitation_link', 'code_ip', 'code_paire', 'code_compte',
--       'mail_global', 'couple', 'compte_entier', 'cle_ip', 'cle_defi_ip'));
--   -- puis rejouer, de 0149, `public.demande_un_code(text, bytea, uuid, bytea, bytea, text)` et
--   -- `private.ouvre_une_session_par_code(...)` et, de 0153, `private.cree_un_defi(uuid, uuid, text, bytea, timestamptz)`
--   -- (les `create or replace` d'avant).
-- <<< retour arrière
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Deux CHECK élargis, deux colonnes, un index ──────────────────────────
alter table public.login_throttle
  drop constraint login_throttle_scope_check,
  add constraint login_throttle_scope_check check (scope in (
    'account', 'ip', 'reset', 'invitation_ip', 'invitation_link',
    'code_ip', 'code_paire', 'code_compte', 'mail_global',
    'couple', 'compte_entier', 'cle_ip', 'cle_defi_ip', 'code_reauth')) not valid;
alter table public.login_throttle validate constraint login_throttle_scope_check;

alter table public.webauthn_challenge
  drop constraint webauthn_challenge_but_check,
  add constraint webauthn_challenge_but_check check (
    (purpose in ('registration', 'reauthentication') and person_id is not null and session_id is not null)
    or (purpose = 'authentication' and person_id is null and session_id is null)) not valid;
alter table public.webauthn_challenge validate constraint webauthn_challenge_but_check;

alter table public.login_code
  add column purpose text not null default 'login' check (purpose in ('login', 'reauth')),
  add column session_id uuid references public.login_session (id) on delete cascade,
  add constraint login_code_but_session_check check ((purpose = 'reauth') = (session_id is not null));
comment on column public.login_code.purpose is
  '`login` : code de connexion ; `reauth` : code de réauthentification, lié à la session qui l''a demandé (session_id).';

create index login_code_session_id_idx on public.login_code (session_id) where session_id is not null;
-- Un code actif par clé de compte ET par but : le code de réauthentification ne révoque pas celui de la connexion.
create unique index login_code_actif_par_but_idx on public.login_code (account_key, purpose)
  where used_at is null and revoked_at is null;
drop index public.login_code_actif_idx;

-- ── 2. La connexion ne voit que les codes de connexion ──────────────────────
/* `demande_un_code` (0149) à signature égale : les deux requêtes sur le code actif se limitent à `purpose = 'login'`. Même corps
   pour le reste, mot pour mot. */
create or replace function public.demande_un_code(
  p_email text,
  p_account_key bytea,
  p_code_request_id uuid,
  p_code_hash bytea,
  p_ip_hash bytea,
  p_request_id text default null
) returns table (personne uuid, demande uuid, nouveau boolean)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_personne uuid;
  v_actif public.login_code%rowtype;
begin
  if p_email is null or p_account_key is null or p_code_request_id is null or p_code_hash is null
     or p_ip_hash is null or pg_catalog.octet_length(p_email) > 254
     or pg_catalog.octet_length(p_account_key) <> 32 or pg_catalog.octet_length(p_code_hash) <> 32
     or pg_catalog.octet_length(p_ip_hash) <> 32
     or (p_request_id is not null and p_request_id !~ '^[0-9a-f]{32}$') then
    raise exception 'Paramètres invalides.' using errcode = 'invalid_parameter_value';
  end if;

  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('login_code'),
                                           pg_catalog.hashtext(pg_catalog.encode(p_account_key, 'hex')));

  /* Le compte se lit DEUX fois (voir 0147) : sans verrou pour connaître la personne, puis, son verrou pris, sous
     `for key share`. L'ordre clé de compte, personne, lignes reste celui de toutes les fonctions. `instance_id` : seul
     l'index `users_instance_id_email_idx` sert la recherche (même durée pour une adresse connue et inconnue). */
  select u.id into v_personne
    from auth.users u
   where u.instance_id = '00000000-0000-0000-0000-000000000000'::uuid
     and pg_catalog.lower(u.email) = p_email
     and private.personne_peut_entrer(u.id)
   order by u.id
   limit 1;

  if v_personne is not null then
    perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_personne::text, 0));
    select u.id into v_personne
      from auth.users u
     where u.id = v_personne
       and private.personne_peut_entrer(u.id)
       for key share of u;
  end if;

  select * into v_actif
    from public.login_code c
   where c.account_key = p_account_key and c.purpose = 'login' and c.used_at is null
     and c.revoked_at is null
     for update;
  if found and v_actif.created_at > pg_catalog.now() - interval '60 seconds' and v_actif.attempts < 5 then
    return query select v_personne, v_actif.id, false;
    return;
  end if;

  update public.login_code c
     set revoked_at = pg_catalog.now()
   where c.account_key = p_account_key and c.purpose = 'login' and c.used_at is null
     and c.revoked_at is null;
  insert into public.login_code (id, account_key, person_id, code_hash)
  values (p_code_request_id, p_account_key, v_personne, p_code_hash);

  if v_personne is not null then
    perform private.ecrit_evenement('code_demande', v_personne, null, null, p_account_key, p_ip_hash, p_request_id);
  end if;
  return query select v_personne, p_code_request_id, true;
end;
$$;

/* `ouvre_une_session_par_code` (0149) : les deux lectures du code se limitent à `purpose = 'login'` : l'identifiant d'un
   code de réauthentification ne connecte jamais. Même corps pour le reste, mot pour mot. */
create or replace function private.ouvre_une_session_par_code(
  p_code_request_id uuid,
  p_account_key bytea,
  p_code_hash bytea,
  p_hash bytea,
  p_browser text,
  p_os text,
  p_old_hash bytea,
  p_now timestamptz,
  p_request_id text default null
) returns table (ouverte boolean, session uuid, personne uuid)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_titulaire uuid;
  v_ligne public.login_code%rowtype;
  v_peut_entrer boolean;
  v_session uuid;
begin
  if p_code_request_id is null or p_account_key is null or p_code_hash is null or p_hash is null or p_now is null
     or pg_catalog.octet_length(p_account_key) <> 32 or pg_catalog.octet_length(p_code_hash) <> 32
     or pg_catalog.octet_length(p_hash) <> 32
     or (p_request_id is not null and p_request_id !~ '^[0-9a-f]{32}$') then
    raise exception 'Paramètres invalides.' using errcode = 'invalid_parameter_value';
  end if;

  -- La personne de la ligne, sans verrou : elle ne change jamais. Demande inconnue ou d'une autre adresse : refus.
  select c.person_id into v_titulaire
    from public.login_code c
   where c.id = p_code_request_id and c.account_key = p_account_key and c.purpose = 'login';
  if not found then
    return query select false, null::uuid, null::uuid;
    return;
  end if;

  if v_titulaire is not null then
    perform private.verrouille_la_personne(v_titulaire, p_old_hash, p_now);
    -- Ordre : la session présentée, puis la ligne d'`auth.users`, puis celle du code.
    -- (1) `delete_my_account` (0145) supprime les sessions PUIS le compte : prendre le compte avant la session
    --     présentée ferait un cycle avec elle (`40P01`). La session ne se verrouille que si elle est encore valable.
    -- (2) La suppression d'un compte par Auth tient le compte puis supprime le code en cascade : le code ne se prend
    --     qu'après le compte (comme `demande_un_code`), jamais avant.
    if p_old_hash is not null then
      perform 1 from public.login_session s
       where s.token_hash = p_old_hash and s.revoked_at is null
         and s.expires_at > p_now and s.absolute_expires_at > p_now
         for update;
    end if;
    perform 1 from auth.users u where u.id = v_titulaire for key share;
  end if;

  -- La preuve se relit SOUS le verrou : une fermeture des sessions ou une demande plus récente a pu la révoquer.
  select * into v_ligne
    from public.login_code c
   where c.id = p_code_request_id and c.account_key = p_account_key and c.purpose = 'login'
     and c.used_at is null and c.revoked_at is null and c.expires_at > p_now and c.attempts < 5
     for update;
  if not found then
    return query select false, null::uuid, null::uuid;
    return;
  end if;

  v_peut_entrer := private.personne_peut_entrer(v_ligne.person_id);
  if v_ligne.person_id is null or not v_peut_entrer or v_ligne.code_hash <> p_code_hash then
    update public.login_code c set attempts = c.attempts + 1 where c.id = v_ligne.id;
    return query select false, null::uuid, null::uuid;
    return;
  end if;

  update public.login_code c set used_at = p_now where c.id = v_ligne.id;
  v_session := private.ouvre_la_session(v_ligne.person_id, p_hash, p_browser, p_os, p_old_hash, 'code', p_now);
  perform private.ecrit_evenement('connexion_par_code', v_ligne.person_id, v_session, null, p_account_key, null,
                                  p_request_id);
  return query select true, v_session, v_ligne.person_id;
end;
$$;

-- ── 3. Demander un code de réauthentification ───────────────────────────────
/* La session se désigne par l'empreinte de son cookie. Rend `session_perimee` (inconnue, fermée, échue, ou la personne ne peut plus
   entrer), `bloquee` (le créneau `code_reauth` est pris : `attente_s`) ou `creee` avec l'identifiant de demande EFFECTIF et si un code neuf vient d'être écrit (faux : un code de la MÊME session,
   de moins de 60 secondes, est déjà parti ; un double clic ne le tue pas). Verrou de personne d'abord ; le code actif d'une autre session
   est révoqué (un seul code actif de réauthentification par compte). */
create or replace function private.demande_un_code_de_reauth(
  p_hash bytea,
  p_code_request_id uuid,
  p_account_key bytea,
  p_code_hash bytea,
  p_now timestamptz,
  p_request_id text default null
) returns table (etat text, demande uuid, nouveau boolean, attente_s integer)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_personne uuid;
  v_session uuid;
  v_actif public.login_code%rowtype;
  v_attente integer;
begin
  if p_hash is null or p_code_request_id is null or p_account_key is null or p_code_hash is null or p_now is null
     or pg_catalog.octet_length(p_hash) <> 32 or pg_catalog.octet_length(p_account_key) <> 32
     or pg_catalog.octet_length(p_code_hash) <> 32
     or (p_request_id is not null and p_request_id !~ '^[0-9a-f]{32}$') then
    raise exception 'Paramètres invalides.' using errcode = 'invalid_parameter_value';
  end if;

  -- La personne de la session, sans verrou : elle ne change jamais ; l'état de la session se juge sous le verrou.
  select s.person_id into v_personne from public.login_session s where s.token_hash = p_hash;
  if not found then
    return query select 'session_perimee'::text, null::uuid, false, 0;
    return;
  end if;
  perform private.verrouille_la_personne(v_personne, p_hash, p_now);
  select s.id into v_session
    from public.login_session s
   where s.token_hash = p_hash and s.person_id = v_personne and s.revoked_at is null
     and s.expires_at > p_now and s.absolute_expires_at > p_now
     for update;
  if not found or not private.personne_peut_entrer(v_personne) then
    return query select 'session_perimee'::text, null::uuid, false, 0;
    return;
  end if;
  perform 1 from auth.users u where u.id = v_personne for key share;

  select * into v_actif
    from public.login_code c
   where c.account_key = p_account_key and c.purpose = 'reauth' and c.used_at is null and c.revoked_at is null
     for update;
  if found and v_actif.session_id = v_session and v_actif.person_id = v_personne
     and v_actif.created_at > p_now - interval '60 seconds' and v_actif.attempts < 5 then
    return query select 'creee'::text, v_actif.id, false, 0;
    return;
  end if;

  -- Le créneau ne se prend qu'ici, pour un code NEUF : un double clic qui retrouve le code déjà parti n'en use aucun.
  -- 3 demandes par 15 minutes et par compte, sans escalade ; la ligne n'est tenue qu'après le verrou de personne
  -- (seule cette fonction touche la portée `code_reauth`), donc aucun cycle avec les autres créneaux.
  select t.attente_s into v_attente
    from private.prend_un_creneau('code_reauth', p_account_key, 3, 900, 900, false, p_now) t;
  if v_attente > 0 then
    return query select 'bloquee'::text, null::uuid, false, v_attente;
    return;
  end if;

  update public.login_code c
     set revoked_at = p_now
   where c.account_key = p_account_key and c.purpose = 'reauth' and c.used_at is null and c.revoked_at is null;
  insert into public.login_code (id, account_key, person_id, code_hash, purpose, session_id, created_at, expires_at)
  values (p_code_request_id, p_account_key, v_personne, p_code_hash, 'reauth', v_session, p_now,
          p_now + interval '10 minutes');
  perform private.ecrit_evenement('code_demande', v_personne, v_session, null, p_account_key, null, p_request_id);
  return query select 'creee'::text, p_code_request_id, true, 0;
end;
$$;
comment on function private.demande_un_code_de_reauth(bytea, uuid, bytea, bytea, timestamptz, text) is
  'Variante à horloge de public.demande_un_code_de_reauth. Interne (tests).';
revoke all on function private.demande_un_code_de_reauth(bytea, uuid, bytea, bytea, timestamptz, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.demande_un_code_de_reauth(
  p_token_hash bytea,
  p_code_request_id uuid,
  p_account_key bytea,
  p_code_hash bytea,
  p_request_id text default null
) returns table (etat text, demande uuid, nouveau boolean, attente_s integer)
language sql
volatile
security definer
set search_path = ''
as $$
  select * from private.demande_un_code_de_reauth(
    p_token_hash, p_code_request_id, p_account_key, p_code_hash, pg_catalog.now(), p_request_id);
$$;
comment on function public.demande_un_code_de_reauth(bytea, uuid, bytea, bytea, text) is
  'Écrit un code de réauthentification lié à la session de ce cookie et révoque le précédent, sauf celui de la même session de moins de 60 s ; rend (creee, bloquee ou session_perimee ; identifiant de demande ; code neuf ; attente en secondes). popote_api seul.';
revoke all on function public.demande_un_code_de_reauth(bytea, uuid, bytea, bytea, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.demande_un_code_de_reauth(bytea, uuid, bytea, bytea, text) to popote_api;

-- ── 4. Vérifier le code et marquer la session : un seul appel ───────────────
/* Rend vrai seulement si : la session du cookie est ouverte, la demande est un code de réauthentification de CETTE session et de
   sa personne, vivant (non utilisé, non révoqué, non échu, moins de 5 essais), et le HMAC est le bon. Alors le code est utilisé,
   `reauth_at` de cette session seule est posé et `reauthentification_reussie` est écrit. Un mauvais code compte un essai ; une
   demande inconnue, d'une autre session ou d'un autre but ne compte rien ici (le créneau de compte, pris avant, compte).
   Le verrou de personne d'abord, puis la session, `auth.users`, enfin la ligne du code (l'ordre de 0149). */
create or replace function private.consomme_un_code_de_reauth(
  p_hash bytea,
  p_code_request_id uuid,
  p_account_key bytea,
  p_code_hash bytea,
  p_now timestamptz,
  p_request_id text default null
) returns boolean
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_personne uuid;
  v_session uuid;
  v_ligne public.login_code%rowtype;
begin
  if p_hash is null or p_code_request_id is null or p_account_key is null or p_code_hash is null or p_now is null
     or pg_catalog.octet_length(p_hash) <> 32 or pg_catalog.octet_length(p_account_key) <> 32
     or pg_catalog.octet_length(p_code_hash) <> 32
     or (p_request_id is not null and p_request_id !~ '^[0-9a-f]{32}$') then
    raise exception 'Paramètres invalides.' using errcode = 'invalid_parameter_value';
  end if;

  select s.person_id into v_personne from public.login_session s where s.token_hash = p_hash;
  if not found then
    return false;
  end if;
  perform private.verrouille_la_personne(v_personne, p_hash, p_now);
  select s.id into v_session
    from public.login_session s
   where s.token_hash = p_hash and s.person_id = v_personne and s.revoked_at is null
     and s.expires_at > p_now and s.absolute_expires_at > p_now
     for update;
  if not found then
    return false;
  end if;
  perform 1 from auth.users u where u.id = v_personne for key share;

  select * into v_ligne
    from public.login_code c
   where c.id = p_code_request_id and c.account_key = p_account_key and c.purpose = 'reauth'
     and c.session_id = v_session and c.person_id = v_personne
     and c.used_at is null and c.revoked_at is null and c.expires_at > p_now and c.attempts < 5
     for update;
  if not found then
    return false;
  end if;

  if not private.personne_peut_entrer(v_personne) or v_ligne.code_hash <> p_code_hash then
    update public.login_code c set attempts = c.attempts + 1 where c.id = v_ligne.id;
    return false;
  end if;

  update public.login_code c set used_at = p_now where c.id = v_ligne.id;
  update public.login_session s set reauth_at = p_now where s.id = v_session;
  perform private.ecrit_evenement('reauthentification_reussie', v_personne, v_session, null, p_account_key, null,
                                  p_request_id);
  return true;
end;
$$;
comment on function private.consomme_un_code_de_reauth(bytea, uuid, bytea, bytea, timestamptz, text) is
  'Variante à horloge de public.consomme_un_code_de_reauth. Interne (tests).';
revoke all on function private.consomme_un_code_de_reauth(bytea, uuid, bytea, bytea, timestamptz, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.consomme_un_code_de_reauth(
  p_token_hash bytea,
  p_code_request_id uuid,
  p_account_key bytea,
  p_code_hash bytea,
  p_request_id text default null
) returns boolean
language sql
volatile
security definer
set search_path = ''
as $$
  select private.consomme_un_code_de_reauth(
    p_token_hash, p_code_request_id, p_account_key, p_code_hash, pg_catalog.now(), p_request_id);
$$;
comment on function public.consomme_un_code_de_reauth(bytea, uuid, bytea, bytea, text) is
  'Vérifie le code de réauthentification de la session de ce cookie, le consomme, marque cette session seule et écrit l''événement, en un appel ; faux sinon (un refus est un résultat, jamais une exception). popote_api seul.';
revoke all on function public.consomme_un_code_de_reauth(bytea, uuid, bytea, bytea, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.consomme_un_code_de_reauth(bytea, uuid, bytea, bytea, text) to popote_api;

-- ── 5. Le défi de réauthentification par clé ────────────────────────────────
/* `cree_un_defi` (0153) à signature égale : le but `reauthentication` est admis, et la borne de dix clés ne vaut que pour
   l'enregistrement. Même corps pour le reste, mot pour mot. */
create or replace function private.cree_un_defi(
  p_person uuid, p_session uuid, p_purpose text, p_defi bytea, p_now timestamptz
) returns text
language plpgsql
volatile
security definer
set search_path = ''
as $$
begin
  if p_person is null or p_session is null or p_defi is null or p_now is null
     or p_purpose is null or p_purpose not in ('registration', 'reauthentication')
     or pg_catalog.octet_length(p_defi) <> 32 then
    raise exception 'Paramètres invalides.' using errcode = 'invalid_parameter_value';
  end if;
  perform private.verrouille_la_personne(p_person);
  if not private.personne_peut_entrer(p_person) or not exists (
       select 1 from public.login_session s
        where s.id = p_session and s.person_id = p_person and s.revoked_at is null
          and s.expires_at > p_now and s.absolute_expires_at > p_now) then
    return 'session_perimee';
  end if;
  if p_purpose = 'registration'
     and (select pg_catalog.count(*) from public.webauthn_credential k where k.person_id = p_person) >= 10 then
    return 'trop_de_cles';
  end if;
  if p_purpose = 'reauthentication' then
    -- Cinq défis de réauthentification vivants par session au plus : une session sans preuve ne remplit pas la table.
    delete from public.webauthn_challenge c
     where c.purpose = 'reauthentication' and c.session_id = p_session
       and c.challenge in (
         select k.challenge from public.webauthn_challenge k
          where k.purpose = 'reauthentication' and k.session_id = p_session
          order by k.created_at desc, k.challenge
          offset 4);
  end if;
  insert into public.webauthn_challenge (challenge, purpose, person_id, session_id, created_at, expires_at)
  values (p_defi, p_purpose, p_person, p_session, p_now, p_now + interval '10 minutes');
  return 'creee';
end;
$$;

/* Le défi, une seule fois (`delete … returning`), sous le verrou de personne, pour la session de ce cookie si elle est ouverte. Rend
   le défi, ou null (inconnu, échu, d'une autre personne, d'une autre session, d'un autre but, session fermée). */
create or replace function private.consomme_un_defi_de_reauth(p_hash bytea, p_defi bytea, p_now timestamptz)
returns bytea
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_personne uuid;
  v_session uuid;
  v_defi bytea;
begin
  if p_hash is null or p_defi is null or p_now is null or pg_catalog.octet_length(p_hash) <> 32 then
    raise exception 'Paramètres invalides.' using errcode = 'invalid_parameter_value';
  end if;
  select s.person_id into v_personne from public.login_session s where s.token_hash = p_hash;
  if not found then
    return null;
  end if;
  perform private.verrouille_la_personne(v_personne, p_hash, p_now);
  select s.id into v_session
    from public.login_session s
   where s.token_hash = p_hash and s.person_id = v_personne and s.revoked_at is null
     and s.expires_at > p_now and s.absolute_expires_at > p_now;
  if not found then
    return null;
  end if;
  delete from public.webauthn_challenge c
   where c.challenge = p_defi and c.purpose = 'reauthentication' and c.person_id = v_personne
     and c.session_id = v_session and c.expires_at > p_now
  returning c.challenge into v_defi;
  return v_defi;
end;
$$;
comment on function private.consomme_un_defi_de_reauth(bytea, bytea, timestamptz) is
  'Variante à horloge de public.consomme_un_defi_de_reauth. Interne (tests).';
revoke all on function private.consomme_un_defi_de_reauth(bytea, bytea, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.consomme_un_defi_de_reauth(p_token_hash bytea, p_defi bytea)
returns bytea
language sql
volatile
security definer
set search_path = ''
as $$
  select private.consomme_un_defi_de_reauth(p_token_hash, p_defi, pg_catalog.now());
$$;
comment on function public.consomme_un_defi_de_reauth(bytea, bytea) is
  'Consomme le défi de réauthentification de la personne et de la session de ce cookie (usage unique, 10 minutes) et le rend ; null sinon. popote_api seul.';
revoke all on function public.consomme_un_defi_de_reauth(bytea, bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.consomme_un_defi_de_reauth(bytea, bytea) to popote_api;

-- ── 6. Marquer la session par la clé ────────────────────────────────────────
/* Appelée APRÈS `cle_pour_connexion` et la vérification de la signature, dans la même transaction (le verrou de la personne est
   tenu). Rend vrai seulement si : la session du cookie est ouverte, la clé est À LA PERSONNE DE CETTE SESSION, son compteur n'a pas
   bougé depuis la lecture, le nouveau compteur croît (deux zéros admis), l'état de sauvegarde ne dépasse pas l'éligibilité. Alors
   la clé est mise à jour, `reauth_at` de cette session seule est posé et `reauthentification_reussie` est écrit. Même ordre de
   verrous que 0154 : personne, session, `auth.users`, clé. */
create or replace function private.marque_la_reauth_par_cle(
  p_hash bytea,
  p_cle uuid,
  p_compteur_ancien bigint,
  p_compteur bigint,
  p_backup_state boolean,
  p_uv boolean,
  p_now timestamptz,
  p_request_id text default null
) returns boolean
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_personne uuid;
  v_session uuid;
  v_ligne public.webauthn_credential%rowtype;
begin
  if p_hash is null or p_cle is null or p_compteur_ancien is null or p_compteur is null or p_backup_state is null
     or p_uv is null or p_now is null or pg_catalog.octet_length(p_hash) <> 32
     or p_compteur not between 0 and 4294967295
     or (p_request_id is not null and p_request_id !~ '^[0-9a-f]{32}$') then
    raise exception 'Paramètres invalides.' using errcode = 'invalid_parameter_value';
  end if;

  select s.person_id into v_personne from public.login_session s where s.token_hash = p_hash;
  if not found then
    return false;
  end if;
  perform private.verrouille_la_personne(v_personne, p_hash, p_now);
  select s.id into v_session
    from public.login_session s
   where s.token_hash = p_hash and s.person_id = v_personne and s.revoked_at is null
     and s.expires_at > p_now and s.absolute_expires_at > p_now
     for update;
  if not found then
    return false;
  end if;
  perform 1 from auth.users u where u.id = v_personne for key share;

  select * into v_ligne
    from public.webauthn_credential k where k.id = p_cle and k.person_id = v_personne for update;
  if not found or v_ligne.sign_count <> p_compteur_ancien
     or not ((p_compteur > 0 or v_ligne.sign_count > 0) and p_compteur > v_ligne.sign_count
             or (p_compteur = 0 and v_ligne.sign_count = 0))
     or (p_backup_state and not v_ligne.backup_eligible)
     or not private.personne_peut_entrer(v_personne) then
    return false;
  end if;

  update public.webauthn_credential k
     set sign_count = p_compteur, backup_state = p_backup_state, uv_initialized = k.uv_initialized or p_uv,
         last_used_at = p_now
   where k.id = p_cle;
  update public.login_session s set reauth_at = p_now where s.id = v_session;
  perform private.ecrit_evenement('reauthentification_reussie', v_personne, v_session, null, null, null, p_request_id);
  return true;
end;
$$;
comment on function private.marque_la_reauth_par_cle(bytea, uuid, bigint, bigint, boolean, boolean, timestamptz, text) is
  'Variante à horloge de public.marque_la_reauth_par_cle. Interne (tests).';
revoke all on function private.marque_la_reauth_par_cle(bytea, uuid, bigint, bigint, boolean, boolean, timestamptz, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.marque_la_reauth_par_cle(
  p_token_hash bytea,
  p_cle uuid,
  p_compteur_ancien bigint,
  p_compteur bigint,
  p_backup_state boolean,
  p_uv boolean,
  p_request_id text default null
) returns boolean
language sql
volatile
security definer
set search_path = ''
as $$
  select private.marque_la_reauth_par_cle(
    p_token_hash, p_cle, p_compteur_ancien, p_compteur, p_backup_state, p_uv, pg_catalog.now(), p_request_id);
$$;
comment on function public.marque_la_reauth_par_cle(bytea, uuid, bigint, bigint, boolean, boolean, text) is
  'Met à jour la clé (compteur, sauvegarde, dernier usage), marque la session de ce cookie réauthentifiée et écrit l''événement ; à appeler après cle_pour_connexion et la vérification de la signature, dans la même transaction. Faux si un contrôle échoue, dont une clé d''une autre personne. popote_api seul.';
revoke all on function public.marque_la_reauth_par_cle(bytea, uuid, bigint, bigint, boolean, boolean, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.marque_la_reauth_par_cle(bytea, uuid, bigint, bigint, boolean, boolean, text)
  to popote_api;
