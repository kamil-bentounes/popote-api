-- ═══════════════════════════════════════════════════════════════════════════
-- 0306 · LES SIGNALEMENTS : L'OUTIL DU PROPRIÉTAIRE (plan Foyer et réglages, G17a, migration GM6c ; spec § 10.3,
-- arbitrage I2, D6)
--
-- Le propriétaire de Popote lit et traite les signalements de tous depuis un script local (`ops/signalements.py`),
-- connecté en `popote_internal` : aucune route, aucun droit de plus pour l'API ni pour une personne.
--
--  - `private.proprietaire` : une ligne au plus, le compte désigné par son UUID (`ops/designe_le_proprietaire.py`).
--    Aucun droit : `instance_setting` (0005) est lisible par tout `authenticated`. Le compte effacé, la désignation
--    part avec lui (cascade, et le registre de l'effacement de 0290 si Auth est en panne).
--  - `security_event.target_id` : ce que l'événement vise (ici le signalement lu), un identifiant, jamais un texte.
--    `private.ecrit_evenement` (0136) est recréée avec `p_target` en dernier paramètre, par défaut nul : la garder à
--    côté rendrait ambigu tout appel à sept arguments. Ses appelants (corps plpgsql et sql, résolus à l'exécution)
--    ne changent pas.
--  - Le type `signalement_lu_par_proprietaire` rejoint la contrainte du journal (et `Evenement`, en Python).
--  - `private.verifie_le_proprietaire(p_owner)` : `insufficient_privilege` si `p_owner` n'est pas le compte désigné,
--    ou si personne ne l'est. Chaque fonction ci-dessous l'appelle d'abord.
--  - `private.owner_liste(p_owner, p_all)` : les signalements ouverts de tous (tous avec `p_all`), du plus récent au
--    plus ancien, sans leur texte ni leurs mots (lire, c'est `owner_lit`, qui laisse une trace) ; l'image, oui ou
--    non ; les mots de la personne et du propriétaire, comptés.
--  - `private.owner_lit(p_owner, p_id)` : l'envoi, ses mots (jsonb, dans l'ordre) et son image ; jamais la personne
--    (inutile pour répondre). Une lecture trouvée écrit `signalement_lu_par_proprietaire` (personne = le
--    propriétaire, cible = le signalement) dans la même transaction ; un inconnu ne rend rien et n'écrit rien.
--  - `private.owner_passe(p_owner, p_id, p_to, p_version)` : sous la ligne `for no key update` (un mot de la
--    personne qui arrive en même temps attend, ou fait attendre) ; `p_to` parmi `seen`, `fixed`, `closed`, et la
--    version obligatoire ; inconnu : `signalement_introuvable` ; déjà dans cet état : `already_done` (rejeu) ;
--    version périmée ou état définitif : `transition_refusee` ; sinon la garde de 0300 compte la version, le
--    déclencheur de 0305 efface l'image, et Réparé ou Fermé mettent en file `report_fixed` ou `report_answered`
--    pour l'auteur (clé `signalement:<id>` : un rejeu n'écrit rien de plus).
--  - `private.owner_repond(p_owner, p_id, p_msg_id, p_text)` : comme `ajoute_un_mot` (0300), un mot
--    `author = 'owner'`, nettoyé comme celui d'une personne, vingt au plus, compté à part de ceux de la personne.
--
-- DROITS : la table, à personne ; les quatre fonctions `owner_*`, `popote_internal` seul ; la vérification et
-- `ecrit_evenement`, à personne (elles s'exécutent dans les fonctions `security definer`).
-- COMPATIBLE avec l'appli en ligne : une colonne nullable, un type de plus, des fonctions neuves ; l'API n'appelle
-- `ecrit_evenement` qu'à travers `public.journalise`, dont l'appel à sept arguments se résout pareil.
-- RETOUR ARRIÈRE :
--   drop function private.owner_repond(uuid, uuid, uuid, text), private.owner_passe(uuid, uuid, text, integer),
--     private.owner_lit(uuid, uuid), private.owner_liste(uuid, boolean), private.verifie_le_proprietaire(uuid);
--   drop function private.ecrit_evenement(text, uuid, uuid, uuid, bytea, bytea, text, uuid);
--   rejouer la définition, le commentaire et le `revoke` de `private.ecrit_evenement` de 0136 ;
--   delete from public.security_event where kind = 'signalement_lu_par_proprietaire'; puis la contrainte sans ce type ;
--   alter table public.security_event drop column target_id;
--   delete from private.efface_registre where tab = 'private.proprietaire'::regclass;
--   drop table private.proprietaire;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le compte du propriétaire ────────────────────────────────────────────
create table private.proprietaire (
  singleton boolean primary key default true check (singleton),
  person_id uuid not null references auth.users (id) on delete cascade,
  designated_at timestamptz not null default now()
);
comment on table private.proprietaire is
  'Le compte du propriétaire, une ligne au plus. Aucun droit : ops/designe_le_proprietaire.py la pose.';
alter table private.proprietaire enable row level security;
alter table private.proprietaire force row level security;
revoke all on table private.proprietaire
  from public, anon, authenticated, service_role, popote_api, popote_internal;
select private.inscrit_a_efface('private.proprietaire', 'person_id');

-- ── 2. Le journal : une cible, un type ──────────────────────────────────────
alter table public.security_event add column target_id uuid;
comment on column public.security_event.target_id is
  'Ce que l''événement vise (un signalement lu par le propriétaire), un identifiant sans clé étrangère.';

do $migration$
declare
  v_definition text;
  v_types text[];
  v_manquants text[];
begin
  select pg_catalog.pg_get_constraintdef(c.oid) into strict v_definition
    from pg_catalog.pg_constraint c
   where c.conrelid = 'public.security_event'::regclass and c.conname = 'security_event_kind_check';
  select pg_catalog.array_agg(t.m[1] order by t.n) into v_types
    from pg_catalog.regexp_matches(v_definition, '''([a-z_]+)''::text', 'g') with ordinality as t (m, n);
  -- Un type que le motif ne lirait pas serait retiré de la contrainte en silence : on s'arrête plutôt.
  if pg_catalog.cardinality(v_types) is distinct from
     (select pg_catalog.count(*) from pg_catalog.regexp_matches(v_definition, '''::text', 'g'))::int then
    raise exception 'security_event_kind_check : un type n''a pas été lu';
  end if;
  v_manquants := array(select t from pg_catalog.unnest(array['signalement_lu_par_proprietaire']) as t
                        where not t = any (v_types));
  if pg_catalog.cardinality(v_manquants) > 0 then
    execute pg_catalog.format(
      'alter table public.security_event drop constraint security_event_kind_check,'
      ' add constraint security_event_kind_check check (kind in (%s)) not valid',
      (select pg_catalog.string_agg(pg_catalog.quote_literal(t), ', ')
         from pg_catalog.unnest(v_types || v_manquants) as t));
  end if;
end $migration$;

drop function private.ecrit_evenement(text, uuid, uuid, uuid, bytea, bytea, text);
create function private.ecrit_evenement(
  p_kind text,
  p_person uuid default null,
  p_session uuid default null,
  p_invitation uuid default null,
  p_account_key bytea default null,
  p_ip_hash bytea default null,
  p_request_id text default null,
  p_target uuid default null
) returns void
language sql
volatile
security invoker
set search_path = ''
as $$
  insert into public.security_event
    (kind, person_id, session_id, invitation_id, account_key, ip_hash, request_id, target_id)
  values (p_kind, p_person, p_session, p_invitation, p_account_key, p_ip_hash, p_request_id, p_target);
$$;
comment on function private.ecrit_evenement(text, uuid, uuid, uuid, bytea, bytea, text, uuid) is
  'Écrit un événement de sécurité dans la transaction de l''appelant. Interne : aucun rôle applicatif ne l''exécute.';
revoke all on function private.ecrit_evenement(text, uuid, uuid, uuid, bytea, bytea, text, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Les fonctions du propriétaire ────────────────────────────────────────
create function private.verifie_le_proprietaire(p_owner uuid)
returns void
language plpgsql
stable
security invoker
set search_path = ''
as $$
begin
  if p_owner is null or not exists (select 1 from private.proprietaire p where p.person_id = p_owner) then
    raise exception 'Réservé au compte désigné du propriétaire.' using errcode = 'insufficient_privilege';
  end if;
end $$;
comment on function private.verifie_le_proprietaire(uuid) is
  'Lève insufficient_privilege si le compte n''est pas celui du propriétaire. Interne.';

create function private.owner_liste(p_owner uuid, p_all boolean default false)
returns table (
  o_id uuid, o_state text, o_version integer, o_screen text, o_app_version text, o_created_at timestamptz,
  o_state_at timestamptz, o_has_image boolean, o_person_words integer, o_owner_words integer
)
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  perform private.verifie_le_proprietaire(p_owner);
  if p_all is null then
    raise exception 'Ouverts seulement ou tous : à dire.' using errcode = 'invalid_parameter_value';
  end if;
  return query
  select r.id, r.state, r.version, r.screen, r.app_version, r.created_at, r.state_at,
         exists (select 1 from public.bug_report_image i where i.report_id = r.id),
         (select pg_catalog.count(*)::integer from public.bug_report_message m
           where m.report_id = r.id and m.author = 'person'),
         (select pg_catalog.count(*)::integer from public.bug_report_message m
           where m.report_id = r.id and m.author = 'owner')
    from public.bug_report r
   where p_all or r.state in ('received', 'seen')
   order by r.created_at desc, r.id;
end $$;
comment on function private.owner_liste(uuid, boolean) is
  'Les signalements ouverts de tous (tous avec p_all), sans texte ni mots. popote_internal seul, propriétaire seul.';

create function private.owner_lit(p_owner uuid, p_id uuid)
returns table (
  o_id uuid, o_state text, o_version integer, o_text text, o_screen text, o_app_version text, o_error_refs text[],
  o_device_os text, o_device_browser text, o_created_at timestamptz, o_state_at timestamptz, o_messages jsonb,
  o_image_type text, o_image bytea
)
language plpgsql
volatile
security definer
set search_path = ''
as $$
begin
  perform private.verifie_le_proprietaire(p_owner);
  if p_id is null then
    raise exception 'Le signalement est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  return query
  select r.id, r.state, r.version, r.text, r.screen, r.app_version, r.error_refs, r.device_os, r.device_browser,
         r.created_at, r.state_at,
         coalesce((select pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
                            'id', m.id, 'author', m.author, 'body', m.body, 'created_at', m.created_at)
                          order by m.created_at, m.id)
                     from public.bug_report_message m where m.report_id = r.id), '[]'::jsonb),
         i.content_type, i.data
    from public.bug_report r
    left join public.bug_report_image i on i.report_id = r.id
   where r.id = p_id;
  if found then
    perform private.ecrit_evenement('signalement_lu_par_proprietaire', p_person => p_owner, p_target => p_id);
  end if;
end $$;
comment on function private.owner_lit(uuid, uuid) is
  'Un signalement, ses mots et son image ; la lecture est journalisée. popote_internal seul, propriétaire seul.';

create function private.owner_passe(p_owner uuid, p_id uuid, p_to text, p_version integer)
returns table (o_status text, o_version integer)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_report public.bug_report%rowtype;
  v_version integer;
begin
  perform private.verifie_le_proprietaire(p_owner);
  if p_id is null or p_version is null or p_to is null or p_to not in ('seen', 'fixed', 'closed') then
    raise exception 'Le signalement, l''état visé (seen, fixed ou closed) et la version sont obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  select * into v_report from public.bug_report r where r.id = p_id for no key update;
  if not found then
    return query select 'signalement_introuvable'::text, null::integer;
    return;
  end if;
  if v_report.state = p_to then
    return query select 'already_done'::text, v_report.version;
    return;
  end if;
  -- Réparé et Fermé sont définitifs ; Reçu ne se rejoint pas (`p_to` l'exclut) : la garde de 0300, sans exception.
  if v_report.version <> p_version or v_report.state in ('fixed', 'closed') then
    return query select 'transition_refusee'::text, v_report.version;
    return;
  end if;
  update public.bug_report r set state = p_to where r.id = p_id returning r.version into v_version;
  if p_to in ('fixed', 'closed') then
    perform private.met_en_file_push(
      case p_to when 'fixed' then 'report_fixed' else 'report_answered' end,
      v_report.person_id, 'signalement:' || p_id::text, pg_catalog.now(), 86400);
  end if;
  return query select 'done'::text, v_version;
end $$;
comment on function private.owner_passe(uuid, uuid, text, integer) is
  'Passe un signalement à Vu, Réparé ou Fermé (version obligatoire) et prévient l''auteur. popote_internal seul.';

create function private.owner_repond(p_owner uuid, p_id uuid, p_msg_id uuid, p_text text)
returns table (o_status text)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_body text := private.nettoie_le_texte(p_text);
  v_report public.bug_report%rowtype;
  v_existing public.bug_report_message%rowtype;
begin
  perform private.verifie_le_proprietaire(p_owner);
  if p_id is null or p_msg_id is null or p_text is null then
    raise exception 'Le signalement, l''identifiant et le corps sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  select * into v_report from public.bug_report r where r.id = p_id for no key update;
  if not found then
    return query select 'signalement_introuvable'::text;
    return;
  end if;

  select * into v_existing from public.bug_report_message m where m.id = p_msg_id;
  if found then
    if v_existing.report_id = p_id and v_existing.author = 'owner' and v_existing.body is not distinct from v_body then
      return query select 'already_done'::text;
    else
      return query select 'identifiant_deja_utilise'::text;
    end if;
    return;
  end if;

  if v_report.state in ('fixed', 'closed') then
    return query select 'signalement_clos'::text;
    return;
  end if;
  if (select pg_catalog.count(*) from public.bug_report_message m
       where m.report_id = p_id and m.author = 'owner') >= 20 then
    return query select 'trop_de_mots'::text;
    return;
  end if;

  insert into public.bug_report_message (id, report_id, person_id, author, body, created_at)
  values (p_msg_id, p_id, v_report.person_id, 'owner', v_body, public.maintenant())
  on conflict (id) do nothing;
  if not found then
    return query select 'identifiant_deja_utilise'::text;
    return;
  end if;
  return query select 'done'::text;
end $$;
comment on function private.owner_repond(uuid, uuid, uuid, text) is
  'Ajoute un mot du propriétaire à un signalement ouvert (20 au plus), nettoyé. popote_internal seul.';

revoke all on function private.verifie_le_proprietaire(uuid), private.owner_liste(uuid, boolean),
  private.owner_lit(uuid, uuid), private.owner_passe(uuid, uuid, text, integer),
  private.owner_repond(uuid, uuid, uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.owner_liste(uuid, boolean), private.owner_lit(uuid, uuid),
  private.owner_passe(uuid, uuid, text, integer), private.owner_repond(uuid, uuid, uuid, text)
  to popote_internal;
