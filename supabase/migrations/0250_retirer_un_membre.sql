-- ═══════════════════════════════════════════════════════════════════════════
-- 0250 · RETIRER L'AUTRE PERSONNE DU FOYER (0.4ter F5, R4 ; décision du 13/11 : réservé au responsable)
--
-- Le responsable (`owner`) retire l'autre membre d'un seul appel. La personne retirée part comme si elle quittait le
-- foyer (0185) : ligne de départ (`left_reason = 'removed'`), copie, liens révoqués, réponses gardées effacées,
-- sortie ; elle garde son compte et ses clés 30 jours. À la différence d'un départ, TOUTES ses sessions et ses codes
-- en attente sont fermés dans la même transaction : une connexion en vol attend le verrou de la personne, puis ne
-- voit plus de foyer (leçon 1 de T15b).
--  - `private.ferme_toutes_les_sessions_de(p_person)` : sous le verrou de la personne (pris en premier, S6), ferme
--    ses sessions actives (un `session_fermee` par session), révoque ses codes de connexion en attente, et ses
--    sessions Supabase Auth. Ni clé d'accès ni compte.
--  - `public.retire_un_membre(p_token_hash, p_membre)` : verrous du foyer, de l'invitation du foyer (l'ordre de S14),
--    puis, une fois la personne reconnue dans ce foyer, de la personne retirée. Le rôle de l'appelant et
--    l'appartenance se relisent sous le verrou du foyer, que toute entrée et toute sortie prennent : ils ne bougent
--    plus. La personne retirée ne se verrouille qu'une fois reconnue : un identifiant d'un autre foyer ne fait
--    attendre personne. Le geste vise une autre personne : la preuve récente se relit en base, comme pour une clé
--    d'accès (0153), sur la session du cookie (`p_token_hash`, l'empreinte de `lit_la_session`) : ouverte, à la
--    personne du contexte, prouvée il y a 300 s au plus. Un jeton d'accès seul, par `/rest/v1/rpc/`, ne suffit
--    donc pas. Issues : `ok`, `aucun_foyer`, `session_perimee`, `preuve_perimee`, `reserve_au_responsable`,
--    `retrait_de_soi`, `membre_introuvable` (même issue pour un identifiant inconnu et pour celui d'un autre
--    foyer). Le mail « retrait du foyer » est mis en file pour la
--    personne retirée (paramètre : le prénom du responsable ; 7 jours) ; l'événement `membre_retire` porte la
--    personne retirée.
--    `sort_du_foyer` tourne ici sous l'identité du responsable : rien n'y lit `auth.uid()`, et `retire_charge` lit
--    `current_household()`, le même foyer (test de parité des trois chemins, `test_parite_des_departs.py`).
--  - Type d'événement `membre_retire` : la liste de la contrainte est LUE puis complétée, comme en 0185.
--
-- DROITS : `retire_un_membre`, `execute` à `authenticated` seul ; `ferme_toutes_les_sessions_de`, à personne.
--
-- COMPATIBLE avec l'appli en ligne : deux fonctions neuves ; le CHECK est élargi.
--
-- RETOUR ARRIÈRE (d'abord la route `DELETE /api/v1/household/members/{member_id}`) :
--   drop function public.retire_un_membre(bytea, uuid), private.ferme_toutes_les_sessions_de(uuid);
--   le CHECK de security_event SANS 'membre_retire' seulement après avoir effacé ces lignes du journal.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le journal : `membre_retire` ─────────────────────────────────────────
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
  v_manquants := array(select t from pg_catalog.unnest(array['membre_retire']) as t
                        where not t = any (v_types));
  if pg_catalog.cardinality(v_manquants) > 0 then
    execute pg_catalog.format(
      'alter table public.security_event drop constraint security_event_kind_check,'
      ' add constraint security_event_kind_check check (kind in (%s)) not valid',
      (select pg_catalog.string_agg(pg_catalog.quote_literal(t), ', ')
         from pg_catalog.unnest(v_types || v_manquants) as t));
  end if;
end $migration$;
alter table public.security_event validate constraint security_event_kind_check;

-- ── 2. Fermer toutes les sessions d'une personne ────────────────────────────
create or replace function private.ferme_toutes_les_sessions_de(p_person uuid)
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_fermees bigint;
begin
  perform private.verrouille_la_personne(p_person);
  with fermees as (
    update public.login_session s
       set revoked_at = pg_catalog.now()
     where s.person_id = p_person
       and s.revoked_at is null
       and s.expires_at > pg_catalog.now()
       and s.absolute_expires_at > pg_catalog.now()
    returning s.id
  )
  select pg_catalog.count(private.ecrit_evenement('session_fermee', p_person, f.id)) into v_fermees
    from fermees f;
  update public.login_code c
     set revoked_at = pg_catalog.now()
   where c.person_id = p_person and c.used_at is null and c.revoked_at is null;
  perform private.ferme_les_sessions_auth(p_person);
end;
$$;
comment on function private.ferme_toutes_les_sessions_de(uuid) is
  'Sous le verrou de la personne : ferme toutes ses sessions actives, révoque ses codes de connexion en attente et ferme ses sessions Supabase Auth. Ni clé ni compte. Interne : aucun rôle ne l''exécute.';
revoke all on function private.ferme_toutes_les_sessions_de(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Retirer un membre ────────────────────────────────────────────────────
/* La clé du mail porte la personne retirée, le responsable et l'instant : un retrait, un mail. */
create or replace function public.retire_un_membre(p_token_hash bytea, p_membre uuid)
returns table (issue text, scheduled_deletion_at timestamptz)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_hh uuid;
  v_appelant public.user_profile%rowtype;
  v_retiree public.user_profile%rowtype;
  v_reauth_at timestamptz;
  v_left_at timestamptz := pg_catalog.now();
  v_echeance timestamptz := pg_catalog.now() + interval '720 hours';
begin
  if v_uid is null then
    raise exception 'non authentifié' using errcode = 'insufficient_privilege';
  end if;
  if p_token_hash is null or p_membre is null then
    raise exception 'Paramètres invalides.' using errcode = 'invalid_parameter_value';
  end if;
  select p.household_id into v_hh from public.user_profile p where p.id = v_uid;
  if not found then
    return query select 'aucun_foyer', null::timestamptz;
    return;
  end if;

  perform public.verrou_du_foyer(v_hh);
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('invitation'), pg_catalog.hashtext(v_hh::text));
  -- Sous le verrou du foyer : un départ concurrent a pu la sortir ; un foyer changé aurait formé un autre ordre.
  select * into v_appelant from public.user_profile p where p.id = v_uid;
  if not found then
    return query select 'aucun_foyer', null::timestamptz;
    return;
  end if;
  if v_appelant.household_id is distinct from v_hh then
    raise exception 'Le foyer de la personne a changé pendant le retrait.' using errcode = '40001';
  end if;
  -- Sans le verrou de la personne : rien ne s'écrit sur cette session. Fermée juste après cette lecture, elle
  -- l'est après le retrait, qu'elle a autorisé.
  select s.reauth_at into v_reauth_at
    from public.login_session s
   where s.token_hash = p_token_hash and s.person_id = v_uid and s.revoked_at is null
     and s.expires_at > pg_catalog.now() and s.absolute_expires_at > pg_catalog.now();
  if not found then
    return query select 'session_perimee', null::timestamptz;
    return;
  end if;
  if v_reauth_at < pg_catalog.now() - interval '300 seconds' then
    return query select 'preuve_perimee', null::timestamptz;
    return;
  end if;
  if v_appelant.role <> 'owner' then
    return query select 'reserve_au_responsable', null::timestamptz;
    return;
  end if;
  if p_membre = v_uid then
    return query select 'retrait_de_soi', null::timestamptz;
    return;
  end if;
  select * into v_retiree from public.user_profile p where p.id = p_membre and p.household_id = v_hh;
  if not found then
    return query select 'membre_introuvable', null::timestamptz;
    return;
  end if;

  perform private.verrouille_la_personne(p_membre);
  insert into public.account_departure (person_id, first_name, left_at, scheduled_deletion_at, other_member_id,
                                        left_reason, removed_by)
  values (p_membre, v_retiree.display_name, v_left_at, v_echeance, v_uid, 'removed', v_uid);
  insert into public.account_departure_archive (person_id, section, seq, payload)
  select p_membre, e.section, e.seq, e.payload from private.export_de_la_personne(p_membre) e;

  perform private.revoque_les_liens_de(p_membre);
  delete from public.idempotency_key k where k.person_id = p_membre;
  perform private.ferme_toutes_les_sessions_de(p_membre);
  perform private.sort_du_foyer(p_membre);

  perform private.met_en_file(
    'retrait', p_membre, array[v_uid], pg_catalog.jsonb_build_object('prenom_reste', v_appelant.display_name),
    pg_catalog.concat_ws(':', p_membre, v_uid, (extract(epoch from v_left_at) * 1000000)::bigint),
    v_left_at + interval '7 days');
  perform private.ecrit_evenement('membre_retire', p_membre, null, null, null, null, null);

  return query select 'ok', v_echeance;
end;
$$;
comment on function public.retire_un_membre(bytea, uuid) is
  'Le responsable du foyer, sur la session de ce cookie et une preuve de 300 s au plus, retire l''autre membre : ligne de départ, copie, liens révoqués, toutes ses sessions fermées, sortie, mail à la personne retirée. Elle garde son compte et ses clés 30 jours. Exécutable par authenticated seul.';
revoke all on function public.retire_un_membre(bytea, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.retire_un_membre(bytea, uuid) to authenticated;
