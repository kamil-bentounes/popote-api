-- ═══════════════════════════════════════════════════════════════════════════
-- 0203 · LA BANQUE : LE DÉPART D'UNE PERSONNE (voie Banque K7, migration K-M4 ; spec Budget § 11.2, § 11.5 ; décisions D29, D44)
--
-- Quitter le foyer et supprimer son compte passent par `private.sort_du_foyer` (0171), appelée par `efface_mes_donnees()` sous les
-- verrous du foyer, de l'invitation du foyer et de la personne. Elle gagne deux lignes, AVANT les suppressions héritées : tant que le
-- profil existe, `granted_by` et les titulaires désignent encore la personne (après, la clé étrangère les a mis à nul).
--   `private.budget_coupe_l_acces_de`  tous les consentements qu'elle a donnés, joint comme perso, vivants, en panne ou en choix.
--                                      D'abord ses demandes vivantes, et celles qui visaient ses connexions, expirent ; puis, par
--                                      connexion : session en file de fermeture avec son contexte d'origine (SQL ne rechiffre rien),
--                                      secret supprimé, lecture en cours close, données lues effacées comme au débranchement (0175 : du
--                                      joint, seules les opérations validées restent au foyer), comptes supprimés, connexion révoquée ;
--                                      le joint perd son donneur ; événement `banque_debranchee`, sans donnée.
--   `private.budget_apres_un_depart`   (I10) sa part de la banque (D44) : ses consentements perso et toutes ses opérations perso.
--                                      C10 la redéfinit à signature égale et y ajoute la part du foyer (sa place, ses charges « à moi »,
--                                      ses virements, la pause du plan).
-- Le départ reste une seule transaction : une erreur n'importe où annule aussi la coupure.
--
-- Le journal gagne `banque_debranchee`. La liste de la contrainte est LUE puis complétée : des piles parallèles (file d'envoi, rôle du
-- foyer) y ajoutent leurs propres types, et réécrire la liste de 0161 les retirerait.
--
-- DROITS : les deux fonctions de `private`, à personne ; `sort_du_foyer` garde les siens (à personne).
-- COMPATIBLE avec l'appli en ligne : `efface_mes_donnees()` et `delete_my_account()` gardent leur signature et leur effet sur ses tables ;
-- les tables de la banque n'ont pas d'autre écrivain que l'API.
-- RETOUR ARRIÈRE : `create or replace private.sort_du_foyer(uuid)` avec le corps de 0171, puis
-- `drop function private.budget_coupe_l_acces_de(uuid), private.budget_apres_un_depart(uuid);`. Le type `banque_debranchee` reste dans la
-- contrainte du journal : des lignes peuvent le porter.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Le journal : `banque_debranchee` ─────────────────────────────────────
do $migration$
declare
  v_definition text;
  v_types text[];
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
  if not 'banque_debranchee' = any (v_types) then
    v_types := pg_catalog.array_append(v_types, 'banque_debranchee');
    execute pg_catalog.format(
      'alter table public.security_event drop constraint security_event_kind_check,'
      ' add constraint security_event_kind_check check (kind in (%s)) not valid',
      (select pg_catalog.string_agg(pg_catalog.quote_literal(t), ', ') from pg_catalog.unnest(v_types) as t));
  end if;
end $migration$;
alter table public.security_event validate constraint security_event_kind_check;

-- ── 2. Couper l'accès ───────────────────────────────────────────────────────
/* Ses demandes, et celles d'un autre qui visaient une de ses connexions (comme au débranchement, 0175), expirent D'ABORD, en une
   instruction, avant tout verrou de connexion : `budget_termine_la_demande` ne prend pas le verrou du foyer mais tient la ligne de la
   demande, puis insère une candidate dont la clé étrangère `supersedes_id` prend un verrou partagé sur la connexion remplacée. Attendre
   la demande en tenant déjà cette connexion serait un interblocage ; ici, le départ attend celle qui est en vol, et la boucle qui suit
   (un nouvel instantané) voit la candidate qu'elle a écrite. Ce qui a été lu part comme au débranchement. La lecture en cours est close :
   `budget_range_une_lecture` ne regarde pas l'état de la connexion, et une lecture du service (sans personne) rangerait encore après la
   coupure. Le perso garde son donneur ici : `budget_apres_un_depart` l'efface en entier juste après. Rien ne lève sur un état de la
   banque : elle ne doit jamais empêcher quelqu'un de partir. */
create function private.budget_coupe_l_acces_de(p_person uuid) returns void
language plpgsql set search_path = '' as $$
declare
  v_maintenant constant timestamptz := public.maintenant();
  v_c record;
  v_coupee boolean := false;
begin
  update public.budget_bank_authorization set state = 'expired', lease_until = null
   where state in ('pending', 'exchanging')
     and (person_id = p_person
          or supersedes_id in (select c.id from public.budget_bank_connection c where c.granted_by = p_person));
  for v_c in
    select id, state, account_use from public.budget_bank_connection where granted_by = p_person order by id for update
  loop
    perform private.budget_ferme_la_session(v_c.id);
    continue when v_c.state = 'revoked';
    update public.budget_bank_read set outcome = 'failed', finished_at = v_maintenant
     where connection_id = v_c.id and outcome = 'running';
    perform private.budget_efface_les_donnees_lues(v_c.id, v_c.account_use = 'personal');
    delete from public.budget_bank_account where connection_id = v_c.id;
    update public.budget_bank_connection set state = 'revoked', revoked_at = v_maintenant, version = version + 1
     where id = v_c.id;
    v_coupee := true;
  end loop;
  update public.budget_bank_connection set granted_by = null where granted_by = p_person and account_use = 'joint';
  if v_coupee then
    perform private.ecrit_evenement('banque_debranchee', p_person);
  end if;
end $$;
comment on function private.budget_coupe_l_acces_de(uuid) is
  'Coupe tous les consentements bancaires donnés par la personne (session en fermeture, secret supprimé, révocation). Interne.';

-- ── 3. Après un départ : sa part de la banque ───────────────────────────────
/* D44 : rien de ce qu'elle a lu de ses propres comptes ne reste, rangé, validé ou non ; ses lectures partent avec ses consentements perso
   (en cascade), ses comptes perso sont déjà partis à la coupure. Ses règles apprises attendent `budget_label_rule.owner_person_id` (C15) :
   aujourd'hui une règle est du foyer. C10 ajoute ici la part du foyer, sans retirer ces deux lignes. */
create function private.budget_apres_un_depart(p_person uuid) returns void
language plpgsql set search_path = '' as $$
begin
  delete from public.budget_operation where scope = 'personal' and owner_person_id = p_person;
  delete from public.budget_bank_connection where granted_by = p_person and account_use = 'personal';
end $$;
comment on function private.budget_apres_un_depart(uuid) is
  'Efface ce que la personne qui part laisse dans le budget : ses consentements perso et ses opérations perso. Interne.';

revoke all on function private.budget_coupe_l_acces_de(uuid), private.budget_apres_un_depart(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 4. Sortir du foyer : le corps de 0171, plus la banque ───────────────────
/* Le corps de 0171 mot pour mot, plus les deux lignes de la banque juste après le verrou du foyer. */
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

  /* La banque d'abord (0203), tant que le profil désigne encore ce qu'elle a donné. */
  perform private.budget_coupe_l_acces_de(p_person);
  perform private.budget_apres_un_depart(p_person);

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
  'Retire la personne de son foyer (consentements bancaires, charges, saisies, comptes perso, profil, foyer ou repartage) ;'
  ' vrai si son profil existait. Interne.';
revoke all on function private.sort_du_foyer(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
