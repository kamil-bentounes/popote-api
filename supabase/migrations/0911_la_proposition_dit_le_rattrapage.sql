-- ═══════════════════════════════════════════════════════════════════════════
-- 0911 · LA PROPOSITION DIT LE RATTRAPAGE QUE SES VIREMENTS COMPRENNENT (spec Budget § 4 ; défaut l.306 de la
-- vérification du monde Budget)
--
-- Une charge posée en cours de cycle (la copropriété, trimestrielle, posée deux mois avant l'échéance) ajoute ce qui
-- lui manque aux virements du mois d'échéance (0163, `topup_cents`). L'état du Budget le dit depuis 0890
-- (`transfers[].shortfalls`), mais une proposition de budget ne disait que ses montants : « toi 1 559 € » au lieu de
-- 1 455 €, sans dire que 160 € de rattrapage y sont. `private.budget_proposition_en_json` gagne `new_shortfalls` :
-- les charges qui manquent d'argent le mois d'effet avec le budget proposé, ce qu'elles ajoutent aux `new_transfers`
-- de ce mois-là, aux mêmes conditions qu'eux (proposition ouverte, de budget, à deux).
--
-- Redéfinie en entier, à signature égale : `private.budget_proposition_en_json` (0166, sa seule définition).
--
-- NUMÉRO : tranche 0910-0919.
-- DROITS : ceux de la fonction redéfinie sont redits (à personne).
-- COMPATIBLE avec l'appli en ligne : une clé de plus dans la proposition, ignorée par l'appli d'avant.
-- RETOUR ARRIÈRE : remettre `private.budget_proposition_en_json` de 0166.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.budget_proposition_en_json(p_proposition public.budget_proposal, p_moi uuid) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_base jsonb;
  v_effet date;
  v_propose jsonb;
  v_ouverte constant boolean := p_proposition.state = 'open';
begin
  select snapshot into v_base from public.budget_plan_baseline where household_id = p_proposition.household_id;
  v_effet := coalesce(p_proposition.effective_month, private.budget_mois_d_effet(p_proposition.household_id));
  if v_ouverte and p_proposition.kind = 'plan' and v_base is not null and jsonb_array_length(v_base -> 'seats') = 2 then
    v_propose := private.budget_instantane(p_proposition.household_id);
  end if;
  return jsonb_build_object(
    'id', p_proposition.id, 'kind', p_proposition.kind, 'state', p_proposition.state,
    'author_seat_id', p_proposition.author_seat_id,
    'author_name', (select coalesce(u.display_name, s.display_name) from public.budget_seat s
                      left join public.user_profile u on u.id = s.person_id where s.id = p_proposition.author_seat_id),
    'i_am_author', p_moi is not distinct from p_proposition.author_seat_id,
    'created_at', p_proposition.created_at, 'answered_at', p_proposition.answered_at,
    'changes', p_proposition.changes, 'effective_month', v_effet,
    'current_transfers', case when v_ouverte and v_base is not null and jsonb_array_length(v_base -> 'seats') = 2
                              then private.budget_prevision(p_proposition.household_id, v_effet, v_base) else '[]'::jsonb end,
    'new_transfers', case when v_propose is null then '[]'::jsonb
                          else private.budget_prevision(p_proposition.household_id, v_effet, v_propose) end,
    'new_shortfalls', case when v_propose is null then '[]'::jsonb else coalesce(
                        (select jsonb_agg(jsonb_build_object('charge_id', l.charge_id, 'label', l.label, 'amount_cents', l.topup_cents)
                                          order by l.label, l.charge_id)
                           from private.budget_lignes_du_mois(p_proposition.household_id, v_effet, v_propose, true) as l
                          where l.topup_cents > 0), '[]'::jsonb) end);
end $$;

revoke all on function private.budget_proposition_en_json(public.budget_proposal, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
