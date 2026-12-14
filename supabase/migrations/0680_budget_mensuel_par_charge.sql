-- ═══════════════════════════════════════════════════════════════════════════
-- 0680 · CHAQUE CHARGE DIT SA PART D'UN MOIS (Budget, spec § 5.2 et § 5.3 ; essai budget, défaut D2)
--
-- La mise en place montre une charge qui ne tombe pas chaque mois par ce qu'elle pèse sur un mois : « La copro : je compte
-- 80 € par mois », la pastille cochée « Copropriété 80 € », « 75 € par mois à prévoir pour elle ». La charge ne rendait que
-- son montant et sa période : le front aurait dû refaire la division et l'arrondi des totaux. Sa part d'un mois vient de
-- `budget_mensualise` (0156), la règle même des totaux et des virements, pour que les pastilles s'additionnent au total.
-- ═══════════════════════════════════════════════════════════════════════════

create or replace function private.budget_charge_en_json(p_charge public.budget_charge) returns jsonb
language sql immutable set search_path = '' as $$
  select jsonb_build_object('id', p_charge.id, 'scope', p_charge.scope, 'owner_seat_id', p_charge.owner_seat_id, 'label', p_charge.label,
                            'code', p_charge.code, 'theme', p_charge.theme, 'amount_cents', p_charge.amount_cents,
                            'monthly_cents', public.budget_mensualise(p_charge.amount_cents, p_charge.period), 'period', p_charge.period,
                            'due_month', p_charge.due_month, 'nature', p_charge.nature, 'version', p_charge.version) $$;
