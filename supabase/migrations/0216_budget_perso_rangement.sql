-- ═══════════════════════════════════════════════════════════════════════════
-- 0216 · RANGER LES OPÉRATIONS D'UN COMPTE PERSO (voie Cœur C15a, migration C-M11a ; spec Budget § 7, § 8.1 ; décisions D39 à D44, D48)
--
-- Une opération lue sur un compte perso (0177) se range avec ce qui est à son titulaire, et à lui seul (D40, D41) : ses règles, ses charges
-- « à moi » (une charge de sa place), « Pas prévu » (`unplanned`), « Autre ». Le classeur est celui du joint (`private.budget_classe`), sur ces
-- règles et ces charges ; `domain/budget/classement.py` (`classe_le_perso`) reste la référence lisible et
-- `tests/integration/test_budget_classement_sql.py` prouve que les deux disent la même chose. Un débit qu'elles n'expliquent pas mais qui
-- ressemble à une dépense du foyer (une règle, un poste ou une charge fixe à deux, lus seulement) reçoit la question « C'était pour le
-- foyer ? » (`household_question = 'for_household'`, D43) sans étiquette ; une enseigne du dictionnaire sans poste « à moi » est « Pas prévu »,
-- estimé. Jamais une étiquette du foyer : une contrainte par périmètre et un déclencheur sur la charge le gardent en base.
--
-- Le titulaire seul range, corrige et valide (`compte_d_un_autre`, `forbidden` par ligne) ; l'autre lit, sans rien toucher. Une opération
-- perso compte dans le mois de sa date : elle se valide toujours, et une validée se corrige dans le mois courant seulement (`mois_clos`).
-- Les étiquettes « pour le foyer » et « virement vers le joint » entrent dans les contraintes ; elles ne sont ni proposées ni permises tant
-- que leurs gestes n'existent pas (C15b et C15c les ouvriront dans `private.budget_etiquettes_perso`).
--
-- Une règle perso a un titulaire (`budget_label_rule.owner_person_id`) ; une règle sans titulaire est du foyer et ne range jamais un perso,
-- une règle perso ne range jamais le joint ni le perso de l'autre. L'historique d'un perso (avant le mois de son premier branchement, 0177)
-- donne ses règles à la première lecture d'un branchement neuf (une charge fixe « à moi » au centime et par un mot), puis s'efface le jour
-- même (D29, D44) ; relu ou renouvelé, il s'efface sans rien donner (une règle oubliée ne renaît pas). Débrancher son dernier perso, ou
-- partir, efface ses règles (D44).
--
-- Le classement d'une lecture (`private.budget_classe_les_operations`, appelée par `private.budget_apres_une_lecture`) passe chaque titulaire
-- des opérations perso lues à `private.budget_classe_le_perso`, qui ne lève jamais : une panne garde la lecture et le rangement du joint, et
-- ne dit que son code (ni libellé ni montant). Le compteur « à ranger » de chacun (D48) : le joint, plus son perso (`personal_mine`).
--
-- Redéfinis à signature égale : `private.budget_garde_la_regle`, `private.budget_retient_une_regle` et `public.budget_oublie_une_regle`
-- (0170) ; `private.budget_classe_les_operations`, `private.budget_extrait_les_regles`, `public.budget_choix_d_etiquette` et
-- `public.budget_valide_les_operations` (0210) ; `private.budget_etat_operations` (0212) ; `private.budget_efface_les_donnees_lues` (0176) ;
-- `private.budget_apres_un_depart` (0203) ; `public.export_my_data()` n'exporte plus que ses propres règles perso.
--
-- DROITS : `public.budget_corrige_une_operation_perso` à `authenticated` seul ; `private.*` à personne ; la colonne neuve de
-- `budget_label_rule` se lit comme les autres (`select` de table à `authenticated`, sous la RLS du foyer).
-- COMPATIBLE avec l'appli en ligne : une colonne nulle, des fonctions neuves ; les fonctions redéfinies gardent leur signature et leur forme
-- de réponse (`budget_valide_les_operations` gagne le résultat `forbidden`, `budget_choix_d_etiquette` et `budget_oublie_une_regle` le statut
-- `compte_d_un_autre`, que l'appli en ligne ne reçoit que pour une opération ou une règle perso, qu'elle ne montre pas).
-- RETOUR ARRIÈRE : `delete from public.budget_label_rule where owner_person_id is not null` ; `drop function` des fonctions créées ci-dessous
-- et `drop trigger budget_operation_charge_du_perimetre on public.budget_operation` ; `create or replace` des fonctions redéfinies avec leur
-- définition d'origine (citée plus haut) et de `public.export_my_data()` (sans la condition sur `owner_person_id`) ; `delete from
-- private.budget_lecteur_inscrit` des quatre signatures ajoutées et `perimetre` d'origine pour les quatre mises à jour ; `update
-- public.budget_operation set label_kind = null, state = 'to_tell', household_question = null where scope = 'personal'` ; `alter table
-- public.budget_operation drop constraint budget_operation_etiquette_du_perimetre`, puis les contraintes `label_kind` et
-- `budget_operation_sens` de 0210 ; `alter table public.budget_label_rule drop constraint budget_label_rule_du_perimetre, drop constraint
-- budget_label_rule_unique, add constraint budget_label_rule_unique unique (household_id, pattern)`, la contrainte `target_kind` de 0170,
-- puis `drop column owner_person_id`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Les règles du titulaire ─────────────────────────────────────────────────────────────────────────────
alter table public.budget_label_rule
  -- Nul : une règle du foyer ; sinon, celle du compte perso de cette personne.
  add column owner_person_id uuid references public.user_profile (id) on delete cascade,
  drop constraint budget_label_rule_unique,
  add constraint budget_label_rule_unique unique nulls not distinct (household_id, owner_person_id, pattern),
  drop constraint budget_label_rule_target_kind_check,
  add constraint budget_label_rule_target_kind_check
    check (target_kind in ('post', 'fixed', 'transfer', 'advance_refund', 'not_shared', 'unplanned', 'other')),
  add constraint budget_label_rule_du_perimetre check (
    case when owner_person_id is null then target_kind <> 'unplanned'
         else target_kind in ('post', 'fixed', 'unplanned', 'other') end);
create index budget_label_rule_titulaire_idx on public.budget_label_rule (owner_person_id) where owner_person_id is not null;

-- Le titulaire d'une règle ne change pas plus que le reste ; la seule exception reste l'auteur disparu.
create or replace function private.budget_garde_la_regle() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.created_by is null and old.created_by is not null
     and (new.id, new.household_id, new.owner_person_id, new.pattern, new.target_kind, new.charge_id, new.seat_id, new.source, new.created_at)
         is not distinct from
         (old.id, old.household_id, old.owner_person_id, old.pattern, old.target_kind, old.charge_id, old.seat_id, old.source, old.created_at) then
    return new;
  end if;
  raise exception 'regle_figee' using errcode = '23514';
end $$;

-- ── Les étiquettes par périmètre (D40, D41) ─────────────────────────────────────────────────────────────
alter table public.budget_operation
  drop constraint budget_operation_label_kind_check,
  add constraint budget_operation_label_kind_check check (label_kind in (
    'post', 'fixed', 'transfer', 'advance_refund', 'not_shared', 'other', 'leftover_take', 'unplanned', 'for_household', 'transfer_to_joint')),
  -- Le sens (D31) : « Pas prévu » range un débit ou un remboursement ; « pour le foyer » et « virement vers le joint », un débit seulement.
  drop constraint budget_operation_sens,
  add constraint budget_operation_sens check (
    label_kind is null or label_kind in ('not_shared', 'other', 'unplanned')
    or (label_kind in ('post', 'fixed', 'advance_refund', 'leftover_take', 'for_household', 'transfer_to_joint') and amount_cents < 0)
    or (label_kind = 'transfer' and amount_cents > 0)),
  add constraint budget_operation_etiquette_du_perimetre check (
    case scope
      when 'household' then (label_kind is null or label_kind not in ('unplanned', 'for_household', 'transfer_to_joint'))
                            and household_question is distinct from 'for_household'
      else (label_kind is null or label_kind in ('post', 'fixed', 'unplanned', 'for_household', 'transfer_to_joint', 'other'))
           and transfer_seat_id is null and household_question is distinct from 'whose_transfer'
    end);

-- Un poste ou une charge fixe du périmètre : une charge à deux pour le joint, une charge de la place du titulaire pour un perso.
create function private.budget_garde_la_charge_du_perimetre() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.charge_id is not null and not exists (
       select 1 from public.budget_charge c left join public.budget_seat s on s.id = c.owner_seat_id
        where c.id = new.charge_id and c.household_id = new.household_id
          and case new.scope when 'household' then c.scope = 'shared'
                             else c.scope = 'seat' and s.person_id = new.owner_person_id end) then
    raise exception 'etiquette_hors_perimetre' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_operation_charge_du_perimetre before insert or update of charge_id on public.budget_operation
  for each row execute function private.budget_garde_la_charge_du_perimetre();

-- ── Le registre des lecteurs (0210) ─────────────────────────────────────────────────────────────────────
insert into private.budget_lecteur_inscrit (signature, perimetre, raison) values
  ('private.budget_ops_perso_de(uuid, uuid)', 'personal', 'la seule lecture des agrégats du perso d''une personne'),
  ('private.budget_extrait_les_regles_perso(uuid, uuid, uuid)', 'personal', 'l''historique du perso donne ses règles'),
  ('private.budget_classe_le_perso(uuid, uuid, uuid[])', 'personal', 'le classement du perso d''une personne, son historique effacé'),
  ('public.budget_corrige_une_operation_perso(uuid, text, uuid, boolean, integer)', 'personal', 'une étiquette du perso, par son titulaire');
update private.budget_lecteur_inscrit set perimetre = 'all', raison = 'le classement d''une lecture : le joint, puis chaque perso'
 where signature = 'private.budget_classe_les_operations(uuid, uuid[])';
update private.budget_lecteur_inscrit set perimetre = 'all', raison = 'valider les opérations du joint et de son perso'
 where signature = 'public.budget_valide_les_operations(jsonb)';
update private.budget_lecteur_inscrit set perimetre = 'all', raison = 'la liste fermée d''une opération du joint ou de son perso'
 where signature = 'public.budget_choix_d_etiquette(uuid)';

-- Les opérations du perso d'une personne qu'elle compte : jamais l'historique, jamais le joint ni le perso de l'autre.
create function private.budget_ops_perso_de(p_household uuid, p_owner uuid) returns setof public.budget_operation
language sql stable set search_path = '' as $$
  select o.* from public.budget_operation o
   where o.household_id = p_household and o.scope = 'personal' and o.owner_person_id = p_owner and o.state <> 'history' $$;

-- ── Le classeur du perso (`classement.classe_le_perso`) ─────────────────────────────────────────────────
-- `p_regles` et `p_charges` : celles du titulaire ; `p_regles_foyer` et `p_charges_foyer` : celles du foyer, lues pour la question seule.
create function private.budget_classe_perso(p_label text, p_amount bigint, p_regles jsonb, p_charges jsonb, p_regles_foyer jsonb,
                                            p_charges_foyer jsonb) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare
  v_propre constant jsonb := private.budget_classe(p_label, p_amount, p_regles, p_charges, '[]'::jsonb);
  v_mots text;
begin
  if v_propre ->> 'kind' <> 'to_tell' or p_amount >= 0 then
    return v_propre;
  end if;
  if private.budget_classe(p_label, p_amount,
       coalesce((select jsonb_agg(r) from jsonb_array_elements(p_regles_foyer) r where r ->> 'target_kind' in ('post', 'fixed')), '[]'::jsonb),
       p_charges_foyer, '[]'::jsonb) ->> 'kind' in ('post', 'fixed') then
    return jsonb_build_object('kind', 'to_tell', 'ref', null, 'estimated', false, 'rule_id', null, 'question', 'for_household');
  end if;
  v_mots := private.budget_normalise(p_label);
  if exists (select 1 from private.budget_enseignes() e where private.budget_contient(v_mots, e.enseigne)) then
    return jsonb_build_object('kind', 'unplanned', 'ref', null, 'estimated', true, 'rule_id', null, 'question', null);
  end if;
  return v_propre;
end $$;

-- ── Les règles du perso ─────────────────────────────────────────────────────────────────────────────────
-- Le foyer seul : une règle perso au même motif est une autre règle, qu'une règle du foyer ne remplace ni ne compte.
create or replace function private.budget_retient_une_regle(p_foyer uuid, p_motif text, p_cible text, p_charge uuid, p_place uuid, p_source text,
                                                            p_auteur uuid) returns uuid
language plpgsql set search_path = '' as $$
declare
  v_id uuid;
begin
  perform public.verrou_du_foyer(p_foyer);
  -- Le motif est vérifié ici : un `check` violé mettrait la ligne (le libellé) dans le message de Postgres.
  if p_motif is null or char_length(p_motif) not between 3 and 60 or p_motif !~ '^[a-z0-9]+( [a-z0-9]+)*$' then
    raise exception 'regle_motif_invalide' using errcode = '23514';
  end if;
  if p_cible in ('post', 'fixed') and not exists (
       select 1 from public.budget_charge c
        where c.id = p_charge and c.household_id = p_foyer and c.scope = 'shared'
          and c.nature = case p_cible when 'post' then 'post' else 'fixed' end) then
    raise exception 'regle_charge_inconnue' using errcode = '23514';
  end if;
  if p_cible = 'transfer' and not exists (select 1 from public.budget_seat s where s.id = p_place and s.household_id = p_foyer) then
    raise exception 'regle_place_inconnue' using errcode = '23514';
  end if;
  delete from public.budget_label_rule where household_id = p_foyer and owner_person_id is null and pattern = p_motif;
  if (select count(*) from public.budget_label_rule where household_id = p_foyer and owner_person_id is null) >= 500 then
    raise exception 'trop_de_regles' using errcode = '23514';
  end if;
  insert into public.budget_label_rule (household_id, pattern, target_kind, charge_id, seat_id, source, created_by)
  values (p_foyer, p_motif, p_cible, case when p_cible in ('post', 'fixed') then p_charge end,
          case when p_cible = 'transfer' then p_place end, p_source, p_auteur)
  returning id into v_id;
  return v_id;
end $$;

-- Retient une règle du perso de `p_titulaire` : un poste ou une charge fixe de sa place, « Pas prévu » ou « Autre ». 500 au plus par
-- titulaire. Une correction a son titulaire pour auteur ; l'historique n'en a pas.
create function private.budget_retient_une_regle_perso(p_foyer uuid, p_titulaire uuid, p_motif text, p_cible text, p_charge uuid,
                                                       p_source text) returns uuid
language plpgsql set search_path = '' as $$
declare
  v_id uuid;
begin
  perform public.verrou_du_foyer(p_foyer);
  if p_motif is null or char_length(p_motif) not between 3 and 60 or p_motif !~ '^[a-z0-9]+( [a-z0-9]+)*$' then
    raise exception 'regle_motif_invalide' using errcode = '23514';
  end if;
  if p_cible is null or p_cible not in ('post', 'fixed', 'unplanned', 'other') then
    raise exception 'regle_cible_invalide' using errcode = '23514';
  end if;
  if p_cible in ('post', 'fixed') and not exists (
       select 1 from public.budget_charge c join public.budget_seat s on s.id = c.owner_seat_id
        where c.id = p_charge and c.household_id = p_foyer and c.scope = 'seat' and s.person_id = p_titulaire and c.nature = p_cible) then
    raise exception 'regle_charge_inconnue' using errcode = '23514';
  end if;
  delete from public.budget_label_rule where household_id = p_foyer and owner_person_id = p_titulaire and pattern = p_motif;
  if (select count(*) from public.budget_label_rule where household_id = p_foyer and owner_person_id = p_titulaire) >= 500 then
    raise exception 'trop_de_regles' using errcode = '23514';
  end if;
  insert into public.budget_label_rule (household_id, owner_person_id, pattern, target_kind, charge_id, source, created_by)
  values (p_foyer, p_titulaire, p_motif, p_cible, case when p_cible in ('post', 'fixed') then p_charge end, p_source,
          case when p_source = 'correction' then p_titulaire end)
  returning id into v_id;
  return v_id;
end $$;

-- Retire une règle du foyer de l'appelant, ou une de ses règles perso ; celle du perso de l'autre ne se retire pas.
create or replace function public.budget_oublie_une_regle(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_titulaire uuid;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select r.owner_person_id into v_titulaire from public.budget_label_rule r where r.id = p_id and r.household_id = v_foyer for update;
  if not found then
    return jsonb_build_object('status', 'regle_introuvable');
  end if;
  if v_titulaire is distinct from auth.uid() and v_titulaire is not null then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  delete from public.budget_label_rule where id = p_id;
  return jsonb_build_object('status', 'ok');
end $$;

-- L'historique du perso de `p_titulaire` donne ses règles : une charge fixe de sa place au centime et par un mot. Seule la première lecture
-- réussie d'un branchement neuf apprend : relu, ou lu par un renouvellement, l'historique ne fait pas renaître une règle oubliée.
create function private.budget_extrait_les_regles_perso(p_foyer uuid, p_titulaire uuid, p_lecture uuid) returns void
language plpgsql set search_path = '' as $$
declare
  v_charges jsonb;
  v_op record;
  v_c jsonb;
  v_motif text;
begin
  if not exists (
       select 1 from public.budget_bank_read r join public.budget_bank_connection c on c.id = r.connection_id
        where r.id = p_lecture and c.household_id = p_foyer and c.account_use = 'personal' and c.granted_by = p_titulaire
          and c.supersedes_id is null
          and not exists (select 1 from public.budget_bank_read a
                           where a.connection_id = r.connection_id and a.id <> r.id and a.outcome in ('ok', 'partial'))) then
    return;
  end if;
  select coalesce(jsonb_agg(jsonb_build_object('id', c.id, 'label', c.label, 'code', c.code, 'nature', c.nature,
                                               'amount_cents', c.amount_cents)), '[]'::jsonb)
    into v_charges
    from public.budget_charge c join public.budget_seat s on s.id = c.owner_seat_id
   where c.household_id = p_foyer and c.scope = 'seat' and c.nature = 'fixed' and s.person_id = p_titulaire;
  -- La plus récente d'abord : à motif égal, c'est elle qui décide.
  for v_op in
    select o.label, o.amount_cents from public.budget_operation o
     where o.household_id = p_foyer and o.scope = 'personal' and o.owner_person_id = p_titulaire and o.state = 'history'
       and o.read_id = p_lecture and o.amount_cents < 0
     order by o.op_date desc, o.id
  loop
    v_c := private.budget_classe(v_op.label, v_op.amount_cents, '[]'::jsonb, v_charges, '[]'::jsonb);
    continue when v_c ->> 'kind' <> 'fixed';
    v_motif := private.budget_motif(v_op.label);
    continue when not private.budget_motif_valide(v_motif)
               or exists (select 1 from public.budget_label_rule r
                           where r.household_id = p_foyer and r.owner_person_id = p_titulaire and r.pattern = v_motif);
    exit when (select count(*) from public.budget_label_rule r where r.household_id = p_foyer and r.owner_person_id = p_titulaire) >= 500;
    perform private.budget_retient_une_regle_perso(p_foyer, p_titulaire, v_motif, 'fixed', (v_c ->> 'ref')::uuid, 'history');
  end loop;
end $$;

-- ── Classer ─────────────────────────────────────────────────────────────────────────────────────────────
-- Classe les opérations perso de `p_titulaire` encore à dire et sans étiquette parmi `p_operations`, après en avoir tiré les règles de
-- l'historique ; puis efface son historique, même en panne (D44). Ne lève jamais : une panne ne dit que son code.
create function private.budget_classe_le_perso(p_household uuid, p_owner uuid, p_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
declare
  v_regles jsonb;
  v_charges jsonb;
  v_regles_foyer jsonb;
  v_charges_foyer jsonb;
  v_op record;
  v_c jsonb;
begin
  begin
    perform private.budget_extrait_les_regles_perso(p_household, p_owner, (
      select o.read_id from public.budget_operation o
       where o.id = any (p_operations) and o.household_id = p_household and o.scope = 'personal' and o.owner_person_id = p_owner
         and o.read_id is not null
       limit 1));
    select coalesce(jsonb_agg(jsonb_build_object('id', r.id, 'pattern', r.pattern, 'target_kind', r.target_kind, 'charge_id', r.charge_id,
                                                 'seat_id', r.seat_id)), '[]'::jsonb)
      into v_regles from public.budget_label_rule r where r.household_id = p_household and r.owner_person_id = p_owner;
    select coalesce(jsonb_agg(jsonb_build_object('id', c.id, 'label', c.label, 'code', c.code, 'nature', c.nature,
                                                 'amount_cents', c.amount_cents)), '[]'::jsonb)
      into v_charges
      from public.budget_charge c join public.budget_seat s on s.id = c.owner_seat_id
     where c.household_id = p_household and c.scope = 'seat' and s.person_id = p_owner;
    select coalesce(jsonb_agg(jsonb_build_object('id', r.id, 'pattern', r.pattern, 'target_kind', r.target_kind, 'charge_id', r.charge_id,
                                                 'seat_id', r.seat_id)), '[]'::jsonb)
      into v_regles_foyer from public.budget_label_rule r where r.household_id = p_household and r.owner_person_id is null;
    select coalesce(jsonb_agg(jsonb_build_object('id', c.id, 'label', c.label, 'code', c.code, 'nature', c.nature,
                                                 'amount_cents', c.amount_cents)), '[]'::jsonb)
      into v_charges_foyer from public.budget_charge c where c.household_id = p_household and c.scope = 'shared';

    for v_op in
      select o.id, o.label, o.amount_cents from public.budget_operation o
       where o.id = any (p_operations) and o.household_id = p_household and o.scope = 'personal' and o.owner_person_id = p_owner
         and o.state = 'to_tell' and o.label_kind is null
       order by o.op_date, o.id
         for update
    loop
      v_c := private.budget_classe_perso(v_op.label, v_op.amount_cents, v_regles, v_charges, v_regles_foyer, v_charges_foyer);
      update public.budget_operation
         set counted_month = date_trunc('month', op_date)::date,
             state = case when v_c ->> 'kind' = 'to_tell' then 'to_tell' else 'proposed' end,
             label_kind = nullif(v_c ->> 'kind', 'to_tell'),
             charge_id = case when v_c ->> 'kind' in ('post', 'fixed') then (v_c ->> 'ref')::uuid end,
             estimated = (v_c ->> 'estimated')::boolean,
             rule_id = (v_c ->> 'rule_id')::uuid,
             household_question = v_c ->> 'question'
       where id = v_op.id;
    end loop;
  exception when others then
    raise warning 'classement perso en panne (%)', sqlstate;
  end;
  delete from public.budget_operation o
   where o.household_id = p_household and o.scope = 'personal' and o.owner_person_id = p_owner and o.state = 'history';
end $$;

-- Classe les opérations du joint encore à dire et sans étiquette parmi `p_operations` (les règles du foyer seules), puis passe celles de
-- chaque perso à son titulaire.
create or replace function private.budget_classe_les_operations(p_foyer uuid, p_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
declare
  v_regles jsonb;
  v_charges jsonb;
  v_op record;
  v_mois date;
  v_c jsonb;
  v_titulaire uuid;
begin
  if p_foyer is null or coalesce(cardinality(p_operations), 0) = 0 then
    return;
  end if;
  select coalesce(jsonb_agg(jsonb_build_object('id', r.id, 'pattern', r.pattern, 'target_kind', r.target_kind, 'charge_id', r.charge_id,
                                               'seat_id', r.seat_id)), '[]'::jsonb)
    into v_regles from public.budget_label_rule r where r.household_id = p_foyer and r.owner_person_id is null;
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

  for v_titulaire in
    select distinct o.owner_person_id from public.budget_operation o
     where o.id = any (p_operations) and o.household_id = p_foyer and o.scope = 'personal'
  loop
    perform private.budget_classe_le_perso(p_foyer, v_titulaire, p_operations);
  end loop;
end $$;

-- L'historique du joint (0210) : les règles du foyer seules.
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
               or exists (select 1 from public.budget_label_rule r
                           where r.household_id = p_foyer and r.owner_person_id is null and r.pattern = v_motif);
    exit when (select count(*) from public.budget_label_rule r where r.household_id = p_foyer and r.owner_person_id is null) >= 500;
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

-- ── La liste fermée du perso ────────────────────────────────────────────────────────────────────────────
-- Débit : les postes puis les charges fixes de la place du titulaire ; les deux sens : « Pas prévu », « Autre ». Dans l'ordre de l'écran.
create function private.budget_etiquettes_perso(p_foyer uuid, p_titulaire uuid, p_montant bigint)
returns table (kind text, ref uuid, name text, rang bigint)
language sql stable set search_path = '' as $$
  select e.kind, e.ref, e.name, row_number() over (order by e.groupe, e.cle collate "C", e.ref)
    from (
      select 1 as groupe, c.nature as kind, c.id as ref, c.label as name, case c.nature when 'post' then '1' else '2' end || lower(c.label) as cle
        from public.budget_charge c join public.budget_seat s on s.id = c.owner_seat_id
       where c.household_id = p_foyer and c.scope = 'seat' and s.person_id = p_titulaire and p_montant < 0
      union all
      select 2, 'unplanned', null, null, ''
      union all
      select 3, 'other', null, null, ''
    ) e $$;

-- ── Les fonctions de la personne ────────────────────────────────────────────────────────────────────────
-- La liste fermée d'une opération du joint, ou d'une opération de son propre perso.
create or replace function public.budget_choix_d_etiquette(p_operation uuid) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_op record;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select o.amount_cents, o.scope, o.owner_person_id into v_op from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.state <> 'history';
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_op.scope = 'personal' and v_op.owner_person_id <> auth.uid() then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  return jsonb_build_object('status', 'ok', 'choices', (
    select coalesce(jsonb_agg(jsonb_build_object('kind', e.kind, 'ref', e.ref, 'name', e.name) order by e.rang), '[]'::jsonb)
      from (select * from private.budget_etiquettes_permises(v_foyer, v_op.amount_cents) where v_op.scope = 'household'
            union all
            select * from private.budget_etiquettes_perso(v_foyer, auth.uid(), v_op.amount_cents) where v_op.scope = 'personal') e));
end $$;

-- Pose l'étiquette d'une opération de son propre perso (`If-Match` : `p_version`) : une proposition acceptée ou corrigée, une validée
-- recorrigée dans le mois courant seulement. `p_remember` retient le libellé comme règle perso, quand il a un motif.
create function public.budget_corrige_une_operation_perso(p_operation uuid, p_kind text, p_ref uuid, p_remember boolean, p_version integer)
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
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'personal' and o.state <> 'history'
     for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_op.owner_person_id <> v_personne then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  if not exists (select 1 from private.budget_etiquettes_perso(v_foyer, v_personne, v_op.amount_cents) e
                  where e.kind = p_kind and e.ref is not distinct from p_ref) then
    return jsonb_build_object('status', 'etiquette_hors_liste');
  end if;
  if v_op.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_op.version);
  end if;
  if v_op.state = 'validated' and v_op.counted_month <> public.budget_mois_courant() then
    return jsonb_build_object('status', 'mois_clos');
  end if;

  -- Une règle de trop annule aussi l'étiquette : la personne qui a demandé de retenir n'a pas un rangement à moitié fait.
  begin
    update public.budget_operation
       set label_kind = p_kind,
           charge_id = case when p_kind in ('post', 'fixed') then p_ref end,
           estimated = false, rule_id = null, household_question = null,
           counted_month = date_trunc('month', op_date)::date,
           state = case when state = 'validated' then 'validated' else 'proposed' end,
           validated_at = case when state = 'validated' then public.maintenant() end,
           validated_by = case when state = 'validated' then v_personne end,
           version = version + 1
     where id = v_op.id
    returning * into v_op;

    if p_remember then
      v_motif := private.budget_motif(v_op.label);
      if private.budget_motif_valide(v_motif) then
        v_regle := private.budget_retient_une_regle_perso(v_foyer, v_personne, v_motif, p_kind, v_op.charge_id, 'correction');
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

-- « Tout valider » (0210), le joint et son propre perso : `forbidden` pour une ligne du perso de l'autre, rien n'y change. Une opération
-- perso compte dans le mois de sa date.
create or replace function public.budget_valide_les_operations(p_operations jsonb) returns jsonb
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
     where o.id = (v_ligne ->> 'id')::uuid and o.household_id = v_foyer and o.state <> 'history'
       for update;
    if not found then
      v_resultat := 'introuvable';
    elsif v_op.scope = 'personal' and v_op.owner_person_id <> v_personne then
      v_resultat := 'forbidden';
    elsif v_op.state = 'validated' then
      v_resultat := 'already_validated';
    elsif v_op.version <> (v_ligne ->> 'version')::integer then
      v_resultat := 'stale_version';
    -- Sans étiquette, ou avec une étiquette sortie de la liste (sa charge retirée ou passée d'un poste à une charge fixe) : à dire.
    elsif v_op.label_kind is null or not exists (
            select 1 from private.budget_etiquettes_permises(v_foyer, v_op.amount_cents) e
             where v_op.scope = 'household'
               and e.kind = v_op.label_kind and e.ref is not distinct from coalesce(v_op.charge_id, v_op.transfer_seat_id)
            union all
            select 1 from private.budget_etiquettes_perso(v_foyer, v_personne, v_op.amount_cents) e
             where v_op.scope = 'personal' and e.kind = v_op.label_kind and e.ref is not distinct from v_op.charge_id) then
      v_resultat := 'needs_label';
    else
      update public.budget_operation
         set state = 'validated', validated_at = public.maintenant(), validated_by = v_personne, estimated = false,
             counted_month = case scope when 'household' then private.budget_mois_compte(v_foyer, coalesce(counted_month, op_date))
                                        else date_trunc('month', op_date)::date end,
             version = version + 1
       where id = v_op.id
      returning * into v_op;
      v_resultat := 'validated';
    end if;
    v_resultats := v_resultats || jsonb_build_object('id', v_ligne ->> 'id', 'result', v_resultat,
                                                     'version', case when v_resultat not in ('introuvable', 'forbidden') then v_op.version end);
  end loop;
  return jsonb_build_object('status', 'ok', 'results', v_resultats);
end $$;

-- ── L'état du mois (0212) : « à ranger », le joint et son perso (D48) ───────────────────────────────────
create or replace function private.budget_etat_operations(p_foyer uuid, p_personne uuid, p_mois date) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
    'household', (select count(*) from private.budget_ops_du_foyer(p_foyer) o where o.state in ('proposed', 'to_tell')),
    'personal_mine', (select count(*) from private.budget_ops_perso_de(p_foyer, p_personne) o where o.state in ('proposed', 'to_tell')),
    'pending_at_bank', coalesce((
      select r.pending_count from public.budget_bank_read r join public.budget_bank_connection c on c.id = r.connection_id
       where c.household_id = p_foyer and c.account_use = 'joint' and c.state in ('reading', 'connected', 'unreachable')
         and r.outcome in ('ok', 'partial')
       order by r.finished_at desc limit 1), 0),
    'spent_by_post', coalesce((
      select jsonb_object_agg(d.charge_id::text, d.depense)
        from (select x.charge_id, sum(x.centimes)::bigint as depense
                from (select o.charge_id, -o.amount_cents as centimes from private.budget_ops_du_foyer(p_foyer) o
                       where o.state = 'validated' and o.label_kind = 'post' and o.counted_month = p_mois and o.charge_id is not null
                      union all
                      select l.charge_id, l.amount_cents
                        from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
                       where a.household_id = p_foyer and a.state = 'confirmed' and a.counted_month = p_mois and l.kind = 'post'
                         and l.charge_id is not null) x
               group by x.charge_id) d), '{}'::jsonb),
    'validated_fixed_ids', coalesce((
      select jsonb_agg(distinct o.charge_id) from private.budget_ops_du_foyer(p_foyer) o
       where o.state = 'validated' and o.label_kind = 'fixed' and o.counted_month = p_mois and o.charge_id is not null), '[]'::jsonb),
    'expenses_noted_cents', 0) $$;

-- ── Débrancher, partir (D44) ────────────────────────────────────────────────────────────────────────────
-- Le corps de 0176, plus les règles : un perso débranché ne laisse rien, pas même ce qu'il a appris, sauf si un autre perso de la personne
-- lit encore (une connexion ni révoquée ni remplacée).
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
  if p_tout then
    delete from public.budget_label_rule r using public.budget_bank_connection c
     where c.id = p_connection and c.account_use = 'personal' and r.household_id = c.household_id and r.owner_person_id = c.granted_by
       and not exists (
         select 1 from public.budget_bank_connection autre
          where autre.household_id = c.household_id and autre.granted_by = c.granted_by and autre.account_use = 'personal'
            and autre.id <> c.id and autre.state <> 'revoked'
            and not exists (select 1 from public.budget_bank_connection n where n.supersedes_id = autre.id));
  end if;
end $$;

-- Le corps de 0203, plus ses règles perso.
create or replace function private.budget_apres_un_depart(p_person uuid) returns void
language plpgsql set search_path = '' as $$
begin
  delete from public.budget_operation where scope = 'personal' and owner_person_id = p_person;
  delete from public.budget_bank_connection where granted_by = p_person and account_use = 'personal';
  delete from public.budget_label_rule where owner_person_id = p_person;
end $$;

-- ── L'export de la personne : ses propres règles perso, jamais celles de l'autre ───────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_avant constant text := 'from public.budget_label_rule r, hh where r.household_id = hh.id)';
  v_apres constant text :=
    'from public.budget_label_rule r, hh where r.household_id = hh.id and (r.owner_person_id is null or r.owner_person_id = auth.uid()))';
begin
  if v_corps not like '%r.owner_person_id is null or r.owner_person_id = auth.uid()%' then
    v_corps := replace(v_corps, v_avant, v_apres);
    if v_corps not like '%r.owner_person_id is null or r.owner_person_id = auth.uid()%' then
      raise exception 'export_my_data : les règles exportées n''ont pas été reconnues';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_garde_la_charge_du_perimetre(),
  private.budget_ops_perso_de(uuid, uuid),
  private.budget_classe_perso(text, bigint, jsonb, jsonb, jsonb, jsonb),
  private.budget_retient_une_regle_perso(uuid, uuid, text, text, uuid, text),
  private.budget_extrait_les_regles_perso(uuid, uuid, uuid),
  private.budget_classe_le_perso(uuid, uuid, uuid[]),
  private.budget_etiquettes_perso(uuid, uuid, bigint),
  public.budget_corrige_une_operation_perso(uuid, text, uuid, boolean, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_corrige_une_operation_perso(uuid, text, uuid, boolean, integer) to authenticated;
