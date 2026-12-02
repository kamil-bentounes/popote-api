-- ═══════════════════════════════════════════════════════════════════════════
-- 0182 · LE RÔLE DU FOYER : UN RESPONSABLE (`owner`) ET UN MEMBRE (`member`) (0.4ter F2 ; spec « Entrer » § 4.5, § 4.10, R2, R5)
--
-- `user_profile.role` : le profil le plus ancien de chaque foyer devient `owner` ; l'index unique partiel garantit un
-- responsable au plus par foyer. QUATRE déclencheurs couvrent tous les chemins d'écriture de `user_profile` (la fonction
-- d'acceptation, `create_household`, l'Edge Function de l'appli en ligne, la suppression d'un compte) :
--  - UN SEUL `before insert` : verrou du foyer, puis verrou de la personne, refus d'un profil pour une personne de
--    `compte_a_supprimer` (S14), puis le rôle : `owner` si le foyer n'a aucun profil, `member` sinon, quoi qu'on ait écrit.
--    Il REMPLACE celui de S14 (`user_profile_refuse_en_suppression`) : plusieurs déclencheurs `before insert` s'ordonnent par
--    nom, ce qui ne garantit pas « foyer, puis personne ».
--  - UN SEUL `before delete` : même ordre de verrous, avant que la ligne disparaisse.
--  - la garde du rôle (`before update`, quand le rôle ou `created_at` change ; `security invoker`) : refus `42501` sous
--    `authenticated` ou `anon`. En `definer`, `current_user` vaudrait le propriétaire et la garde ne refuserait jamais
--    (0095:30-48). Elle ne dépend pas de la liste des colonnes de l'instruction : un déclencheur d'un autre auteur qui
--    change le rôle est vu aussi. `authenticated` et `anon` perdent `trigger`, `truncate` et `references` sur `user_profile` :
--    sinon un membre créerait son propre déclencheur, qui s'exécuterait en propriétaire.
--  - le contrôle (`constraint trigger`, différé à la validation) : un foyer non vide a exactement un `owner`, quel que soit le
--    rôle qui écrit (l'index unique garde « au plus un », ce contrôle « au moins un »).
--  - le transfert (`after delete`, `security definer`) : quand un `owner` part et que le foyer existe encore, le plus ancien
--    membre restant devient `owner` et l'événement `role_transfere` s'écrit ICI, une fois, quel que soit le chemin (départ,
--    retrait, suppression de compte, suppression directe). Il passe malgré la garde : il tourne sous le propriétaire.
--  - le déplacement d'un profil vers un autre foyer (`update of household_id`, que la RLS refuse à `authenticated` : le rôle
--    `service_role` et les bancs de test seulement) : `before update` pose le rôle comme à l'insertion, sous les verrous des
--    deux foyers pris dans l'ordre de leurs identifiants ; `after update` promeut le suivant du foyer quitté.
-- `private.efface_le_compte` appelle `private.efface_les_donnees_push` quand elle existe (plan push N1b, PR #226) : les
-- données de notification d'une personne partent avec son compte, sans que cette migration dépende de celle du push.
-- `public.places_du_foyer()` rend `private.places_du_foyer()` (0161) à l'API : une seule source du chiffre deux.
--
-- COMPATIBLE avec l'appli en ligne : colonne neuve avec défaut, aucun droit retiré. `create_household` et `accept-invite`
-- insèrent sans `role` ; le déclencheur le pose. `delete_my_account()` sur un responsable promeut le membre restant.
--
-- RETOUR ARRIÈRE (le type `role_transfere` reste dans le CHECK : inoffensif) :
--   drop trigger user_profile_controle_un_owner on public.user_profile;
--   drop trigger user_profile_promeut_le_suivant_apres_deplacement on public.user_profile;
--   drop trigger user_profile_avant_deplacement on public.user_profile;
--   drop trigger user_profile_promeut_le_suivant on public.user_profile;
--   drop trigger user_profile_garde_le_role on public.user_profile;
--   drop trigger user_profile_avant_suppression on public.user_profile;
--   drop trigger user_profile_avant_insertion on public.user_profile;
--   drop function private.tg_profil_controle_un_owner(), private.tg_profil_avant_deplacement(), private.tg_profil_promeut_le_suivant(), private.tg_profil_garde_le_role(),
--     private.tg_profil_avant_suppression(), private.tg_profil_avant_insertion(), public.places_du_foyer();
--   drop index public.user_profile_un_owner_par_foyer; alter table public.user_profile drop column role;
--   redéfinir private.refuse_un_profil_en_suppression() et son déclencheur user_profile_refuse_en_suppression (0171) ;
--   redéfinir private.efface_le_compte(uuid, boolean) avec le corps de 0171.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le journal : `role_transfere` ────────────────────────────────────────
-- Le type s'ajoute DANS cette migration, celle du déclencheur qui l'écrit : un CHECK arrivé plus tard ferait annuler par la
-- promotion toute suppression d'un responsable entre les deux.
alter table public.security_event
  drop constraint security_event_kind_check,
  add constraint security_event_kind_check check (kind in (
    'connexion_reussie', 'connexion_ratee', 'connexion_bloquee', 'deconnexion',
    'reauthentification_reussie', 'reauthentification_ratee', 'session_fermee',
    'mot_de_passe_change', 'reinitialisation_demandee', 'reinitialisation_utilisee',
    'invitation_creee', 'invitation_acceptee', 'invitation_revoquee',
    'compte_supprime', 'compte_repris', 'verification_fuites_indisponible',
    'code_demande', 'connexion_par_code', 'cle_ajoutee', 'connexion_par_cle', 'cle_suspecte',
    'cle_supprimee', 'invitation_envoyee', 'invitation_renvoyee', 'mail_abandonne',
    'role_transfere')) not valid;
alter table public.security_event validate constraint security_event_kind_check;

-- ── 2. La colonne, le remplissage, l'index ──────────────────────────────────
alter table public.user_profile
  add column role text not null default 'member' check (role in ('owner', 'member'));

-- Le profil le plus ancien (`created_at`, puis `id`) de chaque foyer.
update public.user_profile p
   set role = 'owner'
 where p.id = (select q.id from public.user_profile q
                where q.household_id = p.household_id
                order by q.created_at, q.id
                limit 1);

create unique index user_profile_un_owner_par_foyer on public.user_profile (household_id) where role = 'owner';

-- ── 3. Le nombre de places, pour l'API ──────────────────────────────────────
create or replace function public.places_du_foyer()
returns integer
language sql
immutable
security definer
set search_path = ''
as $$ select private.places_du_foyer() $$;
comment on function public.places_du_foyer() is 'Le nombre de membres d''un foyer : deux (private.places_du_foyer, la seule source).';
revoke all on function public.places_du_foyer() from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.places_du_foyer() to authenticated;

-- ── 4. Avant l'insertion d'un profil : les verrous, le refus, le rôle ───────
/* L'ordre des verrous est celui du reste de l'appli : le foyer, puis la personne (la fonction d'acceptation et
   `efface_mes_donnees` les tiennent déjà, dans cet ordre : le verrou est réentrant). Le refus du compte en cours de
   suppression est celui de S14 (`55000`), ici pour que ce déclencheur reste le seul `before insert`. */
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
  new.role := case
    when exists (select 1 from public.user_profile p where p.household_id = new.household_id) then 'member'
    else 'owner'
  end;
  return new;
end;
$$;
revoke all on function private.tg_profil_avant_insertion()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

drop trigger user_profile_refuse_en_suppression on public.user_profile;
drop function private.refuse_un_profil_en_suppression();
create trigger user_profile_avant_insertion before insert on public.user_profile
  for each row execute function private.tg_profil_avant_insertion();

-- ── 5. Avant la suppression d'un profil : les mêmes verrous ─────────────────
create or replace function private.tg_profil_avant_suppression()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  perform public.verrou_du_foyer(old.household_id);
  perform private.verrouille_la_personne(old.id);
  return old;
end;
$$;
revoke all on function private.tg_profil_avant_suppression()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger user_profile_avant_suppression before delete on public.user_profile
  for each row execute function private.tg_profil_avant_suppression();

-- ── 6. La garde du rôle : jamais sous authenticated ni anon ─────────────────
/* `authenticated` garde `update` sur la table (la RLS le cadre à son propre profil) : le rôle, l'ancienneté et le foyer ne
   se changent pas à la main. Le déclencheur n'a pas de `of role` : il se déclenche aussi quand un autre déclencheur
   change le rôle. `trigger`, `truncate` et `references` sont retirés : sans cela un membre créerait un déclencheur dont
   le code tournerait avec les droits du propriétaire. */
revoke trigger, truncate, references on public.user_profile from public, anon, authenticated;

create or replace function private.tg_profil_garde_le_role()
returns trigger
language plpgsql
security invoker
set search_path = ''
as $$
begin
  if current_user in ('authenticated', 'anon') then
    raise exception 'Le rôle et l''ancienneté ne se changent pas à la main.' using errcode = '42501';
  end if;
  return new;
end;
$$;
revoke all on function private.tg_profil_garde_le_role()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger user_profile_garde_le_role before update on public.user_profile
  for each row when (new.role is distinct from old.role or new.created_at is distinct from old.created_at)
  execute function private.tg_profil_garde_le_role();

-- ── 7. Après la suppression d'un responsable : le plus ancien membre le devient ─
/* Le foyer disparu (suppression en cascade du foyer) n'a personne à promouvoir. Les déclencheurs `after` d'une
   instruction passent quand tous ses profils sont déjà partis : un foyer qu'on vide d'un coup ne promeut personne. */
create or replace function private.tg_profil_promeut_le_suivant()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_nouveau uuid;
begin
  if not exists (select 1 from public.household h where h.id = old.household_id) then
    return null;
  end if;
  update public.user_profile p
     set role = 'owner'
   where p.id = (select q.id from public.user_profile q
                  where q.household_id = old.household_id
                  order by q.created_at, q.id
                  limit 1)
     and not exists (select 1 from public.user_profile o where o.household_id = old.household_id and o.role = 'owner')
  returning p.id into v_nouveau;
  if v_nouveau is not null then
    perform private.ecrit_evenement('role_transfere', v_nouveau);
  end if;
  return null;
end;
$$;
revoke all on function private.tg_profil_promeut_le_suivant()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger user_profile_promeut_le_suivant after delete on public.user_profile
  for each row when (old.role = 'owner') execute function private.tg_profil_promeut_le_suivant();

-- ── 7 bis. Le déplacement d'un profil vers un autre foyer ──────────────────
/* Aucune route ne déplace un profil (la RLS le refuse à `authenticated`) ; `service_role` et les bancs de test le font.
   Le rôle se recalcule comme à l'insertion, et le foyer quitté promeut son suivant : jamais zéro ni deux responsables. */
create or replace function private.tg_profil_avant_deplacement()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  perform public.verrou_du_foyer(least(old.household_id, new.household_id));
  perform public.verrou_du_foyer(greatest(old.household_id, new.household_id));
  perform private.verrouille_la_personne(new.id);
  new.role := case
    when exists (select 1 from public.user_profile p where p.household_id = new.household_id and p.id <> new.id)
      then 'member'
    else 'owner'
  end;
  return new;
end;
$$;
revoke all on function private.tg_profil_avant_deplacement()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger user_profile_avant_deplacement before update of household_id on public.user_profile
  for each row when (old.household_id is distinct from new.household_id)
  execute function private.tg_profil_avant_deplacement();
create trigger user_profile_promeut_le_suivant_apres_deplacement after update of household_id on public.user_profile
  for each row when (old.household_id is distinct from new.household_id and old.role = 'owner')
  execute function private.tg_profil_promeut_le_suivant();

-- ── 7 ter. Le contrôle : un foyer non vide a exactement un responsable ─────
/* Différé à la validation : il voit l'état final, après la promotion. Il ne dépend d'aucun rôle (`service_role`, le
   propriétaire, GoTrue en cascade) : c'est lui qui tient « jamais zéro » quand une écriture contourne les autres déclencheurs.
   L'index unique tient « jamais deux ». */
create or replace function private.tg_profil_controle_un_owner()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_foyer uuid;
begin
  foreach v_foyer in array array[case when tg_op <> 'INSERT' then old.household_id end,
                                 case when tg_op <> 'DELETE' then new.household_id end] loop
    if v_foyer is not null
       and exists (select 1 from public.user_profile p where p.household_id = v_foyer)
       and (select count(*) from public.user_profile p where p.household_id = v_foyer and p.role = 'owner') <> 1 then
      raise exception 'Un foyer non vide a exactement un responsable.' using errcode = '23514';
    end if;
  end loop;
  return null;
end;
$$;
revoke all on function private.tg_profil_controle_un_owner()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create constraint trigger user_profile_controle_un_owner
  after insert or update of role, household_id or delete on public.user_profile
  deferrable initially deferred
  for each row execute function private.tg_profil_controle_un_owner();

-- ── 8. Effacer le compte : aussi les données de notification, quand elles existent ─
/* Le corps de 0171, plus l'appel à `private.efface_les_donnees_push(uuid)` (plan push N1b), résolu à l'exécution : la
   fonction n'existe que si la migration du push est passée, dans un ordre ou dans l'autre. */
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

  if pg_catalog.to_regprocedure('private.efface_les_donnees_push(uuid)') is not null then
    execute 'select private.efface_les_donnees_push($1)' using p_person;
  end if;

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
  'Efface l''accès de la personne (sessions, codes, clés d''accès, idempotence, notifications, clés du journal) et l''inscrit dans compte_a_supprimer. Interne.';
revoke all on function private.efface_le_compte(uuid, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
