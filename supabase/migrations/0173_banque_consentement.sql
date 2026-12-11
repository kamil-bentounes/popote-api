-- ═══════════════════════════════════════════════════════════════════════════
-- 0173 · LA BANQUE : LE CONSENTEMENT (voie Banque K3b, migration K-M1 ; spec Budget § 11.1, § 11.2 ; décisions D4, D9, D16, D30, D33, D44)
--
-- Les fonctions qui écrivent les tables de 0172 pour donner un consentement :
--   `budget_demarre_un_accord`    (authenticated)  la personne ouvre une demande d'accord (nouveau, renouveler, reprendre), joint ou perso ;
--   `budget_prend_la_demande`     (popote_api)     le retour de la banque, route publique : un seul passage à l'échange, rejouable ensuite ;
--   `budget_termine_la_demande`   (popote_api)     l'issue : refus, aucun compte, ou la connexion candidate avec ses comptes et sa session ;
--   `budget_secret_du_candidat`   (popote_api)     la session de la candidate, au seul donneur ;
--   `budget_comptes_retenus`      (popote_api)     l'id qui restera pour chaque compte proposé (le contexte du chiffrement de l'`uid`) ;
--   `budget_choisit_les_comptes`  (authenticated)  le donneur coche ses comptes (joint : un seul, perso : un ou plusieurs) ;
--   `budget_secret_de_fermeture`  (service_role)   la session d'une ligne de la file de fermeture, tant qu'elle n'est pas purgée.
--
-- Le consentement est lié à la PERSONNE : seul le donneur (`granted_by`) choisit, renouvelle et débranche (`introuvable` pour tout autre, jamais
-- une absence distincte d'une présence). Un secret n'a que deux entrées : la file de fermeture et le candidat de son donneur ; aucune fonction ne
-- le rend sans cette raison. Toute session chiffrée qui quitte une connexion (remplacée, candidate abandonnée) entre dans la file de fermeture
-- AVEC son contexte d'origine : SQL ne rechiffre jamais, il garde le contexte.
--
-- L'heure : les fonctions d'`authenticated` lisent `public.maintenant()` (un client ne dit jamais l'heure) ; celles de `popote_api` reçoivent
-- l'heure de l'application, qu'aucun client ne peut appeler. La comparaison du secret du retour se fait octet par octet, sans sortie anticipée.
--
-- DROITS : `authenticated` seul pour les deux premières ; `popote_api` seul pour `budget_prend_la_demande`, `budget_termine_la_demande` et
-- `budget_secret_du_candidat` et `budget_comptes_retenus` ; `service_role` seul pour `budget_secret_de_fermeture` ; `private.*` à personne ; `public`, `anon`,
-- `popote_internal` : rien. Une garde de rôle se fait par `execute`, jamais sur `current_user`.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function` des fonctions ci-dessous (publiques puis `private.`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Aides ───────────────────────────────────────────────────────────────────────────────────────────────
-- Deux empreintes égales, comparées octet par octet sans sortie anticipée : le temps ne dit rien de l'endroit où elles diffèrent.
create function private.budget_egaux_en_temps_constant(p_a bytea, p_b bytea) returns boolean
language plpgsql immutable set search_path = '' as $$
declare
  v_diff int := 0;
  v_i int;
begin
  if p_a is null or p_b is null or pg_catalog.length(p_a) <> pg_catalog.length(p_b) then
    return false;
  end if;
  for v_i in 0 .. pg_catalog.length(p_a) - 1 loop
    v_diff := v_diff | (pg_catalog.get_byte(p_a, v_i) # pg_catalog.get_byte(p_b, v_i));
  end loop;
  return v_diff = 0;
end $$;

-- La session d'une connexion quitte son secret et entre dans la file de fermeture, avec son contexte d'origine. Rien si elle n'en a pas.
create function private.budget_ferme_la_session(p_connection uuid) returns void
language plpgsql set search_path = '' as $$
begin
  insert into public.budget_bank_closure (key_id, session_enc, aad, next_attempt_at, purge_at)
  select s.key_id, s.session_enc, 'budget_bank_secret|session|' || s.connection_id::text,
         public.maintenant(), public.maintenant() + interval '7 days'
    from public.budget_bank_secret s where s.connection_id = p_connection;
  delete from public.budget_bank_secret where connection_id = p_connection;
end $$;

-- Une session que l'application vient d'obtenir de la banque et qu'aucune connexion n'a gardée : elle part en fermeture avec son contexte.
create function private.budget_ferme_une_session_recue(p_connection uuid, p_key_id smallint, p_session_enc bytea) returns void
language plpgsql set search_path = '' as $$
begin
  if p_connection is null or p_key_id is null or p_session_enc is null then
    return;
  end if;
  insert into public.budget_bank_closure (key_id, session_enc, aad, next_attempt_at, purge_at)
  values (p_key_id, p_session_enc, 'budget_bank_secret|session|' || p_connection::text,
          public.maintenant(), public.maintenant() + interval '7 days');
end $$;

-- Une demande dont le délai ou le bail est passé n'est plus vivante : elle devient `expired` (jamais rejouable).
create function private.budget_expire_les_demandes(p_foyer uuid, p_now timestamptz) returns void
language sql set search_path = '' as $$
  update public.budget_bank_authorization
     set state = 'expired', lease_until = null
   where household_id = p_foyer
     and ((state = 'pending' and expires_at <= p_now) or (state = 'exchanging' and lease_until <= p_now)) $$;

-- ── Ouvrir une demande d'accord ───────────────────────────────────────────────────────────────────────────
-- `new` : un nouveau consentement ; `renew` : remplacer un consentement dont on est le donneur (échu, ou à rafraîchir) ; `take_over` : reprendre
-- le joint d'un autre membre (ou d'un donneur parti), jamais un perso. `p_supersedes` est requis pour `renew` et `take_over`, interdit pour `new`.
-- Rejouée avec le même `p_id` par la même personne : la même ligne, rien de changé.
create function public.budget_demarre_un_accord(
  p_id uuid, p_purpose text, p_account_use text, p_aspsp_name text, p_country text, p_supersedes uuid, p_secret_hash bytea
) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_etat text;
  v_ancienne public.budget_bank_connection;
  v_demande public.budget_bank_authorization;
  v_adhesion timestamptz;
  v_candidate uuid;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or p_purpose is null or p_purpose not in ('new', 'renew', 'take_over')
     or p_account_use is null or p_account_use not in ('joint', 'personal')
     or p_aspsp_name is null or pg_catalog.char_length(p_aspsp_name) not between 1 and 120
     or p_country is null or p_country !~ '^[A-Z]{2}$'
     or p_secret_hash is null or pg_catalog.octet_length(p_secret_hash) <> 32
     or (p_purpose = 'new') <> (p_supersedes is null) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  if p_purpose = 'take_over' and p_account_use <> 'joint' then
    return jsonb_build_object('status', 'reprise_impossible');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select state into v_etat from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if v_etat = 'paused' then
    return jsonb_build_object('status', 'plan_en_pause');
  end if;

  select * into v_demande from public.budget_bank_authorization where id = p_id;
  if found then
    if v_demande.person_id = v_personne and v_demande.household_id = v_foyer and v_demande.purpose = p_purpose
       and v_demande.account_use = p_account_use and v_demande.aspsp_name = p_aspsp_name
       and v_demande.aspsp_country = p_country and v_demande.supersedes_id is not distinct from p_supersedes
       and private.budget_egaux_en_temps_constant(v_demande.secret_hash, p_secret_hash)
       and v_demande.state = 'pending' and v_demande.expires_at > v_now then
      return jsonb_build_object('status', 'ok', 'replay', true, 'id', v_demande.id, 'expires_at', v_demande.expires_at);
    end if;
    return jsonb_build_object('status', 'identifiant_pris');
  end if;

  perform private.budget_expire_les_demandes(v_foyer, v_now);

  if p_purpose = 'new' then
    if p_account_use = 'joint' and exists (
         select 1 from public.budget_bank_connection
          where household_id = v_foyer and account_use = 'joint' and state in ('reading', 'connected', 'unreachable')) then
      return jsonb_build_object('status', 'connexion_existante');
    end if;
  else
    select * into v_ancienne from public.budget_bank_connection
     where id = p_supersedes and household_id = v_foyer and account_use = p_account_use
       and state in ('reading', 'connected', 'unreachable', 'expired');
    if not found then
      return jsonb_build_object('status', 'introuvable');
    end if;
    if p_purpose = 'renew' and v_ancienne.granted_by is distinct from v_personne then
      return jsonb_build_object('status', 'acces_d_un_autre');
    end if;
    if p_purpose = 'take_over' and v_ancienne.granted_by = v_personne then
      return jsonb_build_object('status', 'reprise_de_soi');
    end if;
  end if;

  -- Une seule demande vivante pour le joint du foyer, une par personne pour ses comptes : celle d'un autre n'est jamais écrasée.
  if p_account_use = 'joint' and exists (
       select 1 from public.budget_bank_authorization
        where household_id = v_foyer and account_use = 'joint' and state in ('pending', 'exchanging') and person_id <> v_personne) then
    return jsonb_build_object('status', 'demande_en_cours');
  end if;
  update public.budget_bank_authorization set state = 'expired', lease_until = null
   where person_id = v_personne and account_use = p_account_use and state in ('pending', 'exchanging');

  -- Les candidates abandonnées de CETTE personne et de CET usage : leur session part en fermeture, leurs comptes avec elles.
  for v_candidate in
    select id from public.budget_bank_connection
     where household_id = v_foyer and granted_by = v_personne and account_use = p_account_use and state = 'choosing_account'
  loop
    perform private.budget_ferme_la_session(v_candidate);
    delete from public.budget_bank_connection where id = v_candidate;
  end loop;

  select u.created_at into v_adhesion from public.user_profile u where u.id = v_personne and u.household_id = v_foyer;
  insert into public.budget_bank_authorization
    (id, household_id, person_id, account_use, purpose, supersedes_id, aspsp_name, aspsp_country, secret_hash,
     membership_at, state, expires_at, created_at)
  values (p_id, v_foyer, v_personne, p_account_use, p_purpose, p_supersedes, p_aspsp_name, p_country, p_secret_hash,
          v_adhesion, 'pending', v_now + interval '900 seconds', v_now);
  return jsonb_build_object('status', 'ok', 'replay', false, 'id', p_id, 'expires_at', v_now + interval '900 seconds');
end $$;

-- ── Le retour de la banque (route publique) ───────────────────────────────────────────────────────────────
-- Un seul statut `introuvable` pour : inconnue, périmée, bail en cours ou échu, autre personne (session présente), autre adhésion, mauvais
-- secret. Rien ne change dans ces cas. `pending` passe à `exchanging` pour 60 s et rend la demande ; un état final rejoué dans la fenêtre de
-- 15 minutes, par la même personne (ou sans session) avec le bon secret, rend son issue sans rien changer (D9 : recharger la page est sûr).
create function public.budget_prend_la_demande(
  p_state_id uuid, p_secret_hash bytea, p_session_person uuid, p_now timestamptz
) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_demande public.budget_bank_authorization;
  v_introuvable constant jsonb := jsonb_build_object('status', 'introuvable');
begin
  if p_state_id is null or p_secret_hash is null or p_now is null then
    return v_introuvable;
  end if;
  select * into v_demande from public.budget_bank_authorization where id = p_state_id for update;
  if not found then
    return v_introuvable;
  end if;
  if p_session_person is not null and p_session_person <> v_demande.person_id then
    return v_introuvable;
  end if;
  if not private.budget_egaux_en_temps_constant(v_demande.secret_hash, p_secret_hash) or v_demande.expires_at <= p_now then
    return v_introuvable;
  end if;
  if not exists (
       select 1 from public.user_profile u
        where u.id = v_demande.person_id and u.household_id = v_demande.household_id and u.created_at = v_demande.membership_at) then
    return v_introuvable;
  end if;
  if v_demande.state = 'pending' then
    update public.budget_bank_authorization set state = 'exchanging', lease_until = p_now + interval '60 seconds'
     where id = v_demande.id;
    return jsonb_build_object(
      'status', 'ok', 'replay', false,
      'request', jsonb_build_object(
        'id', v_demande.id, 'person_id', v_demande.person_id, 'household_id', v_demande.household_id,
        'account_use', v_demande.account_use, 'purpose', v_demande.purpose, 'supersedes_id', v_demande.supersedes_id,
        'aspsp_name', v_demande.aspsp_name, 'aspsp_country', v_demande.aspsp_country,
        'disclosure_version', v_demande.disclosure_version));
  end if;
  if v_demande.state in ('consumed', 'refused', 'no_accounts') then
    return jsonb_build_object('status', 'ok', 'replay', true, 'outcome', v_demande.state);
  end if;
  return v_introuvable;
end $$;

-- ── L'issue du retour ─────────────────────────────────────────────────────────────────────────────────────
-- `p_accounts` : `[{ordinal, last4, kind, identity_hmac (hexadécimal)}]` ; l'application calcule l'identité, SQL ne la devine pas.
-- `p_connection_id` est tiré avant le chiffrement : c'est le contexte du chiffrement de la session. `refused` et `no_accounts` n'écrivent
-- aucune connexion. Un bail échu : `demande_perimee` (l'application ferme elle-même la session qu'elle vient d'obtenir).
create function public.budget_termine_la_demande(
  p_state_id uuid, p_connection_id uuid, p_session_enc bytea, p_key_id smallint, p_accounts jsonb, p_outcome text,
  p_valid_until timestamptz, p_required_psu text[], p_now timestamptz
) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_demande public.budget_bank_authorization;
  v_valides boolean;
begin
  if p_state_id is null or p_now is null or p_outcome is null or p_outcome not in ('consumed', 'refused', 'no_accounts') then
    perform private.budget_ferme_une_session_recue(p_connection_id, p_key_id, p_session_enc);
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select * into v_demande from public.budget_bank_authorization where id = p_state_id for update;
  if not found or v_demande.state <> 'exchanging' then
    perform private.budget_ferme_une_session_recue(p_connection_id, p_key_id, p_session_enc);
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_demande.lease_until <= p_now then
    perform private.budget_ferme_une_session_recue(p_connection_id, p_key_id, p_session_enc);
    return jsonb_build_object('status', 'demande_perimee');
  end if;
  if p_outcome <> 'consumed' then
    perform private.budget_ferme_une_session_recue(p_connection_id, p_key_id, p_session_enc);
    update public.budget_bank_authorization set state = p_outcome, lease_until = null, consumed_at = p_now where id = v_demande.id;
    return jsonb_build_object('status', 'ok', 'outcome', p_outcome);
  end if;
  v_valides := p_connection_id is not null and p_session_enc is not null and p_key_id is not null
    and p_accounts is not null and pg_catalog.jsonb_typeof(p_accounts) = 'array'
    and pg_catalog.jsonb_array_length(p_accounts) between 1 and 50;
  if v_valides then
    begin
      select pg_catalog.bool_and(a.ordinal >= 0 and a.last4 ~ '^[0-9A-Za-z]{4}$'
                                 and a.kind in ('CACC', 'CASH', 'CARD', 'LOAN', 'SVGS', 'OTHR')
                                 and a.identity_hmac ~ '^[0-9a-f]{64}$')
             and pg_catalog.count(distinct a.ordinal) = pg_catalog.count(*)
             and pg_catalog.count(distinct a.identity_hmac) = pg_catalog.count(*)
        into v_valides
        from pg_catalog.jsonb_to_recordset(p_accounts) as a (ordinal smallint, last4 text, kind text, identity_hmac text);
    exception when others then
      v_valides := false;
    end;
  end if;
  if v_valides is not true then
    perform private.budget_ferme_une_session_recue(p_connection_id, p_key_id, p_session_enc);
    update public.budget_bank_authorization set state = 'expired', lease_until = null where id = v_demande.id;
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  insert into public.budget_bank_connection
    (id, household_id, granted_by, account_use, aspsp_name, aspsp_country, state, supersedes_id, required_psu_headers, valid_until)
  values (p_connection_id, v_demande.household_id, v_demande.person_id, v_demande.account_use, v_demande.aspsp_name,
          v_demande.aspsp_country, 'choosing_account', v_demande.supersedes_id, coalesce(p_required_psu, '{}'), p_valid_until);
  insert into public.budget_bank_account (id, connection_id, account_use, owner_person_id, ordinal, last4, identity_hmac, kind)
  select gen_random_uuid(), p_connection_id, v_demande.account_use,
         case when v_demande.account_use = 'personal' then v_demande.person_id end,
         a.ordinal, a.last4, pg_catalog.decode(a.identity_hmac, 'hex'), a.kind
    from pg_catalog.jsonb_to_recordset(p_accounts) as a (ordinal smallint, last4 text, kind text, identity_hmac text);
  insert into public.budget_bank_secret (connection_id, key_id, session_enc, updated_at)
  values (p_connection_id, p_key_id, p_session_enc, p_now);
  update public.budget_bank_authorization set state = 'consumed', lease_until = null, consumed_at = p_now where id = v_demande.id;
  return jsonb_build_object('status', 'ok', 'outcome', 'consumed', 'connection_id', p_connection_id);
end $$;

-- ── Les secrets : deux entrées, jamais une de plus ─────────────────────────────────────────────────────
-- La session de la candidate, pour son seul donneur (le consentement est lié à la personne, pas au foyer) : sans quoi, une absence.
create function public.budget_secret_du_candidat(p_person uuid, p_connection uuid)
returns table (key_id smallint, session_enc bytea)
language sql stable security definer set search_path = '' as $$
  select s.key_id, s.session_enc
    from public.budget_bank_secret s
    join public.budget_bank_connection c on c.id = s.connection_id
   where c.id = p_connection and c.granted_by = p_person and c.state = 'choosing_account' $$;

-- La session d'une ligne de la file de fermeture, tant qu'elle n'est pas purgée, `done_at` posé ou non.
create function public.budget_secret_de_fermeture(p_closure uuid)
returns table (key_id smallint, session_enc bytea, aad text)
language sql stable security definer set search_path = '' as $$
  select c.key_id, c.session_enc, c.aad
    from public.budget_bank_closure c
   where c.id = p_closure and c.purge_at > public.maintenant() $$;

-- Ce que rend un choix : la connexion et ses comptes choisis.
create function private.budget_resultat_du_choix(p_connexion public.budget_bank_connection, p_replay boolean) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
           'status', 'ok', 'replay', p_replay, 'connection_id', p_connexion.id, 'version', p_connexion.version,
           'state', p_connexion.state,
           'accounts', coalesce(jsonb_agg(jsonb_build_object('id', a.id, 'ordinal', a.ordinal, 'last4', a.last4, 'kind', a.kind)
                                          order by a.ordinal), '[]'::jsonb))
    from public.budget_bank_account a
   where a.connection_id = p_connexion.id and a.chosen $$;

-- Le compte qui restera pour chaque compte proposé : son propre id, ou, quand on renouvelle ou reprend, celui du compte de la connexion
-- remplacée qui a la même identité. L'`uid` se chiffre pour l'id retenu (contexte `budget_bank_account|uid|<id>`) : l'application demande
-- ici avant de chiffrer, puis range chaque `uid` chiffré sous l'id du compte PROPOSÉ dans `budget_choisit_les_comptes`.
create function public.budget_comptes_retenus(p_person uuid, p_connection uuid, p_accounts uuid[])
returns table (proposed_id uuid, retained_id uuid)
language sql stable security definer set search_path = '' as $$
  select a.id, coalesce(b.id, a.id)
    from public.budget_bank_connection c
    join public.budget_bank_account a on a.connection_id = c.id and a.id = any (p_accounts)
    left join public.budget_bank_account b
      on b.connection_id = c.supersedes_id and b.identity_hmac = a.identity_hmac and b.chosen
   where c.id = p_connection and c.granted_by = p_person and c.state = 'choosing_account' $$;

-- ── Choisir les comptes ───────────────────────────────────────────────────────────────────────────────────
-- Seul le donneur ; joint : exactement un compte courant (`CACC`) et `confirm_joint` ; perso : un ou plusieurs, `confirm_personal`, aucun d'avance.
-- `p_uids_enc` : `{"<compte>": "<base64>"}`, un `uid` chiffré par compte choisi. Refuse `compte_deja_branche` si l'identité d'un compte choisi est
-- celle d'un compte déjà branché du foyer (hors la connexion remplacée). Renouveler ou reprendre : le compte de la connexion remplacée qui a la
-- même identité est rattaché à la nouvelle connexion (ses opérations et son historique restent sur le même compte) et la ligne candidate est
-- supprimée. La connexion remplacée est révoquée et sa session part en fermeture. Les comptes non choisis sont effacés.
create function public.budget_choisit_les_comptes(
  p_connection uuid, p_accounts uuid[], p_confirm text, p_version int, p_uids_enc jsonb, p_key_id smallint
) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_etat text;
  v_c public.budget_bank_connection;
  v_ancienne public.budget_bank_connection;
  v_a public.budget_bank_account;
  v_b public.budget_bank_account;
  v_uid bytea;
  v_attendue text;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_connection is null or p_accounts is null or p_confirm is null or p_version is null or p_key_id is null
     or p_uids_enc is null or pg_catalog.jsonb_typeof(p_uids_enc) <> 'object'
     or pg_catalog.cardinality(p_accounts) not between 1 and 50
     or (select pg_catalog.count(distinct x) from pg_catalog.unnest(p_accounts) as x) <> pg_catalog.cardinality(p_accounts) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_c from public.budget_bank_connection
   where id = p_connection and household_id = v_foyer and granted_by = v_personne for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  -- Un choix déjà fait, rejoué (double clic, relance réseau) : le même résultat, rien de changé.
  if v_c.state <> 'choosing_account' then
    if v_c.state in ('reading', 'connected', 'unreachable') and v_c.version = p_version + 1 then
      return private.budget_resultat_du_choix(v_c, true);
    end if;
    return jsonb_build_object('status', 'introuvable');
  end if;
  select state into v_etat from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if v_etat = 'paused' then
    return jsonb_build_object('status', 'plan_en_pause');
  end if;
  if v_c.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_c.version);
  end if;
  v_attendue := case v_c.account_use when 'joint' then 'confirm_joint' else 'confirm_personal' end;
  if p_confirm <> v_attendue then
    return jsonb_build_object('status', 'confirmation_requise', 'expected', v_attendue);
  end if;
  if v_c.account_use = 'joint' and pg_catalog.cardinality(p_accounts) <> 1 then
    return jsonb_build_object('status', 'un_seul_compte');
  end if;
  if (select pg_catalog.count(*) from public.budget_bank_account a where a.connection_id = p_connection and a.id = any (p_accounts))
     <> pg_catalog.cardinality(p_accounts) then
    return jsonb_build_object('status', 'compte_inconnu');
  end if;
  if v_c.account_use = 'joint' and exists (
       select 1 from public.budget_bank_account a where a.id = any (p_accounts) and a.kind <> 'CACC') then
    return jsonb_build_object('status', 'compte_non_courant');
  end if;
  begin
    if exists (select 1 from pg_catalog.unnest(p_accounts) as x
                where not (p_uids_enc ? x::text) or pg_catalog.jsonb_typeof(p_uids_enc -> x::text) <> 'string'
                   or pg_catalog.octet_length(pg_catalog.decode(p_uids_enc ->> x::text, 'base64')) not between 29 and 2048) then
      return jsonb_build_object('status', 'parametre_invalide');
    end if;
  exception when others then
    return jsonb_build_object('status', 'parametre_invalide');
  end;
  if v_c.account_use = 'joint' and exists (
       select 1 from public.budget_bank_connection
        where household_id = v_foyer and account_use = 'joint' and state in ('reading', 'connected', 'unreachable')
          and id is distinct from v_c.supersedes_id) then
    -- Le refus est définitif : la candidate et sa session ne servent plus.
    perform private.budget_ferme_la_session(p_connection);
    delete from public.budget_bank_connection where id = p_connection;
    return jsonb_build_object('status', 'connexion_existante');
  end if;
  -- Une identité déjà branchée dans le foyer, ailleurs que dans la connexion qu'on remplace : refus.
  if exists (
       select 1
         from public.budget_bank_account a
         join public.budget_bank_account b on b.identity_hmac = a.identity_hmac and b.chosen and b.id <> a.id
         join public.budget_bank_connection bc on bc.id = b.connection_id
        where a.id = any (p_accounts) and bc.household_id = v_foyer and bc.id <> p_connection
          and bc.state in ('reading', 'connected', 'unreachable')
          and bc.id is distinct from v_c.supersedes_id) then
    return jsonb_build_object('status', 'compte_deja_branche');
  end if;

  -- La connexion remplacée : révoquée (sauf si elle a déjà fini), sa session en fermeture.
  if v_c.supersedes_id is not null then
    select * into v_ancienne from public.budget_bank_connection where id = v_c.supersedes_id for update;
    if found then
      if v_ancienne.state not in ('revoked', 'expired') then
        update public.budget_bank_connection
           set state = 'revoked', revoked_at = v_now, version = version + 1
         where id = v_ancienne.id;
      end if;
      perform private.budget_ferme_la_session(v_ancienne.id);
    end if;
  end if;

  for v_a in
    select * from public.budget_bank_account a where a.connection_id = p_connection and a.id = any (p_accounts) order by a.ordinal
  loop
    v_uid := pg_catalog.decode(p_uids_enc ->> v_a.id::text, 'base64');
    select * into v_b from public.budget_bank_account b
     where b.connection_id = v_c.supersedes_id and b.identity_hmac = v_a.identity_hmac and b.chosen;
    if found then
      delete from public.budget_bank_account where id = v_a.id;
      update public.budget_bank_account
         set connection_id = p_connection, ordinal = v_a.ordinal, uid_enc = v_uid, uid_key_id = p_key_id
       where id = v_b.id;
    else
      update public.budget_bank_account set chosen = true, uid_enc = v_uid, uid_key_id = p_key_id where id = v_a.id;
    end if;
  end loop;
  delete from public.budget_bank_account where connection_id = p_connection and not chosen;
  -- Les comptes de la connexion remplacée qui n'ont pas suivi : leur `uid` ne sert plus à rien.
  update public.budget_bank_account set uid_enc = null, uid_key_id = null where connection_id = v_c.supersedes_id;

  update public.budget_bank_connection set state = 'reading', version = version + 1 where id = p_connection
  returning * into v_c;
  return private.budget_resultat_du_choix(v_c, false);
end $$;

-- ── Les droits ────────────────────────────────────────────────────────────────────────────────────────
revoke all on function private.budget_egaux_en_temps_constant(bytea, bytea), private.budget_ferme_la_session(uuid),
  private.budget_expire_les_demandes(uuid, timestamptz), private.budget_ferme_une_session_recue(uuid, smallint, bytea),
  private.budget_resultat_du_choix(public.budget_bank_connection, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function
  public.budget_demarre_un_accord(uuid, text, text, text, text, uuid, bytea),
  public.budget_prend_la_demande(uuid, bytea, uuid, timestamptz),
  public.budget_termine_la_demande(uuid, uuid, bytea, smallint, jsonb, text, timestamptz, text[], timestamptz),
  public.budget_secret_du_candidat(uuid, uuid),
  public.budget_secret_de_fermeture(uuid),
  public.budget_comptes_retenus(uuid, uuid, uuid[]),
  public.budget_choisit_les_comptes(uuid, uuid[], text, int, jsonb, smallint)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_demarre_un_accord(uuid, text, text, text, text, uuid, bytea) to authenticated;
grant execute on function public.budget_choisit_les_comptes(uuid, uuid[], text, int, jsonb, smallint) to authenticated;
grant execute on function public.budget_prend_la_demande(uuid, bytea, uuid, timestamptz) to popote_api;
grant execute on function public.budget_termine_la_demande(uuid, uuid, bytea, smallint, jsonb, text, timestamptz, text[], timestamptz)
  to popote_api;
grant execute on function public.budget_secret_du_candidat(uuid, uuid) to popote_api;
grant execute on function public.budget_comptes_retenus(uuid, uuid, uuid[]) to popote_api;
grant execute on function public.budget_secret_de_fermeture(uuid) to service_role;
