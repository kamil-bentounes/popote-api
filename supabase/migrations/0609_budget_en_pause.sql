-- ═══════════════════════════════════════════════════════════════════════════
-- 0609 · LE BUDGET EN PAUSE NE NOMME NI VIREMENT, NI REFUS, NI PARTAGE (spec Budget § 11.5, C21)
--
-- Quand un membre part, le budget passe en pause : « aucun virement n'est calculé », « rien n'est à poser à un seul », et
-- au retour d'un membre les deux reposent revenus et partage. Trois lectures disaient encore l'avant :
-- - `private.budget_etat_avances` (0213) : la carte « Tu as avancé 13,49 € » nommait le virement de janvier, tiré de la
--   prévision de la baseline. En pause, le mois d'où l'avance se retire n'est plus dit, ni donc son virement.
-- - `public.budget_proposition_courante` (0166) : le départ refuse la proposition qui attendait la personne partie (0225),
--   et le reste lisait « L'autre a dit non ». Une réponse ne se redit que sur un budget posé, et seulement si elle date
--   du budget en cours : après sa validation, qui pose l'accord du partage de qui valide. Cet accord est remis à nul au
--   retour d'un membre (0158) et ne bouge plus ensuite (les accords suivants s'ajoutent par `coalesce`).
-- - `public.budget_options_de_partage` (0162) : le revenu effacé de la place partie valait 0, et « Selon les revenus »
--   donnait 100 % / 0 %, à choisir. En pause, aucune règle n'est disponible.
--
-- DROITS : rappelés pour les trois fonctions (`private.*` à personne, les deux lectures à `authenticated`).
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes formes de réponse ; seules des valeurs deviennent nulles,
-- vides ou fausses, comme le contrat le permettait déjà.
-- RETOUR ARRIÈRE : `create or replace` des trois fonctions avec leurs définitions de 0213, 0166 et 0162, puis les mêmes
-- droits.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.budget_etat_avances(p_foyer uuid, p_personne uuid, p_mois date) returns jsonb
language sql stable set search_path = '' as $$
  with base as (select b.snapshot from public.budget_plan_baseline b where b.household_id = p_foyer),
  cartes as (
    select a.payer_seat_id as seat_id, s.person_id, s.slot, sum(a.total_cents)::bigint as total,
           case when not exists (select 1 from public.budget_plan p where p.household_id = p_foyer and p.state = 'paused')
                then max(a.deduct_month) end as deduct_month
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

create or replace function public.budget_proposition_courante() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_moi uuid;
  v_ouverte public.budget_proposal;
  v_derniere public.budget_proposal;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_moi := private.budget_ma_place(v_foyer, v_personne);
  select * into v_ouverte from public.budget_proposal
   where household_id = v_foyer and state = 'open' and kind in ('plan', 'review');
  select * into v_derniere from public.budget_proposal
   where household_id = v_foyer and kind in ('plan', 'review') and state <> 'open'
     and exists (select 1 from public.budget_plan p where p.household_id = v_foyer and p.state = 'posed')
     and answered_at >= coalesce((select min(s.share_accepted_at) from public.budget_seat s where s.household_id = v_foyer),
                                 '-infinity')
   order by answered_at desc, created_at desc limit 1;
  return jsonb_build_object(
    'status', 'ok',
    'proposal', case when v_ouverte.id is null then null else private.budget_proposition_en_json(v_ouverte, v_moi) end,
    'last_answered', case when v_derniere.id is null then null else private.budget_proposition_en_json(v_derniere, v_moi) end);
end $$;

create or replace function public.budget_options_de_partage(p_custom_bps int default null) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_places public.budget_seat[];
  v_revenus bigint[];
  v_total bigint;
  v_regles jsonb := '[]'::jsonb;
  v_regle text;
  v_poids bigint[];
  v_parts bigint[];
  v_disponible boolean;
  v_pause boolean;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select state = 'paused' into v_pause from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if p_custom_bps is not null and p_custom_bps not between 0 and 10000 then
    return jsonb_build_object('status', 'parts_invalides');
  end if;
  v_places := array(select s from public.budget_seat s where s.household_id = v_foyer order by s.slot);
  v_revenus := array(select coalesce(p.income_cents, 0) from unnest(v_places) as p);
  v_total := coalesce((select sum(public.budget_mensualise(c.amount_cents, c.period)) from public.budget_charge c
                        where c.household_id = v_foyer and c.scope = 'shared'), 0);
  foreach v_regle in array array['income', 'half', 'custom'] loop
    if v_regle = 'custom' and (p_custom_bps is null or cardinality(v_places) <> 2) then
      continue;
    end if;
    v_disponible := not v_pause and case v_regle
                                      when 'income' then coalesce((select sum(r) from unnest(v_revenus) as r), 0) > 0
                                      else cardinality(v_places) > 0
                                    end;
    v_parts := null;
    if v_disponible then
      v_poids := private.budget_poids(v_regle, v_revenus, array[p_custom_bps, 10000 - p_custom_bps]::bigint[]);
      v_parts := public.budget_repartit(v_total, v_poids, 'haut');
    end if;
    v_regles := v_regles || jsonb_build_object(
      'rule', v_regle,
      'available', v_disponible,
      'sum_cents', case when v_parts is null then null else (select sum(x) from unnest(v_parts) as x) end,
      'parts', case when v_parts is null then '[]'::jsonb else
        (select jsonb_agg(jsonb_build_object('seat_id', v_places[i].id, 'slot', v_places[i].slot, 'share_cents', v_parts[i],
                                              'effort_percent', public.budget_effort_percent(v_parts[i], v_revenus[i])) order by i)
           from generate_subscripts(v_parts, 1) as i) end);
  end loop;
  return jsonb_build_object('status', 'ok', 'total_cents', v_total, 'custom_bps', p_custom_bps, 'rules', v_regles);
end $$;

revoke all on function private.budget_etat_avances(uuid, uuid, date), public.budget_proposition_courante(),
  public.budget_options_de_partage(int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_proposition_courante(), public.budget_options_de_partage(int) to authenticated;
