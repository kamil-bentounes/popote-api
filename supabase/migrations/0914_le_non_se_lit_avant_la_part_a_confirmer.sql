-- ═══════════════════════════════════════════════════════════════════════════
-- 0914 · LE « NON » SE LIT AVANT LA PART À CONFIRMER (spec Budget § 6 et § 12.1 ; défaut l.542)
--
-- Léa n'a pas encore dit « D'accord » au budget que Sam a posé ; elle corrige son revenu, Sam dit « Non ». La bulle
-- (0704, 0707) rangeait `share_to_confirm` avant `proposal_refused` : Léa relisait « Sam a posé le budget… D'accord ? »
-- et le refus, promis dans sa bulle par le § 12.1, ne s'y lisait pas tant qu'elle n'avait pas confirmé sa part.
--  - `proposal_refused` passe juste avant `share_to_confirm` : le refus se lit une fois (« Compris »), puis la part à
--    confirmer revient, inchangée. 0704 laissait ce rang « révisable » ; le § 6 ne le range pas.
--  - Il passe ainsi aussi avant `plan_change_to_answer`, sans effet : un refus ne se lit plus dès qu'une proposition
--    est ouverte (0704), les deux faits ne coexistent pas.
--
-- `private.budget_la_bulle` est redite en entier, à signature égale (0707) ; seul l'ordre de ces trois rangs change.
--
-- DROITS : ceux de la fonction sont redits (à personne, comme en 0707).
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes clés, mêmes situations ; seule change celle que lit
-- l'auteur d'un refus qui n'a pas encore confirmé sa part.
-- RETOUR ARRIÈRE : remettre `private.budget_la_bulle` de 0707.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- 0707, `proposal_refused` avant `share_to_confirm`.
create or replace function private.budget_la_bulle(p_faits jsonb) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare
  v_vide constant jsonb := jsonb_build_object('amount', null, 'count', null, 'days', null, 'other_already_paid', false, 'months', null,
                                              'month', null, 'late', false, 'since', null, 'proposal_id', null);
  v_virement jsonb;
  v_etat text;
  v_autre text;
begin
  if p_faits ->> 'etat' = 'paused' then
    return v_vide || jsonb_build_object('situation', 'paused');
  end if;
  if p_faits ->> 'acces' = 'renew' then
    return v_vide || jsonb_build_object('situation', 'bank_access_expiring', 'days', p_faits -> 'jours');
  elsif p_faits ->> 'acces' = 'stopped' then
    return v_vide || jsonb_build_object('situation', 'bank_access_stopped');
  end if;
  if p_faits ->> 'refus_a_lire' is not null then
    return v_vide || jsonb_build_object('situation', 'proposal_refused', 'proposal_id', p_faits -> 'refus_a_lire');
  elsif coalesce((p_faits ->> 'part_a_confirmer')::boolean, false) then
    return v_vide || jsonb_build_object('situation', 'share_to_confirm');
  elsif coalesce((p_faits ->> 'changement_a_repondre')::boolean, false) then
    return v_vide || jsonb_build_object('situation', 'plan_change_to_answer');
  end if;
  if jsonb_typeof(p_faits -> 'point') = 'object' then
    return v_vide || jsonb_build_object('situation', 'month_review', 'month', p_faits -> 'point' -> 'month',
                                        'months', p_faits -> 'point' -> 'months');
  end if;
  for v_virement in select private.budget_virement_a_dire(e) from jsonb_array_elements(coalesce(p_faits -> 'virements', '[]'::jsonb)) as e loop
    if v_virement ->> 'state' in ('to_pay', 'late') then
      return v_vide || jsonb_build_object(
        'situation', 'transfer_due', 'amount', private.budget_montant((v_virement ->> 'amount_cents')::bigint),
        'late', v_virement ->> 'state' = 'late', 'other_already_paid', v_virement ->> 'other_state' = 'received',
        'month', v_virement -> 'month', 'since', v_virement -> 'since');
    end if;
  end loop;
  for v_virement in select private.budget_virement_a_dire(e) from jsonb_array_elements(coalesce(p_faits -> 'virements', '[]'::jsonb)) as e loop
    if v_virement ->> 'state' = 'announced' then
      return v_vide || jsonb_build_object('situation', 'transfer_announced', 'amount', private.budget_montant((v_virement ->> 'amount_cents')::bigint),
                                          'month', v_virement -> 'month');
    end if;
  end loop;
  for v_virement in select private.budget_virement_a_dire(e) from jsonb_array_elements(coalesce(p_faits -> 'virements', '[]'::jsonb)) as e loop
    v_etat := v_virement ->> 'state';
    v_autre := v_virement ->> 'other_state';
    if v_etat = 'received' and v_autre in ('to_pay', 'late', 'announced', 'partly_received') then
      return v_vide || jsonb_build_object('situation', 'transfer_received_other_pending',
                                          'amount', private.budget_montant((v_virement ->> 'amount_cents')::bigint), 'month', v_virement -> 'month');
    end if;
  end loop;
  if coalesce((p_faits ->> 'a_ranger')::int, 0) > 0 then
    return v_vide || jsonb_build_object('situation', 'to_sort', 'count', (p_faits ->> 'a_ranger')::int);
  end if;
  if coalesce((p_faits ->> 'muette')::boolean, false) then
    return v_vide || jsonb_build_object('situation', 'bank_unreachable');
  end if;
  return v_vide || jsonb_build_object('situation', 'all_sorted');
end $$;

revoke all on function private.budget_la_bulle(jsonb) from public, anon, authenticated, service_role, popote_api, popote_internal;
