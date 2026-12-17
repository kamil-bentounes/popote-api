-- ═══════════════════════════════════════════════════════════════════════════
-- 0918 · LE « NON » AU RESTE D'UN MOIS SE LIT CHEZ CELUI QUI L'A PROPOSÉ (spec Budget § 10 ; vérification du monde
--        Budget, tour 4)
--
-- § 10 : « "Non" retire la proposition, celui qui l'a faite le lit (« Léa a dit non pour les 60 € de novembre. »), et
-- la question revient pour les deux. » 0704 puis 0901 ne lisaient dans la bulle que le refus d'une proposition de budget
-- ou de règle : Sam, qui avait proposé « Le reprendre », relisait « Novembre est bouclé ! On fait le point ? » comme
-- Léa, et le refus ne se disait qu'en ouvrant le point.
--  - `private.budget_refus_a_lire` lit aussi le refus d'une proposition du reste (`leftover`), aux mêmes conditions
--    (0901) : la dernière répondue de l'emplacement, pas encore lue, aucune ouverte. La bulle le dit
--    (`proposal_refused`) avant `month_review` ; « Compris » (`budget_prend_acte_du_refus`, qui ne regarde pas le genre)
--    le dit lu, puis la question revient.
--  - `last_refusal` de la question du reste gagne `id`, la proposition refusée : le web y retrouve le refus que la
--    bulle désigne (`proposal_id`), avec son montant et ses mois.
--
-- NUMÉRO : tranche 0910-0919.
-- DROITS : ceux des fonctions sont redits (à personne).
-- COMPATIBLE avec l'appli en ligne : une clé de plus ; l'ancienne appli, qui ne retrouve pas ce refus, dit seulement
--   « Léa a dit non », avec « Compris » (comme en 0901).
-- RETOUR ARRIÈRE : rejouer `private.budget_refus_a_lire` de 0901, et ôter `'id', v_derniere.id, ` du corps de
--   `private.budget_reste_en_json`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- 0901, le refus d'un reste lu comme celui d'une règle.
create or replace function private.budget_refus_a_lire(p_foyer uuid, p_personne uuid) returns uuid
language sql stable set search_path = '' as $$
  select coalesce(
    private.budget_refus_a_lire_parmi(p_foyer, p_personne, array['plan', 'review'], array['plan', 'review']),
    private.budget_refus_a_lire_parmi(p_foyer, p_personne, array['leftover', 'leftover_rule'], array['leftover', 'leftover_rule'])) $$;

do $migration$
declare
  v_avant constant text := $a$jsonb_build_object('choice', v_derniere.changes -> 0 ->> 'choice',$a$;
  v_corps constant text := pg_get_functiondef('private.budget_reste_en_json(public.budget_leftover, uuid)'::regprocedure);
begin
  if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
    raise exception 'private.budget_reste_en_json : texte non reconnu';
  end if;
  execute replace(v_corps, v_avant, $a$jsonb_build_object('id', v_derniere.id, 'choice', v_derniere.changes -> 0 ->> 'choice',$a$);
end $migration$;

revoke all on function private.budget_refus_a_lire(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function private.budget_reste_en_json(public.budget_leftover, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
