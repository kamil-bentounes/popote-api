-- ═══════════════════════════════════════════════════════════════════════════
-- 0168 · ACCEPTER UNE INVITATION : LE LIEN, LE PROFIL ET LA SESSION EN UNE TRANSACTION
--        (0.4bis S13b ; spec § 4 « Invitation », § 5.1 ; leçons 1 et 3 ; amendements A1 et A5)
--
-- Auth a déjà créé ou repris le compte (appel externe, AVANT la transaction) ; cette fonction fait tout le reste en un
-- seul appel : elle vérifie le lien, le code d'invitation et le compte, consomme le lien, insère le profil dans le foyer
-- du lien, ouvre la session et écrit les événements. Une erreur annule TOUT (le lien et le code restent valables, le
-- compte est un orphelin que la tentative suivante reprend) ; un refus est un RÉSULTAT (la transaction se valide : un
-- faux code garde son essai).
--
-- Ordre des refus, qui est la sécurité de la fonction : l'état du lien, puis le code quand l'hôte détient le jeton
-- (`delivered_by_host`), puis seulement les refus qui disent quelque chose du compte ou du foyer.
--   inconnue | utilisee | revoquee | expiree      le lien
--   code_incorrect                                le code d'invitation (faux, absent, échu, utilisé, d'un autre lien)
--   a_deja_un_profil                              la personne est déjà membre d'un foyer
--   foyer_complet                                 le foyer du lien a déjà ses places
--   adresse_differente                            l'adresse du compte n'est pas celle du lien (liaison stricte)
--   compte_refuse                                 le compte est banni ou supprimé
--   acceptee                                      fait ; la session est rendue
-- Le code n'est consommé qu'au succès : un refus du foyer ou du compte ne le brûle pas.
--
-- VERROUS, dans l'ordre du plan : foyer (le verrou du Budget), invitation du foyer, personne (et celle de la session
-- présentée), puis les lignes : le lien, le compte, le code. Le profil s'insère sous ces verrous : deux acceptations du
-- même foyer ne comptent jamais ses membres en même temps (le nombre de places tient).
--
-- Une reprise ferme aussi les sessions et les jetons de renouvellement d'Auth du compte repris
-- (`private.ferme_les_sessions_auth`) : un reste d'ancien lien magique ne doit plus servir.
--
-- Le prénom du profil est celui que l'invitée a corrigé (`p_first_name`, filtré par l'API et revérifié ici), sinon celui
-- de l'invitation, sinon vide. `entre_le` est le 1er du mois prochain à Paris, `password_set` vrai (l'appli en ligne le
-- lit). La session naît avec `opened_with = 'invitation'` et une preuve fraîche (`reauth_at`) : le front peut proposer la
-- clé aussitôt. L'adresse du lien est effacée avec la consommation.
--
-- `adresse_d_une_invitation` rend l'adresse d'un lien VALIDE à la seule route d'acceptation (elle l'envoie à Auth et la
-- cherche parmi les comptes) : elle ne sort jamais de l'API, et un lien fini ne la rend plus.
--
-- DROITS : `service_role` seul. La variante à horloge est fermée à tous les rôles (B19).
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve ; `consomme_invitation`, `termine_invitation` et leurs voisines
-- (0144) sont intactes pour l'ancien chemin.
--
-- RETOUR ARRIÈRE :
--   drop function public.adresse_d_une_invitation(bytea);
--   drop function public.accepte_invitation(bytea, uuid, text, bytea, text, text, bytea, uuid, bytea, bytea, boolean, text);
--   drop function private.accepte_invitation(bytea, uuid, text, bytea, text, text, bytea, uuid, bytea, bytea, boolean,
--     text, timestamptz);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create or replace function private.accepte_invitation(
  p_hash bytea,
  p_person uuid,
  p_first_name text,
  p_session_hash bytea,
  p_browser text,
  p_os text,
  p_old_hash bytea,
  p_code_request_id uuid,
  p_account_key bytea,
  p_code_hash bytea,
  p_reprise boolean,
  p_request_id text,
  p_now timestamptz
) returns table (etat text, session uuid)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_id uuid;
  v_foyer uuid;
  v_lien public.invite_link%rowtype;
  v_code public.login_code%rowtype;
  v_adresse text;
  v_refuse boolean;
  v_lignes integer;
  v_session uuid;
begin
  if p_hash is null or p_person is null or p_session_hash is null or p_now is null or p_reprise is null
     or pg_catalog.octet_length(p_hash) <> 32
     or (p_account_key is not null and pg_catalog.octet_length(p_account_key) <> 32)
     or (p_code_hash is not null and pg_catalog.octet_length(p_code_hash) <> 32)
     or (p_request_id is not null and p_request_id !~ '^[0-9a-f]{32}$') then
    raise exception 'Paramètres invalides.' using errcode = 'invalid_parameter_value';
  end if;
  if p_first_name is not null and (
       pg_catalog.char_length(p_first_name) not between 1 and 30
       or p_first_name <> normalize(p_first_name, NFC)
       or p_first_name !~ '\S'
       or p_first_name ~ '[0-9<>@/:()\\[:cntrl:] ­ᅟᅠ​-‏ -‮⁠-⁤⠀ㅤ﻿ﾠ]') then
    raise exception 'Prénom invalide.' using errcode = 'invalid_parameter_value';
  end if;

  select l.id, l.household_id into v_id, v_foyer from public.invite_link l where l.token_hash = p_hash;
  if not found then
    return query select 'inconnue'::text, null::uuid;
    return;
  end if;

  perform public.verrou_du_foyer(v_foyer);
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('invitation'), pg_catalog.hashtext(v_foyer::text));
  perform private.verrouille_la_personne(p_person, p_old_hash, p_now);

  -- Le lien se relit SOUS les verrous : une consommation ou un retrait concurrent a pu passer avant.
  select * into v_lien from public.invite_link l where l.id = v_id and l.token_hash = p_hash for update;
  if not found then  -- supprimé ou jeton remplacé pendant l'attente des verrous
    return query select 'inconnue'::text, null::uuid;
    return;
  end if;
  if v_lien.accepted_at is not null then
    return query select 'utilisee'::text, null::uuid;
    return;
  elsif v_lien.revoked_at is not null then
    return query select 'revoquee'::text, null::uuid;
    return;
  elsif v_lien.expires_at <= p_now then
    return query select 'expiree'::text, null::uuid;
    return;
  elsif v_lien.invited_email is null then
    return query select 'inconnue'::text, null::uuid;
    return;
  end if;

  -- Le code, quand l'hôte détient le jeton : avant tout refus qui dirait quelque chose du compte ou du foyer.
  if v_lien.delivered_by_host then
    select * into v_code
      from public.login_code c
     where c.id = p_code_request_id and c.account_key = p_account_key and c.purpose = 'invitation'
       and c.invitation_id = v_lien.id and c.used_at is null and c.revoked_at is null and c.expires_at > p_now
       and c.attempts < 5
       for update;
    if not found then
      return query select 'code_incorrect'::text, null::uuid;
      return;
    end if;
    if v_code.code_hash is distinct from p_code_hash then
      update public.login_code c set attempts = c.attempts + 1 where c.id = v_code.id;
      return query select 'code_incorrect'::text, null::uuid;
      return;
    end if;
  end if;

  if exists (select 1 from public.user_profile p where p.id = p_person) then
    return query select 'a_deja_un_profil'::text, null::uuid;
    return;
  end if;
  if (select pg_catalog.count(*) from public.user_profile m where m.household_id = v_foyer)
     >= private.places_du_foyer() then
    return query select 'foyer_complet'::text, null::uuid;
    return;
  end if;

  select pg_catalog.lower(u.email),
         (   u.deleted_at is not null or coalesce(u.banned_until > p_now, false)
          or coalesce(u.is_sso_user, false) or coalesce(u.is_anonymous, false)
          or exists (select 1 from auth.identities i where i.user_id = u.id and i.provider <> 'email'))
    into v_adresse, v_refuse
    from auth.users u where u.id = p_person for key share;
  if not found or v_adresse is distinct from v_lien.invited_email then
    return query select 'adresse_differente'::text, null::uuid;
    return;
  end if;
  if v_refuse then
    return query select 'compte_refuse'::text, null::uuid;
    return;
  end if;

  insert into public.user_profile (id, household_id, display_name, entre_le, password_set)
  values (p_person, v_foyer, coalesce(p_first_name, v_lien.invited_first_name, ''),
          (pg_catalog.date_trunc('month', p_now at time zone 'Europe/Paris') + interval '1 month')::date, true);

  update public.invite_link l
     set accepted_at = p_now, accepted_by = p_person, invited_email = null
   where l.id = v_lien.id and l.accepted_at is null and l.revoked_at is null and l.expires_at > p_now;
  get diagnostics v_lignes = row_count;
  if v_lignes <> 1 then
    raise exception 'Le lien n''a pas pu être consommé.' using errcode = 'invalid_parameter_value';
  end if;
  if v_lien.delivered_by_host then
    update public.login_code c set used_at = p_now where c.id = v_code.id;
  end if;

  if p_reprise then
    perform private.ferme_les_sessions_auth(p_person);
  end if;
  v_session := private.ouvre_la_session(p_person, p_session_hash, p_browser, p_os, p_old_hash, 'invitation', p_now);
  perform private.ecrit_evenement('connexion_reussie', p_person, v_session, null, null, null, p_request_id);
  if p_reprise then
    perform private.ecrit_evenement('compte_repris', p_person, null, null, null, null, p_request_id);
  end if;
  perform private.ecrit_evenement('invitation_acceptee', p_person, v_session, v_lien.id, null, null, p_request_id);
  return query select 'acceptee'::text, v_session;
end;
$$;
comment on function private.accepte_invitation(bytea, uuid, text, bytea, text, text, bytea, uuid, bytea, bytea, boolean, text, timestamptz) is
  'Variante à horloge de public.accepte_invitation. Interne (tests).';
revoke all on function private.accepte_invitation(bytea, uuid, text, bytea, text, text, bytea, uuid, bytea, bytea, boolean, text, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.accepte_invitation(
  p_hash bytea,
  p_person uuid,
  p_first_name text,
  p_session_hash bytea,
  p_browser text,
  p_os text,
  p_old_hash bytea,
  p_code_request_id uuid,
  p_account_key bytea,
  p_code_hash bytea,
  p_reprise boolean,
  p_request_id text default null
) returns table (etat text, session uuid)
language sql
volatile
security definer
set search_path = ''
as $$
  select * from private.accepte_invitation(
    p_hash, p_person, p_first_name, p_session_hash, p_browser, p_os, p_old_hash, p_code_request_id, p_account_key,
    p_code_hash, p_reprise, p_request_id, pg_catalog.now());
$$;
comment on function public.accepte_invitation(bytea, uuid, text, bytea, text, text, bytea, uuid, bytea, bytea, boolean, text) is
  'Accepte le lien de ce jeton pour la personne (compte déjà créé ou repris par Auth) : vérifie le lien, le code d''invitation et l''adresse, consomme le lien, insère le profil dans le foyer du lien, ouvre la session et écrit les événements, en un appel. Un refus est un résultat, une erreur annule tout. service_role seul.';
revoke all on function public.accepte_invitation(bytea, uuid, text, bytea, text, text, bytea, uuid, bytea, bytea, boolean, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.accepte_invitation(bytea, uuid, text, bytea, text, text, bytea, uuid, bytea, bytea, boolean, text)
  to service_role;

-- L'adresse d'un lien valide : rien pour un jeton inconnu, accepté, révoqué ou échu.
create or replace function public.adresse_d_une_invitation(p_hash bytea)
returns text
language sql
stable
security definer
set search_path = ''
as $$
  select l.invited_email
    from public.invite_link l
   where l.token_hash = p_hash and l.accepted_at is null and l.revoked_at is null
     and l.expires_at > pg_catalog.now();
$$;
comment on function public.adresse_d_une_invitation(bytea) is
  'L''adresse d''un lien valide (ni accepté, ni révoqué, ni échu), nulle sinon. Pour la route d''acceptation seule. service_role seul.';
revoke all on function public.adresse_d_une_invitation(bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.adresse_d_une_invitation(bytea) to service_role;
