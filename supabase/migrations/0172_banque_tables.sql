-- ═══════════════════════════════════════════════════════════════════════════
-- 0172 · LA BANQUE : LES TABLES ET LES DROITS (voie Banque K3a, migration K-M1 ; spec Budget § 11.1, § 11.2 ; décisions D4, D9, D16, D44)
--
-- Cinq tables :
--   `budget_bank_connection`    un consentement donné par une personne à une banque : joint (un par foyer) ou perso (autant que l'on veut) ;
--   `budget_bank_account`       ses comptes : seuls ceux que la personne a choisis restent, et pour eux seuls un `uid` chiffré ;
--   `budget_bank_secret`        la session de la banque, chiffrée (AES-256-GCM, côté application) : AUCUN DROIT, lue par fonction seulement ;
--   `budget_bank_authorization` la demande d'accord en cours (son secret n'y est qu'une empreinte) : AUCUN DROIT ;
--   `budget_bank_closure`       la file des sessions à fermer chez la banque : AUCUN DROIT.
--
-- Le foyer lit l'état de ses consentements (banque, fin, état) et les comptes choisis, jamais un secret. Les comptes proposés mais pas
-- encore choisis ne se voient que par celui qui choisit. Aucune écriture directe : les fonctions de K3b et K3c écrivent. Un « ne change
-- pas » est un déclencheur, jamais une politique : l'identité, le foyer, la banque et l'usage d'une connexion sont figés, sa version ne
-- saute pas, ses états suivent les seules transitions écrites.
--
-- DROITS : `select` à `authenticated` sur la première, et sur la deuxième par colonnes (jamais `identity_hmac` ni `uid_enc`) ; rien à personne sur les trois autres ; RLS activée et forcée partout.
-- COMPATIBLE avec l'appli en ligne : cinq tables neuves que rien n'appelle encore ; `public.export_my_data()` gagne deux clés.
-- RETOUR ARRIÈRE : `drop table public.budget_bank_closure, public.budget_bank_authorization, public.budget_bank_secret,
-- public.budget_bank_account, public.budget_bank_connection;` puis `drop function private.budget_garde_la_connexion()`,
-- `private.budget_garde_le_compte()`, `private.budget_garde_le_donneur()`, `private.budget_garde_le_demandeur()` et
-- `private.budget_garde_le_titulaire()`, puis `create or replace public.export_my_data()` avec la définition de 0170. Aucune donnée ne vit
-- encore dedans quand cette migration part.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.budget_bank_connection (
  id                       uuid primary key,
  household_id             uuid not null references public.household (id) on delete cascade,
  -- Nul : le donneur est parti, la ligne est coupée.
  granted_by               uuid references public.user_profile (id) on delete set null,
  -- `joint` : le compte du foyer, un seul vivant par foyer ; `personal` : celui d'une personne, sans plafond par foyer.
  account_use              text not null check (account_use in ('joint', 'personal')),
  aspsp_name               text not null check (char_length(aspsp_name) between 1 and 120),
  aspsp_country            text not null check (aspsp_country ~ '^[A-Z]{2}$'),
  state                    text not null check (state in ('choosing_account', 'reading', 'connected', 'unreachable', 'revoked', 'expired')),
  -- Renouveler, reprendre : la connexion que celle-ci remplace.
  supersedes_id            uuid references public.budget_bank_connection (id) on delete set null,
  required_psu_headers     text[] not null default '{}',
  valid_until              timestamptz,
  last_ok_read_at          timestamptz,
  last_error_at            timestamptz,
  unreachable_since        timestamptz,
  -- Six heures après un refus de débit de la banque.
  background_blocked_until timestamptz,
  revoked_at               timestamptz,
  version                  int not null default 1 check (version >= 1),
  created_at               timestamptz not null default now(),
  constraint budget_bank_connection_revocation check ((state = 'revoked') = (revoked_at is not null)),
  -- La cible de la clé étrangère composite d'un compte : un compte ne prend jamais l'usage d'une autre connexion que la sienne.
  constraint budget_bank_connection_usage unique (id, account_use)
);
-- Un seul joint vivant par foyer ; un perso n'a pas de plafond.
create unique index budget_bank_connection_une_vivante on public.budget_bank_connection (household_id)
  where account_use = 'joint' and state in ('reading', 'connected', 'unreachable');
-- Une candidate (le choix des comptes en cours) par personne et par usage.
create unique index budget_bank_connection_un_choix on public.budget_bank_connection (household_id, granted_by, account_use)
  where state = 'choosing_account';
create index budget_bank_connection_foyer_idx on public.budget_bank_connection (household_id, created_at desc);
create index budget_bank_connection_donneur_idx on public.budget_bank_connection (granted_by) where granted_by is not null;
create index budget_bank_connection_remplace_idx on public.budget_bank_connection (supersedes_id) where supersedes_id is not null;

create table public.budget_bank_account (
  id               uuid primary key,
  connection_id    uuid not null,
  -- Recopié de la connexion et contrôlé par la clé étrangère composite : jamais une ligne d'un autre usage que celui de sa connexion.
  account_use      text not null check (account_use in ('joint', 'personal')),
  -- Le titulaire d'un compte perso ; nul pour le joint. S'il part, ses comptes partent avec lui.
  owner_person_id  uuid references public.user_profile (id) on delete cascade,
  ordinal          smallint not null check (ordinal >= 0),
  last4            text not null check (last4 ~ '^[0-9A-Za-z]{4}$'),
  -- HMAC(clé de dédoublonnage, `identification_hash` du prestataire ; à défaut banque|pays|last4|kind) : l'identité locale du compte
  -- entre deux sessions, jamais l'identifiant lui-même.
  identity_hmac    bytea not null check (octet_length(identity_hmac) = 32),
  kind             text not null check (kind in ('CACC', 'CASH', 'CARD', 'LOAN', 'SVGS', 'OTHR')),
  chosen           boolean not null default false,
  -- L'`uid` du compte choisi, chiffré (contexte « budget_bank_account|uid|<id> ») ; nul tant qu'il n'est pas choisi.
  uid_enc          bytea,
  uid_key_id       smallint,
  constraint budget_bank_account_connexion foreign key (connection_id, account_use)
    references public.budget_bank_connection (id, account_use) on delete cascade,
  constraint budget_bank_account_ordre unique (connection_id, ordinal),
  constraint budget_bank_account_identite unique (connection_id, identity_hmac),
  constraint budget_bank_account_titulaire check ((account_use = 'personal') = (owner_person_id is not null)),
  constraint budget_bank_account_uid check ((uid_enc is not null) = (uid_key_id is not null) and (uid_enc is null or chosen))
);
-- Un seul compte choisi pour un joint ; plusieurs pour un perso.
create unique index budget_bank_account_un_choisi on public.budget_bank_account (connection_id)
  where chosen and account_use = 'joint';
create index budget_bank_account_titulaire_idx on public.budget_bank_account (owner_person_id) where owner_person_id is not null;
create index budget_bank_account_identite_idx on public.budget_bank_account (identity_hmac);

-- AUCUN DROIT : la session de la banque, lue par fonction seulement.
create table public.budget_bank_secret (
  connection_id uuid primary key references public.budget_bank_connection (id) on delete cascade,
  key_id        smallint not null,
  -- AES-256-GCM, contexte « budget_bank_secret|session|<connection_id> ».
  session_enc   bytea not null,
  updated_at    timestamptz not null default now()
);

-- AUCUN DROIT : la demande d'accord. Son identifiant est le `state` renvoyé par la banque ; son secret ne s'y garde qu'en empreinte.
create table public.budget_bank_authorization (
  id                 uuid primary key,
  household_id       uuid not null references public.household (id) on delete cascade,
  person_id          uuid not null references public.user_profile (id) on delete cascade,
  account_use        text not null check (account_use in ('joint', 'personal')),
  purpose            text not null check (purpose in ('new', 'renew', 'take_over')),
  supersedes_id      uuid references public.budget_bank_connection (id) on delete set null,
  aspsp_name         text not null check (char_length(aspsp_name) between 1 and 120),
  aspsp_country      text not null check (aspsp_country ~ '^[A-Z]{2}$'),
  secret_hash        bytea not null check (octet_length(secret_hash) = 32),
  -- L'adhésion : `user_profile.created_at` de la personne à la création de la demande (D30).
  membership_at      timestamptz not null,
  -- Ce qui a été annoncé avant l'accord (D33).
  disclosure_version smallint not null default 1,
  state              text not null check (state in ('pending', 'exchanging', 'refused', 'no_accounts', 'consumed', 'expired')),
  lease_until        timestamptz,
  expires_at         timestamptz not null,
  created_at         timestamptz not null default now(),
  consumed_at        timestamptz,
  -- Reprendre la demande d'un autre n'existe que pour le compte du foyer.
  constraint budget_bank_authorization_reprise check (purpose <> 'take_over' or account_use = 'joint'),
  constraint budget_bank_authorization_bail check ((state = 'exchanging') = (lease_until is not null)),
  constraint budget_bank_authorization_issue check ((state in ('refused', 'no_accounts', 'consumed')) = (consumed_at is not null)),
  constraint budget_bank_authorization_delai check (expires_at > created_at)
);
-- Jamais deux demandes vivantes : une pour le compte du foyer, une par personne pour ses comptes.
create unique index budget_bank_authorization_une_commune on public.budget_bank_authorization (household_id)
  where account_use = 'joint' and state in ('pending', 'exchanging');
create unique index budget_bank_authorization_une_par_personne on public.budget_bank_authorization (person_id)
  where account_use = 'personal' and state in ('pending', 'exchanging');
create index budget_bank_authorization_personne_idx on public.budget_bank_authorization (person_id);
create index budget_bank_authorization_foyer_idx on public.budget_bank_authorization (household_id);
create index budget_bank_authorization_remplace_idx on public.budget_bank_authorization (supersedes_id) where supersedes_id is not null;

-- AUCUN DROIT : la file des sessions à fermer chez la banque.
create table public.budget_bank_closure (
  id             uuid primary key default gen_random_uuid(),
  key_id         smallint not null,
  session_enc    bytea not null,
  -- Le contexte d'origine (« budget_bank_secret|session|<connexion> ») : SQL ne rechiffre pas, il GARDE le contexte.
  aad            text not null,
  attempts       smallint not null default 0 check (attempts >= 0),
  next_attempt_at timestamptz not null default now(),
  -- GARDE_DE_FERMETURE_JOURS : passé ce jour, la ligne s'efface même si la banque n'a pas répondu.
  purge_at       timestamptz not null default now() + interval '7 days',
  done_at        timestamptz
);
create index budget_bank_closure_a_faire_idx on public.budget_bank_closure (next_attempt_at) where done_at is null;
create index budget_bank_closure_purge_idx on public.budget_bank_closure (purge_at);

alter table public.budget_bank_connection enable row level security;
alter table public.budget_bank_connection force row level security;
alter table public.budget_bank_account enable row level security;
alter table public.budget_bank_account force row level security;
-- Les trois autres : RLS activée et forcée, aucune politique, aucun droit.
alter table public.budget_bank_secret enable row level security;
alter table public.budget_bank_secret force row level security;
alter table public.budget_bank_authorization enable row level security;
alter table public.budget_bank_authorization force row level security;
alter table public.budget_bank_closure enable row level security;
alter table public.budget_bank_closure force row level security;

-- Tout le foyer lit l'état de ses consentements.
create policy budget_bank_connection_lecture on public.budget_bank_connection for select to authenticated
  using (household_id = (select public.current_household()));
-- Les comptes choisis se lisent dans le foyer ; ceux qui ne sont que proposés, par celui qui choisit.
create policy budget_bank_account_lecture on public.budget_bank_account for select to authenticated
  using (exists (
    select 1 from public.budget_bank_connection c
     where c.id = budget_bank_account.connection_id
       and c.household_id = (select public.current_household())
       and (budget_bank_account.chosen or c.granted_by = (select auth.uid()))
  ));

revoke all on table public.budget_bank_connection, public.budget_bank_account, public.budget_bank_secret,
  public.budget_bank_authorization, public.budget_bank_closure
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_bank_connection to authenticated;
-- Par colonnes : ni l'identité du compte (`identity_hmac`) ni son `uid` chiffré ne se lisent d'un membre du foyer, même pour un compte choisi.
grant select (id, connection_id, account_use, owner_person_id, ordinal, last4, kind, chosen)
  on table public.budget_bank_account to authenticated;

-- ── Les gardes : ce qui ne change jamais, en déclencheur ───────────────────────────────────────────────────
-- Une clé étrangère `set null` met la ligne à jour sans toucher `version` : `granted_by` et `supersedes_id` peuvent devenir nuls, jamais
-- changer. Les états suivent les seules transitions écrites ; un état terminal ne revient jamais.
create function private.budget_garde_la_connexion() returns trigger
language plpgsql set search_path = '' as $$
begin
  if (new.id, new.household_id, new.account_use, new.aspsp_name, new.aspsp_country, new.created_at)
     is distinct from (old.id, old.household_id, old.account_use, old.aspsp_name, old.aspsp_country, old.created_at) then
    raise exception 'connexion_figee' using errcode = '23514';
  end if;
  if new.granted_by is distinct from old.granted_by and new.granted_by is not null then
    raise exception 'donneur_fige' using errcode = '23514';
  end if;
  if new.supersedes_id is distinct from old.supersedes_id and new.supersedes_id is not null then
    raise exception 'remplacement_fige' using errcode = '23514';
  end if;
  if new.version <> old.version and new.version <> old.version + 1 then
    raise exception 'version_sautee' using errcode = '23514';
  end if;
  if old.state = 'revoked' and new.revoked_at is distinct from old.revoked_at then
    raise exception 'revocation_figee' using errcode = '23514';
  end if;
  if new.state <> old.state and not (
       (old.state = 'choosing_account' and new.state in ('reading', 'revoked', 'expired'))
    or (old.state = 'reading' and new.state in ('connected', 'unreachable', 'revoked', 'expired'))
    or (old.state = 'connected' and new.state in ('unreachable', 'revoked', 'expired'))
    or (old.state = 'unreachable' and new.state in ('connected', 'revoked', 'expired'))
    or (old.state = 'expired' and new.state = 'revoked')
  ) then
    raise exception 'etat_interdit' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_bank_connection_garde before update on public.budget_bank_connection
  for each row execute function private.budget_garde_la_connexion();

-- L'identité d'un compte ne change jamais ; un compte choisi ne se désélectionne pas (il se supprime avec sa connexion).
-- `connection_id` peut changer : renouveler rattache le compte à la nouvelle connexion (K3b).
create function private.budget_garde_le_compte() returns trigger
language plpgsql set search_path = '' as $$
begin
  if (new.id, new.account_use, new.identity_hmac, new.kind, new.last4)
     is distinct from (old.id, old.account_use, old.identity_hmac, old.kind, old.last4) then
    raise exception 'compte_fige' using errcode = '23514';
  end if;
  if new.owner_person_id is distinct from old.owner_person_id then
    raise exception 'titulaire_fige' using errcode = '23514';
  end if;
  if old.chosen and not new.chosen then
    raise exception 'compte_choisi_fige' using errcode = '23514';
  end if;
  if new.connection_id is distinct from old.connection_id and not exists (
       select 1
         from public.budget_bank_connection ancienne, public.budget_bank_connection nouvelle
        where ancienne.id = old.connection_id and nouvelle.id = new.connection_id
          and nouvelle.household_id = ancienne.household_id
          and (new.owner_person_id is null or nouvelle.granted_by = new.owner_person_id)) then
    raise exception 'rattachement_interdit' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_bank_account_garde before update on public.budget_bank_account
  for each row execute function private.budget_garde_le_compte();

-- Les personnes d'une ligne sont du foyer de cette ligne : aucune clé étrangère ne le dit, `user_profile` n'ayant pas de clé (id, foyer).
-- Une fonction par table : un champ d'enregistrement absent fait échouer l'expression même derrière un `and`.
create function private.budget_garde_le_donneur() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.granted_by is not null and not exists (
       select 1 from public.user_profile u where u.id = new.granted_by and u.household_id = new.household_id) then
    raise exception 'donneur_hors_foyer' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_bank_connection_appartenance before insert on public.budget_bank_connection
  for each row execute function private.budget_garde_le_donneur();

create function private.budget_garde_le_demandeur() returns trigger
language plpgsql set search_path = '' as $$
begin
  if not exists (select 1 from public.user_profile u where u.id = new.person_id and u.household_id = new.household_id) then
    raise exception 'personne_hors_foyer' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_bank_authorization_appartenance before insert on public.budget_bank_authorization
  for each row execute function private.budget_garde_le_demandeur();

create function private.budget_garde_le_titulaire() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.owner_person_id is not null and not exists (
       select 1 from public.budget_bank_connection c where c.id = new.connection_id and c.granted_by = new.owner_person_id) then
    raise exception 'titulaire_hors_connexion' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_bank_account_appartenance before insert on public.budget_bank_account
  for each row execute function private.budget_garde_le_titulaire();

-- ── L'export de la personne connaît les consentements ───────────────────────────────────────────────────
-- Les consentements du foyer (sans secret : la session et les `uid` n'y sont pas) et ses demandes d'accord (sans l'empreinte du secret).
-- `export_my_data` est `security definer` : les droits des tables ne comptent pas ici.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_bank_connections\', (select coalesce(jsonb_agg(to_jsonb(c)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_bank_connection c, hh where c.household_id = hh.id),\n'
    || E'    \'budget_bank_authorizations\', (select coalesce(jsonb_agg(jsonb_build_object(\'id\', a.id, \'person_id\', a.person_id,\n'
    || E'                              \'account_use\', a.account_use, \'purpose\', a.purpose, \'aspsp_name\', a.aspsp_name,\n'
    || E'                              \'aspsp_country\', a.aspsp_country, \'state\', a.state, \'created_at\', a.created_at,\n'
    || E'                              \'expires_at\', a.expires_at)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_bank_authorization a, hh where a.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_bank_connections%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_bank_connections%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

revoke all on function private.budget_garde_la_connexion(), private.budget_garde_le_compte(),
  private.budget_garde_le_donneur(), private.budget_garde_le_demandeur(), private.budget_garde_le_titulaire()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
