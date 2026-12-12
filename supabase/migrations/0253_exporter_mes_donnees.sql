-- ═══════════════════════════════════════════════════════════════════════════
-- 0253 · TÉLÉCHARGER SES DONNÉES : UNE FONCTION PAR SECTION DE L'EXPORT (0.4ter F10a, droit d'accès complet)
--
-- `GET /api/v1/me/export/{section}` lit une page d'une section par une fonction `public.mon_export_<section>`, cadrée sur
-- `auth.uid()` : la route ne passe jamais l'identifiant de la personne, et une personne n'atteint que ses lignes. Chaque
-- fonction paginée rend ses lignes ordonnées par leur CLÉ NATIVE, que sa signature prend en paramètres (la clé de la
-- dernière ligne lue) : aucun rang recalculé, une ligne écrite entre deux pages ne décale pas les suivantes.
--  - `mon_export_donnees` : ses données. Avec un profil, `private.export_de_la_personne` (0184), chaque ligne clée par la
--    table et l'empreinte de sa clé primaire (`private.cle_d_export`) ; sans profil, la copie faite au départ
--    (`account_departure_archive`), clée par la table et son `seq` persisté. Jamais `export_de_la_personne` sans profil :
--    elle relirait les lignes qui survivent au profil (saisies, parts, versements), déjà dans la copie.
--  - `mon_export_sessions` : clé `(created_at, id)`, pas `last_seen_at`, qui avance à chaque requête de ses appareils.
--    Jamais l'empreinte du jeton ni la date de la preuve.
--  - `mon_export_evenements` : son journal de sécurité (`security_event.person_id`), jamais les empreintes HMAC
--    (`account_key`, `ip_hash`). Les demandes de code (`code_demande`) y sont : le code lui-même n'est jamais gardé.
--  - `mon_export_cles` : ses clés d'accès, comme `mes_cles` (0155) ; jamais la clé publique, l'identifiant ni l'AAGUID.
--  - `mon_export_mails` : les mails qu'on lui adresse (`mail_outbox.person_id`) ; jamais `params` (le prénom d'une
--    autre personne), la clé de dédoublonnage ni les personnes concernées.
--  - `mon_export_sortie`, `mon_export_compte` : une ligne au plus (sa ligne de départ ; son adresse de connexion).
--  - `mon_export_index` : le nombre de lignes de chaque section, pour l'index.
-- Il n'y a pas d'instantané entre les pages (une transaction par page) : `docs/securite.md` § 4.29.
--
-- DROITS : `authenticated` seul exécute les fonctions publiques, et seulement sous la connexion de l'API (`popote_api`) :
-- PostgREST n'atteint pas l'export, qui exige une preuve récente. `private` n'est ouvert à aucun rôle.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves, rien d'autre.
--
-- RETOUR ARRIÈRE : retirer d'abord les routes `GET /api/v1/me/export…`, puis :
--   drop function public.mon_export_index();
--   drop function public.mon_export_compte();
--   drop function public.mon_export_sortie();
--   drop function public.mon_export_mails(timestamptz, uuid, integer);
--   drop function public.mon_export_cles(timestamptz, uuid, integer);
--   drop function public.mon_export_evenements(bigint, integer);
--   drop function public.mon_export_sessions(timestamptz, uuid, integer);
--   drop function public.mon_export_donnees(text, text, integer);
--   drop function private.mes_donnees(uuid);
--   drop function private.cle_d_export(text, jsonb);
--   drop function private.limite_d_export(integer);
--   drop function private.qui_exporte();
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les gardes communes ──────────────────────────────────────────────────
/* L'API seule : la preuve récente (E-A1) se vérifie dans la route. PostgREST (`authenticator`) emprunte aussi
   `authenticated` avec un jeton GoTrue, sans session ni preuve : l'export n'y sort pas. `session_user` est le rôle de
   connexion, que ni `set role` ni une fonction `security definer` ne changent (comme `is_service_role`, 0131). */
create or replace function private.qui_exporte()
returns uuid
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  if session_user <> 'popote_api' then
    raise exception 'L''export ne se lit que par l''API.' using errcode = 'insufficient_privilege';
  end if;
  if auth.uid() is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  return auth.uid();
end;
$$;
comment on function private.qui_exporte() is
  'La personne du contexte (auth.uid()) sous la connexion de l''API, ou une erreur : aucune section ne se lit sans elle. Interne.';
revoke all on function private.qui_exporte()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- L'API demande une ligne de plus que la page (500 au plus) pour savoir s'il y a une suite.
create or replace function private.limite_d_export(p_limite integer)
returns integer
language plpgsql
immutable
security definer
set search_path = ''
as $$
begin
  if p_limite is null or p_limite < 1 or p_limite > 501 then
    raise exception 'La taille de page doit valoir de 1 à 501.' using errcode = 'invalid_parameter_value';
  end if;
  return p_limite;
end;
$$;
comment on function private.limite_d_export(integer) is
  'La taille de page d''une section de l''export si elle vaut de 1 à 501 ; sinon une erreur. Interne.';
revoke all on function private.limite_d_export(integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. Ses données : la clé native de chaque ligne ──────────────────────────
/* L'empreinte SHA-256 (hex) de la clé primaire de la ligne dans sa table : 64 caractères quelle que soit la clé
   (`rappel_envoye.cle` est un texte sans borne, que le curseur ne pourrait pas porter), et deux clés distinctes ont
   deux empreintes distinctes. Une section neuve d'`export_de_la_personne` sans `id` fait échouer l'export plutôt
   que de rendre des lignes sans clé (que la pagination sauterait ou répéterait). */
create or replace function private.cle_d_export(p_section text, p_payload jsonb)
returns text
language plpgsql
immutable
security definer
set search_path = ''
as $$
declare
  v_cle text;
begin
  v_cle := case p_section
    when 'user_profile' then ''
    when 'depense_part' then p_payload ->> 'depense_id'
    when 'cloture_choix' then p_payload ->> 'cloture_id'
    when 'rappel_reglage' then p_payload ->> 'type'
    when 'rappel_envoye' then pg_catalog.jsonb_build_array(p_payload -> 'type', p_payload -> 'cle')::text
    else p_payload ->> 'id'
  end;
  if v_cle is null then
    raise exception 'La section % de l''export n''a pas de clé.', p_section using errcode = 'data_exception';
  end if;
  return pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(v_cle, 'UTF8')), 'hex');
end;
$$;
comment on function private.cle_d_export(text, jsonb) is
  'L''empreinte de la clé native d''une ligne d''export_de_la_personne (clé primaire de sa table) ; erreur si elle manque. Interne.';
revoke all on function private.cle_d_export(text, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function private.mes_donnees(p_person uuid)
returns table (source text, cle text, donnees jsonb)
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  if exists (select 1 from public.user_profile p where p.id = p_person) then
    return query
    select e.section, private.cle_d_export(e.section, e.payload), e.payload
      from private.export_de_la_personne(p_person) e;
  else
    -- Un `seq` est un `bigint` positif : 19 chiffres le rangent dans l'ordre du texte.
    return query
    select a.section, pg_catalog.lpad(a.seq::text, 19, '0'), a.payload
      from public.account_departure_archive a
     where a.person_id = p_person;
  end if;
end;
$$;
comment on function private.mes_donnees(uuid) is
  'Les données d''une personne, clées par (table, clé native) : vivantes avec un profil, la copie du départ sans. Interne.';
revoke all on function private.mes_donnees(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Les sections ─────────────────────────────────────────────────────────
-- L'ordre binaire (`collate "C"`) : total, et le même à chaque page quelle que soit la collation de la base.
create or replace function public.mon_export_donnees(p_apres_source text, p_apres_cle text, p_limite integer)
returns table (source text, cle text, item jsonb)
language sql
stable
security definer
set search_path = ''
as $$
  select d.source, d.cle, pg_catalog.jsonb_build_object('table', d.source, 'data', d.donnees)
    from private.mes_donnees(private.qui_exporte()) d
   where p_apres_source is null
      or (d.source collate "C", d.cle collate "C") > (p_apres_source collate "C", p_apres_cle collate "C")
   order by d.source collate "C", d.cle collate "C"
   limit private.limite_d_export(p_limite)
$$;

create or replace function public.mon_export_sessions(p_apres_cree timestamptz, p_apres_id uuid, p_limite integer)
returns table (created_at timestamptz, id uuid, item jsonb)
language sql
stable
security definer
set search_path = ''
as $$
  select s.created_at, s.id,
         pg_catalog.jsonb_build_object('id', s.id, 'browser', s.browser, 'os', s.os, 'opened_with', s.opened_with,
                                       'created_at', s.created_at, 'last_seen_at', s.last_seen_at,
                                       'expires_at', s.expires_at, 'revoked_at', s.revoked_at)
    from public.login_session s
   where s.person_id = private.qui_exporte()
     and (p_apres_cree is null or (s.created_at, s.id) > (p_apres_cree, p_apres_id))
   order by s.created_at, s.id
   limit private.limite_d_export(p_limite)
$$;

create or replace function public.mon_export_evenements(p_apres_id bigint, p_limite integer)
returns table (id bigint, item jsonb)
language sql
stable
security definer
set search_path = ''
as $$
  select e.id, pg_catalog.jsonb_build_object('id', e.id, 'kind', e.kind, 'occurred_at', e.occurred_at)
    from public.security_event e
   where e.person_id = private.qui_exporte()
     and (p_apres_id is null or e.id > p_apres_id)
   order by e.id
   limit private.limite_d_export(p_limite)
$$;

create or replace function public.mon_export_cles(p_apres_cree timestamptz, p_apres_id uuid, p_limite integer)
returns table (created_at timestamptz, id uuid, item jsonb)
language sql
stable
security definer
set search_path = ''
as $$
  select k.created_at, k.id,
         pg_catalog.jsonb_build_object('id', k.id, 'name', k.name, 'created_at', k.created_at,
                                       'last_used_at', k.last_used_at,
                                       'device_type',
                                       case when k.backup_eligible then 'multi_device' else 'single_device' end,
                                       'backed_up', k.backup_state, 'transports', k.transports)
    from public.webauthn_credential k
   where k.person_id = private.qui_exporte()
     and (p_apres_cree is null or (k.created_at, k.id) > (p_apres_cree, p_apres_id))
   order by k.created_at, k.id
   limit private.limite_d_export(p_limite)
$$;

create or replace function public.mon_export_mails(p_apres_cree timestamptz, p_apres_id uuid, p_limite integer)
returns table (created_at timestamptz, id uuid, item jsonb)
language sql
stable
security definer
set search_path = ''
as $$
  select m.created_at, m.id,
         pg_catalog.jsonb_build_object('id', m.id, 'kind', m.kind, 'state', m.state, 'created_at', m.created_at,
                                       'sent_at', m.sent_at, 'abandoned_at', m.abandoned_at,
                                       'provider_id', m.provider_id)
    from public.mail_outbox m
   where m.person_id = private.qui_exporte()
     and (p_apres_cree is null or (m.created_at, m.id) > (p_apres_cree, p_apres_id))
   order by m.created_at, m.id
   limit private.limite_d_export(p_limite)
$$;

-- La personne restée et le responsable qui l'a retirée : leur identifiant seulement, jamais leur prénom.
create or replace function public.mon_export_sortie()
returns table (item jsonb)
language sql
stable
security definer
set search_path = ''
as $$
  select pg_catalog.jsonb_build_object('first_name', d.first_name, 'left_at', d.left_at,
                                       'scheduled_deletion_at', d.scheduled_deletion_at,
                                       'left_reason', d.left_reason, 'removed_by', d.removed_by,
                                       'other_member_id', d.other_member_id,
                                       'reminder_queued_at', d.reminder_queued_at)
    from public.account_departure d
   where d.person_id = private.qui_exporte()
$$;

create or replace function public.mon_export_compte()
returns table (item jsonb)
language sql
stable
security definer
set search_path = ''
as $$
  select pg_catalog.jsonb_build_object('email', u.email)
    from auth.users u
   where u.id = private.qui_exporte() and u.deleted_at is null and u.email is not null
$$;

create or replace function public.mon_export_index()
returns table (
  donnees bigint, sortie bigint, sessions bigint, evenements bigint, cles bigint, mails bigint, compte bigint
)
language sql
stable
security definer
set search_path = ''
as $$
  select (select count(*) from private.mes_donnees(private.qui_exporte())),
         (select count(*) from public.mon_export_sortie()),
         (select count(*) from public.login_session s where s.person_id = private.qui_exporte()),
         (select count(*) from public.security_event e where e.person_id = private.qui_exporte()),
         (select count(*) from public.webauthn_credential k where k.person_id = private.qui_exporte()),
         (select count(*) from public.mail_outbox m where m.person_id = private.qui_exporte()),
         (select count(*) from public.mon_export_compte())
$$;

comment on function public.mon_export_donnees(text, text, integer) is
  'Une page des données de la personne du contexte, après (table, clé). Exécutable par authenticated seul.';
comment on function public.mon_export_sessions(timestamptz, uuid, integer) is
  'Une page de ses sessions, après (created_at, id), sans empreinte de jeton. authenticated seul.';
comment on function public.mon_export_evenements(bigint, integer) is
  'Une page de son journal de sécurité, après id, sans empreinte HMAC. authenticated seul.';
comment on function public.mon_export_cles(timestamptz, uuid, integer) is
  'Une page de ses clés d''accès, après (created_at, id), sans clé publique ni identifiant. authenticated seul.';
comment on function public.mon_export_mails(timestamptz, uuid, integer) is
  'Une page des mails qui lui sont adressés, après (created_at, id), sans leurs paramètres. authenticated seul.';
comment on function public.mon_export_sortie() is
  'Sa ligne de départ, s''il en a une. authenticated seul.';
comment on function public.mon_export_compte() is
  'Son adresse de connexion. authenticated seul.';
comment on function public.mon_export_index() is
  'Le nombre de lignes de chaque section de son export. authenticated seul.';

revoke all on function public.mon_export_donnees(text, text, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_sessions(timestamptz, uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_evenements(bigint, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_cles(timestamptz, uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_mails(timestamptz, uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_sortie()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_compte()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_index()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

grant execute on function public.mon_export_donnees(text, text, integer) to authenticated;
grant execute on function public.mon_export_sessions(timestamptz, uuid, integer) to authenticated;
grant execute on function public.mon_export_evenements(bigint, integer) to authenticated;
grant execute on function public.mon_export_cles(timestamptz, uuid, integer) to authenticated;
grant execute on function public.mon_export_mails(timestamptz, uuid, integer) to authenticated;
grant execute on function public.mon_export_sortie() to authenticated;
grant execute on function public.mon_export_compte() to authenticated;
grant execute on function public.mon_export_index() to authenticated;
