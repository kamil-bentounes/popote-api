-- ═══════════════════════════════════════════════════════════════════════════
-- 1172 · UN VIREMENT EN RETARD DE PLUS D'UN MOIS SE RAPPELLE, ET SANS BANQUE IL NE COMPTE PAS AVANT SON ANNONCE
--        (spec Budget § 4, « Un virement en retard reste dû » ; vérification du monde Budget, tour 5)
--
-- Le 1er juillet, avec les virements de mai et de juin en retard :
--   * la bulle et la tuile disaient « Ton virement de juin est en retard » : leurs faits ne lisaient que le mois
--     d'avant (`v_precedents`, 0169), 0917 n'avait élargi que `late_transfers`. Après « C'est fait » pour juin, elles
--     passaient à juillet et mai n'était plus jamais rappelé. Les faits lisent désormais aussi les mois plus anciens
--     encore dus, du plus ancien au plus récent : la bulle rappelle d'abord le plus ancien ;
--   * sans banque, le solde estimé supposait versés les mois passés (« Sur le compte : 2 540,11 € » avec 5 651 €
--     jamais arrivés). Il retranche désormais ce qui reste dû des lignes « En retard » (`late_transfers`, mêmes
--     règles qu'à l'écran) : l'argent n'y entre qu'à l'annonce, qui sans banque tient lieu de reçu.
--
-- `private.budget_etat_calcule`, longue, est reprise de sa définition en place, comme en 0915 et 0917.
--
-- NUMÉRO : tranche 1170-1179.
-- DROITS : `private.*` à personne (redits ci-dessous).
-- COMPATIBLE avec l'appli en ligne : mêmes clés ; la bulle peut nommer un mois plus ancien, que l'appli sait dire
--   (« Ton virement de mai est en retard »).
-- RETOUR ARRIÈRE : dans le corps de `private.budget_etat_calcule`, remettre les deux textes d'avant ci-dessous.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_corps text := pg_get_functiondef('private.budget_etat_calcule(uuid, uuid, timestamptz)'::regprocedure);
  v_remplacement text[];
  -- Chaque remplacement : le texte en place, sa forme nouvelle.
  v_remplacements constant text[][] := array[
    array[$a$from (select 0 as rang, private.budget_tenu_pour_recu(v_precedents, v_connecte) as lignes$a$,
          $a$from (select m.month - v_precedent as rang,
                                 private.budget_tenu_pour_recu(private.budget_virements_lus(p_foyer, m.month, v_moi.id, v_aujourdhui, v_mois),
                                                               v_connecte) as lignes
                            from (select distinct t.month from public.budget_transfer t
                                   where t.household_id = p_foyer and t.month < v_precedent
                                     and t.received_on is null and t.amount_cents > t.received_cents
                                     and (t.announced_at is null or v_connecte)) as m
                          union all select 0, private.budget_tenu_pour_recu(v_precedents, v_connecte)$a$],
    array[$a$v_coussin_reporte, coalesce((v_ops ->> 'expenses_noted_cents')::bigint, 0));$a$,
          $a$v_coussin_reporte, coalesce((v_ops ->> 'expenses_noted_cents')::bigint, 0))
        -- Un virement d'un mois passé pas arrivé n'est pas sur le joint : il n'y entre qu'à son annonce (§ 4).
        - coalesce((select sum((e -> 'amount' ->> 'amount_cents')::bigint - (e -> 'received' ->> 'amount_cents')::bigint)
                      from jsonb_array_elements(private.budget_virements_en_retard(p_foyer, v_moi.id, v_aujourdhui, v_mois, v_connecte)) as e),
                   0);$a$]];
begin
  foreach v_remplacement slice 1 in array v_remplacements loop
    if (length(v_corps) - length(replace(v_corps, v_remplacement[1], ''))) / length(v_remplacement[1]) <> 1 then
      raise exception 'budget_etat_calcule : texte non reconnu : %', left(v_remplacement[1], 60);
    end if;
    v_corps := replace(v_corps, v_remplacement[1], v_remplacement[2]);
  end loop;
  execute v_corps;
end $migration$;

revoke all on function private.budget_etat_calcule(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
