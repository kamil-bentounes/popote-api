-- ═══════════════════════════════════════════════════════════════════════════
-- 0600 · LE RESTE DU MOIS : LA RÉPONSE PROPOSÉE SE LIT (spec Budget § 10 ; B1, B10)
--
-- Tant que la proposition attend l'autre, la question du reste dit ce qu'elle propose : `proposed_choice` (`take`,
-- `cushion`, `deduct`) et `proposed_always` (« Toujours pareil » : l'accord change aussi la règle du foyer). La bulle
-- de l'autre la nomme (« Léa propose de les garder en coussin. D'accord ? ») au lieu d'une réponse anonyme ; les
-- deux sont nuls hors de l'état `proposed`. La lecture de `GET /me/budget` (`private.budget_etat_du_reste`) et celle
-- de `GET /budget/leftovers/current` (`public.budget_reste_courant`) passent par `private.budget_reste_en_json`.
--
-- Redéfinies à signature égale : `private.budget_reste_en_json` (0223), `private.budget_etat_du_reste` (0222 : le
-- reste vide porte les deux clés).
--
-- DROITS : inchangés, rappelés ci-dessous (`private.*` à personne).
-- COMPATIBLE avec l'appli en ligne : les réponses ne gagnent que deux clés, qu'elle ignore.
-- RETOUR ARRIÈRE : `create or replace` de `private.budget_reste_en_json` avec sa définition de 0223 et de
-- `private.budget_etat_du_reste` avec celle de 0222.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.budget_reste_en_json(p_reste public.budget_leftover, p_ma_place uuid) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_mois public.budget_month;
  v_parts bigint[];
  v_ouverte public.budget_proposal;
  v_derniere public.budget_proposal;
begin
  select * into v_mois from public.budget_month
   where household_id = p_reste.household_id and month = p_reste.months[cardinality(p_reste.months)];
  v_parts := private.budget_parts_du_reste_du_mois(v_mois, p_reste.amount_cents);
  if p_reste.status = 'proposed' then
    select * into v_ouverte from public.budget_proposal where id = p_reste.proposal_id;
  end if;
  if p_reste.status = 'to_decide' then
    select * into v_derniere from public.budget_proposal
     where household_id = p_reste.household_id and kind = 'leftover' and changes -> 0 ->> 'leftover_id' = p_reste.id::text
     order by created_at desc limit 1;
  end if;
  return jsonb_build_object(
    'id', p_reste.id, 'version', p_reste.version, 'state', p_reste.status,
    'months', (select jsonb_agg(to_char(m, 'YYYY-MM') order by rang) from unnest(p_reste.months) with ordinality as t (m, rang)),
    'amount', private.budget_montant(p_reste.amount_cents),
    'shares', coalesce((select jsonb_agg(jsonb_build_object('seat_id', s.place, 'slot', s.rang_de_place, 'amount', private.budget_montant(v_parts[s.rang]),
                                                           'taken', private.budget_montant(coalesce(
                                                             (select r.taken_cents from public.budget_leftover_share r
                                                               where r.leftover_id = p_reste.id and r.seat_id = s.place), 0)),
                                                           'person', jsonb_build_object('first_name', private.budget_prenom_de_place(s.place),
                                                                                        'is_me', s.place is not distinct from p_ma_place))
                                         order by s.rang)
                          from (select (e ->> 'seat_id')::uuid as place, (e ->> 'slot')::int as rang_de_place, rang
                                  from jsonb_array_elements(v_mois.plan_snapshot -> 'seats') with ordinality as t (e, rang)) s
                         where v_parts is not null), '[]'::jsonb),
    'to_cushion', private.budget_montant(p_reste.amount_cents - coalesce((select sum(p) from unnest(v_parts) as p), 0)::bigint),
    'deduct_month', to_char(private.budget_mois_d_effet(p_reste.household_id), 'YYYY-MM'),
    'choice', p_reste.choice,
    'by_rule', p_reste.by_rule,
    'proposer', case when v_ouverte.id is not null then
                  jsonb_build_object('first_name', private.budget_prenom_de_place(v_ouverte.author_seat_id),
                                     'is_me', v_ouverte.author_seat_id = p_ma_place) end,
    'proposal_id', case when p_reste.status = 'proposed' then p_reste.proposal_id end,
    'proposed_choice', v_ouverte.changes -> 0 ->> 'choice',
    'proposed_always', (v_ouverte.changes -> 0 ->> 'always')::boolean,
    'effective_month', to_char(p_reste.effective_month, 'YYYY-MM'),
    'last_refusal', case when v_derniere.state = 'refused' then
                      jsonb_build_object('choice', v_derniere.changes -> 0 ->> 'choice',
                                         'by', jsonb_build_object('first_name', private.budget_prenom_de_place(v_derniere.answered_by_seat_id),
                                                                  'is_me', v_derniere.answered_by_seat_id = p_ma_place)) end);
end $$;

create or replace function private.budget_etat_du_reste(p_foyer uuid, p_personne uuid, p_now timestamptz) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_regle constant text := coalesce((select leftover_rule from public.budget_setting where household_id = p_foyer), 'ask');
  v_mois_courant constant date := date_trunc('month', p_now at time zone 'Europe/Paris')::date;
  v_reste constant public.budget_leftover := private.budget_reste_en_cours(p_foyer, p_now);
  v_a_decider bigint;
  v_a_reprendre bigint;
  v_a_deduire bigint;
begin
  v_a_decider := coalesce((select amount_cents from public.budget_leftover where household_id = p_foyer and status in ('to_decide', 'proposed')), 0);
  v_a_reprendre := coalesce((select sum(p.share_cents - p.taken_cents) from public.budget_leftover_share p
                               join public.budget_leftover l on l.id = p.leftover_id
                              where l.household_id = p_foyer and l.status = 'decided' and l.choice = 'take'), 0);
  v_a_deduire := coalesce((select sum(d.amount_cents) from public.budget_transfer_deduction d
                             join public.budget_leftover l on l.id = d.leftover_id
                            where l.household_id = p_foyer and l.status = 'decided' and l.choice = 'deduct'
                              and l.effective_month > v_mois_courant), 0);
  return jsonb_build_object(
    'set_aside', jsonb_build_object('total_cents', v_a_decider + v_a_reprendre + v_a_deduire, 'leftover_to_decide_cents', v_a_decider,
                                    'to_take_cents', v_a_reprendre, 'to_deduct_cents', v_a_deduire),
    'leftover', case when v_reste.id is null
                     then jsonb_build_object('state', 'none', 'months', '[]'::jsonb, 'amount', null, 'shares', '[]'::jsonb, 'choice', null,
                                             'proposer', null, 'proposed_choice', null, 'proposed_always', null,
                                             'effective_month', null, 'rule', v_regle)
                     else private.budget_reste_en_json(v_reste, private.budget_ma_place(p_foyer, p_personne))
                          || jsonb_build_object('rule', v_regle) end);
end $$;

revoke all on function
  private.budget_reste_en_json(public.budget_leftover, uuid),
  private.budget_etat_du_reste(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
