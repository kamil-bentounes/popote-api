-- ═══════════════════════════════════════════════════════════════════════════
-- 0171 · SUPPRIMER SON COMPTE : CODES, CLÉS, LIENS, ET LA SUPPRESSION D'AUTH QUI SE TERMINE SEULE
--        (0.4bis S14 ; spec § 4, § 7.7 ; amendements 3, 12, 25, 28 ; A1, A5, A6 ; amendement 33 du Budget)
--
-- `public.efface_mes_donnees()` (0145) garde sa signature, ses droits et son effet sur les tables de l'appli en ligne ; son
-- corps est éclaté en trois fonctions privées (A6) pour que « quitter le foyer » et « retirer un membre » (0.4ter) en
-- réutilisent une partie sans fermer de sessions :
--  - `private.revoque_les_liens_de(p_person)` : révoque les liens en attente de la personne, efface prénom et adresse de
--    l'invité sur tous ses liens, supprime les codes d'invitation de ces liens. AVANT la suppression du profil :
--    `invite_link.created_by` passe à null avec lui (0142) et plus rien ne la désignerait.
--  - `private.sort_du_foyer(p_person)` : les lignes 141 à 237 de 0145, sans changer une ligne de logique, avec
--    `v_uid := p_person`. Rend vrai si le profil existait.
--  - `private.efface_le_compte(p_person, p_existait)` : verrou de personne, clés du journal, sessions de l'API et de GoTrue,
--    puis codes, défis, clés d'accès et identifiant WebAuthn (les sessions d'abord : amendement 25), lignes d'idempotence,
--    inscription dans `compte_a_supprimer`, événement `compte_supprime`.
--  - `public.efface_mes_donnees()` : les trois verrous dans l'ordre foyer, invitation du foyer, personne, puis les trois
--    fonctions. Une session ouverte ou une clé enregistrée en parallèle attend le verrou, puis est refusée ou emportée.
--
-- `public.compte_a_supprimer` : la personne dont les données sont parties et dont le compte Auth reste à vider. L'inscription
-- se fait DANS la transaction de l'effacement (la route n'a pas à la faire : un arrêt entre deux ne laisse aucun compte
-- sans reprise). La ligne ne porte ni adresse ni nom ; elle part avec `auth.users` (clé étrangère en cascade). Une personne
-- inscrite n'entre plus (`personne_peut_entrer`) et n'est pas reprise par une invitation (`compte_pour_acceptation`).
--
-- Reliquats de S12 et S13 : `compte_pour_acceptation.en_suppression` se branche ; le code d'invitation d'un lien est
-- plafonné à cinq par 24 heures (état `plafond`) : sans cela l'hôte, qui détient le jeton du lien de secours, demandait un
-- code par minute et en devinait un en quelques jours.
--
-- DROITS : `efface_mes_donnees` à `authenticated` seul (inchangé). Les fonctions de `private`, à personne. La table, à
-- personne (RLS activée et forcée, aucune politique). `comptes_a_supprimer` : `service_role` seul.
--
-- COMPATIBLE avec l'appli en ligne : `delete_my_account()` appelle toujours `efface_mes_donnees()`, puis supprime
-- `auth.users` : la ligne inscrite part avec lui. Tables de l'appli : mêmes effets (test différentiel, `tests/db`).
--
-- RETOUR ARRIÈRE (le déplacement est sans perte) :
--   create or replace public.efface_mes_donnees() avec le corps de 0145 ; drop function private.efface_le_compte(uuid, boolean),
--   private.sort_du_foyer(uuid), private.revoque_les_liens_de(uuid), private.refuse_un_profil_en_suppression() (et son déclencheur
--   user_profile_refuse_en_suppression), public.comptes_a_supprimer(integer) ;
--   drop table public.compte_a_supprimer ; redéfinir private.personne_peut_entrer
--   (0149), public.compte_pour_acceptation (0167) et private.demande_un_code_d_invitation (0167) avec leurs corps d'avant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. La table des suppressions à finir ────────────────────────────────────
create table public.compte_a_supprimer (
  person_id  uuid primary key references auth.users (id) on delete cascade,
  created_at timestamptz not null default now()
);
comment on table public.compte_a_supprimer is
  'Personnes dont les données sont effacées et dont le compte Auth reste à supprimer. Ni adresse ni nom ; la ligne part avec auth.users.';
alter table public.compte_a_supprimer enable row level security;
alter table public.compte_a_supprimer force row level security;
revoke all on table public.compte_a_supprimer from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. Les liens de la personne ─────────────────────────────────────────────
/* À appeler avant la suppression du profil. Le prénom et l'adresse de l'invité sont la donnée d'un tiers : ils partent
   de tous les liens de la personne, y compris les liens déjà terminés. Un code d'invitation dont le lien est révoqué ne sert à
   rien : il part avec lui. */
create or replace function private.revoque_les_liens_de(p_person uuid)
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
begin
  if p_person is null then
    raise exception 'Une personne est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  update public.invite_link l
     set revoked_at = case when l.accepted_at is null and l.revoked_at is null then pg_catalog.now() else l.revoked_at end,
         invited_email = null, invited_first_name = null
   where l.created_by = p_person
     and (l.invited_email is not null or l.invited_first_name is not null
          or (l.accepted_at is null and l.revoked_at is null));
  -- Le prénom que l'hôte avait saisi pour elle ne reste pas sur le lien qu'elle a accepté.
  update public.invite_link l set invited_first_name = null
   where l.accepted_by = p_person and l.invited_first_name is not null;
  delete from public.login_code c
   where c.purpose = 'invitation'
     and c.invitation_id in (select l.id from public.invite_link l where l.created_by = p_person);
end;
$$;
comment on function private.revoque_les_liens_de(uuid) is
  'Révoque les liens en attente de la personne et efface prénom et adresse de l''invité sur tous ses liens. Avant la suppression du profil. Interne.';
revoke all on function private.revoque_les_liens_de(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Sortir du foyer : le corps de 0145, sans la fermeture des sessions ───
/* Les lignes 141 à 237 de 0145, mot pour mot. `v_uid` vaut la personne passée ; rien d'autre dans ce bloc ne lit `auth.uid()`
   (`retire_charge` lit `current_household()`, le foyer de l'appelant). Le verrou du foyer est réentrant : l'appelant le tient déjà. */
create or replace function private.sort_du_foyer(p_person uuid)
returns boolean
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare v_uid uuid := p_person; v_hh uuid; v_existait boolean := false; ch uuid; m date; retirees uuid[] := '{}';
begin
  if p_person is null then
    raise exception 'Une personne est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  select household_id into v_hh from public.user_profile where id = v_uid;

  /* Le verrou du foyer AVANT la première écriture : la fonction écrit désormais
     dans `saisie`, `cloture_choix` et `facture`. Sans lui, un départ pendant un
     « Revenir dessus » s'interbloquait. */
  perform public.verrou_du_foyer(v_hh);

  /* Ses charges à lui seul s'en vont avec lui : plus personne ne les porte, et
     elles resteraient dans le budget de Kamil comme une dépense sans propriétaire.
     `retire_charge` fait le tri : les lignes des mois ouverts et leurs saisies
     partent, la charge avec si elle n'a pas d'histoire ; sinon elle s'arrête, et
     les mois clôturés, confirmés ou payés restent tels quels. AVANT la
     suppression du profil : elle lit `current_household()`. Le dernier membre n'a
     pas à le faire, le foyer entier part. */
  if v_hh is not null and exists (select 1 from public.user_profile
                                  where household_id = v_hh and id <> v_uid) then
    for ch in
      select c.id from public.charge c
      where c.household_id = v_hh and c.archive_le is null
        and exists (select 1 from public.charge_participant p
                    where p.charge_id = c.id and p.user_profile_id = v_uid)
        and not exists (select 1 from public.charge_participant p
                        where p.charge_id = c.id and p.user_profile_id <> v_uid)
    loop
      perform public.retire_charge(ch, true);
      retirees := retirees || ch;
      /* `retire_charge` ne retire jamais un ajustement, et la charge qui a une
         histoire s'archive : le recalage de son archivage vient de poser, sur le mois
         courant, un ajustement qui porte les parts de la partante seule. Personne ne
         le repartagerait (`refige_pour` ne lit que `modele`) : il compterait dans le
         mois, dans le reste de personne. Ce qui n'est ni confirmé, ni réglé, ni dans
         un mois clôturé part avec elle. */
      delete from public.depense d
      where d.charge_id = ch and d.confirme_le is null and d.regle_le is null
        and not exists (select 1 from public.cloture k
                        where k.household_id = v_hh and k.mois = d.mois);
    end loop;
  end if;

  if v_hh is not null then
    /* Le détail part, le total reste : les saisies des lignes dont il est le
       seul à porter une part, dans tous les mois, clôturés compris. Le montant
       confirmé de la ligne reste : c'est le fait comptable du mois. */
    delete from public.saisie s
    where s.household_id = v_hh
      and exists (select 1 from public.depense_part p
                  where p.depense_id = s.depense_id and p.user_profile_id = v_uid)
      and not exists (select 1 from public.depense_part p
                      where p.depense_id = s.depense_id and p.user_profile_id <> v_uid);

    /* Son revenu part avec son compte (`revenu` en cascade) : son reste ne se
       redirait plus. Il garde `versement_id` : c'est par lui que « Revenir
       dessus » épargne son versement, l'argent restant dans la poche. */
    update public.cloture_choix set reste_cents = null
    where household_id = v_hh and user_profile_id = v_uid;
  end if;

  /* 0090 : ses comptes perso partent AVANT son profil. Supprimer le profil
     mettait `titulaire_id` à null, ce que `compte_titulaire_coherent` refuse. */
  delete from public.compte where genre = 'perso' and titulaire_id = v_uid;
  /* C'est l'effet de la suppression, sous le verrou du foyer, qui dit si le profil existait : deux appels
     simultanés du même compte n'écrivent pas deux `compte_supprime`. */
  delete from public.user_profile where id = v_uid returning true into v_existait;
  v_existait := coalesce(v_existait, false);

  if v_hh is not null
     and not exists (select 1 from public.user_profile where household_id = v_hh) then
    /* Le dernier membre : ses factures et ses lignes d'abord. La cascade
       `household → charge` pourrait buter sur leur `restrict`, l'ordre des
       cascades n'étant pas garanti. */
    delete from public.facture where household_id = v_hh;
    delete from public.depense where household_id = v_hh;
    delete from public.household where id = v_hh;
  elsif v_hh is not null then
    /* Les mois OUVERTS se repartagent entre ceux qui restent : ses parts des
       lignes ni confirmées ni réglées reviennent aux autres, au prorata de
       leurs revenus. Un mois clôturé vaut son `reste_cents` : `refige_pour` ne le
       touche pas, ni les lignes gelées (« le total reste »). Après la suppression
       du profil : il pèse les membres PRÉSENTS. */
    for m in select distinct d.mois from public.depense d where d.household_id = v_hh order by 1
    loop
      perform public.refige_pour(v_hh, m);
    end loop;
    /* Son départ peut retirer des mois suivis, s'il était le seul à avoir un
       revenu : on recale chaque charge qui a des factures dans une année
       ouverte. `recale_la_charge` ne lit pas `current_household()` — il n'y en
       a plus. */
    for ch in
      select distinct f.charge_id from public.facture f
      where f.household_id = v_hh
        and not exists (select 1 from public.releve_annuel r
                        where r.charge_id = f.charge_id and r.annee = f.annee)
        and f.charge_id <> all (retirees)
    loop
      perform public.recale_la_charge(ch);
    end loop;
  end if;
  return v_existait;
end $$;
comment on function private.sort_du_foyer(uuid) is
  'Retire la personne de son foyer (charges, saisies, comptes perso, profil, foyer ou repartage) ; vrai si son profil existait. Interne.';
revoke all on function private.sort_du_foyer(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 4. Effacer l'accès de la personne ───────────────────────────────────────
/* `p_existait` : vrai si `sort_du_foyer` a supprimé un profil ; l'événement `compte_supprime` ne s'écrit qu'alors. Chaque
   instruction se rejoue sans erreur quand il n'y a plus rien (nouvelle tentative après une panne d'Auth). Le verrou de
   personne vient d'abord : une connexion ou un enregistrement en vol attend ici, puis est refusé. */
create or replace function private.efface_le_compte(p_person uuid, p_existait boolean)
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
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

  -- Le compte Auth reste à vider : la ligne le dit, sans adresse ni nom.
  insert into public.compte_a_supprimer (person_id)
  select u.id from auth.users u where u.id = p_person
  on conflict do nothing;

  if p_existait then
    perform private.ecrit_evenement('compte_supprime', p_person);
  end if;
end;
$$;
comment on function private.efface_le_compte(uuid, boolean) is
  'Efface l''accès de la personne (sessions, codes, clés d''accès, idempotence, clés du journal) et l''inscrit dans compte_a_supprimer. Interne.';
revoke all on function private.efface_le_compte(uuid, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 5. La fonction publique : trois verrous, puis les trois étapes ──────────
create or replace function public.efface_mes_donnees()
returns void
language plpgsql security definer set search_path = ''
as $$
declare v_uid uuid := auth.uid(); v_hh uuid; v_existait boolean;
begin
  if v_uid is null then
    raise exception 'non authentifié' using errcode = 'insufficient_privilege';
  end if;
  select household_id into v_hh from public.user_profile where id = v_uid;

  -- L'ordre des verrous : le foyer, l'invitation du foyer (celui de `cree_invitation_par_mail`, pour qu'un lien créé en vol ne
  -- passe pas entre la révocation et la suppression), la personne.
  perform public.verrou_du_foyer(v_hh);
  if v_hh is not null then
    perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('invitation'), pg_catalog.hashtext(v_hh::text));
  end if;
  perform private.verrouille_la_personne(v_uid);
  -- Le foyer lu avant les verrous doit être celui d'après : sinon un autre ordre de verrous se serait formé.
  if v_hh is distinct from (select p.household_id from public.user_profile p where p.id = v_uid) then
    raise exception 'Le foyer de la personne a changé pendant son effacement.' using errcode = '40001';
  end if;

  perform private.revoque_les_liens_de(v_uid);
  v_existait := private.sort_du_foyer(v_uid);
  perform private.efface_le_compte(v_uid, v_existait);
end $$;
revoke all on function public.efface_mes_donnees() from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.efface_mes_donnees() to authenticated;
comment on function public.efface_mes_donnees() is
  'Efface les données de la personne appelante (foyer, charges, liens, sessions, clés, codes) SANS supprimer son compte Auth, qu''elle inscrit dans compte_a_supprimer. Idempotente. Exécutable par authenticated seul.';

-- ── 6. Qui peut entrer, qui peut être reprise ───────────────────────────────
create or replace function private.personne_peut_entrer(p_person uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1
      from auth.users u
      join public.user_profile p on p.id = u.id
     where u.id = p_person
       and u.deleted_at is null
       and (u.banned_until is null or u.banned_until <= pg_catalog.now())
       and not exists (select 1 from public.compte_a_supprimer s where s.person_id = u.id));
$$;

create or replace function public.compte_pour_acceptation(p_adresse text)
returns table (id uuid, a_un_profil boolean, externe boolean, en_suppression boolean)
language sql
stable
security definer
set search_path = ''
as $$
  select t.id, t.a_un_profil, t.externe, t.en_suppression
    from (
      select u.id,
             exists (select 1 from public.user_profile p where p.id = u.id) as a_un_profil,
             (   coalesce(u.is_sso_user, false) or coalesce(u.is_anonymous, false)
              or u.deleted_at is not null or coalesce(u.banned_until > pg_catalog.now(), false)
              or exists (select 1 from auth.identities i where i.user_id = u.id and i.provider <> 'email')) as externe,
             exists (select 1 from public.compte_a_supprimer s where s.person_id = u.id) as en_suppression
        from auth.users u
       where u.instance_id = '00000000-0000-0000-0000-000000000000'::uuid
         and pg_catalog.lower(u.email) = p_adresse
    ) t
   order by t.a_un_profil desc, t.id
   limit 1;
$$;

/* Aucun profil ne naît pour une personne inscrite, quel que soit le chemin (acceptation d'une invitation, `create_household`,
   Edge Function de l'appli en ligne) : sans cela une acceptation qui attendait derrière la suppression recréerait un profil et
   une session pour une personne dont le compte va disparaître. */
create or replace function private.refuse_un_profil_en_suppression()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if exists (select 1 from public.compte_a_supprimer s where s.person_id = new.id) then
    raise exception 'Ce compte est en cours de suppression.' using errcode = '55000';
  end if;
  return new;
end;
$$;
revoke all on function private.refuse_un_profil_en_suppression()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger user_profile_refuse_en_suppression before insert on public.user_profile
  for each row execute function private.refuse_un_profil_en_suppression();

-- ── 7. Le code d'invitation : cinq par lien et par 24 heures ────────────────
-- Le plafond compte les lignes `login_code` des dernières 24 heures : une purge ne doit pas les retirer plus tôt (celle de 0147 attend un jour
-- après l'échéance de dix minutes).
create or replace function private.demande_un_code_d_invitation(
  p_hash bytea, p_code_request_id uuid, p_account_key bytea, p_code_hash bytea, p_now timestamptz
) returns table (etat text, demande uuid, nouveau boolean, adresse text)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  c_plafond constant integer := 5;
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

  -- Chaque code neuf offre cinq essais : sans plafond, qui détient le jeton (l'hôte, avec le lien de secours) en demanderait un
  -- par minute et devinerait celui de l'invité.
  if (select pg_catalog.count(*) from public.login_code c
       where c.invitation_id = v_lien.id and c.purpose = 'invitation' and c.created_at > p_now - interval '24 hours')
     >= c_plafond then
    return query select 'plafond'::text, null::uuid, false, null::text;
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

-- ── 8. La reprise des suppressions : la liste, pour la tâche interne ────────
create or replace function public.comptes_a_supprimer(p_limite integer)
returns setof uuid
language sql
stable
security definer
set search_path = ''
as $$
  select s.person_id from public.compte_a_supprimer s order by s.created_at, s.person_id
   limit greatest(1, least(coalesce(p_limite, 50), 500));
$$;
comment on function public.comptes_a_supprimer(integer) is
  'Les personnes dont le compte Auth reste à supprimer, les plus anciennes d''abord (500 au plus). service_role seul.';
revoke all on function public.comptes_a_supprimer(integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.comptes_a_supprimer(integer) to service_role;
