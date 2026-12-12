-- ═══════════════════════════════════════════════════════════════════════════
-- 0252 · REDEMANDER UN LIEN D'INVITATION (0.4ter F9 ; R1, R8 ; spec § 4.5, § 4.7)
--
-- L'invité dont le lien ne marche plus le dit à l'hôte, sans compte et sans rien apprendre du lien.
--  - `public.demande_un_renouvellement(p_hash, p_ip_key, p_link_key, limites, fenêtre)`, UN SEUL appel de la route
--    publique : (1) le créneau `renouvellement_ip`, puis (2) le créneau `renouvellement_lien`, dont les clés sont des
--    HMAC de la valeur ENVOYÉE (l'IP, le jeton tel quel), jamais de l'existence du lien ; un refus rend l'attente sans
--    rien lire ; (3) le lien, par l'empreinte de son jeton, sous le verrou d'invitation du foyer (celui du renvoi et du
--    retrait, 0164) puis de la ligne ; (4) ÉLIGIBLE : ni accepté, ni annulé, hôte là (`created_by`), adresse gardée
--    (sans elle l'hôte ne peut rien renvoyer ; la purge l'efface sept jours après l'échéance), échéance + 7 jours
--    passée de moins que maintenant. Éligible : `renewal_requested_at` posé, événement `renouvellement_demande` (l'hôte,
--    l'invitation, la clé d'IP), et le mail « demande de nouveau lien » mis en file pour l'hôte DANS CETTE TRANSACTION
--    si le dernier date de 24 heures ou plus (fenêtre glissante, lue et écrite sous le verrou de la ligne : deux
--    demandes simultanées se suivent, la seconde voit la date de la première) ; clé `<invitation>:<instant>`, échéance
--    utile 24 heures ; (5) sinon une écriture de même forme sur la ligne de limite du jeton, ni mail ni événement (une
--    IP ne remplit pas le journal). Rend toujours une ligne : l'attente (0 : passée) et la ligne de file mise.
--  - `public.retire_une_invitation(p_id)` : le corps de 0164, et le retrait efface aussi la demande de lien (comme le
--    renvoi et le lien de secours) ; la fenêtre des mails (`renewal_mail_queued_at`) ne revient jamais à zéro.
--  - `public.liste_les_invitations(…)` : le corps de 0164 ; la demande n'est rendue que pour une invitation non acceptée.
--  - Scopes `renouvellement_ip` et `renouvellement_lien`, type d'événement `renouvellement_demande` : les listes des
--    contraintes sont LUES puis complétées, comme en 0185.
--
-- DROITS : `demande_un_renouvellement`, `execute` à `popote_api` seul ; `retire_une_invitation` et
-- `liste_les_invitations` gardent les leurs (`authenticated` seul).
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, un retrait qui efface une colonne de plus, une liste de même
-- forme, deux CHECK élargis.
--
-- RETOUR ARRIÈRE (d'abord la route `POST /api/v1/invitations/renewal-requests`) :
--   drop function public.demande_un_renouvellement(bytea, bytea, bytea, integer, integer, integer);
--   `public.retire_une_invitation(uuid)` et `public.liste_les_invitations(integer, timestamptz, uuid)` : rejouer leurs
--   corps de 0164 ;
--   les CHECK sans 'renouvellement_ip', 'renouvellement_lien' et 'renouvellement_demande' seulement après avoir
--   effacé ces lignes de `login_throttle` et du journal. Les colonnes `renewal_*` (0161) restent.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Deux scopes, un type d'événement ─────────────────────────────────────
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
  v_manquants := array(select t from pg_catalog.unnest(array['renouvellement_demande']) as t
                        where not t = any (v_types));
  if pg_catalog.cardinality(v_manquants) > 0 then
    execute pg_catalog.format(
      'alter table public.security_event drop constraint security_event_kind_check,'
      ' add constraint security_event_kind_check check (kind in (%s)) not valid',
      (select pg_catalog.string_agg(pg_catalog.quote_literal(t), ', ')
         from pg_catalog.unnest(v_types || v_manquants) as t));
  end if;
end $migration$;

do $migration$
declare
  v_definition text;
  v_scopes text[];
  v_manquants text[];
begin
  select pg_catalog.pg_get_constraintdef(c.oid) into strict v_definition
    from pg_catalog.pg_constraint c
   where c.conrelid = 'public.login_throttle'::regclass and c.conname = 'login_throttle_scope_check';
  select pg_catalog.array_agg(t.m[1] order by t.n) into v_scopes
    from pg_catalog.regexp_matches(v_definition, '''([a-z_]+)''::text', 'g') with ordinality as t (m, n);
  -- Un scope que le motif ne lirait pas serait retiré de la contrainte en silence : on s'arrête plutôt.
  if pg_catalog.cardinality(v_scopes) is distinct from
     (select pg_catalog.count(*) from pg_catalog.regexp_matches(v_definition, '''::text', 'g'))::int then
    raise exception 'login_throttle_scope_check : un scope n''a pas été lu';
  end if;
  v_manquants := array(select t from pg_catalog.unnest(array['renouvellement_ip', 'renouvellement_lien']) as t
                        where not t = any (v_scopes));
  if pg_catalog.cardinality(v_manquants) > 0 then
    execute pg_catalog.format(
      'alter table public.login_throttle drop constraint login_throttle_scope_check,'
      ' add constraint login_throttle_scope_check check (scope in (%s)) not valid',
      (select pg_catalog.string_agg(pg_catalog.quote_literal(t), ', ')
         from pg_catalog.unnest(v_scopes || v_manquants) as t));
    alter table public.login_throttle validate constraint login_throttle_scope_check;
  end if;
end $migration$;

-- ── 2. La demande ───────────────────────────────────────────────────────────
create or replace function public.demande_un_renouvellement(
  p_hash bytea, p_ip_key bytea, p_link_key bytea, p_ip_limit integer, p_link_limit integer, p_window_s integer
) returns table (attente_s integer, mail_id uuid)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_maintenant constant timestamptz := pg_catalog.now();
  v_attente integer;
  v_foyer uuid;
  v_lien public.invite_link;
  v_mail uuid;
begin
  -- `prend_un_creneau` refuse une clé qui n'a pas 32 octets et une limite hors bornes.
  select t.attente_s into v_attente
    from private.prend_un_creneau('renouvellement_ip', p_ip_key, p_ip_limit, p_window_s, p_window_s, false,
                                  v_maintenant) t;
  if v_attente = 0 then
    select t.attente_s into v_attente
      from private.prend_un_creneau('renouvellement_lien', p_link_key, p_link_limit, p_window_s, p_window_s, false,
                                    v_maintenant) t;
  end if;
  if v_attente > 0 then
    return query select v_attente, null::uuid;
    return;
  end if;

  select l.household_id into v_foyer from public.invite_link l where l.token_hash = p_hash;
  if v_foyer is not null then
    perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('invitation'), pg_catalog.hashtext(v_foyer::text));
    -- Relu sous les verrous : un renvoi passé entre-temps a changé l'empreinte, et l'ancien jeton est mort.
    select l.* into v_lien
      from public.invite_link l
     where l.token_hash = p_hash
       and l.accepted_at is null and l.revoked_at is null
       and l.created_by is not null and l.invited_email is not null
       and l.expires_at + interval '7 days' > v_maintenant
       for update;
  end if;
  if v_lien.id is null then
    -- Une vraie écriture, de la forme de celle d'un lien éligible : la durée ne dit pas si le lien existe.
    update public.login_throttle t set attempts = t.attempts
     where t.scope = 'renouvellement_lien' and t.key = p_link_key;
    return query select 0, null::uuid;
    return;
  end if;

  if v_lien.renewal_mail_queued_at is null or v_lien.renewal_mail_queued_at <= v_maintenant - interval '24 hours' then
    v_mail := private.met_en_file(
      'demande_de_lien', v_lien.created_by, '{}',
      pg_catalog.jsonb_build_object('prenom_demandeur', coalesce(v_lien.invited_first_name, '')),
      v_lien.id::text || ':' || pg_catalog.to_char(v_maintenant at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
      v_maintenant + interval '24 hours');
  end if;
  update public.invite_link l
     set renewal_requested_at = v_maintenant,
         renewal_mail_queued_at = case when v_mail is null then l.renewal_mail_queued_at else v_maintenant end
   where l.id = v_lien.id;
  perform private.ecrit_evenement('renouvellement_demande', v_lien.created_by, null, v_lien.id, null, p_ip_key);
  return query select 0, v_mail;
end;
$$;
comment on function public.demande_un_renouvellement(bytea, bytea, bytea, integer, integer, integer) is
  'Demande de nouveau lien par l''invité : créneaux par IP et par jeton, puis, pour un lien éligible, la demande notée et au plus un mail à l''hôte par 24 heures glissantes. Une ligne de même forme pour tout jeton. popote_api seul.';
revoke all on function public.demande_un_renouvellement(bytea, bytea, bytea, integer, integer, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.demande_un_renouvellement(bytea, bytea, bytea, integer, integer, integer)
  to popote_api;

-- ── 3. Le retrait efface aussi la demande ───────────────────────────────────
/* Le corps de 0164 ; en plus, `renewal_requested_at = null`, comme le renvoi et le lien de secours. */
create or replace function public.retire_une_invitation(p_id uuid)
returns text
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
  v_foyer uuid;
  v_ligne public.invite_link;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  select p.household_id into v_foyer from public.user_profile p where p.id = v_person;
  if v_foyer is null then
    return 'inconnue';
  end if;
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('invitation'), pg_catalog.hashtext(v_foyer::text));
  select l.* into v_ligne from public.invite_link l where l.id = p_id and l.household_id = v_foyer for update;
  if not found then
    return 'inconnue';
  elsif v_ligne.accepted_at is not null then
    return 'utilisee';
  elsif v_ligne.revoked_at is not null then
    return 'deja';
  end if;
  update public.invite_link l
     set revoked_at = pg_catalog.now(), invited_email = null, renewal_requested_at = null
   where l.id = p_id;
  perform private.ecrit_evenement('invitation_revoquee', v_person, null, p_id);
  return 'retiree';
end;
$$;
comment on function public.retire_une_invitation(uuid) is
  'Révoque une invitation du foyer de la personne du contexte, efface l''adresse et la demande de lien : retiree, deja, utilisee ou inconnue. authenticated seul.';
revoke all on function public.retire_une_invitation(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.retire_une_invitation(uuid) to authenticated;

-- ── 4. La liste ne montre plus la demande d'une invitation acceptée ──────────
/* Le corps de 0164 ; la demande de lien n'a plus d'objet une fois l'invitation acceptée (un lien encore valable est
   éligible : l'invité a pu le croire perdu, puis s'en servir) : comme l'adresse, elle n'est rendue qu'avant. */
create or replace function public.liste_les_invitations(
  p_limit integer default 20, p_after_created timestamptz default null, p_after_id uuid default null
) returns table (
  id uuid, created_at timestamptz, expires_at timestamptz, first_name text, email text, status text,
  mail_state text, last_sent_at timestamptz, resend_count integer, renewal_requested_at timestamptz
)
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
  v_foyer uuid;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_limit is null or p_limit < 1 or p_limit > 101 then
    raise exception 'La taille de page doit valoir de 1 à 101.' using errcode = 'invalid_parameter_value';
  end if;
  select p.household_id into v_foyer from public.user_profile p where p.id = v_person;
  if v_foyer is null then
    return;
  end if;
  return query
  select l.id, l.created_at, l.expires_at, l.invited_first_name,
         case when l.accepted_at is null then l.invited_email end,
         case
           when l.accepted_at is not null then 'accepted'
           when l.expires_at <= pg_catalog.now() then 'expired'
           when l.opened_at is not null then 'opened'
           else 'sent'
         end,
         case
           when l.mail_state = 'queued' and l.last_sent_at < pg_catalog.now() - interval '5 minutes' then 'failed'
           else l.mail_state
         end,
         l.last_sent_at, l.resend_count::integer,
         case when l.accepted_at is null then l.renewal_requested_at end
    from public.invite_link l
   where l.household_id = v_foyer
     and l.revoked_at is null
     and (l.accepted_at > pg_catalog.now() - interval '30 days'
          or (l.accepted_at is null and l.expires_at > pg_catalog.now() - interval '7 days'))
     and (p_after_created is null or (l.created_at, l.id) < (p_after_created, p_after_id))
   order by l.created_at desc, l.id desc
   limit p_limit;
end;
$$;
comment on function public.liste_les_invitations(integer, timestamptz, uuid) is
  'Les invitations du foyer de la personne du contexte : en attente ou échues depuis moins de sept jours, acceptées depuis 30 jours. Ni l''adresse ni la demande de lien d''une invitation acceptée ; jamais le jeton ni l''empreinte. authenticated seul.';
revoke all on function public.liste_les_invitations(integer, timestamptz, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.liste_les_invitations(integer, timestamptz, uuid) to authenticated;
