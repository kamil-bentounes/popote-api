-- ═══════════════════════════════════════════════════════════════════════════
-- 0910 · « POUR FINIR LE MOIS » DIT LE VIREMENT QUI MANQUE (spec Budget § 6 ; défaut l.313 de la vérification du monde Budget)
--
-- Spec § 6 : « À partir du 6 (…) s'il manque encore un virement, sa dernière phrase le dit (« Il manque le virement de
-- Léa. ») ». La note du bloc (`to_finish.note`) n'était posée que du 1er au 5 avec une banque (`on_account`,
-- `whole_month`) : le 6, aucun virement reçu, le bloc disait « Il manque 399 € pour finir janvier » sans dire pourquoi.
-- En mode `finish`, la note dit désormais le virement du mois qui manque (pas reçu, ou reçu en partie) avec les trois
-- valeurs déjà connues de l'appli : `missing_other_transfer`, `other_paid_missing_mine`, `awaiting_both_transfers`.
-- Les deux reçus, ou les virements du mois pas encore préparés (`v_prets`), elle reste nulle comme avant.
--
-- `private.budget_etat_calcule`, longue, est reprise de sa définition en place, comme en 0704 et 0707.
--
-- NUMÉRO : tranche 0910-0919.
-- DROITS : ceux de `private.budget_etat_calcule` sont redits (à personne).
-- COMPATIBLE avec l'appli en ligne : mêmes clés, mêmes valeurs ; seule la note du mode `finish` peut ne plus être nulle,
--   et l'appli la lit déjà en mode `on_account`.
-- RETOUR ARRIÈRE : ôter du corps de `private.budget_etat_calcule` le bloc `if v_mode = 'finish' and v_prets …` ajouté
--   avant `if v_mode in ('on_account', 'whole_month') then`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_corps text := pg_get_functiondef('private.budget_etat_calcule(uuid, uuid, timestamptz)'::regprocedure);
  v_repere constant text := $repere$
  if v_mode in ('on_account', 'whole_month') then
$repere$;
  v_ajout constant text := $ajout$
  if v_mode = 'finish' and v_prets and not (v_recu_moi and v_recu_autre) then
    v_note := case when v_recu_moi then 'missing_other_transfer' when v_recu_autre then 'other_paid_missing_mine'
                   else 'awaiting_both_transfers' end;
  end if;
$ajout$;
begin
  if (length(v_corps) - length(replace(v_corps, v_repere, ''))) / length(v_repere) <> 1 then
    raise exception 'budget_etat_calcule : le calcul du montant du bloc n''a pas été reconnu';
  end if;
  execute replace(v_corps, v_repere, v_ajout || v_repere);
end $migration$;

revoke all on function private.budget_etat_calcule(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
