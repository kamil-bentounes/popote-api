-- ═══════════════════════════════════════════════════════════════════════════
-- 1161 · UNE ACCEPTATION NE FIGE PLUS UN MOIS PASSÉ (défaut verif-banc, tour 4, T4-23 : une charge à deux acceptée
--        « à partir d'août » après une longue absence faisait apparaître un virement de janvier en retard)
--
-- `private.budget_prepare_si_du` (0163) prépare le mois du début des virements à chaque baseline écrite : c'est le
-- premier mois, préparé tout de suite quand l'accord tombe après le 29. Mais chaque acceptation réécrit la baseline :
-- si ce mois de début n'avait jamais été préparé (un foyer qui n'a pas ouvert son budget de plusieurs mois), il était
-- figé des mois plus tard, sur le plan qu'on venait d'accepter, et ses virements se disaient en retard. Un mois passé
-- ne se prépare plus ici : le mois courant s'ouvre, et se prépare s'il le faut, à sa lecture et au calendrier.
--
-- Redéfinie en entier, à signature égale : `private.budget_prepare_si_du(uuid, timestamptz)` (0163).
--
-- NUMÉRO : tranche 1160-1169.
-- DROITS : `create or replace` garde ceux de la fonction (aucun rôle de connexion).
-- COMPATIBLE avec l'appli en ligne : mêmes réponses ; seule la préparation d'un mois passé disparaît.
-- RETOUR ARRIÈRE : remettre la fonction de 0163. Les mois figés à tort avant cette migration restent figés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.budget_prepare_si_du(p_foyer uuid, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
declare
  v_debut constant date := (select transfers_from from public.budget_plan where household_id = p_foyer);
begin
  if v_debut is not null and v_debut >= date_trunc('month', p_now at time zone 'Europe/Paris')::date then
    perform private.budget_prepare_les_virements(p_foyer, v_debut, p_now);
  end if;
end $$;
