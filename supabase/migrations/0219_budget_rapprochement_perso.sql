-- ═══════════════════════════════════════════════════════════════════════════
-- 0219 · LE RAPPROCHEMENT DU VIREMENT PERSO → JOINT ET « ANNONCÉ » À UN SEUL ÉCRIVAIN (voie Cœur C15c, migration C-M11c ; D47, N15,
-- A-6)
--
-- (1) Un seul écrivain de la coche « Annoncé » (D47). `private.budget_marque_annonce` écrit `announced_at` et sa source
-- (`announced_source` : `declared` « C'est fait », `personal_auto` le rapprochement, `personal_validation` la personne qui confirme le lien) ;
-- déjà annoncé, elle rend `already_announced` sans rien changer : trois chemins, une écriture. « Pas encore fait »
-- (`public.budget_retire_l_annonce`) efface la coche, quelle qu'en soit la source, et ferme la coche automatique de ce virement pour
-- toujours (`auto_announce_closed`) ; ses débits liés sortent du rapprochement (`transfer_link_dismissed`). Le garde du virement réserve
-- les trois colonnes au réglage `annonce` ; une contrainte lie la source à la coche.
--
-- (2) Le rapprochement (`private.budget_rapproche_un_virement_perso`, après chaque lecture, avant la reconnaissance des crédits du joint
-- pour que la coche y serve, A-6). Candidat : un débit du perso du titulaire encore à ranger, sans règle, daté entre le jour de préparation
-- du virement et le 5 du mois (`private.budget_mois_du_virement_perso`). Sa cible : le plus ancien virement de sa place qui attendait,
-- avant cette lecture, exactement ce montant (D46) ; sinon le virement de ce mois déjà reçu de ce montant. Puis, dans l'ordre :
-- - une cible dont la coche automatique est fermée, ou aucune cible : rien ; un débit que le rapprochement avait rangé retourne au
--   classement ;
-- - un autre débit du même montant dans la même fenêtre : la question « C'est ton virement vers le joint ? », sans attente ;
-- - une cible déjà reçue : le débit est proposé « Virement vers le joint » (estimé), sans coche ;
-- - sûr (un crédit du joint du même montant, du jour du débit à trois jours plus tard, compté dans la cible, ou sans place et sans autre
--   virement qui l'attende ; ou le libellé, critère fermé par N15) : la coche `personal_auto`, et le débit proposé ;
-- - sinon le débit attend le crédit (`link_state = 'waiting_credit'`) : `public.budget_attend_le_credit` le tient hors du rangement
--   jusqu'au troisième jour après sa date, à l'horloge et non à une lecture ; la question apparaît alors seule.
-- Le rapprochement réécrit une proposition de machine : il ne monte pas la version (la personne n'a rien dit). Il ne lève jamais : une
-- panne garde la lecture et ne dit que son code.
--
-- (3) La personne : `public.budget_repond_au_lien` (« Oui » : la coche `personal_validation` si le virement n'est pas reçu, le débit
-- proposé ; « Non » : écarté du rapprochement, rangé sur une charge « à moi » ou « Pas prévu ») ; `public.budget_corrige_une_operation_perso`
-- (le `PATCH`) pose « Virement vers le joint », qui entre dans la liste fermée d'un débit perso, et coche de même ; il n'en retient pas de
-- règle : le virement se reconnaît à son montant et au crédit du joint, pas à son libellé.
--
-- Écarts au plan, voulus : `budget_marque_annonce` n'a pas de paramètre d'opération (le lien est `budget_operation.linked_transfer_id`,
-- écrit par l'appelant) ; le rapprochement reçoit les opérations de la lecture, pas l'heure : il retranche leurs crédits pour lire le
-- reste attendu d'avant la passe, et l'heure est `public.maintenant()`.
--
-- Verrous : foyer, personne (`private.verrouille_la_personne`, le titulaire de la place), puis lignes. Chaque fonction qui finit par
-- `budget_marque_annonce` prend la personne avant ses lignes.
--
-- Redéfinis : `private.budget_garde_le_virement` (0165), `public.budget_annonce_le_virement` et `public.budget_retire_l_annonce` (0178),
-- `private.budget_virements_lus` (0211 : `announced_source`), `private.budget_apres_une_lecture` (0213), `private.budget_etiquettes_perso`,
-- `public.budget_corrige_une_operation_perso` et `private.budget_etat_operations` (0216), la contrainte
-- `budget_operation_etiquette_du_perimetre` (0216) et la liste des questions (0210) ; `public.export_my_data()` exporte les trois colonnes
-- du lien d'une opération.
--
-- DROITS : `public.budget_repond_au_lien` et `public.budget_attend_le_credit` à `authenticated` seul ; les fonctions redéfinies gardent les
-- leurs ; `private.*` à personne ; les deux colonnes neuves de `budget_operation` en `select` à `authenticated` (ses droits sont par
-- colonne) ; `budget_transfer` se lit déjà en entier.
-- COMPATIBLE avec l'appli en ligne : des colonnes neuves à défaut, des fonctions de même signature et de même réponse ; une coche déjà posée
-- devient `declared` (sa version monte d'un cran : un « Pas encore fait » sur l'ancienne version relit le virement) ; la question
-- `transfer_to_joint` et l'étiquette `transfer_to_joint` n'apparaissent qu'avec l'API qui les rend.
-- RETOUR ARRIÈRE : `delete from private.budget_lecteur_inscrit` des quatre signatures ajoutées ; `drop function` des fonctions créées
-- ci-dessous ; `create or replace` des fonctions redéfinies avec leur corps d'origine (migrations citées) ; `update public.budget_operation
-- set household_question = null, link_state = null, state = 'to_tell' where household_question = 'transfer_to_joint'` et `update … set
-- label_kind = null, state = 'to_tell' where label_kind = 'transfer_to_joint' and state <> 'validated'` avant de remettre les deux
-- contraintes d'origine ; `alter table public.budget_operation drop column linked_transfer_id, drop column transfer_link_dismissed` ;
-- `alter table public.budget_transfer drop constraint budget_transfer_annonce_et_source, drop column announced_source, drop column
-- auto_announce_closed` ; `create or replace` de `public.export_my_data()` sans les trois clés ajoutées.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Les colonnes ────────────────────────────────────────────────────────────────────────────────────────
alter table public.budget_transfer
  add column announced_source text check (announced_source in ('declared', 'personal_auto', 'personal_validation')),
  -- « Pas encore fait » : le rapprochement ne coche plus jamais ce virement ; la personne le peut toujours.
  add column auto_announce_closed boolean not null default false;

alter table public.budget_operation
  -- Le virement que ce débit perso paie : le rapprochement, la réponse ou l'étiquette l'écrivent ; « Pas encore fait » le défait.
  add column linked_transfer_id uuid references public.budget_transfer (id) on delete set null,
  add column transfer_link_dismissed boolean not null default false,
  drop constraint budget_operation_household_question_check,
  add constraint budget_operation_household_question_check
    check (household_question in ('whose_transfer', 'for_household', 'transfer_to_joint')),
  drop constraint budget_operation_etiquette_du_perimetre,
  add constraint budget_operation_etiquette_du_perimetre check (
    case scope
      when 'household' then (label_kind is null or label_kind not in ('unplanned', 'for_household', 'transfer_to_joint'))
                            and (household_question is null or household_question = 'whose_transfer')
                            and linked_transfer_id is null and not transfer_link_dismissed
      else (label_kind is null or label_kind in ('post', 'fixed', 'unplanned', 'for_household', 'transfer_to_joint', 'other'))
           and transfer_seat_id is null and household_question is distinct from 'whose_transfer'
    end);
create index budget_operation_virement_lie_idx on public.budget_operation (linked_transfer_id) where linked_transfer_id is not null;
grant select (linked_transfer_id, transfer_link_dismissed) on table public.budget_operation to authenticated;

-- ── Le garde du virement (0165) : la coche, sa source et sa fermeture sous le réglage `annonce` ──────────
create or replace function private.budget_garde_le_virement() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_virement constant boolean := coalesce(current_setting('popote.budget_virement', true), '') = 'on';
  v_reception constant boolean := coalesce(current_setting('popote.budget_reception', true), '') = 'on';
  v_annonce constant boolean := coalesce(current_setting('popote.budget_annonce', true), '') = 'on';
  v_clos constant boolean := exists (select 1 from public.budget_month m
                                      where m.household_id = old.household_id and m.month = old.month and m.closed_at is not null);
begin
  if (new.id, new.household_id, new.month, new.seat_id, new.share_cents)
     is distinct from (old.id, old.household_id, old.month, old.seat_id, old.share_cents) then
    raise exception 'virement_fige' using errcode = '23514';
  end if;
  if new.carry_out_cents is distinct from old.carry_out_cents and exists (
       select 1 from public.budget_transfer t where t.household_id = old.household_id and t.seat_id = old.seat_id
          and t.month = (old.month + interval '1 month')::date) then
    raise exception 'report_deja_pris' using errcode = '23514';
  end if;
  if (new.adjustment_cents, new.topup_cents, new.advances_cents, new.carry_in_cents, new.amount_cents, new.carry_out_cents)
     is distinct from (old.adjustment_cents, old.topup_cents, old.advances_cents, old.carry_in_cents, old.amount_cents, old.carry_out_cents) then
    if v_clos then
      raise exception 'mois_clos_fige' using errcode = '23514';
    end if;
    if not v_virement then
      raise exception 'virement_fige' using errcode = '23514';
    end if;
    if old.announced_at is not null or old.received_on is not null then
      raise exception 'virement_annonce_ou_recu' using errcode = '23514';
    end if;
  end if;
  if (new.received_cents, new.received_on) is distinct from (old.received_cents, old.received_on) then
    if not v_reception then
      raise exception 'reception_reservee' using errcode = '23514';
    end if;
    if v_clos and greatest(new.received_cents - new.amount_cents, 0) is distinct from greatest(old.received_cents - old.amount_cents, 0) then
      raise exception 'mois_clos_fige' using errcode = '23514';
    end if;
  end if;
  if (new.announced_at, new.announced_source, new.auto_announce_closed)
     is distinct from (old.announced_at, old.announced_source, old.auto_announce_closed) and not v_annonce then
    raise exception 'annonce_reservee' using errcode = '23514';
  end if;
  if new.* is distinct from old.* then
    new.version := old.version + 1;
  end if;
  return new;
end $$;

-- Une coche déjà posée l'a été par « C'est fait », le seul chemin jusqu'ici.
select private.budget_autorise('annonce', true);
update public.budget_transfer set announced_source = 'declared' where announced_at is not null;
select private.budget_autorise('annonce', false);
alter table public.budget_transfer
  add constraint budget_transfer_annonce_et_source check ((announced_source is null) = (announced_at is null));

-- ── L'écrivain de la coche (D47) ────────────────────────────────────────────────────────────────────────
-- `announced` : écrite ; `already_announced` : déjà là, rien ne change (ni l'heure ni la source) ; `closed` : la coche automatique d'un
-- virement où la personne a dit « Pas encore fait ».
create function private.budget_marque_annonce(p_transfer uuid, p_source text) returns text
language plpgsql set search_path = '' as $$
declare
  v_foyer uuid;
  v_titulaire uuid;
  v_virement public.budget_transfer;
begin
  if p_source is null or p_source not in ('declared', 'personal_auto', 'personal_validation') then
    raise exception 'source_inconnue' using errcode = '22023';
  end if;
  select t.household_id into v_foyer from public.budget_transfer t where t.id = p_transfer;
  if v_foyer is null then
    raise exception 'virement_inconnu' using errcode = '22023';
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select s.person_id into v_titulaire from public.budget_transfer t join public.budget_seat s on s.id = t.seat_id where t.id = p_transfer;
  if v_titulaire is not null then
    perform private.verrouille_la_personne(v_titulaire);
  end if;
  select * into v_virement from public.budget_transfer t where t.id = p_transfer for update;
  if v_virement.announced_at is not null then
    return 'already_announced';
  end if;
  if p_source = 'personal_auto' and v_virement.auto_announce_closed then
    return 'closed';
  end if;
  perform private.budget_autorise('annonce', true);
  update public.budget_transfer set announced_at = public.maintenant(), announced_source = p_source where id = p_transfer;
  perform private.budget_autorise('annonce', false);
  return 'announced';
end $$;

-- ── « C'est fait » et « Pas encore fait » (0178) ────────────────────────────────────────────────────────
-- Le corps de 0178 ; la coche passe par son écrivain, la personne est verrouillée avant la ligne.
create or replace function public.budget_annonce_le_virement(p_transfer uuid, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_maintenant constant timestamptz := public.maintenant();
  v_virement public.budget_transfer;
  v_place public.budget_seat;
  v_plan_etat text;
  v_resultat text := 'done';
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  perform private.verrouille_la_personne(v_personne);
  select * into v_virement from public.budget_transfer where id = p_transfer and household_id = v_foyer;
  select * into v_place from public.budget_seat where household_id = v_foyer and person_id = v_personne;
  if v_virement.id is null or v_place.id is null or v_virement.seat_id <> v_place.id then
    return jsonb_build_object('status', 'virement_inconnu');
  end if;
  select state into v_plan_etat from public.budget_plan where household_id = v_foyer;
  if v_plan_etat is distinct from 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  if v_place.share_accepted_at is null then
    return jsonb_build_object('status', 'part_a_confirmer');
  end if;
  if v_virement.announced_at is not null then
    v_resultat := 'already_done';
  else
    if v_virement.received_on is not null or v_virement.received_cents > 0 then
      return jsonb_build_object('status', 'virement_recu');
    end if;
    if p_version is distinct from v_virement.version then
      return jsonb_build_object('status', 'virement_perime');
    end if;
    perform private.budget_marque_annonce(v_virement.id, 'declared');
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', v_resultat,
                            'transfer', private.budget_virement_lu(v_foyer, v_virement.id, v_place.id, v_maintenant));
end $$;

-- Rend des débits perso que le rapprochement avait rangés à leur classement d'origine (`private.budget_classe_le_perso`, 0216). Une
-- opération validée ne bouge pas.
create function private.budget_rend_au_classement(p_household uuid, p_owner uuid, p_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
begin
  if coalesce(cardinality(p_operations), 0) = 0 then
    return;
  end if;
  update public.budget_operation
     set state = 'to_tell', label_kind = null, charge_id = null, estimated = false, rule_id = null, household_question = null,
         link_state = null, linked_transfer_id = null
   where id = any (p_operations) and household_id = p_household and scope = 'personal' and owner_person_id = p_owner
     and state <> 'validated';
  perform private.budget_classe_le_perso(p_household, p_owner, p_operations);
end $$;

-- Le corps de 0178 ; la coche tombe quelle qu'en soit la source et ne revient plus d'elle-même (D47) : les débits liés sortent du
-- rapprochement, ceux qu'il avait rangés retournent au classement.
create or replace function public.budget_retire_l_annonce(p_transfer uuid, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_maintenant constant timestamptz := public.maintenant();
  v_virement public.budget_transfer;
  v_place public.budget_seat;
  v_plan_etat text;
  v_resultat text := 'done';
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  perform private.verrouille_la_personne(v_personne);
  select * into v_virement from public.budget_transfer where id = p_transfer and household_id = v_foyer;
  select * into v_place from public.budget_seat where household_id = v_foyer and person_id = v_personne;
  if v_virement.id is null or v_place.id is null or v_virement.seat_id <> v_place.id then
    return jsonb_build_object('status', 'virement_inconnu');
  end if;
  select state into v_plan_etat from public.budget_plan where household_id = v_foyer;
  if v_plan_etat is distinct from 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  if v_virement.announced_at is null and v_virement.received_on is null and v_virement.received_cents = 0 then
    v_resultat := 'already_done';
  else
    if v_virement.received_on is not null or v_virement.received_cents > 0 then
      return jsonb_build_object('status', 'virement_recu');
    end if;
    if p_version is distinct from v_virement.version then
      return jsonb_build_object('status', 'virement_perime');
    end if;
    perform private.budget_autorise('annonce', true);
    update public.budget_transfer set announced_at = null, announced_source = null, auto_announce_closed = true where id = v_virement.id;
    perform private.budget_autorise('annonce', false);
    update public.budget_operation set transfer_link_dismissed = true
     where linked_transfer_id = v_virement.id and household_id = v_foyer and scope = 'personal' and owner_person_id = v_personne;
    perform private.budget_rend_au_classement(v_foyer, v_personne, array(
      select o.id from public.budget_operation o
       where o.linked_transfer_id = v_virement.id and o.household_id = v_foyer and o.scope = 'personal'
         and o.owner_person_id = v_personne and o.state in ('to_tell', 'proposed')
         and (o.label_kind = 'transfer_to_joint' or o.household_question = 'transfer_to_joint')));
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', v_resultat,
                            'transfer', private.budget_virement_lu(v_foyer, v_virement.id, v_place.id, v_maintenant));
end $$;

-- ── Le rapprochement ────────────────────────────────────────────────────────────────────────────────────
-- Le mois du virement qu'un débit perso de ce jour peut payer : celui qui suit, à partir de son jour de préparation ; le mois même,
-- jusqu'au 5 ; aucun entre les deux.
create function private.budget_mois_du_virement_perso(p_jour date) returns date
language sql immutable strict parallel safe set search_path = '' as $$
  select case
    when p_jour >= public.budget_jour_de_preparation(p_jour) then (date_trunc('month', p_jour) + interval '1 month')::date
    when extract(day from p_jour) <= 5 then date_trunc('month', p_jour)::date
  end $$;

-- Le libellé seul ne suffit pas (N15) : un « VIR VERS COMPTE JOINT » n'en dit pas le mois. Le critère reste écrit, fermé.
create function private.budget_rapprochement_par_libelle() returns boolean
language sql immutable parallel safe set search_path = '' as $$
  select false $$;

-- Un débit qui attend le crédit du joint reste hors du rangement jusqu'au troisième jour après sa date (jour de Paris).
create function public.budget_attend_le_credit(p_link_state text, p_op_date date) returns boolean
language sql stable set search_path = '' as $$
  select coalesce(p_link_state = 'waiting_credit' and (public.maintenant() at time zone 'Europe/Paris')::date < p_op_date + 3, false) $$;

-- Rapproche les débits du perso de `p_owner` des virements de sa place. `p_new_operations` : la lecture en cours, dont les crédits déjà
-- comptés ne font pas d'un virement qui attendait un virement « reçu avant ». Idempotente ; ne lève jamais.
create function private.budget_rapproche_un_virement_perso(p_household uuid, p_owner uuid, p_new_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
declare
  v_place uuid;
  v_op record;
  v_mois date;
  v_attendu public.budget_transfer;
  v_recu uuid;
  v_cible uuid;
  v_ferme boolean;
  v_sur boolean;
  v_etat text;
  v_genre text;
  v_estime boolean;
  v_question text;
  v_attente text;
begin
  begin
    select s.id into v_place from public.budget_seat s where s.household_id = p_household and s.person_id = p_owner;
    if v_place is null then
      return;
    end if;
    perform public.verrou_du_foyer(p_household);
    perform private.verrouille_la_personne(p_owner);
    for v_op in
      select o.id, o.label, o.amount_cents, o.op_date, o.label_kind, o.household_question from public.budget_operation o
       where o.household_id = p_household and o.scope = 'personal' and o.owner_person_id = p_owner and o.amount_cents < 0
         and o.state in ('to_tell', 'proposed') and not o.transfer_link_dismissed and o.rule_id is null
         and (o.label_kind is null or o.estimated) and o.household_question is distinct from 'for_household'
         and private.budget_mois_du_virement_perso(o.op_date) is not null
       order by o.op_date, o.id
         for update
    loop
      v_mois := private.budget_mois_du_virement_perso(v_op.op_date);
      -- Le plus ancien virement préparé au jour du débit dont le reste attendu, avant les crédits de cette lecture, est le débit (D46).
      select t.* into v_attendu from public.budget_transfer t
       where t.household_id = p_household and t.seat_id = v_place
         and v_op.op_date >= public.budget_jour_de_preparation((t.month - interval '1 month')::date)
         and t.amount_cents - t.received_cents + coalesce((
               select sum(c.amount_cents) from public.budget_operation c
                where c.id = any (p_new_operations) and c.transfer_id = t.id), 0) = -v_op.amount_cents
       order by t.month
       limit 1;
      v_recu := null;
      if v_attendu.id is null then
        select t.id into v_recu from public.budget_transfer t
         where t.household_id = p_household and t.seat_id = v_place and t.month = v_mois and t.received_on is not null
           and t.amount_cents = -v_op.amount_cents;
      end if;
      v_cible := coalesce(v_attendu.id, v_recu);
      select t.auto_announce_closed into v_ferme from public.budget_transfer t where t.id = v_cible;

      if v_cible is null or v_ferme then
        if v_op.label_kind = 'transfer_to_joint' or v_op.household_question = 'transfer_to_joint' then
          perform private.budget_rend_au_classement(p_household, p_owner, array[v_op.id]);
        end if;
        continue;
      end if;

      if (select count(*) from public.budget_operation d
           where d.household_id = p_household and d.scope = 'personal' and d.owner_person_id = p_owner and d.state <> 'history'
             and d.amount_cents = v_op.amount_cents and private.budget_mois_du_virement_perso(d.op_date) = v_mois) > 1 then
        v_etat := 'to_tell'; v_genre := null; v_estime := false; v_question := 'transfer_to_joint'; v_attente := null;
      elsif v_attendu.id is null then
        v_etat := 'proposed'; v_genre := 'transfer_to_joint'; v_estime := true; v_question := null; v_attente := null;
      else
        v_sur := (private.budget_rapprochement_par_libelle()
                  and (private.budget_contient(private.budget_normalise(v_op.label), 'joint')
                       or private.budget_contient(private.budget_normalise(v_op.label), 'commun')))
          or exists (
               select 1 from public.budget_operation c
                where c.household_id = p_household and c.scope = 'household' and c.state <> 'history'
                  and c.amount_cents = -v_op.amount_cents and c.op_date between v_op.op_date and v_op.op_date + 3
                  and (c.transfer_id = v_attendu.id
                       -- Pas encore à une place : sûr si aucun autre virement n'attend ce montant (jamais celui de l'autre place).
                       or (c.transfer_id is null and c.transfer_seat_id is null and c.rule_id is null
                           and coalesce(c.label_kind, 'transfer') = 'transfer'
                           and not exists (
                                 select 1 from public.budget_transfer a
                                  where a.household_id = p_household and a.id <> v_attendu.id and a.received_on is null
                                    and a.amount_cents - a.received_cents = c.amount_cents
                                    and c.op_date >= public.budget_jour_de_preparation((a.month - interval '1 month')::date)))));
        if v_sur then
          perform private.budget_marque_annonce(v_attendu.id, 'personal_auto');
          v_etat := 'proposed'; v_genre := 'transfer_to_joint'; v_estime := true; v_question := null; v_attente := null;
        else
          v_etat := 'to_tell'; v_genre := null; v_estime := false; v_question := 'transfer_to_joint'; v_attente := 'waiting_credit';
        end if;
      end if;

      update public.budget_operation
         set state = v_etat, label_kind = v_genre, charge_id = null, estimated = v_estime, household_question = v_question,
             link_state = v_attente, linked_transfer_id = v_cible, counted_month = date_trunc('month', op_date)::date
       where id = v_op.id
         and (state, label_kind, charge_id, estimated, household_question, link_state, linked_transfer_id, counted_month)
             is distinct from
             (v_etat, v_genre, null::uuid, v_estime, v_question, v_attente, v_cible, date_trunc('month', op_date)::date);
    end loop;
  exception when others then
    raise warning 'rapprochement perso en panne (%)', sqlstate;
  end;
end $$;

-- ── Après une lecture (0213) : le rapprochement de chaque perso, avant la reconnaissance des crédits ────
create or replace function private.budget_apres_une_lecture(p_household uuid, p_read uuid, p_new_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
declare
  v_suivi date;
  v_lecture record;
  v_titulaire uuid;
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
    perform private.budget_reconnait_un_double_paiement(p_household, p_new_operations);
    -- La coche du rapprochement sert à la reconnaissance qui suit (A-6).
    for v_titulaire in
      select s.person_id from public.budget_seat s where s.household_id = p_household and s.person_id is not null order by s.slot
    loop
      perform private.budget_rapproche_un_virement_perso(p_household, v_titulaire, p_new_operations);
    end loop;
    perform private.budget_reconnait_un_virement(p_household, p_new_operations);
    select r.kind, r.finished_at into v_lecture from public.budget_bank_read r where r.id = p_read;
    perform private.budget_apres_classement(p_household, p_read, v_lecture.kind, coalesce(v_lecture.finished_at, public.maintenant()));
  exception when others then
    raise warning 'classement en panne (%)', sqlstate;
  end;
end $$;

-- ── « C'est ton virement vers le joint ? » ──────────────────────────────────────────────────────────────
-- Répond pour un débit de son perso qui porte la question. Rend sa version. Refus : `parametre_invalide`, `introuvable`,
-- `compte_d_un_autre`, `etiquette_hors_liste` (un crédit), `question_close`.
create function public.budget_repond_au_lien(p_operation uuid, p_answer text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_op public.budget_operation;
  v_c jsonb;
  v_reconnue boolean;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_operation is null or p_answer is null or p_answer not in ('yes', 'no') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  perform private.verrouille_la_personne(v_moi);
  select * into v_op from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'personal' and o.state <> 'history'
     for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_op.owner_person_id <> v_moi then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  if v_op.amount_cents >= 0 then
    return jsonb_build_object('status', 'etiquette_hors_liste');
  end if;
  if v_op.household_question is distinct from 'transfer_to_joint' then
    return jsonb_build_object('status', 'question_close');
  end if;

  if p_answer = 'yes' then
    -- Un virement déjà reçu n'a plus à être annoncé, comme « C'est fait » le refuse.
    perform private.budget_marque_annonce(t.id, 'personal_validation')
       from public.budget_transfer t where t.id = v_op.linked_transfer_id and t.received_on is null;
    update public.budget_operation
       set state = 'proposed', label_kind = 'transfer_to_joint', charge_id = null, estimated = false, rule_id = null,
           household_question = null, link_state = null, counted_month = date_trunc('month', op_date)::date, version = version + 1
     where id = v_op.id
    returning * into v_op;
  else
    v_c := private.budget_classe_pour_soi(v_foyer, v_moi, v_op.label, v_op.amount_cents);
    v_reconnue := v_c ->> 'kind' in ('post', 'fixed');
    update public.budget_operation
       set state = 'proposed', label_kind = case when v_reconnue then v_c ->> 'kind' else 'unplanned' end,
           charge_id = case when v_reconnue then (v_c ->> 'ref')::uuid end,
           estimated = false, rule_id = null, household_question = null, link_state = null, linked_transfer_id = null,
           transfer_link_dismissed = true, counted_month = date_trunc('month', op_date)::date, version = version + 1
     where id = v_op.id
    returning * into v_op;
  end if;
  return jsonb_build_object('status', 'ok', 'version', v_op.version);
end $$;

-- ── La liste fermée du perso (0216) : « Virement vers le joint » pour un débit ──────────────────────────
create or replace function private.budget_etiquettes_perso(p_foyer uuid, p_titulaire uuid, p_montant bigint)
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
      select 3, 'transfer_to_joint', null, null, '' where p_montant < 0
      union all
      select 4, 'other', null, null, ''
    ) e $$;

-- ── L'étiquette du perso (0216) : « Virement vers le joint » coche le virement qu'il paie ───────────────
create or replace function public.budget_corrige_une_operation_perso(p_operation uuid, p_kind text, p_ref uuid, p_remember boolean,
                                                                     p_version integer)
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
  perform private.verrouille_la_personne(v_personne);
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
           linked_transfer_id = case when p_kind = 'transfer_to_joint'
                                     then coalesce(linked_transfer_id,
                                                   private.budget_virement_du_montant(private.budget_ma_place(v_foyer, v_personne),
                                                                                      op_date, -amount_cents)) end,
           estimated = false, rule_id = null, household_question = null, link_state = null,
           counted_month = date_trunc('month', op_date)::date,
           state = case when state = 'validated' then 'validated' else 'proposed' end,
           validated_at = case when state = 'validated' then public.maintenant() end,
           validated_by = case when state = 'validated' then v_personne end,
           version = version + 1
     where id = v_op.id
    returning * into v_op;

    perform private.budget_marque_annonce(t.id, 'personal_validation')
       from public.budget_transfer t where t.id = v_op.linked_transfer_id and t.received_on is null;

    -- Un virement vers le joint se reconnaît à son montant et au crédit du joint, jamais à son libellé : aucune règle.
    if p_remember and p_kind <> 'transfer_to_joint' then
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

-- ── L'état du mois (0216) : un débit qui attend le crédit n'est pas encore à ranger ─────────────────────
create or replace function private.budget_etat_operations(p_foyer uuid, p_personne uuid, p_mois date) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
    'household', (select count(*) from private.budget_ops_du_foyer(p_foyer) o where o.state in ('proposed', 'to_tell')),
    'personal_mine', (select count(*) from private.budget_ops_perso_de(p_foyer, p_personne) o
                       where o.state in ('proposed', 'to_tell') and not public.budget_attend_le_credit(o.link_state, o.op_date)),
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

-- ── Les virements lus (0211) : la source de la coche ────────────────────────────────────────────────────
create or replace function private.budget_virements_lus(p_foyer uuid, p_mois date, p_moi uuid, p_aujourdhui date, p_courant date)
returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_plan public.budget_plan;
  v_base jsonb;
  v_prepare boolean;
  v_prevision jsonb;
  v_a_departager uuid[];
begin
  select * into v_plan from public.budget_plan where household_id = p_foyer;
  select snapshot into v_base from public.budget_plan_baseline where household_id = p_foyer;
  if v_plan.state is distinct from 'posed' or v_base is null or p_mois < v_plan.transfers_from or p_mois < v_plan.tracking_from
     or jsonb_array_length(v_base -> 'seats') <> 2
     or exists (select 1 from jsonb_array_elements(v_base -> 'seats') as e where e ->> 'income_cents' is null) then
    return '[]'::jsonb;
  end if;
  v_prepare := exists (select 1 from public.budget_month where household_id = p_foyer and month = p_mois and prepared_at is not null);
  if not v_prepare then
    v_prevision := private.budget_prevision(p_foyer, p_mois, v_base);
  else
    v_a_departager := array(select private.budget_virement_du_montant(s.id, o.op_date, o.amount_cents)
                              from private.budget_ops_du_foyer(p_foyer) o
                              join public.budget_seat s on s.household_id = p_foyer
                             where o.household_question = 'whose_transfer');
  end if;
  return coalesce((
    select jsonb_agg(jsonb_build_object(
             'id', r.id, 'version', r.version, 'forecast', not v_prepare,
             'calendar', case when not v_prepare then 'forecast' when p_mois > p_courant then 'prepared' else 'open' end,
             'month', to_char(p_mois, 'YYYY-MM'),
             'person', jsonb_build_object('first_name', private.budget_prenom_de_place(r.seat_id), 'is_me', r.seat_id is not distinct from p_moi),
             'amount', private.budget_montant(r.amount_cents),
             'state', case when s.person_id is null then 'waiting_for_partner'
                           when s.share_accepted_at is null then 'to_confirm'
                           when r.received_on is not null then 'received'
                           when r.id = any (v_a_departager) then 'tied'
                           when r.received_cents > 0 then 'partly_received'
                           when r.announced_at is not null then 'announced'
                           when v_prepare and p_aujourdhui > p_mois + 4 then 'late'
                           else 'to_pay' end,
             'announced_at', r.announced_at, 'announced_source', r.announced_source,
             'received', private.budget_montant(r.received_cents), 'received_on', r.received_on)
           order by (r.seat_id is not distinct from p_moi) desc, s.slot)
      from (select t.id, t.version, t.seat_id, t.amount_cents, t.announced_at, t.announced_source, t.received_cents, t.received_on
              from public.budget_transfer t where v_prepare and t.household_id = p_foyer and t.month = p_mois
            union all
            select null::uuid, null::int, f.seat_id, f.amount_cents, null::timestamptz, null::text, 0::bigint, null::date
              from jsonb_to_recordset(coalesce(v_prevision, '[]'::jsonb)) as f (seat_id uuid, amount_cents bigint) where not v_prepare) as r
      join public.budget_seat s on s.id = r.seat_id), '[]'::jsonb);
end $$;

-- ── Le registre des lecteurs (0210) ─────────────────────────────────────────────────────────────────────
insert into private.budget_lecteur_inscrit (signature, perimetre, raison) values
  ('private.budget_rapproche_un_virement_perso(uuid, uuid, uuid[])', 'all',
   'les débits du perso d''une personne et les crédits du joint qui paient son virement'),
  ('private.budget_rend_au_classement(uuid, uuid, uuid[])', 'personal', 'reclasser des débits du perso que le rapprochement avait rangés'),
  ('public.budget_repond_au_lien(uuid, text)', 'personal', '« C''est ton virement vers le joint ? », sur une opération de son perso'),
  ('public.budget_retire_l_annonce(uuid, integer)', 'personal', 'les débits de son perso liés au virement dont la coche tombe');

-- ── L'export de la personne : le lien d'une opération ───────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_avant constant text := E'\'household_question\', o.household_question,';
  v_apres constant text := E'\'household_question\', o.household_question, \'link_state\', o.link_state,\n'
    || E'                              \'linked_transfer_id\', o.linked_transfer_id, \'transfer_link_dismissed\', o.transfer_link_dismissed,';
begin
  if v_corps not like '%''linked_transfer_id''%' then
    v_corps := replace(v_corps, v_avant, v_apres);
    if v_corps not like '%''linked_transfer_id''%' then
      raise exception 'export_my_data : les opérations exportées n''ont pas été reconnues';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_marque_annonce(uuid, text),
  private.budget_rend_au_classement(uuid, uuid, uuid[]),
  private.budget_mois_du_virement_perso(date),
  private.budget_rapprochement_par_libelle(),
  private.budget_rapproche_un_virement_perso(uuid, uuid, uuid[]),
  public.budget_attend_le_credit(text, date),
  public.budget_repond_au_lien(uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function
  public.budget_attend_le_credit(text, date),
  public.budget_repond_au_lien(uuid, text)
  to authenticated;
