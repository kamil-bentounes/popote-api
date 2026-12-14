-- ═══════════════════════════════════════════════════════════════════════════
-- 0606 · LE COMPTE SUPPRIMÉ (revue « œil frais » du parcours Entrer, E8 n° 11 ; spec § 4)
--
-- `DELETE /me` efface les sessions de la personne. Si sa réponse se perd et que l'appareil rejoue la requête avec le
-- même cookie, l'API ne trouvait plus rien et rendait `401 pas_de_session` : l'écran disait « Connecte-toi », comme si
-- rien ne s'était passé. Désormais l'effacement retient l'empreinte de chaque session encore ouverte, sans la
-- personne, et `public.raison_du_refus_de_session` dit `compte_supprime` pour ces empreintes (et `session_fermee`
-- comme `la_session_est_fermee` de 0524).
--
-- CE QUE ÇA APPREND : rien à qui invente un jeton ni à qui connaît une adresse (aucune empreinte ne correspond, et
-- l'empreinte n'est liée à aucune personne ni adresse). Seul l'appareil qui tenait une session OUVERTE au moment de la
-- suppression apprend que le compte est supprimé : une session déjà fermée ou échue garde `pas_de_session`. La ligne
-- vit 30 jours, comme une session fermée (`purge_login_session`) ; ensuite `pas_de_session`. Un départ échu
-- (`efface_un_compte_expire`) ne retient rien : le départ a déjà fermé les sessions.
--
-- COMPATIBLE avec l'appli en ligne : une table et une fonction neuves ; `efface_le_compte` et `purge_login_session`
-- gardent leur signature et leur effet, plus une ligne chacune. L'API en ligne appelle encore `la_session_est_fermee`,
-- qui reste ; elle partira avec la version qui suit.
--
-- DROITS : la table, à personne ; la fonction, `popote_api` seul (la lecture de la session se fait sous lui).
--
-- RETOUR ARRIÈRE (dans cet ordre) :
--   redéfinir `private.efface_le_compte(uuid, boolean)` avec le corps de 0290 ;
--   redéfinir `private.purge_login_session(timestamptz, integer)` avec le corps de 0139 ;
--   drop function public.raison_du_refus_de_session(bytea);
--   drop table private.jeton_de_compte_supprime;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les empreintes retenues ─────────────────────────────────────────────
create table private.jeton_de_compte_supprime (
  token_hash bytea primary key,
  deleted_at timestamptz not null default now()
);
comment on table private.jeton_de_compte_supprime is
  'L''empreinte des sessions ouvertes d''un compte au moment de sa suppression, sans la personne, 30 jours. Interne.';
alter table private.jeton_de_compte_supprime enable row level security;
alter table private.jeton_de_compte_supprime force row level security;
revoke all on table private.jeton_de_compte_supprime
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. La raison du refus ──────────────────────────────────────────────────
create function public.raison_du_refus_de_session(p_hash bytea)
returns text
language sql
stable
security definer
set search_path = ''
as $$
  select case
    when exists (
      select 1
        from public.login_session s
        join auth.users u on u.id = s.person_id
       where s.token_hash = p_hash
         and s.revoked_at is not null
         and (u.banned_until is null or u.banned_until <= pg_catalog.now())
         and u.deleted_at is null)
      then 'session_fermee'
    when exists (select 1 from private.jeton_de_compte_supprime j where j.token_hash = p_hash)
      then 'compte_supprime'
  end;
$$;
comment on function public.raison_du_refus_de_session(bytea) is
  'session_fermee, compte_supprime ou null, pour l''empreinte d''une session refusée ; n''écrit rien. popote_api seulement.';
revoke all on function public.raison_du_refus_de_session(bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.raison_du_refus_de_session(bytea) to popote_api;

-- ── 3. L'effacement retient les sessions ouvertes ──────────────────────────
-- Le corps de 0290, plus l'insertion des empreintes avant la suppression des sessions.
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

  -- E8 n° 11 : l'appareil dont la réponse s'est perdue saura que le compte est supprimé. Les sessions ouvertes
  -- seules : une session fermée ou échue était déjà refusée et n'en apprend pas plus.
  insert into private.jeton_de_compte_supprime (token_hash)
  select s.token_hash from public.login_session s
   where s.person_id = p_person and s.revoked_at is null and s.expires_at > pg_catalog.now()
  on conflict do nothing;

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
  'Efface l''accès de la personne (sessions, codes, clés d''accès, idempotence, notifications, réglages inscrits, clés du journal, ligne de départ et sa copie), retient l''empreinte de ses sessions ouvertes sans la personne et l''inscrit dans compte_a_supprimer. Interne.';
revoke all on function private.efface_le_compte(uuid, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 4. La purge les retire après 30 jours ──────────────────────────────────
-- Le corps de 0139, plus les empreintes retenues (peu nombreuses : une suppression de compte en laisse une poignée).
create or replace function private.purge_login_session(p_now timestamptz default now(), p_lot integer default 5000)
returns integer
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_total integer := 0;
  v_lot integer;
begin
  if p_lot is null or p_lot < 1 then
    raise exception 'La taille du lot doit être positive.' using errcode = 'invalid_parameter_value';
  end if;
  loop
    delete from public.login_session
     where id in (
       select id from public.login_session
        where revoked_at < p_now - interval '30 days' or expires_at < p_now - interval '30 days'
        order by id
        limit p_lot
          for update skip locked);
    get diagnostics v_lot = row_count;
    v_total := v_total + v_lot;
    exit when v_lot < p_lot;
  end loop;
  delete from private.jeton_de_compte_supprime where deleted_at < p_now - interval '30 days';
  raise notice 'purge des sessions de connexion : % ligne(s) effacee(s)', v_total;
  return v_total;
end;
$$;
comment on function private.purge_login_session(timestamptz, integer) is
  'Efface les sessions échues ou révoquées depuis plus de 30 jours, par lots, et rend leur nombre ; efface aussi les empreintes de comptes supprimés depuis plus de 30 jours. Lancée chaque nuit par pg_cron.';
revoke all on function private.purge_login_session(timestamptz, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
