-- ═══════════════════════════════════════════════════════════════════════════
-- 0186 · LES DÉPARTS QUOTIDIENS, LA BASE : LE RAPPEL À J − 7, L'EFFACEMENT À J, L'APPEL DE PG_CRON
--        (0.4ter F8a ; décisions du 13/11 : compte gardé 30 jours, rappel à J − 7 ; § 9 R7 ; RGPD art. 17)
--
-- Une personne partie (0184, 0185) garde son compte 720 heures. Une passe quotidienne, la route interne de F8b,
-- s'appuie sur ces fonctions :
--  - `public.departs_a_traiter(p_limite)` : des identifiants, jamais d'adresse ; les rappels d'abord, puis les comptes
--    échus, ceux-ci seulement si le drapeau est armé. Une ligne de départ à côté d'un profil n'y figure pas (le
--    déclencheur de 0185 l'efface quand un profil naît ; la relecture sous verrou refuserait de toute façon).
--  - `public.met_en_file_le_rappel_de_depart(p)` : sous le verrou de la personne, relit la fenêtre, pose
--    `reminder_queued_at` et met le mail en file dans la même transaction (`rappel_depart_envoye`). La clé du mail
--    porte la personne ET l'instant du départ : une personne partie, revenue, repartie reçoit le rappel de son
--    second départ (le plan disait « la personne » seule, ce qui l'aurait tu).
--  - `public.efface_un_compte_expire(p)` : drapeau armé, verrou de la personne, puis relit « ligne de départ, aucun
--    profil, échéance passée » ; sinon ne fait rien et le dit (`desarme`, `aucun_depart`, `pas_echu`). Sinon
--    `private.efface_le_compte(p, false)` (aucun profil n'existait : c'est la ligne de départ qui fait écrire
--    `compte_supprime`), qui inscrit la personne dans `compte_a_supprimer` dans la même transaction ; `depart_efface`.
--    Il ne reste qu'Auth à vider : `public.comptes_a_supprimer(p_limite)` (0171) les rend déjà, y compris ceux
--    d'une passe coupée avant Auth. Pas de seconde fonction pour cela.
--  - `public.etat_des_departs()` : le drapeau et trois nombres (à rappeler, échus — drapeau armé ou non —, à vider)
--    pour la réponse de la route (`armed`, `due`, `remaining`).
--  - Drapeau `instance_setting.efface_les_departs`, FAUX ici. Il s'arme dans la fiche de bascule qui supprime les
--    Edge Functions `accept-invite` et `invite` (qui insèrent un profil sans passer par l'API) :
--      update public.instance_setting set value = '{"enabled": true}' where key = 'efface_les_departs';
--  - `public.appelle_les_departs()`, pour `pg_cron` (job `departs-quotidiens`, 04 h 11 UTC) : calquée sur
--    `appelle_les_rappels()` (0126). Elle POSTe le corps `{}` à `/internal/departures/processing`, signé en SQL par
--    `private.signe_interne` (la formule de `security/signature.py`) avec le secret du coffre, et note la passe dans
--    `depart_passe`. `pg_net` répond plus tard et ne garde ses réponses que 6 heures (`pg_net.ttl`) : un second job
--    (`departs-releve`, 04 h 41 UTC) recopie le statut dans `depart_passe` (`private.releve_les_departs()`).
--  - `depart_passe` : RLS activée et forcée, aucune politique, aucun droit ; 120 jours. Une erreur y garde son
--    SQLSTATE (une panne durable se distingue d'un incident), jamais son message.
--  - `private.tg_profil_avant_insertion()` redéfinie (corps de 0185) : un profil recréé écarte aussi le rappel encore
--    en file ou en cours d'envoi (`dropped`) : sans cela, un rappel pas encore parti (file en retard, nouvelles
--    tentatives) atteindrait la personne revenue.
--  - Types d'événement `depart_efface` et `rappel_depart_envoye`, ajoutés à la liste lue de la contrainte (comme 0185).
--
-- DROITS : les quatre fonctions publiques de la passe, `execute` à `service_role` seul ; `appelle_les_departs()` et
-- les fonctions de `private`, à personne (`pg_cron` les exécute en propriétaire) ; la table et sa séquence, à
-- personne.
--
-- COMPATIBLE avec l'appli en ligne : fonctions, table et réglage neufs ; le CHECK du journal est élargi ; le
-- déclencheur garde son contrat et n'écrit de plus que dans la file d'envoi. Aucun effet
-- tant que les secrets du coffre ne sont pas posés et que le drapeau est faux.
--
-- À POSER À LA MAIN, une fois par projet (rien de secret ici ; geste du propriétaire, F11) :
--   select vault.create_secret('https://<adresse de l''API>', 'popote_api_url');
--   select vault.create_secret('<la valeur de POPOTE_INTERNAL_SECRET du conteneur>', 'popote_internal_secret');
--
-- RETOUR ARRIÈRE, en deux temps : d'abord la route et le workflow de F8b, puis :
--   select cron.unschedule('departs-quotidiens'); select cron.unschedule('departs-releve');
--   drop function public.appelle_les_departs(), private.releve_les_departs(),
--     private.signe_interne(text, text, bytea, text, bigint), public.etat_des_departs(),
--     public.efface_un_compte_expire(uuid), public.met_en_file_le_rappel_de_depart(uuid),
--     public.departs_a_traiter(integer), private.efface_les_departs_arme();
--   drop table public.depart_passe;
--   redéfinir private.tg_profil_avant_insertion() avec le corps de 0185 ;
--   delete from public.instance_setting where key = 'efface_les_departs';
--   le CHECK de security_event SANS 'depart_efface' ni 'rappel_depart_envoye' seulement après avoir effacé ces lignes
--   du journal.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le journal : `depart_efface`, `rappel_depart_envoye` ─────────────────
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
  v_manquants := array(select t from pg_catalog.unnest(array['depart_efface', 'rappel_depart_envoye']) as t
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

-- ── 2. Le drapeau d'effacement ──────────────────────────────────────────────
insert into public.instance_setting (key, value) values ('efface_les_departs', '{"enabled": false}')
on conflict (key) do nothing;

/* Armé seulement par la valeur exacte `true` : une ligne absente, une faute de frappe ou `"true"` (texte) laissent
   les comptes en place. Une erreur ici coûte un jour de retard ; l'inverse effacerait un compte. */
create or replace function private.efface_les_departs_arme()
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select coalesce((select s.value -> 'enabled' = 'true'::jsonb
                     from public.instance_setting s where s.key = 'efface_les_departs'), false);
$$;
revoke all on function private.efface_les_departs_arme()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Ce que la passe a à faire ────────────────────────────────────────────
/* « 168 hours » et non « 7 days » : l'addition de jours dépend du fuseau de la session (0184). */
create or replace function public.departs_a_traiter(p_limite integer)
returns table (person_id uuid, action text)
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  if p_limite is null or p_limite not between 1 and 100 then
    raise exception 'La limite va de 1 à 100.' using errcode = 'invalid_parameter_value';
  end if;
  return query
    select d.person_id, case when d.scheduled_deletion_at > pg_catalog.now() then 'rappel' else 'effacement' end
      from public.account_departure d
     where not exists (select 1 from public.user_profile p where p.id = d.person_id)
       and ((d.reminder_queued_at is null
             and d.scheduled_deletion_at - interval '168 hours' <= pg_catalog.now()
             and d.scheduled_deletion_at > pg_catalog.now())
            or (d.scheduled_deletion_at <= pg_catalog.now() and private.efface_les_departs_arme()))
     order by d.scheduled_deletion_at > pg_catalog.now() desc, d.scheduled_deletion_at, d.person_id
     limit p_limite;
end;
$$;
comment on function public.departs_a_traiter(integer) is
  'Les personnes parties à rappeler (J − 7), puis celles à effacer (échues, drapeau armé) : des identifiants, jamais d''adresse. Exécutable par service_role seul.';
revoke all on function public.departs_a_traiter(integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.departs_a_traiter(integer) to service_role;

-- ── 4. Le rappel à J − 7 ────────────────────────────────────────────────────
/* Le fuseau est fixé : `efface_le` s'écrit en UTC, quel que soit celui de l'appelant. */
create or replace function public.met_en_file_le_rappel_de_depart(p_person uuid)
returns boolean
language plpgsql
volatile
security definer
set search_path = ''
set timezone = 'UTC'
as $$
declare
  v_left_at timestamptz;
  v_echeance timestamptz;
  v_mail uuid;
begin
  if p_person is null then
    raise exception 'Une personne est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  perform private.verrouille_la_personne(p_person);

  update public.account_departure d
     set reminder_queued_at = pg_catalog.now()
   where d.person_id = p_person
     and d.reminder_queued_at is null
     and d.scheduled_deletion_at - interval '168 hours' <= pg_catalog.now()
     and d.scheduled_deletion_at > pg_catalog.now()
     and not exists (select 1 from public.user_profile p where p.id = p_person)
  returning d.left_at, d.scheduled_deletion_at into v_left_at, v_echeance;
  if not found then
    return false;
  end if;

  v_mail := private.met_en_file(
    'rappel_d_effacement', p_person, '{}',
    pg_catalog.jsonb_build_object('efface_le', v_echeance),
    pg_catalog.concat_ws(':', p_person, (extract(epoch from v_left_at) * 1000000)::bigint),
    v_echeance);
  if v_mail is null then
    return false;
  end if;
  perform private.ecrit_evenement('rappel_depart_envoye', p_person);
  return true;
end;
$$;
comment on function public.met_en_file_le_rappel_de_depart(uuid) is
  'Met en file le rappel d''effacement d''une personne partie, une fois par départ, dans la semaine qui précède l''échéance. Vrai si un mail est mis en file. Exécutable par service_role seul.';
revoke all on function public.met_en_file_le_rappel_de_depart(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.met_en_file_le_rappel_de_depart(uuid) to service_role;

-- ── 5. L'effacement à l'échéance ────────────────────────────────────────────
/* La relecture se fait sous le verrou de la personne, celui que prend le déclencheur d'insertion d'un profil (0185) :
   un profil inséré avant attend, puis l'effacement ne trouve plus de ligne de départ ; inséré après, il attend, puis
   est refusé (la personne est dans `compte_a_supprimer`). */
create or replace function public.efface_un_compte_expire(p_person uuid)
returns text
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_echeance timestamptz;
begin
  if p_person is null then
    raise exception 'Une personne est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  if not private.efface_les_departs_arme() then
    return 'desarme';
  end if;
  perform private.verrouille_la_personne(p_person);

  select d.scheduled_deletion_at into v_echeance
    from public.account_departure d
   where d.person_id = p_person
     and not exists (select 1 from public.user_profile p where p.id = p_person)
     for update;
  if not found then
    return 'aucun_depart';
  end if;
  if v_echeance > pg_catalog.now() then
    return 'pas_echu';
  end if;

  perform private.efface_le_compte(p_person, false);
  perform private.ecrit_evenement('depart_efface', p_person);
  return 'efface';
end;
$$;
comment on function public.efface_un_compte_expire(uuid) is
  'Efface l''accès d''une personne partie dont l''échéance est passée et l''inscrit dans compte_a_supprimer (Auth reste à vider). Rend efface, desarme, aucun_depart ou pas_echu. Exécutable par service_role seul.';
revoke all on function public.efface_un_compte_expire(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.efface_un_compte_expire(uuid) to service_role;

-- ── 6. L'état, pour la réponse de la passe ──────────────────────────────────
create or replace function public.etat_des_departs()
returns table (efface_arme boolean, a_rappeler integer, echus integer, a_vider integer)
language sql
stable
security definer
set search_path = ''
as $$
  select private.efface_les_departs_arme(),
         (select count(*)::integer from public.account_departure d
           where d.reminder_queued_at is null
             and d.scheduled_deletion_at - interval '168 hours' <= pg_catalog.now()
             and d.scheduled_deletion_at > pg_catalog.now()
             and not exists (select 1 from public.user_profile p where p.id = d.person_id)),
         (select count(*)::integer from public.account_departure d
           where d.scheduled_deletion_at <= pg_catalog.now()
             and not exists (select 1 from public.user_profile p where p.id = d.person_id)),
         (select count(*)::integer from public.compte_a_supprimer);
$$;
comment on function public.etat_des_departs() is
  'Le drapeau d''effacement et les nombres de personnes parties à rappeler, échues (drapeau armé ou non) et de comptes Auth à vider. Exécutable par service_role seul.';
revoke all on function public.etat_des_departs()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.etat_des_departs() to service_role;

-- ── 7. Un profil recréé écarte le rappel en file ───────────────────────────
create or replace function private.tg_profil_avant_insertion()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  perform public.verrou_du_foyer(new.household_id);
  perform private.verrouille_la_personne(new.id);
  if exists (select 1 from public.compte_a_supprimer s where s.person_id = new.id) then
    raise exception 'Ce compte est en cours de suppression.' using errcode = '55000';
  end if;
  delete from public.account_departure d where d.person_id = new.id;
  update public.mail_outbox m
     set state = 'dropped', params = '{}', claimed_until = null, claim = null
   where m.person_id = new.id and m.kind = 'rappel_d_effacement' and m.state in ('queued', 'sending');
  new.role := case
    when exists (select 1 from public.user_profile p where p.household_id = new.household_id) then 'member'
    else 'owner'
  end;
  return new;
end;
$$;
revoke all on function private.tg_profil_avant_insertion()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 8. Les passes de pg_cron ────────────────────────────────────────────────
create table public.depart_passe (
  id              bigint generated always as identity primary key,
  called_at       timestamptz not null default now(),
  outcome         text not null check (outcome in ('sans_extension', 'sans_secret', 'appelee', 'erreur')),
  request_id      bigint,
  response_status integer,
  responded_at    timestamptz,
  error_code      text check (error_code ~ '^[0-9A-Z]{5}$'),
  constraint depart_passe_requete_appelee check ((outcome = 'appelee') = (request_id is not null)),
  constraint depart_passe_code_d_erreur check ((outcome = 'erreur') = (error_code is not null))
);
comment on table public.depart_passe is
  'Les appels quotidiens de pg_cron à la route des départs et, relevée ensuite, la réponse (statut nul et responded_at posé : pas de réponse HTTP, délai ou erreur réseau). Une erreur garde son SQLSTATE, jamais son message (il pourrait citer l''adresse). 120 jours. Aucun droit.';
alter table public.depart_passe enable row level security;
alter table public.depart_passe force row level security;
revoke all on table public.depart_passe from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on sequence public.depart_passe_id_seq
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* La formule de `security/signature.py` : `t=<instant>,v1=<hex de HMAC-SHA256(secret, "<t>.<MÉTHODE>.<chemin>.<hex
   de sha256(corps)>")>`. */
create or replace function private.signe_interne(
  p_methode text, p_chemin text, p_corps bytea, p_secret text, p_instant bigint
) returns text
language sql
immutable
strict
set search_path = ''
as $$
  select 't=' || p_instant || ',v1=' || pg_catalog.encode(
    extensions.hmac(
      pg_catalog.convert_to(p_instant || '.' || pg_catalog.upper(p_methode) || '.' || p_chemin || '.', 'UTF8')
        || pg_catalog.convert_to(pg_catalog.encode(extensions.digest(p_corps, 'sha256'), 'hex'), 'UTF8'),
      pg_catalog.convert_to(p_secret, 'UTF8'),
      'sha256'),
    'hex');
$$;
revoke all on function private.signe_interne(text, text, bytea, text, bigint)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function private.releve_les_departs()
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
begin
  if pg_catalog.to_regclass('net._http_response') is null then
    return;
  end if;
  execute $q$
    update public.depart_passe p
       set response_status = r.status_code, responded_at = r.created
      from net._http_response r
     where r.id = p.request_id and p.responded_at is null$q$;
end;
$$;
revoke all on function private.releve_les_departs()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Les secrets manquent : on ne fait rien, mais on le dit dans `depart_passe` (une panne se voit). Le corps signé est
   le texte exact que `pg_net` envoie pour `v_corps` ; l'instant, l'horloge réelle (pas celle de la transaction). */
create or replace function public.appelle_les_departs()
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_chemin constant text := '/internal/departures/processing';
  v_corps constant jsonb := '{}';
  v_base text;
  v_secret text;
  v_requete bigint;
begin
  delete from public.depart_passe where called_at < pg_catalog.now() - interval '120 days';
  if pg_catalog.to_regclass('vault.decrypted_secrets') is null or pg_catalog.to_regnamespace('net') is null then
    insert into public.depart_passe (outcome) values ('sans_extension');
    return;
  end if;
  perform private.releve_les_departs();
  execute $q$select decrypted_secret from vault.decrypted_secrets where name = 'popote_api_url' limit 1$q$
    into v_base;
  execute $q$select decrypted_secret from vault.decrypted_secrets where name = 'popote_internal_secret' limit 1$q$
    into v_secret;
  if coalesce(pg_catalog.btrim(v_base), '') = '' or coalesce(v_secret, '') = '' then
    insert into public.depart_passe (outcome) values ('sans_secret');
    return;
  end if;
  begin
    execute $q$select net.http_post(url := $1, body := $2, headers := $3, timeout_milliseconds := 60000)$q$
      into v_requete
      using pg_catalog.rtrim(pg_catalog.btrim(v_base), '/') || v_chemin,
            v_corps,
            pg_catalog.jsonb_build_object(
              'Content-Type', 'application/json',
              'X-Popote-Signature', private.signe_interne(
                'POST', v_chemin, pg_catalog.convert_to(v_corps::text, 'UTF8'), v_secret,
                pg_catalog.floor(extract(epoch from pg_catalog.clock_timestamp()))::bigint));
    insert into public.depart_passe (outcome, request_id) values ('appelee', v_requete);
  exception when others then
    insert into public.depart_passe (outcome, error_code) values ('erreur', sqlstate);
  end;
end;
$$;
comment on function public.appelle_les_departs() is
  'Appelle la route interne des départs par pg_net, signée avec le secret du coffre, et note la passe dans depart_passe. Pour pg_cron ; exécutable par personne d''autre.';
revoke all on function public.appelle_les_departs()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Planification gardée comme 0181 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('departs-quotidiens', '11 4 * * *', 'select public.appelle_les_departs()')$q$;
      execute $q$select cron.schedule('departs-releve', '41 4 * * *', 'select private.releve_les_departs()')$q$;
    exception when others then
      raise warning 'LES DÉPARTS QUOTIDIENS NE SONT PAS PLANIFIÉS : % (jobs « departs-quotidiens », « departs-releve »).',
        sqlerrm;
    end;
  else
    raise warning 'LES DÉPARTS QUOTIDIENS NE SONT PAS PLANIFIÉS : pg_cron est absent. Active-le (Database > Extensions), '
      'puis : select cron.schedule(''departs-quotidiens'', ''11 4 * * *'', ''select public.appelle_les_departs()''); '
      'select cron.schedule(''departs-releve'', ''41 4 * * *'', ''select private.releve_les_departs()''). '
      'Le workflow departs.yml appelle la même route en doublon.';
  end if;
end $$;
