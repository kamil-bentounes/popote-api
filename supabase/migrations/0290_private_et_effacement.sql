-- ═══════════════════════════════════════════════════════════════════════════
-- 0290 · LE SCHÉMA `private` OUVERT, LE REGISTRE DE L'EFFACEMENT DES RÉGLAGES (plan Foyer et réglages, G0a, migration GM0 ;
--        amendement E-A6)
--
-- 0136 a retiré `usage` sur `private` à tous les rôles de l'appli. Les réglages ont des fonctions `security invoker` qui
-- appellent des fonctions de `private` (une fonction `invoker` s'exécute avec les droits de son appelant), et le script
-- du propriétaire passe par `popote_internal` : les deux rôles retrouvent `usage`. Rien ne s'ouvre pour autant : chaque
-- fonction de `private` garde son `revoke execute` et aucune table n'y a de droit. Une fonction créée sans `revoke` serait
-- exécutable par `public` (le privilège par défaut de PostgreSQL, qu'un réglage propre au schéma ne peut pas retirer) :
-- `tests/integration/test_surface.py` lit le catalogue et tient la liste écrite de ce qui s'exécute.
--
-- L'effacement avec Auth en panne (E-A6) : `efface_mes_donnees` supprime le profil mais pas `auth.users`, donc la cascade
-- des clés étrangères vers `auth.users` ne suffit pas. Chaque migration des réglages inscrit ses tables par
-- `private.inscrit_a_efface(table, colonne)` ; `private.efface_les_donnees_reglages(p_person)` supprime les lignes de la
-- personne dans chacune ; `private.efface_le_compte` l'appelle quand elle existe (`to_regprocedure`, comme le crochet
-- push), sous le verrou de la personne déjà pris. Une colonne inscrite est une colonne `uuid` d'une table.
--
-- DROITS : `usage` sur `private` à `authenticated` et `popote_internal` ; le registre et les deux fonctions, à personne.
-- COMPATIBLE avec l'appli en ligne : objets neufs ; `efface_le_compte` garde sa signature, et son effet tant que le
-- registre est vide.
-- RETOUR ARRIÈRE : redéfinir `private.efface_le_compte(uuid, boolean)` avec le corps de 0184 ;
--   drop function private.efface_les_donnees_reglages(uuid), private.inscrit_a_efface(regclass, name);
--   drop table private.efface_registre;
--   revoke usage on schema private from authenticated, popote_internal;
-- (après le retrait des migrations qui inscrivent leurs tables : leur effacement repasse sinon par la seule cascade).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le schéma ────────────────────────────────────────────────────────────
grant usage on schema private to authenticated, popote_internal;

-- ── 2. Le registre ──────────────────────────────────────────────────────────
-- Une table peut inscrire plusieurs colonnes : chacune est un choix écrit (l'auteur d'une ligne n'en est pas toujours
-- le propriétaire).
create table private.efface_registre (
  tab regclass not null,
  col name not null,
  primary key (tab, col)
);
comment on table private.efface_registre is
  'Les colonnes de personne dont les lignes partent avec le compte, même quand auth.users reste (Auth en panne). Interne.';
revoke all on table private.efface_registre
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create function private.inscrit_a_efface(p_tab regclass, p_col name)
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_type regtype;
begin
  if p_tab is null or p_col is null then
    raise exception 'Une table et une colonne sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  if (select c.relkind from pg_catalog.pg_class c where c.oid = p_tab) not in ('r', 'p') then
    raise exception '% n''est pas une table.', p_tab using errcode = 'wrong_object_type';
  end if;
  select a.atttypid into v_type
  from pg_catalog.pg_attribute a
  where a.attrelid = p_tab and a.attname = p_col and a.attnum > 0 and not a.attisdropped;
  if v_type is null then
    raise exception '% n''a pas de colonne %.', p_tab, p_col using errcode = 'undefined_column';
  end if;
  if v_type <> 'uuid'::regtype then
    raise exception '%.% n''est pas une personne (uuid).', p_tab, p_col using errcode = 'datatype_mismatch';
  end if;
  insert into private.efface_registre (tab, col) values (p_tab, p_col) on conflict do nothing;
end;
$$;
comment on function private.inscrit_a_efface(regclass, name) is
  'Inscrit une colonne uuid d''une table au registre de l''effacement. Appelée par les migrations. Interne.';
revoke all on function private.inscrit_a_efface(regclass, name)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create function private.efface_les_donnees_reglages(p_person uuid)
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  r record;
begin
  if p_person is null then
    raise exception 'Une personne est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  -- Sous `search_path = ''`, une `regclass` s'écrit qualifiée de son schéma.
  for r in select tab, col from private.efface_registre order by tab::text, col loop
    execute pg_catalog.format('delete from %s where %I = $1', r.tab, r.col) using p_person;
  end loop;
end;
$$;
comment on function private.efface_les_donnees_reglages(uuid) is
  'Supprime les lignes de la personne dans chaque colonne de private.efface_registre. Appelée par efface_le_compte. Interne.';
revoke all on function private.efface_les_donnees_reglages(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. L'effacement du compte appelle le crochet ────────────────────────────
-- Le corps de 0184, plus l'appel au crochet des réglages après celui du push.
create or replace function private.efface_le_compte(p_person uuid, p_existait boolean)
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_parti boolean;
begin
  if p_person is null or p_existait is null then
    raise exception 'Une personne et son état sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  perform private.verrouille_la_personne(p_person);

  -- B7 : plus aucune clé de la personne dans le journal. Avant `compte_supprime`, qui n'en porte pas.
  update public.security_event set account_key = null, ip_hash = null
  where person_id = p_person and (account_key is not null or ip_hash is not null);

  -- Les sessions d'abord (celles de l'API, puis celles de GoTrue : B9), les clés d'accès ensuite : la session née d'une clé
  -- se ferme avec elle (amendement 25).
  delete from public.login_session where person_id = p_person;
  perform private.ferme_les_sessions_auth(p_person);

  delete from public.login_code where person_id = p_person;
  delete from public.webauthn_challenge where person_id = p_person;
  delete from public.webauthn_credential where person_id = p_person;
  delete from public.webauthn_user where person_id = p_person;
  delete from public.idempotency_key where person_id = p_person;

  if pg_catalog.to_regprocedure('private.efface_les_donnees_push(uuid)') is not null then
    execute 'select private.efface_les_donnees_push($1)' using p_person;
  end if;
  if pg_catalog.to_regprocedure('private.efface_les_donnees_reglages(uuid)') is not null then
    execute 'select private.efface_les_donnees_reglages($1)' using p_person;
  end if;

  -- La copie ne survit pas à l'effacement, même quand la suppression du compte Auth échoue ensuite.
  delete from public.account_departure where person_id = p_person returning true into v_parti;

  -- Le compte Auth reste à vider : la ligne le dit, sans adresse ni nom.
  insert into public.compte_a_supprimer (person_id)
  select u.id from auth.users u where u.id = p_person
  on conflict do nothing;

  -- Le second appel ne trouve plus ni profil ni ligne de départ : un seul événement.
  if p_existait or v_parti then
    perform private.ecrit_evenement('compte_supprime', p_person);
  end if;
end;
$$;
comment on function private.efface_le_compte(uuid, boolean) is
  'Efface l''accès de la personne (sessions, codes, clés d''accès, idempotence, notifications, réglages inscrits, clés du journal, ligne de départ et sa copie) et l''inscrit dans compte_a_supprimer. Interne.';
revoke all on function private.efface_le_compte(uuid, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
