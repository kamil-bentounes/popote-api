-- ═══════════════════════════════════════════════════════════════════════════
-- 0906 · LE POINT DIT LE MOIS DE LA HAUSSE ACCEPTÉE (spec Budget § 10 ; défaut verif-monde-budget, « point d'un mois
--        décidé, rouvert »)
--
-- Un point rangé après « Verser plus » accepté se rouvre : l'écran doit rappeler la décision (« 1 057 € de plus pour
-- chacun, en mars »). La décision du point (`decision`) disait le choix, le montant et l'état de la proposition, pas le
-- mois du virement où la hausse s'ajoute : `choices.pay_more.target_month` est le premier mois pas encore préparé
-- aujourd'hui, qui avance avec le calendrier. `decision.effective_month` dit celui que la proposition a retenu à
-- l'accord (`budget_proposal.effective_month`) ; nul tant qu'elle n'est pas acceptée, et pour le coussin.
--
-- `public.budget_lit_le_point`, longue (0220), est reprise de sa définition en place, comme 0910 le fait pour
-- `private.budget_etat_calcule`.
--
-- NUMÉRO : tranche 0900-0909.
-- DROITS : `authenticated`, comme dans 0220 ; redits.
-- COMPATIBLE avec l'appli en ligne : une clé de plus dans `decision`, que l'appli en ligne ignore.
-- RETOUR ARRIÈRE : ôter du corps de `public.budget_lit_le_point` la clé `effective_month` ajoutée après
--   `proposal_state`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_corps text := pg_get_functiondef('public.budget_lit_le_point(date)'::regprocedure);
  v_repere constant text := $repere$'proposal_state', (select state from public.budget_proposal where id = v_revue.proposal_id))$repere$;
  v_remplace constant text := $remplace$'proposal_state', (select state from public.budget_proposal where id = v_revue.proposal_id),
                                     'effective_month', (select to_char(effective_month, 'YYYY-MM') from public.budget_proposal
                                                          where id = v_revue.proposal_id and state = 'accepted'))$remplace$;
begin
  if (length(v_corps) - length(replace(v_corps, v_repere, ''))) / length(v_repere) <> 1 then
    raise exception 'budget_lit_le_point : la décision du point n''a pas été reconnue';
  end if;
  execute replace(v_corps, v_repere, v_remplace);
end $migration$;

revoke all on function public.budget_lit_le_point(date) from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_lit_le_point(date) to authenticated;
