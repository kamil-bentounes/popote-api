-- ═══════════════════════════════════════════════════════════════════════════
-- 0167 · L'ACCEPTATION SANS MOT DE PASSE : LA LECTURE DU LIEN, LE CODE D'INVITATION, LE COMPTE DE L'ADRESSE
--        (0.4bis S13a ; spec § 4 « Invitation », § 5.1 ; risque 9 ; amendement A5)
--
-- Quand l'hôte détient le jeton (lien de secours, `delivered_by_host`), le lien ne prouve plus la boîte de l'invité :
-- l'acceptation exige alors un code envoyé à l'adresse DE L'INVITATION. Cette migration pose ce qu'il faut pour le
-- demander et le vérifier, et les deux lectures de l'acceptation. L'acceptation elle-même est 0168.
--
--  - `login_code.purpose = 'invitation'` et `login_code.invitation_id` : un code d'invitation est LIÉ au lien. Il ne
--    connecte jamais (les fonctions de connexion et de réauthentification ne lisent que leur but), il n'a pas de
--    personne (l'invité n'a pas forcément de compte). Sa clé de compte est un HMAC de l'identifiant du lien : un seul
--    code actif par lien (index unique de 0160), et un renvoi qui change le jeton n'en ouvre pas un second.
--  - `public.lit_une_invitation` : l'état du lien SANS EFFET (ni `opened_at`, ni compteur), plus ce que l'acceptation
--    doit savoir avant d'appeler Auth : le foyer, `delivered_by_host`, si le foyer est complet. Jamais l'adresse.
--    Un lien valide sans adresse (reste de l'ancien chemin) se lit `inconnue` : l'adresse ne vient jamais du client.
--  - `public.demande_un_code_d_invitation` : écrit le code, révoque le précédent sauf s'il a moins de 60 s (un double
--    clic ne le tue pas), et rend l'adresse DU LIEN pour que le mail parte là, jamais à une adresse du client.
--  - `public.verifie_un_code_d_invitation` : vrai si le code est le bon, sans le consommer (la consommation est celle de
--    `accepte_invitation`, dans la transaction qui consomme le lien : une erreur après la preuve ne brûle pas le code).
--    Un faux code compte un essai (cinq au plus, ligne tuée au cinquième), un refus est un résultat, jamais une erreur.
--  - `public.compte_pour_acceptation` : le compte de l'adresse ; `compte_pour_invitation` (0089) sert l'appli en ligne et
--    garde sa signature. `externe` : SSO, anonyme, autre fournisseur, banni ou supprimé (jamais repris) ;
--    `en_suppression` : faux tant que la suppression de compte en deux temps n'existe pas.
--
-- DROITS : `service_role` seul exécute les cinq fonctions publiques (route publique, rôle de service). Les variantes à
-- horloge vivent dans `private`, fermées à tous les rôles (B19).
--
-- COMPATIBLE avec l'appli en ligne : une colonne nulle, un CHECK élargi (aucune valeur retirée), des fonctions neuves.
--
-- RETOUR ARRIÈRE (sans perte pour l'appli : un code se redemande) :
--   drop function public.compte_pour_acceptation(text);
--   drop function public.verifie_un_code_d_invitation(bytea, uuid, bytea, bytea);
--   drop function private.verifie_un_code_d_invitation(bytea, uuid, bytea, bytea, timestamptz);
--   drop function public.demande_un_code_d_invitation(bytea, uuid, bytea, bytea);
--   drop function private.demande_un_code_d_invitation(bytea, uuid, bytea, bytea, timestamptz);
--   drop function public.lit_une_invitation(bytea);
--   drop function private.lit_une_invitation(bytea, timestamptz);
--   delete from public.login_code where purpose = 'invitation';
--   drop index public.login_code_invitation_active_idx;
--   alter table public.login_code drop constraint login_code_but_invitation_check;
--   alter table public.login_code drop column invitation_id;
--   alter table public.login_code drop constraint login_code_purpose_check,
--     add constraint login_code_purpose_check check (purpose in ('login', 'reauth'));
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le code d'invitation : un but et un lien ─────────────────────────────
alter table public.login_code
  drop constraint login_code_purpose_check,
  add constraint login_code_purpose_check check (purpose in ('login', 'reauth', 'invitation')) not valid;
alter table public.login_code validate constraint login_code_purpose_check;

alter table public.login_code
  add column invitation_id uuid references public.invite_link (id) on delete cascade;
alter table public.login_code
  add constraint login_code_but_invitation_check check ((purpose = 'invitation') = (invitation_id is not null)) not valid;
alter table public.login_code validate constraint login_code_but_invitation_check;
-- Un seul code actif par lien, quelle que soit la clé de compte écrite.
create unique index login_code_invitation_active_idx on public.login_code (invitation_id)
  where purpose = 'invitation' and used_at is null and revoked_at is null;
comment on column public.login_code.invitation_id is
  'Le lien d''invitation d''un code d''invitation (purpose = invitation) ; nul pour les autres codes.';
create index login_code_invitation_id_idx on public.login_code (invitation_id) where invitation_id is not null;

-- ── 2. Lire un lien à accepter, sans effet ──────────────────────────────────
/* Un jeton inconnu rend la seule ligne `inconnue`. Le prénom de l'hôte ne se rend que pour un lien valide ou échu depuis
   moins de sept jours (comme `ouvre_une_invitation`). `foyer_complet` : le foyer a déjà ses places (lecture, sans verrou :
   `accepte_invitation` le revérifie sous le verrou du foyer). */
create or replace function private.lit_une_invitation(p_hash bytea, p_now timestamptz)
returns table (
  etat text, id uuid, household_id uuid, host_first_name text, invited_first_name text,
  delivered_by_host boolean, foyer_complet boolean
)
language sql
stable
security definer
set search_path = ''
as $$
  select e.etat, e.id, e.household_id,
         case when e.montre_l_hote then nullif(pg_catalog.btrim(p.display_name), '') end,
         e.invited_first_name, e.delivered_by_host,
         (select pg_catalog.count(*) from public.user_profile m where m.household_id = e.household_id)
           >= private.places_du_foyer()
    from (
      select case
               when l.accepted_at is not null then 'utilisee'
               when l.revoked_at is not null then 'revoquee'
               when l.expires_at <= p_now then 'expiree'
               when l.invited_email is null then 'inconnue'
               else 'valide'
             end as etat,
             l.id, l.household_id, l.created_by, l.invited_first_name, l.delivered_by_host,
             (l.accepted_at is null and l.revoked_at is null
              and l.expires_at + interval '7 days' > p_now) as montre_l_hote
        from public.invite_link l
       where l.token_hash = p_hash
    ) e
    left join public.user_profile p on p.id = e.created_by
  union all
  select 'inconnue', null::uuid, null::uuid, null, null, false, false
   where not exists (select 1 from public.invite_link l2 where l2.token_hash = p_hash);
$$;
comment on function private.lit_une_invitation(bytea, timestamptz) is
  'Variante à horloge de public.lit_une_invitation. Interne (tests).';
revoke all on function private.lit_une_invitation(bytea, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.lit_une_invitation(p_hash bytea)
returns table (
  etat text, id uuid, household_id uuid, host_first_name text, invited_first_name text,
  delivered_by_host boolean, foyer_complet boolean
)
language sql
stable
security definer
set search_path = ''
as $$
  select * from private.lit_une_invitation(p_hash, pg_catalog.now());
$$;
comment on function public.lit_une_invitation(bytea) is
  'État d''un lien par l''empreinte de son jeton, son foyer, les prénoms, delivered_by_host et foyer_complet ; aucun effet, jamais l''adresse. service_role seul.';
revoke all on function public.lit_une_invitation(bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.lit_une_invitation(bytea) to service_role;

-- ── 3. Demander un code d'invitation ────────────────────────────────────────
/* Rend `valide` (avec l'identifiant de demande EFFECTIF, si un code neuf vient d'être écrit, et l'adresse du lien) ou l'état
   d'un lien qui n'en reçoit pas (`inconnue`, `utilisee`, `revoquee`, `expiree`). Le lien se lit `for share` : une acceptation
   qui le consomme en même temps passe avant ou après, jamais entre les deux. Ordre des verrous : lien, puis ligne du code. */
create or replace function private.demande_un_code_d_invitation(
  p_hash bytea, p_code_request_id uuid, p_account_key bytea, p_code_hash bytea, p_now timestamptz
) returns table (etat text, demande uuid, nouveau boolean, adresse text)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_lien_id uuid;
  v_lien public.invite_link%rowtype;
  v_actif public.login_code%rowtype;
begin
  if p_hash is null or p_code_request_id is null or p_account_key is null or p_code_hash is null or p_now is null
     or pg_catalog.octet_length(p_hash) <> 32 or pg_catalog.octet_length(p_account_key) <> 32
     or pg_catalog.octet_length(p_code_hash) <> 32 then
    raise exception 'Paramètres invalides.' using errcode = 'invalid_parameter_value';
  end if;

  select l.id into v_lien_id from public.invite_link l where l.token_hash = p_hash;
  if not found then
    return query select 'inconnue'::text, null::uuid, false, null::text;
    return;
  end if;
  -- Deux demandes du même lien se suivent : sans cela, deux codes naîtraient ensemble (violation de l'index unique)
  -- ou la seconde révoquerait le code que la première vient d'écrire.
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('code_d_invitation'), pg_catalog.hashtext(v_lien_id::text));
  select * into v_lien from public.invite_link l where l.id = v_lien_id for share;
  if v_lien.accepted_at is not null or v_lien.revoked_at is not null or v_lien.expires_at <= p_now
     or v_lien.invited_email is null then
    return query select case
                          when v_lien.accepted_at is not null then 'utilisee'
                          when v_lien.revoked_at is not null then 'revoquee'
                          when v_lien.expires_at <= p_now then 'expiree'
                          else 'inconnue'
                        end, null::uuid, false, null::text;
    return;
  end if;

  select * into v_actif
    from public.login_code c
   where c.invitation_id = v_lien.id and c.purpose = 'invitation' and c.used_at is null and c.revoked_at is null
     for update;
  if found and v_actif.created_at > p_now - interval '60 seconds' and v_actif.attempts < 5 then
    return query select 'valide'::text, v_actif.id, false, v_lien.invited_email;
    return;
  end if;

  update public.login_code c
     set revoked_at = p_now
   where c.invitation_id = v_lien.id and c.purpose = 'invitation' and c.used_at is null and c.revoked_at is null;
  insert into public.login_code (id, account_key, person_id, code_hash, purpose, invitation_id, created_at, expires_at)
  values (p_code_request_id, p_account_key, null, p_code_hash, 'invitation', v_lien.id, p_now,
          p_now + interval '10 minutes');
  return query select 'valide'::text, p_code_request_id, true, v_lien.invited_email;
end;
$$;
comment on function private.demande_un_code_d_invitation(bytea, uuid, bytea, bytea, timestamptz) is
  'Variante à horloge de public.demande_un_code_d_invitation. Interne (tests).';
revoke all on function private.demande_un_code_d_invitation(bytea, uuid, bytea, bytea, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.demande_un_code_d_invitation(
  p_hash bytea, p_code_request_id uuid, p_account_key bytea, p_code_hash bytea
) returns table (etat text, demande uuid, nouveau boolean, adresse text)
language sql
volatile
security definer
set search_path = ''
as $$
  select * from private.demande_un_code_d_invitation(
    p_hash, p_code_request_id, p_account_key, p_code_hash, pg_catalog.now());
$$;
comment on function public.demande_un_code_d_invitation(bytea, uuid, bytea, bytea) is
  'Écrit un code lié au lien de ce jeton et révoque le précédent, sauf s''il a moins de 60 s ; rend (état du lien, identifiant de demande, code neuf, adresse DU LIEN). service_role seul.';
revoke all on function public.demande_un_code_d_invitation(bytea, uuid, bytea, bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.demande_un_code_d_invitation(bytea, uuid, bytea, bytea) to service_role;

-- ── 4. Vérifier un code d'invitation, sans le consommer ─────────────────────
/* Vrai seulement si la demande est un code d'invitation de CE lien, vivant (non utilisé, non révoqué, non échu, moins de cinq
   essais) et si l'empreinte est la bonne. Un faux code compte un essai ; le reste (demande inconnue, d'un autre lien, morte)
   ne compte rien : la ligne n'est pas à celui qui la nomme. */
create or replace function private.verifie_un_code_d_invitation(
  p_hash bytea, p_code_request_id uuid, p_account_key bytea, p_code_hash bytea, p_now timestamptz
) returns boolean
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_lien uuid;
  v_ligne public.login_code%rowtype;
begin
  if p_hash is null or p_code_request_id is null or p_account_key is null or p_code_hash is null or p_now is null
     or pg_catalog.octet_length(p_hash) <> 32 or pg_catalog.octet_length(p_account_key) <> 32
     or pg_catalog.octet_length(p_code_hash) <> 32 then
    raise exception 'Paramètres invalides.' using errcode = 'invalid_parameter_value';
  end if;

  select l.id into v_lien from public.invite_link l where l.token_hash = p_hash;
  if not found then
    return false;
  end if;
  select * into v_ligne
    from public.login_code c
   where c.id = p_code_request_id and c.account_key = p_account_key and c.purpose = 'invitation'
     and c.invitation_id = v_lien and c.used_at is null and c.revoked_at is null and c.expires_at > p_now
     and c.attempts < 5
     for update;
  if not found then
    return false;
  end if;
  if v_ligne.code_hash <> p_code_hash then
    update public.login_code c set attempts = c.attempts + 1 where c.id = v_ligne.id;
    return false;
  end if;
  return true;
end;
$$;
comment on function private.verifie_un_code_d_invitation(bytea, uuid, bytea, bytea, timestamptz) is
  'Variante à horloge de public.verifie_un_code_d_invitation. Interne (tests).';
revoke all on function private.verifie_un_code_d_invitation(bytea, uuid, bytea, bytea, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.verifie_un_code_d_invitation(
  p_hash bytea, p_code_request_id uuid, p_account_key bytea, p_code_hash bytea
) returns boolean
language sql
volatile
security definer
set search_path = ''
as $$
  select private.verifie_un_code_d_invitation(p_hash, p_code_request_id, p_account_key, p_code_hash, pg_catalog.now());
$$;
comment on function public.verifie_un_code_d_invitation(bytea, uuid, bytea, bytea) is
  'Dit si le code est le bon pour le lien de ce jeton, sans le consommer ; un faux code compte un essai (cinq au plus). Un refus est un résultat, jamais une exception. service_role seul.';
revoke all on function public.verifie_un_code_d_invitation(bytea, uuid, bytea, bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.verifie_un_code_d_invitation(bytea, uuid, bytea, bytea) to service_role;

-- ── 5. Le compte de l'adresse ───────────────────────────────────────────────
/* `p_adresse` est DÉJÀ normalisée. `a_un_profil` : un membre de foyer, jamais repris. `externe` : un compte qu'une invitation
   ne reprend jamais (SSO, anonyme, autre fournisseur que l'e-mail, banni, supprimé). Un compte sans profil et non externe est
   une reprise (orphelin d'une acceptation inachevée, ou personne partie d'un foyer). `en_suppression` : la table des
   suppressions en cours n'existe pas encore, la colonne est fixe. */
create or replace function public.compte_pour_acceptation(p_adresse text)
returns table (id uuid, a_un_profil boolean, externe boolean, en_suppression boolean)
language sql
stable
security definer
set search_path = ''
as $$
  select t.id, t.a_un_profil, t.externe, false
    from (
      select u.id,
             exists (select 1 from public.user_profile p where p.id = u.id) as a_un_profil,
             (   coalesce(u.is_sso_user, false) or coalesce(u.is_anonymous, false)
              or u.deleted_at is not null or coalesce(u.banned_until > pg_catalog.now(), false)
              or exists (select 1 from auth.identities i where i.user_id = u.id and i.provider <> 'email')) as externe
        from auth.users u
       where u.instance_id = '00000000-0000-0000-0000-000000000000'::uuid
         and pg_catalog.lower(u.email) = p_adresse
    ) t
   order by t.a_un_profil desc, t.id
   limit 1;
$$;
comment on function public.compte_pour_acceptation(text) is
  'Le compte de l''adresse normalisée : son identifiant, s''il est membre d''un foyer, s''il est externe (jamais repris), s''il est en suppression. service_role seul.';
revoke all on function public.compte_pour_acceptation(text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.compte_pour_acceptation(text) to service_role;
