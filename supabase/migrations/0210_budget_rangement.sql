-- ═══════════════════════════════════════════════════════════════════════════
-- 0210 · RANGER LES OPÉRATIONS DU COMPTE JOINT (voie Cœur C6, migration C-M4 ; spec Budget § 8, § 14 ; décisions D10, D25, D29, D31, D40, D45)
--
-- Une opération lue sur le joint (0176, 0177) reçoit une étiquette : un poste, une charge fixe, le virement d'une place, le remboursement d'une
-- avance, « pas pour le foyer » ou « autre ». La lecture la classe dans sa transaction, en SQL ; `domain/budget/classement.py` reste la référence
-- lisible et `tests/integration/test_budget_classement_sql.py` prouve que les deux disent la même chose. Dans l'ordre : une règle retenue, une
-- charge fixe au centime et par un mot de son libellé, un virement attendu, le dictionnaire public de commerçants (estimé), sinon « À toi de
-- dire ». Le sens compte (D31) : un poste, une charge fixe, un remboursement ne rangent qu'un débit, un virement qu'un crédit ; une contrainte le
-- garde. Un libellé est une donnée : comparé mot à mot, jamais interprété, jamais dans un message ni un journal (une panne du classement le dit
-- par son seul code d'erreur).
--
-- Le périmètre est le foyer seul (D40) : une opération perso n'est jamais classée, étiquetée ni validée ici (C15a). Toute fonction qui cite
-- `budget_operation` s'inscrit au registre `private.budget_lecteurs_d_operations` avec son périmètre ; les agrégats du foyer lisent par
-- `private.budget_ops_du_foyer`.
--
-- L'historique (avant `tracking_from`, D29) ne se range jamais : à la validation du budget, il donne des règles (une charge fixe à deux au
-- centime et par un mot), puis s'efface ; relu une fois le suivi commencé, il s'efface sans rien donner (une règle oubliée ne renaît pas). Une
-- règle naît aussi d'une correction de la personne.
-- `counted_month` est le mois de la date, ou le premier mois ouvert quand le point de ce mois est validé (D25) ; la ligne garde sa date.
--
-- « Reprise du reste » (`leftover_take`, D45) entre dans la contrainte des étiquettes, mais n'est ni proposée ni permise tant que
-- `budget_leftover_share` n'existe pas (C16 l'ouvrira dans `private.budget_etiquettes_permises` et dans `private.budget_classe_les_operations`).
--
-- Crochets créés ici, vides : `private.budget_point_valide` (C9), `private.budget_reconnait_un_virement` (C7), `private.budget_apres_classement`
-- (C11e). Redéfinis à signature égale : `private.budget_apres_une_lecture` (0176), `private.budget_extrait_les_regles` (0162),
-- `private.budget_etat_operations` (0169).
--
-- DROITS : les colonnes neuves de `budget_operation` en `select` à `authenticated` (comme les autres) ; `budget_etiquette_une_operation`,
-- `budget_valide_les_operations` et `budget_choix_d_etiquette` à `authenticated` seul ; `private.*` (fonctions, table et vue du registre) à
-- personne.
-- COMPATIBLE avec l'appli en ligne : des colonnes nulles ou avec défaut, des fonctions neuves ; les trois crochets redéfinis gardent leur
-- signature et leur forme de réponse ; `public.export_my_data()` gagne des clés dans `budget_operations`.
-- RETOUR ARRIÈRE : `drop function` de chaque fonction créée ci-dessous ; `drop view private.budget_lecteurs_d_operations` puis `drop table
-- private.budget_lecteur_inscrit` ; `alter table public.budget_operation drop constraint budget_operation_place, drop constraint
-- budget_operation_sens, drop constraint budget_operation_cible, drop constraint budget_operation_etiquetee, drop constraint
-- budget_operation_validee, drop constraint budget_operation_question` puis `drop column` des douze colonnes ajoutées (label_kind …
-- version) ; `create or replace` de `private.budget_apres_une_lecture` (corps vide de 0176), `private.budget_extrait_les_regles` (0162),
-- `private.budget_etat_operations` (0169) et de `public.export_my_data()` (définition de 0176, plus la clé de 0170).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Les colonnes du rangement ────────────────────────────────────────────────────────────────────────────
alter table public.budget_operation
  add column label_kind               text check (label_kind in ('post', 'fixed', 'transfer', 'advance_refund', 'not_shared', 'other',
                                                                 'leftover_take')),
  -- La charge d'un poste ou d'une charge fixe ; partie, l'étiquette reste sans cible.
  add column charge_id                uuid references public.budget_charge (id) on delete set null,
  -- La place dont c'est le virement.
  add column transfer_seat_id         uuid,
  -- Vrai quand le dictionnaire a proposé : la personne confirme.
  add column estimated                boolean not null default false,
  -- La règle qui a proposé, effacée avec elle.
  add column rule_id                  uuid references public.budget_label_rule (id) on delete set null,
  -- La question posée au lieu d'une étiquette : `whose_transfer` (foyer, ici) ; `for_household` (perso, C15a, D43).
  add column household_question       text check (household_question in ('whose_transfer', 'for_household')),
  -- Un débit perso qui attend le crédit du joint (C15c).
  add column link_state               text check (link_state in ('waiting_credit')),
  add column counted_month            date check (counted_month = date_trunc('month', counted_month)::date),
  add column validated_at             timestamptz,
  add column validated_by             uuid references public.user_profile (id) on delete set null,
  -- La ligne d'avance en conflit avec ce débit (C8).
  add column conflict_advance_line_id uuid,
  add column version                  integer not null default 1 check (version >= 1),
  add constraint budget_operation_place foreign key (transfer_seat_id, household_id)
    references public.budget_seat (id, household_id) on delete set null (transfer_seat_id),
  -- Le sens (D31, I-6) : un poste, une charge fixe, un remboursement, une reprise ne rangent qu'un débit ; un virement, qu'un crédit.
  add constraint budget_operation_sens check (
    label_kind is null or label_kind in ('not_shared', 'other')
    or (label_kind in ('post', 'fixed', 'advance_refund', 'leftover_take') and amount_cents < 0)
    or (label_kind = 'transfer' and amount_cents > 0)),
  add constraint budget_operation_cible check (
    (charge_id is null or label_kind in ('post', 'fixed')) and (transfer_seat_id is null or label_kind = 'transfer')),
  -- Une étiquette ou une validation ne vont qu'aux états qui les portent ; à sens unique, parce que des lignes proposées ou validées sans
  -- étiquette existent avant 0210 (et les opérations perso, hors de ce classement, n'en ont pas).
  add constraint budget_operation_etiquetee check (label_kind is null or state in ('proposed', 'validated')),
  add constraint budget_operation_validee check (validated_at is null or state = 'validated'),
  -- La question remplace l'étiquette.
  add constraint budget_operation_question check (household_question is null or label_kind is null);

create index budget_operation_charge_idx on public.budget_operation (charge_id) where charge_id is not null;
create index budget_operation_place_idx on public.budget_operation (transfer_seat_id, household_id) where transfer_seat_id is not null;
create index budget_operation_regle_idx on public.budget_operation (rule_id) where rule_id is not null;
create index budget_operation_valideur_idx on public.budget_operation (validated_by) where validated_by is not null;
create index budget_operation_mois_idx on public.budget_operation (household_id, counted_month) where state = 'validated';

grant select (label_kind, charge_id, transfer_seat_id, estimated, rule_id, household_question, link_state, counted_month, validated_at,
              validated_by, conflict_advance_line_id, version)
  on table public.budget_operation to authenticated;

-- ── Le registre des lecteurs d'opérations (D40) ─────────────────────────────────────────────────────────
-- La signature en texte, résolue par la vue : une colonne `regprocedure` empêcherait `pg_upgrade`.
create table private.budget_lecteur_inscrit (
  signature text primary key,
  perimetre text not null check (perimetre in ('household', 'personal', 'all')),
  raison    text not null
);
create view private.budget_lecteurs_d_operations as
  select coalesce(to_regprocedure(l.signature)::text, l.signature) as fonction, l.perimetre, l.raison
    from private.budget_lecteur_inscrit l;
revoke all on table private.budget_lecteur_inscrit, private.budget_lecteurs_d_operations
  from public, anon, authenticated, service_role, popote_api, popote_internal;

insert into private.budget_lecteur_inscrit (signature, perimetre, raison) values
  ('public.budget_range_une_lecture(uuid, uuid, jsonb, integer, integer, integer, text, timestamptz, boolean)', 'all',
   'insère ce que la banque rend, au périmètre du compte'),
  ('public.export_my_data()', 'all', 'le joint et les comptes perso de la personne seule'),
  ('private.budget_efface_les_donnees_lues(uuid, boolean)', 'all', 'débrancher un compte'),
  ('private.budget_oublie_les_comptes_laisses()', 'all', 'les comptes laissés par un renouvellement'),
  ('private.budget_apres_un_depart(uuid)', 'personal', 'les opérations perso de la personne qui part'),
  ('private.budget_ops_du_foyer(uuid)', 'household', 'la seule lecture des agrégats du foyer'),
  ('private.budget_extrait_les_regles(uuid, date)', 'household', 'l''historique du joint donne ses règles, s''efface ou entre dans le suivi'),
  ('private.budget_apres_une_lecture(uuid, uuid, uuid[])', 'household', 'l''historique relu, suivi commencé, s''efface'),
  ('private.budget_classe_les_operations(uuid, uuid[])', 'household', 'le classement du joint'),
  ('public.budget_etiquette_une_operation(uuid, text, uuid, boolean, integer)', 'household', 'une étiquette du joint'),
  ('public.budget_valide_les_operations(jsonb)', 'household', 'valider les opérations du joint'),
  ('public.budget_choix_d_etiquette(uuid)', 'household', 'la liste fermée d''une opération du joint');

-- Les opérations du joint que le foyer compte : jamais l'historique, jamais une opération perso.
create function private.budget_ops_du_foyer(p_household uuid) returns setof public.budget_operation
language sql stable set search_path = '' as $$
  select o.* from public.budget_operation o
   where o.household_id = p_household and o.scope = 'household' and o.state <> 'history' $$;

-- ── Les mots d'un libellé (`domain/budget/classement.py`) ───────────────────────────────────────────────
-- Minuscules ASCII sans accent (NFKD, comme `unicodedata`), sans dates ; les mots, sans références ni nombres de quatre chiffres ou plus.
create function private.budget_normalise(p_libelle text) returns text
language sql immutable parallel safe set search_path = '' as $$
  select coalesce(string_agg(m.mot, ' ' order by m.rang), '')
    from regexp_split_to_table(
           regexp_replace(
             lower(regexp_replace(
               normalize(replace(replace(replace(replace(p_libelle, 'œ', 'oe'), 'Œ', 'OE'), 'æ', 'ae'), 'Æ', 'AE'), nfkd),
               '[^\x01-\x7f]', '', 'g')),
             '[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}[/-][0-9]{1,2}([/-][0-9]{2,4})?', ' ', 'g'),
           '[^a-z0-9]+') with ordinality as m (mot, rang)
   where m.mot <> ''
     and m.mot !~ '^[0-9]{4,}$'
     and not (char_length(m.mot) >= 5 and char_length(regexp_replace(m.mot, '[^0-9]', '', 'g')) >= 3 and m.mot ~ '[a-z]') $$;

-- Le motif à retenir : les mots normalisés, coupés au mot près à 60 caractères.
create function private.budget_motif(p_libelle text) returns text
language sql immutable parallel safe set search_path = '' as $$
  select coalesce(string_agg(m.mot, ' ' order by m.rang), '')
    from (select u.mot, u.rang, sum(char_length(u.mot) + 1) over (order by u.rang) - 1 as longueur
            from unnest(string_to_array(private.budget_normalise(p_libelle), ' ')) with ordinality as u (mot, rang)) m
   where m.longueur <= 60 $$;

create function private.budget_motif_valide(p_motif text) returns boolean
language sql immutable parallel safe set search_path = '' as $$
  select coalesce(char_length(p_motif) between 3 and 60 and p_motif ~ '^[a-z0-9]+( [a-z0-9]+)*$', false) $$;

-- Les mots d'un libellé de charge qui comptent : trois lettres au moins, hors des mots de banque.
create function private.budget_mots_utiles(p_texte text) returns text[]
language sql immutable parallel safe set search_path = '' as $$
  select array(
    select distinct m.mot from unnest(string_to_array(private.budget_normalise(p_texte), ' ')) as m (mot)
     where char_length(m.mot) >= 3
       and m.mot <> all (array['assurance', 'au', 'aux', 'bancaire', 'carte', 'cb', 'client', 'clients', 'compte', 'contrat', 'de', 'des', 'du',
                               'en', 'et', 'facture', 'frais', 'la', 'le', 'les', 'paiement', 'prelevement', 'prlv', 'sa', 'sepa', 'ses', 'un',
                               'une', 'vir', 'virement'])
     order by m.mot) $$;

-- Des mots normalisés contiennent une suite de mots : `p_suite` est entourée d'espaces, elle ne tombe donc que sur des mots entiers.
create function private.budget_contient(p_mots text, p_suite text) returns boolean
language sql immutable parallel safe set search_path = '' as $$
  select p_suite <> '' and position(' ' || p_suite || ' ' in ' ' || p_mots || ' ') > 0 $$;

-- Le dictionnaire public de commerçants (`domain/budget/commercants.py`) : une enseigne est une suite de mots normalisés.
create function private.budget_enseignes() returns table (code text, enseigne text)
language sql immutable parallel safe set search_path = '' as $$
  select d.code, unnest(d.enseignes) from (values
    ('groceries', array['carrefour', 'leclerc', 'auchan', 'lidl', 'aldi', 'intermarche', 'monoprix', 'franprix', 'picard', 'biocoop',
                        'grand frais', 'super u', 'systeme u', 'cora', 'netto']),
    ('fuel', array['total access', 'esso', 'shell', 'station service']),
    ('tolls_parking', array['vinci autoroutes', 'sanef', 'aprr', 'peage', 'parking', 'indigo']),
    ('restaurants', array['restaurant', 'brasserie', 'pizzeria', 'trattoria', 'bistrot']),
    ('fast_food', array['mcdonald', 'mc donald', 'burger king', 'kfc', 'subway', 'five guys', 'o tacos']),
    ('bakery_coffee', array['boulangerie', 'patisserie', 'starbucks', 'brioche doree']),
    ('pharmacy', array['pharmacie', 'parapharmacie']),
    ('doctor', array['docteur', 'cabinet medical', 'kine', 'dentiste', 'laboratoire']),
    ('hairdresser_beauty', array['coiffeur', 'coiffure', 'sephora', 'institut de beaute']),
    ('shopping', array['amazon', 'fnac', 'zara', 'decathlon', 'kiabi', 'cdiscount']),
    ('outings', array['cinema', 'ugc', 'pathe', 'gaumont', 'theatre', 'concert', 'billetterie']),
    ('vet', array['veterinaire']),
    ('pet_food', array['animalerie', 'zooplus', 'truffaut'])
  ) as d (code, enseignes) $$;

-- ── Le classeur (`classement.classe`) ────────────────────────────────────────────────────────────────────
-- Entrées : `p_regles` [{id, pattern, target_kind, charge_id, seat_id}], `p_charges` [{id, label, code, nature, amount_cents}],
-- `p_virements` [{seat_id, seat_name, remaining_cents}]. Rend {kind, ref, estimated, rule_id, question} ; `kind` vaut `to_tell` sans étiquette.
create function private.budget_classe(p_label text, p_amount bigint, p_regles jsonb, p_charges jsonb, p_virements jsonb) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare
  v_mots constant text := private.budget_normalise(p_label);
  v_liste constant text[] := string_to_array(v_mots, ' ');
  v_debit constant boolean := p_amount < 0;
  v_places uuid[];
  v_regle record;
  v_ids uuid[];
begin
  if p_amount = 0 then
    return jsonb_build_object('kind', 'to_tell', 'ref', null, 'estimated', false, 'rule_id', null, 'question', null);
  end if;

  -- (1) Une règle retenue, dans le bon sens, vers une charge de sa nature ou une place connue : la plus longue, puis le plus grand identifiant.
  v_places := array(select (v ->> 'seat_id')::uuid from jsonb_array_elements(p_virements) v);
  select r.id, r.target_kind, coalesce(r.charge_id, r.seat_id) as ref into v_regle
    from jsonb_to_recordset(p_regles) as r (id uuid, pattern text, target_kind text, charge_id uuid, seat_id uuid)
   where private.budget_contient(v_mots, array_to_string(array_remove(regexp_split_to_array(r.pattern, '\s+'), ''), ' '))
     and case when r.target_kind = 'transfer' then not v_debit
              when r.target_kind in ('post', 'fixed', 'advance_refund') then v_debit
              else true end
     and case when r.target_kind in ('post', 'fixed') then exists (
                select 1 from jsonb_to_recordset(p_charges) as c (id uuid, nature text) where c.id = r.charge_id and c.nature = r.target_kind)
              when r.target_kind = 'transfer' then coalesce(r.seat_id = any (v_places), false)
              else true end
   order by char_length(r.pattern) desc, r.id::text collate "C" desc
   limit 1;
  if found then
    return jsonb_build_object('kind', v_regle.target_kind, 'ref', v_regle.ref, 'estimated', false, 'rule_id', v_regle.id, 'question', null);
  end if;

  if v_debit then
    -- (2) Une charge fixe au centime : celle qui partage le plus de mots utiles avec le libellé, seule à ce rang.
    v_ids := array(
      with communs as (
        select c.id, (select count(*) from unnest(private.budget_mots_utiles(c.label)) m where m = any (v_liste)) as n
          from jsonb_to_recordset(p_charges) as c (id uuid, label text, nature text, amount_cents bigint)
         where c.nature = 'fixed' and c.amount_cents = -p_amount)
      select id from communs where n > 0 and n = (select max(n) from communs));
    if cardinality(v_ids) = 1 then
      return jsonb_build_object('kind', 'fixed', 'ref', v_ids[1], 'estimated', false, 'rule_id', null, 'question', null);
    end if;
  else
    -- (3) Un virement attendu du même montant ; deux : le prénom de la place les départage, sinon la question.
    v_ids := array(select v.seat_id from jsonb_to_recordset(p_virements) as v (seat_id uuid, seat_name text, remaining_cents bigint)
                    where v.remaining_cents = p_amount);
    if cardinality(v_ids) = 1 then
      return jsonb_build_object('kind', 'transfer', 'ref', v_ids[1], 'estimated', false, 'rule_id', null, 'question', null);
    elsif cardinality(v_ids) >= 2 then
      v_ids := array(select v.seat_id from jsonb_to_recordset(p_virements) as v (seat_id uuid, seat_name text, remaining_cents bigint)
                      where v.remaining_cents = p_amount and private.budget_contient(v_mots, private.budget_normalise(v.seat_name)));
      if cardinality(v_ids) = 1 then
        return jsonb_build_object('kind', 'transfer', 'ref', v_ids[1], 'estimated', false, 'rule_id', null, 'question', null);
      end if;
      return jsonb_build_object('kind', 'to_tell', 'ref', null, 'estimated', false, 'rule_id', null, 'question', 'whose_transfer');
    end if;
  end if;

  if v_debit then
    -- (4) Le dictionnaire : le poste du foyer dont une enseigne du libellé a le plus de mots, seul à ce rang. Estimé.
    v_ids := array(
      with postes as (
        select distinct on (c.code) c.code, c.id
          from jsonb_to_recordset(p_charges) as c (id uuid, code text, nature text)
         where c.nature = 'post' and c.code <> ''
         order by c.code, c.id::text collate "C" desc
      ), trouves as (
        select p.id, max(cardinality(string_to_array(e.enseigne, ' '))) as n
          from postes p join private.budget_enseignes() e on e.code = p.code
         where private.budget_contient(v_mots, e.enseigne)
         group by p.id)
      select id from trouves where n = (select max(n) from trouves));
    if cardinality(v_ids) = 1 then
      return jsonb_build_object('kind', 'post', 'ref', v_ids[1], 'estimated', true, 'rule_id', null, 'question', null);
    end if;
  end if;

  return jsonb_build_object('kind', 'to_tell', 'ref', null, 'estimated', false, 'rule_id', null, 'question', null);
end $$;

-- ── Les crochets des tâches suivantes ───────────────────────────────────────────────────────────────────
-- Le point du mois est-il validé ? C9 le remplace ; d'ici là, aucun.
create function private.budget_point_valide(p_foyer uuid, p_mois date) returns boolean
language sql stable set search_path = '' as $$
  select false $$;

-- Reconnaître un crédit du joint comme un virement reçu (C7). Vide ici.
create function private.budget_reconnait_un_virement(p_household uuid, p_new_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
begin
  null;
end $$;

-- Après le classement d'une lecture : la notification « à ranger » (C11e). Vide ici ; un crochet, jamais un déclencheur sur la lecture.
create function private.budget_apres_classement(p_household uuid, p_read uuid, p_kind text, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
begin
  null;
end $$;

-- Le mois où compte une opération : celui de sa date, ou le premier mois ouvert après lui quand son point est validé (D25).
create function private.budget_mois_compte(p_foyer uuid, p_date date) returns date
language plpgsql stable set search_path = '' as $$
declare
  v_mois date := date_trunc('month', p_date)::date;
begin
  -- Le point ne se valide que pour un mois passé : la boucle s'arrête au mois courant au plus tard. La borne garde d'un crochet fautif.
  for i in 1..240 loop
    exit when not private.budget_point_valide(p_foyer, v_mois);
    v_mois := (v_mois + interval '1 month')::date;
  end loop;
  return v_mois;
end $$;

-- ── Classer ─────────────────────────────────────────────────────────────────────────────────────────────
-- Classe les opérations du joint encore à dire et sans étiquette parmi `p_operations` : pose le mois compté, puis une proposition ou la
-- question. Une opération perso, d'historique ou déjà rangée n'est pas touchée.
create function private.budget_classe_les_operations(p_foyer uuid, p_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
declare
  v_regles jsonb;
  v_charges jsonb;
  v_op record;
  v_mois date;
  v_c jsonb;
begin
  if p_foyer is null or coalesce(cardinality(p_operations), 0) = 0 then
    return;
  end if;
  select coalesce(jsonb_agg(jsonb_build_object('id', r.id, 'pattern', r.pattern, 'target_kind', r.target_kind, 'charge_id', r.charge_id,
                                               'seat_id', r.seat_id)), '[]'::jsonb)
    into v_regles from public.budget_label_rule r where r.household_id = p_foyer;
  select coalesce(jsonb_agg(jsonb_build_object('id', c.id, 'label', c.label, 'code', c.code, 'nature', c.nature,
                                               'amount_cents', c.amount_cents)), '[]'::jsonb)
    into v_charges from public.budget_charge c where c.household_id = p_foyer and c.scope = 'shared';

  for v_op in
    select o.id, o.label, o.amount_cents, o.op_date from public.budget_operation o
     where o.id = any (p_operations) and o.household_id = p_foyer and o.scope = 'household' and o.state = 'to_tell' and o.label_kind is null
     order by o.op_date, o.id
       for update
  loop
    v_mois := private.budget_mois_compte(p_foyer, v_op.op_date);
    -- Chaque place, avec le reste attendu de son virement du mois compté (0 sans virement) : une règle vers une place reste connue.
    v_c := private.budget_classe(v_op.label, v_op.amount_cents, v_regles, v_charges, (
      select coalesce(jsonb_agg(jsonb_build_object('seat_id', s.id, 'seat_name', private.budget_prenom_de_place(s.id),
                                                   'remaining_cents', coalesce(t.amount_cents - t.received_cents, 0)) order by s.slot), '[]'::jsonb)
        from public.budget_seat s
        left join public.budget_transfer t on t.seat_id = s.id and t.household_id = p_foyer and t.month = v_mois
       where s.household_id = p_foyer));
    update public.budget_operation
       set counted_month = v_mois,
           state = case when v_c ->> 'kind' = 'to_tell' then 'to_tell' else 'proposed' end,
           label_kind = nullif(v_c ->> 'kind', 'to_tell'),
           charge_id = case when v_c ->> 'kind' in ('post', 'fixed') then (v_c ->> 'ref')::uuid end,
           transfer_seat_id = case when v_c ->> 'kind' = 'transfer' then (v_c ->> 'ref')::uuid end,
           estimated = (v_c ->> 'estimated')::boolean,
           rule_id = (v_c ->> 'rule_id')::uuid,
           household_question = v_c ->> 'question'
     where id = v_op.id;
  end loop;
end $$;

-- ── L'historique ────────────────────────────────────────────────────────────────────────────────────────
-- Appelée à la validation du budget (0162), le suivi posé. Les débits du joint d'avant `p_depuis` donnent des règles : une charge fixe à deux
-- au centime et par un mot de son libellé ; une règle déjà retenue pour le même motif (une correction) reste. Puis cet historique s'efface
-- (D29), et celui d'après entre dans le suivi et se classe. Rend le nombre de règles créées.
create or replace function private.budget_extrait_les_regles(p_foyer uuid, p_depuis date) returns integer
language plpgsql volatile set search_path = '' as $$
declare
  v_charges jsonb;
  v_op record;
  v_c jsonb;
  v_motif text;
  v_n integer := 0;
  v_suivies uuid[];
begin
  if p_foyer is null or p_depuis is null then
    return 0;
  end if;
  select coalesce(jsonb_agg(jsonb_build_object('id', c.id, 'label', c.label, 'code', c.code, 'nature', c.nature,
                                               'amount_cents', c.amount_cents)), '[]'::jsonb)
    into v_charges from public.budget_charge c where c.household_id = p_foyer and c.scope = 'shared' and c.nature = 'fixed';
  -- La plus récente d'abord : à motif égal, c'est elle qui décide.
  for v_op in
    select o.label, o.amount_cents from public.budget_operation o
     where o.household_id = p_foyer and o.scope = 'household' and o.state = 'history' and o.op_date < p_depuis and o.amount_cents < 0
     order by o.op_date desc, o.id
  loop
    v_c := private.budget_classe(v_op.label, v_op.amount_cents, '[]'::jsonb, v_charges, '[]'::jsonb);
    continue when v_c ->> 'kind' <> 'fixed';
    v_motif := private.budget_motif(v_op.label);
    continue when not private.budget_motif_valide(v_motif)
               or exists (select 1 from public.budget_label_rule r where r.household_id = p_foyer and r.pattern = v_motif);
    exit when (select count(*) from public.budget_label_rule r where r.household_id = p_foyer) >= 500;
    perform private.budget_retient_une_regle(p_foyer, v_motif, 'fixed', (v_c ->> 'ref')::uuid, null, 'history', null);
    v_n := v_n + 1;
  end loop;
  delete from public.budget_operation o
   where o.household_id = p_foyer and o.scope = 'household' and o.state = 'history' and o.op_date < p_depuis;

  with suivies as (
    update public.budget_operation set state = 'to_tell'
     where household_id = p_foyer and scope = 'household' and state = 'history' and op_date >= p_depuis
    returning id)
  select coalesce(array_agg(id), '{}') into v_suivies from suivies;
  perform private.budget_classe_les_operations(p_foyer, v_suivies);
  return v_n;
end $$;

-- ── Après une lecture (I3) ──────────────────────────────────────────────────────────────────────────────
-- Ne lève jamais : une panne annule le classement, garde la lecture et ne dit que son code (ni libellé ni montant).
create or replace function private.budget_apres_une_lecture(p_household uuid, p_read uuid, p_new_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
declare
  v_suivi date;
  v_lecture record;
begin
  begin
    select p.tracking_from into v_suivi from public.budget_plan p where p.household_id = p_household;
    -- Suivi commencé, l'historique qui arrive encore (une relecture d'une semaine, une reconnexion de 90 jours) s'efface sans rien retenir : il
    -- a donné ses règles à la validation du budget, et une règle que la personne a oubliée ne doit pas en renaître.
    if v_suivi is not null then
      delete from public.budget_operation o
       where o.household_id = p_household and o.scope = 'household' and o.state = 'history' and o.op_date < v_suivi;
    end if;
    perform private.budget_classe_les_operations(p_household, p_new_operations);
    perform private.budget_reconnait_un_virement(p_household, p_new_operations);
    select r.kind, r.finished_at into v_lecture from public.budget_bank_read r where r.id = p_read;
    perform private.budget_apres_classement(p_household, p_read, v_lecture.kind, coalesce(v_lecture.finished_at, public.maintenant()));
  exception when others then
    raise warning 'classement en panne (%)', sqlstate;
  end;
end $$;

-- ── La liste fermée du foyer ────────────────────────────────────────────────────────────────────────────
-- Débit : les postes et les charges fixes à deux, le remboursement d'une avance ; crédit : le virement de chaque place ; les deux : « pas pour
-- le foyer », « autre ». Un montant nul n'a que ces deux-là. Dans l'ordre de l'écran.
create function private.budget_etiquettes_permises(p_foyer uuid, p_montant bigint)
returns table (kind text, ref uuid, name text, rang bigint)
language sql stable set search_path = '' as $$
  select e.kind, e.ref, e.name, row_number() over (order by e.groupe, e.cle collate "C", e.ref)
    from (
      select 1 as groupe, c.nature as kind, c.id as ref, c.label as name, case c.nature when 'post' then '1' else '2' end || lower(c.label) as cle
        from public.budget_charge c
       where c.household_id = p_foyer and c.scope = 'shared' and p_montant < 0
      union all
      select 2, 'advance_refund', null, null, '' where p_montant < 0
      union all
      select 3, 'transfer', s.id, private.budget_prenom_de_place(s.id), lpad(s.slot::text, 2, '0')
        from public.budget_seat s where s.household_id = p_foyer and p_montant > 0
      union all
      select 4, 'not_shared', null, null, ''
      union all
      select 5, 'other', null, null, ''
    ) e $$;

-- ── Les fonctions de la personne ────────────────────────────────────────────────────────────────────────
-- La liste fermée pour une opération du joint du foyer de l'appelant.
create function public.budget_choix_d_etiquette(p_operation uuid) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_montant bigint;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select o.amount_cents into v_montant from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'household' and o.state <> 'history';
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  return jsonb_build_object('status', 'ok', 'choices', (
    select coalesce(jsonb_agg(jsonb_build_object('kind', e.kind, 'ref', e.ref, 'name', e.name) order by e.rang), '[]'::jsonb)
      from private.budget_etiquettes_permises(v_foyer, v_montant) e));
end $$;

-- Pose l'étiquette d'une opération du joint (`If-Match` : `p_version`) : une proposition acceptée ou corrigée, une validée recorrigée tant que
-- le point de son mois n'est pas validé. `p_remember` retient le libellé comme règle (une correction), quand il a un motif.
create function public.budget_etiquette_une_operation(p_operation uuid, p_kind text, p_ref uuid, p_remember boolean, p_version integer)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_op public.budget_operation;
  v_motif text;
  v_regle uuid;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_operation is null or p_kind is null or p_remember is null or p_version is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_op from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'household' and o.state <> 'history'
     for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if not exists (select 1 from private.budget_etiquettes_permises(v_foyer, v_op.amount_cents) e
                  where e.kind = p_kind and e.ref is not distinct from p_ref) then
    return jsonb_build_object('status', 'etiquette_hors_liste');
  end if;
  if v_op.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_op.version);
  end if;
  if v_op.state = 'validated' and private.budget_point_valide(v_foyer, v_op.counted_month) then
    return jsonb_build_object('status', 'mois_valide');
  end if;

  -- Une règle de trop annule aussi l'étiquette : la personne qui a demandé de retenir n'a pas un rangement à moitié fait.
  begin
    update public.budget_operation
       set label_kind = p_kind,
           charge_id = case when p_kind in ('post', 'fixed') then p_ref end,
           transfer_seat_id = case when p_kind = 'transfer' then p_ref end,
           estimated = false, rule_id = null, household_question = null,
           counted_month = case when state = 'validated' then counted_month else private.budget_mois_compte(v_foyer, op_date) end,
           state = case when state = 'validated' then 'validated' else 'proposed' end,
           validated_at = case when state = 'validated' then public.maintenant() end,
           validated_by = case when state = 'validated' then v_personne end,
           version = version + 1
     where id = v_op.id
    returning * into v_op;

    if p_remember then
      v_motif := private.budget_motif(v_op.label);
      if private.budget_motif_valide(v_motif) then
        v_regle := private.budget_retient_une_regle(v_foyer, v_motif, p_kind, v_op.charge_id, v_op.transfer_seat_id, 'correction', v_personne);
      end if;
    end if;
  exception when check_violation then
    if sqlerrm <> 'trop_de_regles' then
      raise;
    end if;
    return jsonb_build_object('status', 'trop_de_regles');
  end;
  return jsonb_build_object('status', 'ok', 'version', v_op.version, 'retained_rule', v_regle);
end $$;

-- « Tout valider » : `p_operations` = [{id, version}], 500 au plus. Un résultat par ligne, dans l'ordre : `introuvable`, `already_validated`
-- (l'autre a déjà validé), `stale_version`, `needs_label` (« À toi de dire »), `validated`. Une liste périmée ne valide que ce qui restait.
create function public.budget_valide_les_operations(p_operations jsonb) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_ligne jsonb;
  v_op public.budget_operation;
  v_resultats jsonb := '[]'::jsonb;
  v_resultat text;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_operations is null or jsonb_typeof(p_operations) <> 'array' or jsonb_array_length(p_operations) > 500
     or exists (select 1 from jsonb_array_elements(p_operations) e
                 where jsonb_typeof(e) <> 'object'
                    or coalesce(e ->> 'id', '') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                    or jsonb_typeof(e -> 'version') is distinct from 'number' or (e ->> 'version') !~ '^[0-9]{1,9}$') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  for v_ligne in select e from jsonb_array_elements(p_operations) with ordinality as x (e, rang) order by x.rang loop
    select * into v_op from public.budget_operation o
     where o.id = (v_ligne ->> 'id')::uuid and o.household_id = v_foyer and o.scope = 'household' and o.state <> 'history'
       for update;
    if not found then
      v_resultat := 'introuvable';
    elsif v_op.state = 'validated' then
      v_resultat := 'already_validated';
    elsif v_op.version <> (v_ligne ->> 'version')::integer then
      v_resultat := 'stale_version';
    -- Sans étiquette, ou avec une étiquette sortie de la liste (sa charge retirée ou passée d'un poste à une charge fixe) : à dire.
    elsif v_op.label_kind is null or not exists (
            select 1 from private.budget_etiquettes_permises(v_foyer, v_op.amount_cents) e
             where e.kind = v_op.label_kind and e.ref is not distinct from coalesce(v_op.charge_id, v_op.transfer_seat_id)) then
      v_resultat := 'needs_label';
    else
      update public.budget_operation
         set state = 'validated', validated_at = public.maintenant(), validated_by = v_personne, estimated = false,
             counted_month = private.budget_mois_compte(v_foyer, coalesce(counted_month, op_date)), version = version + 1
       where id = v_op.id
      returning * into v_op;
      v_resultat := 'validated';
    end if;
    v_resultats := v_resultats || jsonb_build_object('id', v_ligne ->> 'id', 'result', v_resultat,
                                                     'version', case when v_resultat <> 'introuvable' then v_op.version end);
  end loop;
  return jsonb_build_object('status', 'ok', 'results', v_resultats);
end $$;

-- ── L'état du mois (0169) ───────────────────────────────────────────────────────────────────────────────
-- À ranger (le joint ; le perso de la personne vient avec C15a), les débits en attente chez la banque (dernière lecture réussie du joint),
-- la dépense validée de chaque poste et les charges fixes validées du mois. Les dépenses notées sans banque ne sont pas encore écrites.
create or replace function private.budget_etat_operations(p_foyer uuid, p_personne uuid, p_mois date) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
    'household', (select count(*) from private.budget_ops_du_foyer(p_foyer) o where o.state in ('proposed', 'to_tell')),
    'personal_mine', 0,
    'pending_at_bank', coalesce((
      select r.pending_count from public.budget_bank_read r join public.budget_bank_connection c on c.id = r.connection_id
       where c.household_id = p_foyer and c.account_use = 'joint' and c.state in ('reading', 'connected', 'unreachable')
         and r.outcome in ('ok', 'partial')
       order by r.finished_at desc limit 1), 0),
    'spent_by_post', coalesce((
      select jsonb_object_agg(d.charge_id::text, d.depense)
        from (select o.charge_id, -sum(o.amount_cents) as depense from private.budget_ops_du_foyer(p_foyer) o
               where o.state = 'validated' and o.label_kind = 'post' and o.counted_month = p_mois and o.charge_id is not null
               group by o.charge_id) d), '{}'::jsonb),
    'validated_fixed_ids', coalesce((
      select jsonb_agg(distinct o.charge_id) from private.budget_ops_du_foyer(p_foyer) o
       where o.state = 'validated' and o.label_kind = 'fixed' and o.counted_month = p_mois and o.charge_id is not null), '[]'::jsonb),
    'expenses_noted_cents', 0) $$;

-- ── L'export de la personne connaît le rangement ────────────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_avant constant text := E'\'undated\', o.undated, \'created_at\', o.created_at)),';
  v_apres constant text := E'\'undated\', o.undated, \'created_at\', o.created_at,\n'
    || E'                              \'label_kind\', o.label_kind, \'charge_id\', o.charge_id, \'transfer_seat_id\', o.transfer_seat_id,\n'
    || E'                              \'estimated\', o.estimated, \'household_question\', o.household_question,\n'
    || E'                              \'counted_month\', o.counted_month, \'validated_at\', o.validated_at, \'validated_by\', o.validated_by,\n'
    || E'                              \'version\', o.version)),';
begin
  if v_corps not like '%''counted_month''%' then
    v_corps := replace(v_corps, v_avant, v_apres);
    if v_corps not like '%''counted_month''%' then
      raise exception 'export_my_data : les opérations exportées n''ont pas été reconnues';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_ops_du_foyer(uuid),
  private.budget_normalise(text),
  private.budget_motif(text),
  private.budget_motif_valide(text),
  private.budget_mots_utiles(text),
  private.budget_contient(text, text),
  private.budget_enseignes(),
  private.budget_classe(text, bigint, jsonb, jsonb, jsonb),
  private.budget_point_valide(uuid, date),
  private.budget_reconnait_un_virement(uuid, uuid[]),
  private.budget_apres_classement(uuid, uuid, text, timestamptz),
  private.budget_mois_compte(uuid, date),
  private.budget_classe_les_operations(uuid, uuid[]),
  private.budget_extrait_les_regles(uuid, date),
  private.budget_apres_une_lecture(uuid, uuid, uuid[]),
  private.budget_etiquettes_permises(uuid, bigint),
  private.budget_etat_operations(uuid, uuid, date),
  public.budget_choix_d_etiquette(uuid),
  public.budget_etiquette_une_operation(uuid, text, uuid, boolean, integer),
  public.budget_valide_les_operations(jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function
  public.budget_choix_d_etiquette(uuid),
  public.budget_etiquette_une_operation(uuid, text, uuid, boolean, integer),
  public.budget_valide_les_operations(jsonb)
  to authenticated;
