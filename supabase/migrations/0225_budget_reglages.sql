-- ═══════════════════════════════════════════════════════════════════════════
-- 0225 · LES RÉGLAGES DU BUDGET ET LE DÉPART DU FOYER (voie Cœur C10, migration C-M8 ; spec Budget § 11.5, § 12 ; B3, B11 ; D27, D44, D50)
--
-- `public.budget_reglages()` rend ce que l'écran « Réglages » du budget dit, le même pour les deux membres (B-C4) au `is_me` près : le plan
-- (état, version), le mois à partir duquel un changement vaudrait (`changes_from`, `private.budget_mois_d_effet`), la banque du joint et qui
-- l'a branchée, les comptes perso (les siens en entier ; ceux de l'autre ne disent que leur existence : ni banque, ni état, ni numéro), la
-- règle du reste, le partage, « Mémoire : 1 an » comme un code (D50 : aucune durée réglable, aucune route), les charges à deux, par place le
-- revenu (et s'il est modifiable par l'appelant), la part, les charges « à moi », les charges payées par une avance qui se répète, et le
-- nombre de règles de rangement retenues (celles du foyer et les siennes).
--
-- `private.budget_apres_un_depart(uuid)` (stub de K7, 0216 : les opérations, les connexions et les règles perso) fait désormais tout le départ
-- côté budget, dans la transaction de `sort_du_foyer` et sous le verrou du foyer (0203). La place reste (les virements et l'historique la
-- référencent) mais se détache : `person_id`, revenu, accords et nom s'effacent par la garde de la place (0166). Partent avec elle :
--   ses propositions ouvertes (retirées) et celles qui attendaient sa réponse (refusées), avec ce qu'elles avaient posé en attendant :
--     la baseline du plan, la décision du point, le reste revenu à la question ;
--   ses virements à venir qui n'ont rien reçu (`month` ≥ mois courant), et les retenues qu'ils consommaient ou qui les attendaient ;
--   ses avances, sauf celles qu'un fait a figées : une avance à rembourser comptée dans un point validé, une avance à déduire d'un
--     virement qui reste ; celles qui restent ne se répètent plus (le nouvel arrivant n'hérite d'aucune) ;
--   ses charges « à moi » (les opérations rangées dessus restent, sans charge) et les règles qui reconnaissent son virement à son libellé.
-- Le plan posé passe en pause ; un brouillon reste un brouillon. Les opérations du joint restent, `validated_by` mis à nul par le profil.
-- Ce qui reste tel quel, à dessein : les virements passés non reçus (l'historique d'un mois clos), ceux qui ont reçu quelque chose, les
-- parts du reste et les déclarations de virement (la place, anonyme, les porte encore).
--
-- `private.export_de_la_personne(uuid)` gagne la section `budget_advance` : ses avances, leurs lignes (D44).
--
-- DROITS : `public.budget_reglages()` à `authenticated` seul ; `private.*` à personne.
-- COMPATIBLE avec l'appli en ligne : une fonction de lecture neuve que rien n'appelle encore ; `private.budget_apres_un_depart` garde sa
-- signature et n'est appelée que par `sort_du_foyer` ; l'export gagne une section. Indépendante de l'ordre avec les migrations voisines.
-- RETOUR ARRIÈRE : `drop function public.budget_reglages(), private.budget_part_en_bps(bigint[], int),
-- private.budget_ferme_les_propositions(uuid, uuid, timestamptz)` ;
-- `create or replace` de `private.budget_apres_un_depart(uuid)` avec sa définition de 0216, et de `private.export_de_la_personne(uuid)` sans
-- la section `budget_advance`. Un départ déjà passé est irréversible : corriger en avant (la personne n'est plus là).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Fermer les propositions ouvertes à un départ ────────────────────────────────────────────────────────
-- Comme un retrait (0222, `public.budget_retire_une_proposition`) : ce que la proposition avait posé en attendant revient. Celle de la place
-- qui part est retirée ; celle de l'autre, qui attendait sa réponse, est refusée.
create function private.budget_ferme_les_propositions(p_foyer uuid, p_place uuid, p_now timestamptz) returns void
language plpgsql security definer set search_path = '' as $$
declare
  v_proposition public.budget_proposal;
  v_revue public.budget_review;
begin
  for v_proposition in
    select * from public.budget_proposal where household_id = p_foyer and state = 'open' order by created_at, id
  loop
    if v_proposition.kind = 'plan' and (select state from public.budget_plan where household_id = p_foyer) = 'posed' then
      perform private.budget_restaure_la_baseline(p_foyer);
    elsif v_proposition.kind = 'review' then
      select * into v_revue from public.budget_review where proposal_id = v_proposition.id;
      if v_revue.id is not null and v_revue.validated_at is null then
        -- Elle ferme la proposition elle-même, avec le même état.
        perform private.budget_leve_la_decision(v_revue.id, p_place, p_now);
        continue;
      end if;
    elsif v_proposition.kind = 'leftover' then
      update public.budget_leftover set status = 'to_decide', proposal_id = null, version = version + 1
       where proposal_id = v_proposition.id and status = 'proposed';
    end if;
    update public.budget_proposal
       set state = case when author_seat_id = p_place then 'withdrawn' else 'refused' end, answered_at = p_now,
           answered_by_seat_id = p_place, effective_month = private.budget_mois_d_effet(p_foyer)
     where id = v_proposition.id;
  end loop;
end $$;

-- ── Le départ ───────────────────────────────────────────────────────────────────────────────────────────
create or replace function private.budget_apres_un_depart(p_person uuid) returns void
language plpgsql security definer set search_path = '' as $$
declare
  v_place public.budget_seat;
  v_now constant timestamptz := public.maintenant();
  v_mois constant date := public.budget_mois_courant();
  v_partants uuid[];
begin
  delete from public.budget_operation where scope = 'personal' and owner_person_id = p_person;
  delete from public.budget_bank_connection where granted_by = p_person and account_use = 'personal';
  delete from public.budget_label_rule where owner_person_id = p_person;

  select * into v_place from public.budget_seat where person_id = p_person;
  if not found then
    return;
  end if;

  perform private.budget_ferme_les_propositions(v_place.household_id, v_place.id, v_now);

  select coalesce(array_agg(t.id), '{}') into v_partants
    from public.budget_transfer t
   where t.seat_id = v_place.id and t.month >= v_mois and t.received_cents = 0 and t.received_on is null;
  -- Les retenues d'abord : la garde des retenues refuse qu'une retenue consommée perde son virement (0163).
  delete from public.budget_transfer_deduction
   where seat_id = v_place.id and (consumed_transfer_id is null or consumed_transfer_id = any (v_partants));
  delete from public.budget_transfer where id = any (v_partants);

  delete from public.budget_advance a
   where a.payer_seat_id = v_place.id
     and not (a.state = 'confirmed'
              and case a.mode
                    when 'deduct' then exists (select 1 from public.budget_transfer t
                                                where t.seat_id = v_place.id and t.month = a.deduct_month)
                    else private.budget_point_valide(v_place.household_id, a.counted_month)
                  end);
  -- Sinon la préparation du mois suivant les recopierait pour qui prendra la place.
  update public.budget_advance set recurring = false where payer_seat_id = v_place.id and recurring;

  delete from public.budget_charge where owner_seat_id = v_place.id;
  -- Le motif d'une règle de virement est son libellé, qui porte son nom.
  delete from public.budget_label_rule where seat_id = v_place.id;

  update public.budget_seat set person_id = null where id = v_place.id;
  update public.budget_plan set state = 'paused' where household_id = v_place.household_id and state = 'posed';
end $$;

-- ── Les réglages ────────────────────────────────────────────────────────────────────────────────────────
-- La part d'une place en points de base, à partir des poids de la règle (`private.budget_poids`) : la première arrondie, la seconde son
-- complément, pour que les deux fassent toujours 100 %. Nulle tant qu'un poids manque ou qu'ils sont tous nuls.
create function private.budget_part_en_bps(p_poids bigint[], p_rang int) returns int
language sql immutable set search_path = '' as $$
  select case when p_rang = 1 then premiere else 10000 - premiere end
    from (select round(10000.0 * p_poids[1] / (select sum(p) from unnest(p_poids) as p))::int as premiere) as t
   where array_position(p_poids, null) is null and (select sum(p) from unnest(p_poids) as p) > 0 $$;

create function public.budget_reglages() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_poids bigint[];
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if private.budget_ma_place(v_foyer, v_moi) is null then
    return jsonb_build_object('status', 'aucune_place');
  end if;
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  -- Les poids de la règle, dans l'ordre des places ; un revenu inconnu ne pèse pas zéro, il laisse la part inconnue.
  v_poids := private.budget_poids(v_plan.share_rule,
                                  array(select s.income_cents from public.budget_seat s where s.household_id = v_foyer order by s.slot),
                                  array(select s.share_bps::bigint from public.budget_seat s where s.household_id = v_foyer order by s.slot));
  return (
    with connexions as (
      select c.*, c.granted_by is not distinct from v_moi as a_moi,
             (select coalesce(jsonb_agg(a.last4 order by a.ordinal), '[]'::jsonb)
                from public.budget_bank_account a where a.connection_id = c.id and a.chosen) as last4
        from public.budget_bank_connection c
       where c.household_id = v_foyer and c.state <> 'revoked'),
    charges as (
      select c.scope, c.owner_seat_id, public.budget_mensualise(c.amount_cents, c.period) as mensuel
        from public.budget_charge c where c.household_id = v_foyer),
    series as (
      select distinct on (coalesce(a.repeat_of, a.id)) a.id, a.payer_seat_id
        from public.budget_advance a
       where a.household_id = v_foyer and a.recurring and a.state = 'confirmed'
       order by coalesce(a.repeat_of, a.id), a.counted_month desc, a.created_at desc)
    select jsonb_build_object(
      'status', 'ok',
      'plan', jsonb_build_object('state', v_plan.state, 'version', v_plan.version),
      'changes_from', to_char(private.budget_mois_d_effet(v_foyer), 'YYYY-MM'),
      'bank', (
        select jsonb_build_object(
                 'id', c.id, 'owner', jsonb_build_object('first_name', u.display_name, 'is_me', c.a_moi),
                 'can_manage', c.a_moi, 'state', c.state, 'bank_name', c.aspsp_name, 'valid_until', c.valid_until,
                 'last4', c.last4)
          from connexions c left join public.user_profile u on u.id = c.granted_by
         where c.account_use = 'joint'
         order by c.created_at desc, c.id limit 1),
      'personal_accounts', coalesce((
        select jsonb_agg(jsonb_build_object(
                 'id', c.id, 'owner', jsonb_build_object('first_name', u.display_name, 'is_me', c.a_moi),
                 'can_manage', c.a_moi,
                 'state', case when c.a_moi then c.state end,
                 'bank_name', case when c.a_moi then c.aspsp_name end,
                 'valid_until', case when c.a_moi then c.valid_until end,
                 'last4', case when c.a_moi then c.last4 else '[]'::jsonb end)
               order by not c.a_moi, c.created_at, c.id)
          from connexions c left join public.user_profile u on u.id = c.granted_by
         where c.account_use = 'personal'), '[]'::jsonb),
      'leftover_rule', coalesce((select r.leftover_rule from public.budget_setting r where r.household_id = v_foyer), 'ask'),
      'share_rule', v_plan.share_rule,
      'memory', 'one_year',
      'shared_charges', (
        select jsonb_build_object('count', count(*), 'monthly', private.budget_montant(coalesce(sum(c.mensuel), 0)::bigint))
          from charges c where c.scope = 'shared'),
      'seats', coalesce((
        select jsonb_agg(jsonb_build_object(
                 'seat_id', s.id, 'slot', s.slot,
                 'person', case when s.person_id is not null then jsonb_build_object(
                             'first_name', private.budget_prenom_de_place(s.id), 'is_me', s.person_id = v_moi) end,
                 'income', case when s.income_cents is not null then private.budget_montant(s.income_cents) end,
                 'income_editable', s.person_id is not null
                                    and private.budget_peut_dire_le_revenu(v_foyer, s.person_id, s.income_confirmed_at, v_moi),
                 'share_bps', private.budget_part_en_bps(v_poids, s.slot),
                 'personal_charges', (
                   select jsonb_build_object('count', count(*), 'monthly', private.budget_montant(coalesce(sum(c.mensuel), 0)::bigint))
                     from charges c where c.scope = 'seat' and c.owner_seat_id = s.id),
                 'recurring_advance_charges', (
                   select count(distinct l.charge_id)
                     from series r join public.budget_advance_line l on l.advance_id = r.id
                    where r.payer_seat_id = s.id and l.charge_id is not null))
               order by s.slot)
          from public.budget_seat s where s.household_id = v_foyer), '[]'::jsonb),
      'remembered_rules', (
        select count(*) from public.budget_label_rule r
         where r.household_id = v_foyer and (r.owner_person_id is null or r.owner_person_id = v_moi))));
end $$;

-- ── L'export de la personne : ses avances ───────────────────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('private.export_de_la_personne(uuid)'::regprocedure);
  v_fin constant text := E'  )\n  select l.section, l.seq, l.payload from lignes l';
  v_ajout constant text :=
    E'    union all\n'
    || E'    select \'budget_advance\', row_number() over (order by a.counted_month, a.created_at, a.id),\n'
    || E'           jsonb_build_object(\'id\', a.id, \'incurred_on\', a.incurred_on, \'counted_month\', a.counted_month,\n'
    || E'                              \'mode\', a.mode, \'deduct_month\', a.deduct_month, \'recurring\', a.recurring,\n'
    || E'                              \'state\', a.state, \'total_cents\', a.total_cents,\n'
    || E'                              \'lines\', (select coalesce(jsonb_agg(jsonb_build_object(\'label\', l.label,\n'
    || E'                                                                                   \'amount_cents\', l.amount_cents)\n'
    || E'                                                                 order by l.position), \'[]\'::jsonb)\n'
    || E'                                            from public.budget_advance_line l where l.advance_id = a.id))\n'
    || E'      from public.budget_advance a join public.budget_seat s on s.id = a.payer_seat_id\n'
    || E'     where s.person_id = p_person\n';
begin
  if v_corps not like '%''budget_advance''%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%''budget_advance''%' then
      raise exception 'export_de_la_personne : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_ferme_les_propositions(uuid, uuid, timestamptz),
  private.budget_part_en_bps(bigint[], int),
  private.budget_apres_un_depart(uuid),
  public.budget_reglages()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_reglages() to authenticated;
