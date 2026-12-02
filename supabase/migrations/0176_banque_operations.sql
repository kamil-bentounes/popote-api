-- ═══════════════════════════════════════════════════════════════════════════
-- 0176 · LA BANQUE : LES OPÉRATIONS LUES, LES SOLDES ET LES LECTURES (voie Banque K5b1, migration K-M2 ; spec Budget § 11.3 ; décisions D5, D29, D40, D44)
--
-- Trois tables :
--   `budget_bank_read`   une lecture chez la banque : son genre, son issue, ses requêtes et ses chargements (le quota se compte ici), un curseur chiffré ;
--   `budget_operation`   une opération lue : date, montant signé, libellé de 140 caractères, clé de dédoublonnage opaque (HMAC), état de rangement ;
--   `budget_balance`     le solde du compte JOINT seulement (le solde d'un compte perso n'est ni demandé ni gardé, spec § 11.3).
-- Une opération a un périmètre : `household` (le compte joint) ou `personal` (le compte d'une personne, avec son titulaire) ; le périmètre et le
-- titulaire ne changent jamais (un déclencheur, jamais une politique). Elle n'a que les champs que D5 garde : jamais l'IBAN, le nom du titulaire,
-- la contrepartie ni la référence brute de la banque.
--
-- Le foyer lit les opérations rangées (l'historique d'avant la mise en place, `history`, ne se montre jamais : D29) et les soldes ; il ne lit
-- ni la clé de dédoublonnage ni le curseur. Aucune écriture directe : les fonctions de K5b2 écrivent. Une opération rattachée à un compte est
-- du périmètre de ce compte (joint : foyer ; perso : son titulaire), du même foyer.
--
-- DÉBRANCHER : `private.budget_efface_les_donnees_lues` (crochet vide de 0175) reçoit son corps. Le joint : les opérations qui ne sont pas
-- validées et les soldes s'en vont, les validées restent sans compte (D29) ; les lectures restent, sans curseur (le quota les compte). Un perso :
-- toutes ses opérations et ses soldes (D44). Les règles apprises d'un perso attendent `budget_label_rule.owner_person_id` (C15).
-- `private.budget_apres_une_lecture` : crochet vide de la lecture (I3), que le classement remplace (C6).
--
-- DROITS : `select` à `authenticated` (par colonnes : ni `dedupe_key` ni `cursor_enc`) ; rien à personne d'autre ; RLS activée et forcée.
-- COMPATIBLE avec l'appli en ligne : trois tables neuves que rien n'appelle encore ; `public.export_my_data()` gagne une clé.
-- RETOUR ARRIÈRE : `drop table public.budget_balance, public.budget_operation, public.budget_bank_read;` puis `drop function
-- private.budget_garde_l_operation(), private.budget_garde_le_rattachement(), private.budget_garde_le_solde(),
-- private.budget_oublie_les_comptes_laisses(), private.budget_apres_une_lecture(uuid, uuid, uuid[])`, `create or replace private.budget_efface_les_donnees_lues(uuid, boolean)` avec le
-- corps vide de 0175, et `create or replace public.export_my_data()` avec la définition de 0175.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.budget_bank_read (
  id                uuid primary key,
  connection_id     uuid not null references public.budget_bank_connection (id) on delete cascade,
  -- Nul pour un tour du consentement ; un compte pour « Actualiser ». Le compte parti, la ligne reste pour le quota.
  account_id        uuid references public.budget_bank_account (id) on delete set null,
  -- La personne qui a demandé « Actualiser » ; nulle pour les tours planifiés.
  requested_by      uuid references public.user_profile (id) on delete set null,
  kind              text not null check (kind in ('morning', 'evening', 'retry', 'user')),
  -- Vrai quand les en-têtes `Psu-*` ont été envoyés : une lecture avec la personne ne compte pas dans le quota.
  with_psu          boolean not null,
  started_at        timestamptz not null default now(),
  finished_at       timestamptz,
  outcome           text not null default 'running'
                    check (outcome in ('running', 'ok', 'partial', 'unreachable', 'rate_limited', 'lost_access', 'failed')),
  request_count     smallint not null default 0 check (request_count >= 0),
  fetch_count       smallint not null default 0 check (fetch_count >= 0),
  pending_count     int not null default 0 check (pending_count >= 0),
  new_count         int not null default 0 check (new_count >= 0),
  pages             smallint not null default 0 check (pages >= 0),
  cursor_enc        bytea,
  cursor_expires_at timestamptz,
  constraint budget_bank_read_fin check ((outcome = 'running') = (finished_at is null)),
  constraint budget_bank_read_curseur check ((cursor_enc is null) = (cursor_expires_at is null))
);
-- Une seule lecture en cours par consentement.
create unique index budget_bank_read_une_en_cours on public.budget_bank_read (connection_id) where outcome = 'running';
create index budget_bank_read_quota_idx on public.budget_bank_read (connection_id, started_at desc);
create index budget_bank_read_compte_idx on public.budget_bank_read (account_id, started_at desc) where account_id is not null;

create table public.budget_operation (
  id             uuid primary key default gen_random_uuid(),
  household_id   uuid not null references public.household (id) on delete cascade,
  -- Le compte parti (débrancher), l'opération validée reste sans compte.
  account_id     uuid references public.budget_bank_account (id) on delete set null,
  scope          text not null default 'household' check (scope in ('household', 'personal')),
  -- Le titulaire d'une opération perso ; s'il part, ses opérations partent avec lui.
  owner_person_id uuid references public.user_profile (id) on delete cascade,
  op_date        date not null,
  amount_cents   bigint not null,
  label          text not null check (char_length(label) <= 140),
  -- HMAC-SHA-256 de la référence de la banque, ou des champs gardés et du rang : opaque, jamais la référence brute.
  dedupe_key     bytea not null check (octet_length(dedupe_key) = 32),
  read_id        uuid references public.budget_bank_read (id) on delete set null,
  state          text not null default 'history' check (state in ('history', 'proposed', 'to_tell', 'validated')),
  undated        boolean not null default false,
  created_at     timestamptz not null default now(),
  constraint budget_operation_perimetre check ((scope = 'personal') = (owner_person_id is not null))
);
-- Dédoublonner sur le foyer (joint) ou sur le titulaire (perso), pas sur le compte : une opération validée garde son foyer quand son compte
-- s'en va, et la relire après une reconnexion ne la compte pas deux fois. La clé porte l'identité du compte, pas son identifiant.
create unique index budget_operation_dedoublonnage_joint on public.budget_operation (household_id, dedupe_key) where scope = 'household';
create unique index budget_operation_dedoublonnage_perso on public.budget_operation (owner_person_id, dedupe_key) where scope = 'personal';
create index budget_operation_liste_idx on public.budget_operation (household_id, op_date desc, id);
create index budget_operation_titulaire_idx on public.budget_operation (owner_person_id) where owner_person_id is not null;
create index budget_operation_lecture_idx on public.budget_operation (read_id) where read_id is not null;
create index budget_operation_compte_idx on public.budget_operation (account_id) where account_id is not null;

create table public.budget_balance (
  account_id          uuid primary key references public.budget_bank_account (id) on delete cascade,
  balance_cents       bigint not null,
  pending_debit_cents bigint not null default 0,
  -- Les charges fixes rapprochées d'un débit en attente : leurs identifiants seuls, jamais un libellé ni un montant par ligne.
  pending_charge_ids  uuid[] not null default '{}',
  balance_kind        text not null check (balance_kind in ('ITBD', 'CLBD', 'OPBD', 'ITAV', 'CLAV')),
  read_at             timestamptz not null
);

alter table public.budget_bank_read enable row level security;
alter table public.budget_bank_read force row level security;
alter table public.budget_operation enable row level security;
alter table public.budget_operation force row level security;
alter table public.budget_balance enable row level security;
alter table public.budget_balance force row level security;

create policy budget_bank_read_lecture on public.budget_bank_read for select to authenticated
  using (exists (
    select 1 from public.budget_bank_connection c
     where c.id = budget_bank_read.connection_id and c.household_id = (select public.current_household())));
-- L'historique d'avant la mise en place ne se montre jamais ; le reste des opérations se lit dans le foyer, celles d'un compte perso aussi.
create policy budget_operation_lecture on public.budget_operation for select to authenticated
  using (household_id = (select public.current_household()) and state <> 'history');
create policy budget_balance_lecture on public.budget_balance for select to authenticated
  using (exists (
    select 1 from public.budget_bank_account a
      join public.budget_bank_connection c on c.id = a.connection_id
     where a.id = budget_balance.account_id and c.household_id = (select public.current_household())));

revoke all on table public.budget_bank_read, public.budget_operation, public.budget_balance
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select (id, connection_id, account_id, requested_by, kind, with_psu, started_at, finished_at, outcome, request_count, fetch_count,
              pending_count, new_count, pages)
  on table public.budget_bank_read to authenticated;
grant select (id, household_id, account_id, scope, owner_person_id, op_date, amount_cents, label, read_id, state, undated, created_at)
  on table public.budget_operation to authenticated;
grant select on table public.budget_balance to authenticated;

-- ── Les gardes ────────────────────────────────────────────────────────────────────────────────────────────
-- Le périmètre, le titulaire, le foyer et la clé d'une opération ne changent jamais ; le compte ne passe qu'à nul (la clé étrangère).
create function private.budget_garde_l_operation() returns trigger
language plpgsql set search_path = '' as $$
begin
  if (new.id, new.household_id, new.scope, new.owner_person_id, new.dedupe_key)
     is distinct from (old.id, old.household_id, old.scope, old.owner_person_id, old.dedupe_key) then
    raise exception 'operation_figee' using errcode = '23514';
  end if;
  if new.account_id is distinct from old.account_id and new.account_id is not null then
    raise exception 'compte_fige' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_operation_garde before update on public.budget_operation
  for each row execute function private.budget_garde_l_operation();

-- Une opération rattachée à un compte a le périmètre de ce compte, dans son foyer : joint -> foyer ; perso -> son titulaire.
create function private.budget_garde_le_rattachement() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.account_id is not null and not exists (
       select 1
         from public.budget_bank_account a join public.budget_bank_connection c on c.id = a.connection_id
        where a.id = new.account_id and c.household_id = new.household_id
          and ((a.account_use = 'joint' and new.scope = 'household')
               or (a.account_use = 'personal' and new.scope = 'personal' and a.owner_person_id = new.owner_person_id))) then
    raise exception 'operation_hors_compte' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_operation_rattachement before insert on public.budget_operation
  for each row execute function private.budget_garde_le_rattachement();

-- Seul un compte joint a un solde.
create function private.budget_garde_le_solde() returns trigger
language plpgsql set search_path = '' as $$
begin
  if not exists (select 1 from public.budget_bank_account a where a.id = new.account_id and a.account_use = 'joint') then
    raise exception 'solde_hors_joint' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_balance_garde before insert or update of account_id on public.budget_balance
  for each row execute function private.budget_garde_le_solde();

-- Un renouvellement ou une reprise a rattaché les comptes qui suivent à la nouvelle connexion : ceux de l'ancienne qui n'ont pas suivi ne
-- gardent rien de ce qui a été lu (D44 pour un perso ; pour le joint, les opérations validées restent, sans compte) et s'en vont.
create function private.budget_oublie_les_comptes_laisses() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_perso constant boolean := new.account_use = 'personal';
begin
  -- Jamais les données d'une connexion encore vivante : la remplacée est déjà révoquée ou expirée.
  if not exists (select 1 from public.budget_bank_connection c
                  where c.id = new.supersedes_id and c.state in ('revoked', 'expired')) then
    return null;
  end if;
  delete from public.budget_operation o using public.budget_bank_account a
   where o.account_id = a.id and a.connection_id = new.supersedes_id and (v_perso or o.state <> 'validated');
  delete from public.budget_balance b using public.budget_bank_account a
   where b.account_id = a.id and a.connection_id = new.supersedes_id;
  delete from public.budget_bank_account where connection_id = new.supersedes_id;
  return null;
end $$;
create trigger budget_connexion_comptes_laisses after update of state on public.budget_bank_connection
  for each row when (old.state = 'choosing_account' and new.state = 'reading' and new.supersedes_id is not null)
  execute function private.budget_oublie_les_comptes_laisses();

-- ── Les crochets ──────────────────────────────────────────────────────────────────────────────────────────
-- I3 : classer, reconnaître un virement, mettre « à ranger » en file. Vide ici ; le classement (C6) le remplace, à signature égale.
create function private.budget_apres_une_lecture(p_household uuid, p_read uuid, p_new_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
begin
  null;
end $$;

-- Débrancher : ce qui a été lu s'en va. Le joint garde ses opérations validées (sans compte) ; un perso ne garde rien.
create or replace function private.budget_efface_les_donnees_lues(p_connection uuid, p_tout boolean) returns void
language plpgsql set search_path = '' as $$
begin
  delete from public.budget_operation o
   using public.budget_bank_account a
   where o.account_id = a.id and a.connection_id = p_connection and (p_tout or o.state <> 'validated');
  delete from public.budget_balance b using public.budget_bank_account a
   where b.account_id = a.id and a.connection_id = p_connection;
  -- Les lectures restent : elles ne portent que des compteurs, et le quota de la banque se compte par personne, pas par connexion.
  -- Un perso part en entier (D44) : la lecture ne dit plus ni quel compte ni combien d'opérations ; il reste les dates et le coût pour le quota.
  update public.budget_bank_read
     set cursor_enc = null, cursor_expires_at = null,
         account_id = case when p_tout then null else account_id end,
         new_count = case when p_tout then 0 else new_count end,
         pending_count = case when p_tout then 0 else pending_count end
   where connection_id = p_connection;
end $$;

-- ── L'export de la personne connaît les opérations ───────────────────────────────────────────────────────
-- Celles du joint et celles de ses propres comptes perso, jamais celles de l'autre ; sans clé de dédoublonnage. Le solde ne s'exporte pas : il n'est pas une donnée de la personne.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_operations\', (select coalesce(jsonb_agg(jsonb_build_object(\'id\', o.id, \'scope\', o.scope,\n'
    || E'                              \'owner_person_id\', o.owner_person_id, \'op_date\', o.op_date, \'amount_cents\', o.amount_cents,\n'
    || E'                              \'label\', o.label, \'state\', o.state, \'undated\', o.undated, \'created_at\', o.created_at)),\n'
    || E'                              \'[]\'::jsonb)\n'
    || E'                            from public.budget_operation o, hh\n'
    || E'                           where o.household_id = hh.id and o.state <> \'history\'\n'
    || E'                             and (o.scope = \'household\' or o.owner_person_id = auth.uid()))\n';
begin
  if v_corps not like '%budget_operations%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_operations%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

revoke all on function private.budget_garde_l_operation(), private.budget_garde_le_rattachement(), private.budget_garde_le_solde(),
  private.budget_oublie_les_comptes_laisses(), private.budget_apres_une_lecture(uuid, uuid, uuid[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;
