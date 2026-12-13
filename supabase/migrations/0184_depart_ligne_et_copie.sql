-- ═══════════════════════════════════════════════════════════════════════════
-- 0184 · LE DÉPART D'UN FOYER, LA BASE : LA LIGNE DE DÉPART, LA COPIE DES DONNÉES, L'IDEMPOTENCE SANS PROFIL
--        (0.4ter F3a ; décisions du 13/11 : compte gardé 30 jours ; C2 à C6)
--
-- Une personne qui quitte le foyer perd son profil mais garde son compte 30 jours : elle se connecte encore, lit la copie de
-- ses données, et revient dans un foyer si on l'invite. Cette migration pose ce qui le permet ; `quitte_le_foyer()`, qui
-- s'en sert, arrive avec F3b.
--  - `account_departure` : une ligne par personne partie. `scheduled_deletion_at` vaut `left_at + 720 heures`, pas
--    `+ 30 jours` : l'addition de jours dépend du fuseau de la session (721 heures au passage à l'heure d'hiver), et tout
--    `update` de la ligne réévaluerait le CHECK. `other_member_id` est la personne restée (son prénom se lit à la volée,
--    jamais copié) ; `removed_by`, le responsable qui l'a retirée (nul quand elle est partie d'elle-même).
--  - `account_departure_archive` : la copie de ses données, une ligne par élément, paginable par `(section, seq)`, sans
--    limite de taille. Elle part avec la ligne de départ (cascade), qui part avec le compte Auth : un profil recréé
--    efface les deux d'un `delete` (F3b), et le départ pose sa ligne avant d'y ranger la copie.
--    Les deux tables : RLS activée et forcée, aucune politique, aucun droit. On n'y accède que par des fonctions.
--  - `idempotency_key.person_id` référence `auth.users` au lieu de `user_profile` (C6) : une personne sans profil fait
--    encore des requêtes qui écrivent. SEULE contraction de l'étape : l'appli en ligne n'écrit pas dans cette table (0135
--    date de 0.3 ; aucune occurrence dans `tests/db/front-fige`). Les lignes ne partent plus avec le profil :
--    `efface_le_compte` les supprimait déjà explicitement (0171).
--  - `private.efface_le_compte` redéfinie : supprime aussi la ligne de départ (et sa copie) ; une personne partie qui
--    efface son compte écrit `compte_supprime` comme une personne qui a un profil.
--  - `private.personne_peut_entrer` redéfinie : un profil OU une ligne de départ dont l'échéance n'est pas passée, ni
--    bannie, ni supprimée, ni inscrite dans `compte_a_supprimer`. Les chemins d'entrée (code, clé, acceptation) s'en
--    servent déjà. L'échéance tient même si l'effacement quotidien (F8) prend du retard.
--  - `private.export_de_la_personne(p)` : SES seules données, en lignes `(section, seq, payload)` ordonnées. Le garde-fou
--    (`tests/integration/test_export_de_la_personne.py`) lit le catalogue : une colonne qui désigne une personne est soit
--    exportée ici, soit une exception écrite avec sa raison. Pas d'adresse e-mail (elle est dans Auth). Trois index
--    neufs (`recipe.created_by`, `versement_epargne` et `cloture_choix` par personne) lui évitent de lire ces tables
--    entières : leurs lignes survivent au profil, on ne peut pas les chercher par le foyer.
--
-- DROITS : les deux tables, à personne. Les fonctions de `private`, à personne (elles sont appelées par des fonctions
-- `security definer` du propriétaire).
--
-- COMPATIBLE avec l'appli en ligne : tables et fonction neuves ; les deux fonctions redéfinies gardent leur signature et leur
-- effet pour une personne qui a un profil ; la clé étrangère d'idempotence est relâchée (la nouvelle, puis le retrait de
-- l'ancienne). À reconfirmer sur l'essai et la prod avant la fusion : aucune ligne d'`idempotency_key` écrite par l'appli.
--
-- RETOUR ARRIÈRE, en deux temps : d'abord le code qui lit ces objets (F3b et suivantes), puis :
--   drop function private.export_de_la_personne(uuid);
--   drop index public.recipe_created_by_idx, public.versement_epargne_personne_idx, public.cloture_choix_personne_idx;
--   redéfinir private.personne_peut_entrer(uuid) avec le corps de 0171, private.efface_le_compte(uuid, boolean) avec celui
--   de 0182 ;
--   la clé étrangère d'idempotence NE REVIENT PAS vers user_profile tant qu'il existe des lignes pour des personnes sans
--   profil (la nouvelle est inoffensive : on la garde) ;
--   drop table public.account_departure_archive, public.account_departure SEULEMENT après l'export à la main des copies
--   (la personne perd sinon son export).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. La ligne de départ ───────────────────────────────────────────────────
create table public.account_departure (
  person_id             uuid primary key references auth.users (id) on delete cascade,
  first_name            text,
  left_at               timestamptz not null,
  scheduled_deletion_at timestamptz not null,
  other_member_id       uuid references public.user_profile (id) on delete set null,
  left_reason           text not null check (left_reason in ('left', 'removed')),
  removed_by            uuid references public.user_profile (id) on delete set null,
  reminder_queued_at    timestamptz,
  constraint account_departure_trente_jours check (scheduled_deletion_at = left_at + interval '720 hours'),
  -- `removed` sans `removed_by` reste permis : le responsable a pu partir depuis (`on delete set null`).
  constraint account_departure_retiree_par check (left_reason = 'removed' or removed_by is null)
);
comment on table public.account_departure is
  'Une personne partie de son foyer, gardée 30 jours (720 heures) avant l''effacement de son compte. Aucun droit : lue et écrite par des fonctions.';
create index account_departure_other_member on public.account_departure (other_member_id)
  where other_member_id is not null;
create index account_departure_removed_by on public.account_departure (removed_by) where removed_by is not null;
alter table public.account_departure enable row level security;
alter table public.account_departure force row level security;
revoke all on table public.account_departure from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. La copie de ses données ──────────────────────────────────────────────
create table public.account_departure_archive (
  person_id uuid not null references public.account_departure (person_id) on delete cascade,
  section   text not null check (section ~ '^[a-z_]{1,40}$'),
  seq       bigint not null check (seq > 0),
  payload   jsonb not null check (jsonb_typeof(payload) = 'object'),
  primary key (person_id, section, seq)
);
comment on table public.account_departure_archive is
  'La copie des données d''une personne partie, une ligne par élément, paginable par (section, seq). Part avec sa ligne de départ. Aucun droit.';
alter table public.account_departure_archive enable row level security;
alter table public.account_departure_archive force row level security;
revoke all on table public.account_departure_archive
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. L'idempotence d'une personne sans profil ─────────────────────────────
/* Validée d'un coup : chaque ligne vise un profil, qui vise un compte Auth, aucune ne peut être orpheline. Dans une
   transaction, `not valid` puis `validate` ne raccourcirait aucun verrou : le retrait de l'ancienne clé prend de toute
   façon un verrou exclusif sur `user_profile` (comme 0182), borné par `lock_timeout`. */
alter table public.idempotency_key
  add constraint idempotency_key_person_id_compte_fkey
  foreign key (person_id) references auth.users (id) on delete cascade;
alter table public.idempotency_key drop constraint idempotency_key_person_id_fkey;
alter table public.idempotency_key
  rename constraint idempotency_key_person_id_compte_fkey to idempotency_key_person_id_fkey;

-- ── 4. Qui peut entrer : un profil ou une ligne de départ ───────────────────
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
     where u.id = p_person
       and u.deleted_at is null
       and (u.banned_until is null or u.banned_until <= pg_catalog.now())
       and (exists (select 1 from public.user_profile p where p.id = u.id)
            or exists (select 1 from public.account_departure d
                        where d.person_id = u.id and d.scheduled_deletion_at > pg_catalog.now()))
       and not exists (select 1 from public.compte_a_supprimer s where s.person_id = u.id));
$$;
revoke all on function private.personne_peut_entrer(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 5. L'effacement d'un compte emporte la ligne de départ ──────────────────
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
  'Efface l''accès de la personne (sessions, codes, clés d''accès, idempotence, notifications, clés du journal, ligne de départ et sa copie) et l''inscrit dans compte_a_supprimer. Interne.';
revoke all on function private.efface_le_compte(uuid, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 6. La copie de ses seules données ───────────────────────────────────────
create index recipe_created_by_idx on public.recipe (created_by) where created_by is not null;
create index versement_epargne_personne_idx on public.versement_epargne (user_profile_id);
create index cloture_choix_personne_idx on public.cloture_choix (user_profile_id);

/* Une section par table, des colonnes choisies une à une : jamais l'identifiant ni le prénom d'une autre personne, jamais
   le foyer (la copie lui survit). Chaque section est numérotée dans un ordre stable, pour la ranger telle quelle dans
   `account_departure_archive` ou la paginer. Ses parts, ses choix de clôture et ses versements restent au foyer (C4), comme
   les charges et les virements de sa place du Budget : ils sont aussi dans la copie. */
create or replace function private.export_de_la_personne(p_person uuid)
returns table (section text, seq bigint, payload jsonb)
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  -- Ses repas partent avec son profil : ils ne sont que dans son foyer, et l'index du foyer les trouve.
  v_foyer uuid;
begin
  if p_person is null then
    raise exception 'Une personne est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  select p.household_id into v_foyer from public.user_profile p where p.id = p_person;
  return query
  with lignes (section, seq, payload) as (
    select 'user_profile', 1::bigint,
           jsonb_build_object('display_name', p.display_name, 'entre_le', p.entre_le, 'created_at', p.created_at)
      from public.user_profile p where p.id = p_person
    union all
    select 'nutrition_target', row_number() over (order by t.valid_from, t.id),
           jsonb_build_object('id', t.id, 'kcal', t.kcal, 'protein_g', t.protein_g, 'fiber_g', t.fiber_g,
                              'carb_g', t.carb_g, 'fat_g', t.fat_g, 'valid_from', t.valid_from,
                              'effective_on', (t.valid_from at time zone 'Europe/Paris')::date)
      from public.nutrition_target t where t.user_profile_id = p_person
    union all
    select 'revenu', row_number() over (order by r.valid_from, r.id),
           jsonb_build_object('id', r.id, 'net_mensuel_cents', r.net_mensuel_cents, 'valid_from', r.valid_from,
                              'created_at', r.created_at)
      from public.revenu r where r.user_profile_id = p_person
    union all
    select 'budget_seat', row_number() over (order by s.id),
           jsonb_build_object('id', s.id, 'slot', s.slot, 'display_name', s.display_name,
                              'income_cents', s.income_cents, 'income_confirmed_at', s.income_confirmed_at,
                              'share_accepted_at', s.share_accepted_at, 'share_bps', s.share_bps,
                              'created_at', s.created_at)
      from public.budget_seat s where s.person_id = p_person
    union all
    select 'budget_charge', row_number() over (order by c.created_at, c.id),
           jsonb_build_object('id', c.id, 'label', c.label, 'code', c.code, 'theme', c.theme,
                              'amount_cents', c.amount_cents, 'period', c.period, 'due_month', c.due_month,
                              'nature', c.nature, 'created_at', c.created_at)
      from public.budget_charge c join public.budget_seat s on s.id = c.owner_seat_id
     where s.person_id = p_person
    union all
    select 'budget_transfer', row_number() over (order by t.month, t.id),
           jsonb_build_object('id', t.id, 'month', t.month, 'share_cents', t.share_cents,
                              'adjustment_cents', t.adjustment_cents, 'topup_cents', t.topup_cents,
                              'advances_cents', t.advances_cents, 'carry_in_cents', t.carry_in_cents,
                              'amount_cents', t.amount_cents, 'carry_out_cents', t.carry_out_cents,
                              'announced_at', t.announced_at, 'received_cents', t.received_cents,
                              'received_on', t.received_on, 'nudged_on', t.nudged_on, 'created_at', t.created_at)
      from public.budget_transfer t join public.budget_seat s on s.id = t.seat_id
     where s.person_id = p_person
    union all
    select 'budget_transfer_deduction', row_number() over (order by d.created_at, d.id),
           jsonb_build_object('id', d.id, 'leftover_id', d.leftover_id, 'amount_cents', d.amount_cents,
                              'sign', d.sign, 'consumed_transfer_id', d.consumed_transfer_id,
                              'created_at', d.created_at)
      from public.budget_transfer_deduction d join public.budget_seat s on s.id = d.seat_id
     where s.person_id = p_person
    union all
    select 'compte', row_number() over (order by c.created_at, c.id),
           jsonb_build_object('id', c.id, 'nom', c.nom, 'matelas_cents', c.matelas_cents,
                              'archive_le', c.archive_le, 'created_at', c.created_at)
      from public.compte c where c.genre = 'perso' and c.titulaire_id = p_person
    union all
    select 'charge', row_number() over (order by c.created_at, c.id),
           jsonb_build_object('id', c.id, 'libelle', c.libelle, 'montant_cents', c.montant_cents,
                              'periodicite', c.periodicite, 'variable', c.variable, 'mode', c.mode,
                              'categorie', c.categorie, 'debut', c.debut, 'fin', c.fin,
                              'archive_le', c.archive_le, 'created_at', c.created_at)
      from public.charge c
     where exists (select 1 from public.charge_participant p where p.charge_id = c.id and p.user_profile_id = p_person)
       and not exists (select 1 from public.charge_participant p
                        where p.charge_id = c.id and p.user_profile_id <> p_person)
    union all
    select 'depense_part', row_number() over (order by d.mois, d.libelle, d.id),
           jsonb_build_object('depense_id', d.id, 'mois', d.mois, 'libelle', d.libelle,
                              'part_cents', p.part_cents, 'part_bps', p.part_bps)
      from public.depense_part p join public.depense d on d.id = p.depense_id
     where p.user_profile_id = p_person
    union all
    select 'saisie', row_number() over (order by s.fait_le, s.created_at, s.id),
           jsonb_build_object('id', s.id, 'depense_id', s.depense_id, 'fait_le', s.fait_le,
                              'montant_cents', s.montant_cents, 'source', s.source,
                              'reference_externe', s.reference_externe, 'created_at', s.created_at)
      from public.saisie s where s.saisi_par = p_person
    union all
    select 'versement_epargne', row_number() over (order by v.fait_le, v.created_at, v.id),
           jsonb_build_object('id', v.id, 'poche_id', v.poche_id, 'montant_cents', v.montant_cents,
                              'motif', v.motif, 'fait_le', v.fait_le, 'created_at', v.created_at)
      from public.versement_epargne v where v.user_profile_id = p_person
    union all
    select 'cloture_choix', row_number() over (order by k.mois, k.id),
           jsonb_build_object('cloture_id', k.id, 'mois', k.mois, 'reste_cents', c.reste_cents,
                              'mis_de_cote_cents', c.mis_de_cote_cents, 'baisse_cents', c.baisse_cents,
                              'poche_id', c.poche_id, 'versement_id', c.versement_id)
      from public.cloture_choix c join public.cloture k on k.id = c.cloture_id
     where c.user_profile_id = p_person
    union all
    select 'meal_slot', row_number() over (order by m.day, m.meal, m.id),
           jsonb_build_object('id', m.id, 'day', m.day, 'meal', m.meal, 'state', m.state,
                              'eaten_at', m.eaten_at, 'portion_id', m.portion_id)
      from public.meal_slot m where m.household_id = v_foyer and m.user_profile_id = p_person
    union all
    select 'meal_extra', row_number() over (order by m.day, m.meal, e.created_at, e.id),
           jsonb_build_object('id', e.id, 'meal_slot_id', e.meal_slot_id, 'label', e.label, 'food_id', e.food_id,
                              'aliment_id', e.aliment_id, 'grams', e.grams, 'kcal', e.kcal,
                              'protein_g', e.protein_g, 'fiber_g', e.fiber_g, 'carb_g', e.carb_g, 'fat_g', e.fat_g,
                              'planifie', e.planifie, 'created_at', e.created_at)
      from public.meal_extra e join public.meal_slot m on m.id = e.meal_slot_id
     where e.household_id = v_foyer and m.household_id = v_foyer and m.user_profile_id = p_person
    union all
    select 'rappel_reglage', row_number() over (order by r.type),
           jsonb_build_object('type', r.type, 'actif', r.actif, 'modifie_le', r.modifie_le)
      from public.rappel_reglage r where r.user_id = p_person
    union all
    select 'rappel_envoye', row_number() over (order by r.envoye_le, r.type, r.cle),
           jsonb_build_object('type', r.type, 'cle', r.cle, 'envoye_le', r.envoye_le)
      from public.rappel_envoye r where r.user_id = p_person
    union all
    select 'aide_signalement', row_number() over (order by a.cree_le, a.id),
           jsonb_build_object('id', a.id, 'question', a.question, 'reponse', a.reponse, 'pages', a.pages,
                              'cree_le', a.cree_le)
      from public.aide_signalement a where a.user_profile_id = p_person
    union all
    -- L'identifiant d'auteur est une donnée de la personne ; la recette reste au foyer, sa fiche n'est pas copiée.
    select 'recipe', row_number() over (order by r.created_at, r.id),
           jsonb_build_object('id', r.id, 'title', r.title, 'created_at', r.created_at)
      from public.recipe r where r.created_by = p_person
  )
  select l.section, l.seq, l.payload from lignes l order by l.section, l.seq;
end;
$$;
comment on function private.export_de_la_personne(uuid) is
  'Les seules données de la personne, en lignes (section, seq, payload) ordonnées, sans limite de taille. Interne : le départ les range dans account_departure_archive, l''export vivant les pagine.';
revoke all on function private.export_de_la_personne(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
