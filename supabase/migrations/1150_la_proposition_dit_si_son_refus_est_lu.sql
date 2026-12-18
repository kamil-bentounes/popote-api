-- ═══════════════════════════════════════════════════════════════════════════
-- 1150 · LA PROPOSITION DIT SI SON REFUS EST LU (spec Budget § 12.1 ; défaut l.800 de la vérification du monde Budget)
--
-- L'auteur d'une proposition refusée lit le « non » dans sa bulle jusqu'à « Compris » (0704, `answer_seen_at`). Les
-- réglages le redisaient ensuite sans fin, la proposition ne disant pas qu'il était lu : « Sam a dit non pour le
-- partage » restait en tête des réglages des mois plus tard. `private.budget_proposition_en_json` gagne
-- `answer_seen_at` : quand l'auteur a lu le refus, nul sinon (et toujours nul pour une proposition qui n'est pas
-- refusée, 0704 l'impose).
--
-- Redéfinie en entier, à signature égale : `private.budget_proposition_en_json` (0911, sa dernière définition).
--
-- NUMÉRO : tranche 1150-1159 (0910-0919 pleine ; règle du superviseur du 17/12 17:10).
-- DROITS : ceux de la fonction redéfinie sont redits (à personne).
-- COMPATIBLE avec l'appli en ligne : une clé de plus dans la proposition, ignorée par l'appli d'avant.
-- RETOUR ARRIÈRE : remettre `private.budget_proposition_en_json` de 0911.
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
    'answer_seen_at', p_proposition.answer_seen_at,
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
