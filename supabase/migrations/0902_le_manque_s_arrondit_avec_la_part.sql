-- ═══════════════════════════════════════════════════════════════════════════
-- 0902 · LE MANQUE D'ÉCHÉANCE S'ARRONDIT AVEC LA PART DU MOIS (spec Budget § 4 ; défaut verif-monde-budget, « virements
--        d'un mois avec rattrapage »)
--
-- § 4 : « Chaque part est arrondie à l'euro supérieur : le compte joint n'est jamais à court […] ; l'écart va au
-- coussin. » 0163 arrondissait à part la part du mois (`share_cents`) et le manque d'échéance (`topup_cents`) : chacun
-- à l'euro supérieur, ils pouvaient faire un euro de trop par place (296 + 23 = 319 € pour 317,33 €), versé au coussin.
-- Le virement d'une place est maintenant la répartition du total et du manque ensemble, à l'euro supérieur : la part
-- du mois ne change pas (celle des mois sans échéance), le manque est ce qui s'y ajoute. Une répartition à l'euro
-- supérieur ne baisse jamais quand le montant monte : le manque n'est jamais négatif.
--
-- Redéfinie en entier, à signature égale : `private.budget_virements_du_mois` (0163, sa seule définition). Elle sert
-- la préparation du 29 et toutes les prévisions (état du Budget, virements prévus, propositions) ; un mois déjà
-- préparé garde ses virements.
--
-- NUMÉRO : tranche 0900-0909.
-- DROITS : ceux de la fonction redéfinie sont redits (à personne).
-- COMPATIBLE avec l'appli en ligne : mêmes clés, un euro de moins au plus par place un mois d'échéance.
-- RETOUR ARRIÈRE : remettre `private.budget_virements_du_mois` de 0163.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.budget_virements_du_mois(p_foyer uuid, p_mois date, p_instantane jsonb, p_total bigint, p_manque bigint)
returns table (seat_id uuid, share_cents bigint, topup_cents bigint, adjustment_cents bigint, advances_cents bigint,
               carry_in_cents bigint, amount_cents bigint, carry_out_cents bigint)
language plpgsql stable set search_path = '' as $$
declare
  v_places constant uuid[] := array(select (s ->> 'seat_id')::uuid
                                      from jsonb_array_elements(p_instantane -> 'seats') with ordinality as t (s, rang) order by rang);
  v_poids constant bigint[] := private.budget_poids_de(p_instantane);
  v_parts constant bigint[] := public.budget_repartit(p_total, v_poids, 'haut');
  v_parts_et_manques constant bigint[] := public.budget_repartit(p_total + p_manque, v_poids, 'haut');
  v_rang int;
  v_manque bigint;
  v_ajustement bigint;
  v_avances bigint;
  v_report bigint;
begin
  for v_rang in 1 .. cardinality(v_places) loop
    v_manque := v_parts_et_manques[v_rang] - v_parts[v_rang];
    v_ajustement := coalesce((select sum(case d.sign when 'deduct' then -d.amount_cents else d.amount_cents end)
                                from public.budget_transfer_deduction d
                               where d.household_id = p_foyer and d.seat_id = v_places[v_rang] and d.consumed_transfer_id is null), 0)
                    + private.budget_decision_du_point(p_foyer, v_places[v_rang], p_mois);
    v_avances := private.budget_applique_les_avances(p_foyer, v_places[v_rang], p_mois);
    v_report := coalesce((select t.carry_out_cents from public.budget_transfer t
                           where t.household_id = p_foyer and t.seat_id = v_places[v_rang] and t.month < p_mois
                           order by t.month desc limit 1), 0);
    seat_id := v_places[v_rang];
    share_cents := v_parts[v_rang];
    topup_cents := v_manque;
    adjustment_cents := v_ajustement;
    advances_cents := v_avances;
    carry_in_cents := v_report;
    select v.amount_cents, v.carry_out_cents into amount_cents, carry_out_cents
      from public.budget_virement(v_parts[v_rang], v_ajustement, v_manque, v_avances, v_report) as v;
    return next;
  end loop;
end $$;

revoke all on function private.budget_virements_du_mois(uuid, date, jsonb, bigint, bigint)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
