-- ═══════════════════════════════════════════════════════════════════════════
-- 0213 · « PAYÉE DEUX FOIS ? » (voie Cœur C8c ; spec Budget § 9, critère 25 ; décision D28, arbitrage B2)
--
-- Une charge fixe avancée ce mois-ci (0212) passe ensuite sur le compte joint : les deux paiements sont vrais, Popote garde les deux
-- écritures et demande. Après le classement d'une lecture, une opération neuve rangée sur une charge fixe que porte une ligne d'avance non
-- annulée du même mois compté redevient « À toi de dire », reliée à cette ligne (`conflict_advance_line_id`, qui reste ensuite comme trace
-- du lien) ; l'avance prend `double_payment`. La question est ouverte tant que l'opération est « À toi de dire » et l'avance pas annulée :
-- B1 la rend aux deux membres (`double_payments`). Deux réponses, du payeur ou de celui qui a dit l'avance : `paid_twice` (l'avance reste,
-- l'opération est rangée sur la charge) et `mistaken` (l'avance est annulée comme par « Annuler », le virement recalculé, puis l'opération
-- est rangée). Ranger l'opération autrement (l'étiquette ordinaire, C6) fait aussi tomber la question : le classement s'était trompé de
-- charge, et l'avance reste.
--
-- Seule une opération rangée par le classement sur la charge est reconnue : une charge fixe étiquetée à la main ne pose pas la question.
--
-- Redéfinis à signature égale : `private.budget_apres_une_lecture` (0210, qui reconnaît le double paiement après le classement) et
-- `private.budget_etat_avances` (0212, qui remplit `double_payments`).
--
-- DROITS : `public.budget_tranche_un_double_paiement` à `authenticated` seul ; `private.*` à personne.
-- COMPATIBLE avec l'appli en ligne : un index et deux fonctions neuves ; les fonctions redéfinies gardent leur signature et leur forme de
-- réponse (`double_payments` était une liste vide, sans forme publiée).
-- RETOUR ARRIÈRE : `drop function public.budget_tranche_un_double_paiement(uuid, text, integer),
-- private.budget_reconnait_un_double_paiement(uuid, uuid[])` ; `delete from private.budget_lecteur_inscrit` des trois signatures inscrites
-- ci-dessous ; `drop index public.budget_operation_conflit_idx` ; `create or replace` de `private.budget_apres_une_lecture` (0210) et de
-- `private.budget_etat_avances` (0212). Les opérations déjà reliées gardent leur lien, sans effet sans ces fonctions.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create index budget_operation_conflit_idx on public.budget_operation (conflict_advance_line_id)
  where conflict_advance_line_id is not null;

insert into private.budget_lecteur_inscrit (signature, perimetre, raison) values
  ('private.budget_reconnait_un_double_paiement(uuid, uuid[])', 'household', 'une charge avancée passée aussi sur le joint'),
  ('public.budget_tranche_un_double_paiement(uuid, text, integer)', 'household', 'trancher « Payée deux fois ? »'),
  ('private.budget_etat_avances(uuid, uuid, date)', 'household', 'les doubles paiements à trancher, dans B1');

-- ── Reconnaître ─────────────────────────────────────────────────────────────────────────────────────────
-- Parmi `p_new_operations`, celles que le classement vient de ranger sur une charge fixe déjà avancée dans leur mois compté. Une avance à
-- confirmer compte : son payeur l'a peut-être vraiment payée.
create function private.budget_reconnait_un_double_paiement(p_household uuid, p_new_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
declare
  v_paire record;
begin
  for v_paire in
    select o.id as operation_id, l.id as line_id, l.advance_id
      from public.budget_operation o
      cross join lateral (
        select x.id, x.advance_id
          from public.budget_advance_line x join public.budget_advance a on a.id = x.advance_id
         where a.household_id = p_household and a.state <> 'cancelled' and a.counted_month = o.counted_month and x.kind = 'fixed'
           and x.charge_id = o.charge_id
         order by a.created_at, a.id
         limit 1) l
     where o.id = any (p_new_operations) and o.household_id = p_household and o.scope = 'household' and o.state = 'proposed'
       and o.label_kind = 'fixed'
  loop
    update public.budget_operation
       set state = 'to_tell', label_kind = null, charge_id = null, estimated = false, rule_id = null,
           conflict_advance_line_id = v_paire.line_id
     where id = v_paire.operation_id;
    update public.budget_advance set double_payment = true, version = version + 1
     where id = v_paire.advance_id and not double_payment;
  end loop;
end $$;

-- ── Après une lecture (0210) ────────────────────────────────────────────────────────────────────────────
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
    perform private.budget_reconnait_un_double_paiement(p_household, p_new_operations);
    perform private.budget_reconnait_un_virement(p_household, p_new_operations);
    select r.kind, r.finished_at into v_lecture from public.budget_bank_read r where r.id = p_read;
    perform private.budget_apres_classement(p_household, p_read, v_lecture.kind, coalesce(v_lecture.finished_at, public.maintenant()));
  exception when others then
    raise warning 'classement en panne (%)', sqlstate;
  end;
end $$;

-- ── Trancher ────────────────────────────────────────────────────────────────────────────────────────────
-- « Oui, deux fois » (`paid_twice`) ou « Je m'étais trompé » (`mistaken`), à la version de l'opération (`If-Match`). Rend la réponse de
-- l'étiquette (C6). Refus : `parametre_invalide`, `introuvable`, `version_perimee` (`version`), `sans_double_paiement` (la question est
-- tombée), `reserve_au_payeur`, `mois_valide` (annuler après le point), et ceux de l'étiquette (`etiquette_hors_liste` : la charge n'est
-- plus une charge fixe à deux).
create function public.budget_tranche_un_double_paiement(p_operation uuid, p_answer text, p_version integer) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_op public.budget_operation;
  v_charge uuid;
  v_avance public.budget_advance;
  v_rangee jsonb;
  v_annulee jsonb;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_operation is null or p_version is null or p_answer is null or p_answer not in ('paid_twice', 'mistaken') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_op from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'household' and o.state <> 'history'
     for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_op.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_op.version);
  end if;
  select l.charge_id into v_charge from public.budget_advance_line l where l.id = v_op.conflict_advance_line_id;
  select * into v_avance from public.budget_advance a
   where a.id = (select l.advance_id from public.budget_advance_line l where l.id = v_op.conflict_advance_line_id)
     for update;
  if v_op.state <> 'to_tell' or not found or v_avance.state = 'cancelled' then
    return jsonb_build_object('status', 'sans_double_paiement');
  end if;
  if v_avance.created_by is distinct from v_moi
     and not exists (select 1 from public.budget_seat s where s.id = v_avance.payer_seat_id and s.person_id = v_moi) then
    return jsonb_build_object('status', 'reserve_au_payeur');
  end if;
  if p_answer = 'mistaken' and private.budget_point_valide(v_foyer, v_avance.counted_month) then
    return jsonb_build_object('status', 'mois_valide');
  end if;

  v_rangee := public.budget_etiquette_une_operation(p_operation, 'fixed', v_charge, false, p_version);
  if v_rangee ->> 'status' <> 'ok' then
    return v_rangee;
  end if;
  if p_answer = 'mistaken' then
    v_annulee := public.budget_annule_une_avance(v_avance.id);
    -- Vérifié plus haut sous le verrou du foyer : un refus ici serait une règle d'annulation changée sans cette fonction.
    if v_annulee ->> 'status' <> 'ok' or v_annulee ? 'replayed' then
      raise exception 'budget_tranche_un_double_paiement : annulation refusée (%)', v_annulee ->> 'status';
    end if;
  end if;
  return v_rangee;
end $$;

-- ── L'état du mois (0212) ───────────────────────────────────────────────────────────────────────────────
-- Une carte par place qui a avancé ce mois-ci (confirmé) : ce qu'elle a avancé, et le virement dont c'est retiré (préparé, sinon prévu) ;
-- les avances dites pour la personne, à confirmer ; les doubles paiements à trancher, de tous les mois, les mêmes pour les deux membres ;
-- les charges fixes avancées du mois (passées, réserve 0).
create or replace function private.budget_etat_avances(p_foyer uuid, p_personne uuid, p_mois date) returns jsonb
language sql stable set search_path = '' as $$
  with base as (select b.snapshot from public.budget_plan_baseline b where b.household_id = p_foyer),
  cartes as (
    select a.payer_seat_id as seat_id, s.person_id, s.slot, sum(a.total_cents)::bigint as total,
           max(a.deduct_month) as deduct_month
      from public.budget_advance a join public.budget_seat s on s.id = a.payer_seat_id
     where a.household_id = p_foyer and a.counted_month = p_mois and a.state = 'confirmed'
     group by a.payer_seat_id, s.person_id, s.slot)
  select jsonb_build_object(
    'advances', coalesce((
      select jsonb_agg(jsonb_build_object(
               'person', jsonb_build_object('first_name', private.budget_prenom_de_place(c.seat_id),
                                            'is_me', c.person_id is not distinct from p_personne),
               'advanced', private.budget_montant(c.total),
               'next_month', to_char(c.deduct_month, 'YYYY-MM'),
               'next_transfer', private.budget_montant(coalesce(
                  (select t.amount_cents from public.budget_transfer t
                    where t.household_id = p_foyer and t.seat_id = c.seat_id and t.month = c.deduct_month),
                  (select (f ->> 'amount_cents')::bigint
                     from base, jsonb_array_elements(private.budget_prevision(p_foyer, c.deduct_month, base.snapshot)) as f
                    where c.deduct_month is not null and (f ->> 'seat_id')::uuid = c.seat_id))))
             order by c.person_id is not distinct from p_personne desc, c.slot)
        from cartes c), '[]'::jsonb),
    'to_confirm', coalesce((
      select jsonb_agg(jsonb_build_object(
               'id', a.id, 'version', a.version, 'incurred_on', a.incurred_on, 'mode', a.mode,
               'said_by', jsonb_build_object('first_name', (select u.display_name from public.user_profile u where u.id = a.created_by),
                                             'is_me', a.created_by is not distinct from p_personne),
               'total', private.budget_montant(a.total_cents),
               'lines', (select jsonb_agg(jsonb_build_object('kind', l.kind, 'charge_id', l.charge_id, 'label', l.label,
                                                             'amount', private.budget_montant(l.amount_cents)) order by l.position)
                           from public.budget_advance_line l where l.advance_id = a.id))
             order by a.created_at, a.id)
        from public.budget_advance a join public.budget_seat s on s.id = a.payer_seat_id
       where a.household_id = p_foyer and a.state = 'pending_confirmation' and s.person_id = p_personne), '[]'::jsonb),
    'double_payments', coalesce((
      select jsonb_agg(jsonb_build_object(
               'operation_id', o.id, 'operation_version', o.version, 'op_date', o.op_date,
               'paid', private.budget_montant(-o.amount_cents),
               'advance_id', a.id, 'incurred_on', a.incurred_on, 'advanced', private.budget_montant(l.amount_cents),
               'charge_id', l.charge_id, 'label', l.label,
               'payer', jsonb_build_object('first_name', private.budget_prenom_de_place(a.payer_seat_id),
                                           'is_me', s.person_id is not distinct from p_personne),
               'can_answer', a.created_by is not distinct from p_personne or s.person_id is not distinct from p_personne)
             order by o.op_date, o.id)
        from public.budget_operation o
        join public.budget_advance_line l on l.id = o.conflict_advance_line_id
        join public.budget_advance a on a.id = l.advance_id
        join public.budget_seat s on s.id = a.payer_seat_id
       where o.household_id = p_foyer and o.scope = 'household' and o.state = 'to_tell' and a.state <> 'cancelled'), '[]'::jsonb),
    'advanced_charge_ids', coalesce((
      select jsonb_agg(distinct l.charge_id)
        from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
       where a.household_id = p_foyer and a.counted_month = p_mois and a.state = 'confirmed' and l.kind = 'fixed'
         and l.charge_id is not null), '[]'::jsonb)) $$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_reconnait_un_double_paiement(uuid, uuid[]),
  private.budget_apres_une_lecture(uuid, uuid, uuid[]),
  private.budget_etat_avances(uuid, uuid, date),
  public.budget_tranche_un_double_paiement(uuid, text, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_tranche_un_double_paiement(uuid, text, integer) to authenticated;
