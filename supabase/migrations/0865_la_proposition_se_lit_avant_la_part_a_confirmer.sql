-- ═══════════════════════════════════════════════════════════════════════════
-- 0865 · UNE PROPOSITION À REPONDRE SE LIT AVANT LA PART À CONFIRMER
-- (spec Budget § 6 et § 12.1 ; verif-banc : Sam pose le budget puis change le partage avant que Léa n'ait confirmé sa
-- part ; la bulle et la tuile de Léa disent « Ta part à confirmer », son « D'accord » est refusé tant que la
-- proposition est ouverte, et rien ne lui montre la proposition qui l'attend)
--
-- `public.budget_accepte` rend `proposition_en_cours` tant qu'une proposition est ouverte : la part ne se confirme
-- alors qu'en répondant à la proposition, dont l'acceptation vaut « D'accord » (§ 12.1). Les faits de la bulle et de la
-- tuile ne disent donc la part à confirmer que si aucune proposition de l'autre n'attend de réponse : la bulle passe à
-- `plan_change_to_answer`, la tuile à `share_to_confirm` pour `change`. `my_share` reste `to_confirm`.
--
-- `private.budget_etat_calcule`, longue, est reprise de sa définition en place, comme en 0704, 0707 et 0910 : le fait
-- est redit après la construction des faits, sans toucher au passage que 0704 reconnaît. Le passage reconnu ici ne
-- recoupe celui d'aucune migration plus haute (0910) : le schéma est le même dans les deux ordres.
--
-- NUMÉRO : tranche 0860-0869.
-- DROITS : ceux de `private.budget_etat_calcule` sont redits (à personne).
-- COMPATIBLE avec l'appli en ligne : mêmes clés, mêmes valeurs, qu'elle sait déjà montrer.
-- RETOUR ARRIÈRE : ôter du corps de `private.budget_etat_calcule` la ligne `v_faits := v_faits || …` ajoutée après la
--   construction des faits (`'remaining_cents', … end);`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_corps text := pg_get_functiondef('private.budget_etat_calcule(uuid, uuid, timestamptz)'::regprocedure);
  v_repere constant text :=
    $repere$'remaining_cents', case when v_mode = 'finish' and v_etat_du_bloc in ('ok', 'negative') then to_jsonb(v_montant) end);$repere$;
  v_ajout constant text := $ajout$
  v_faits := v_faits || jsonb_build_object('part_a_confirmer', v_a_confirmer and not v_a_repondre);$ajout$;
begin
  if (length(v_corps) - length(replace(v_corps, v_repere, ''))) / length(v_repere) <> 1 then
    raise exception 'budget_etat_calcule : la fin des faits de la bulle n''a pas été reconnue';
  end if;
  execute replace(v_corps, v_repere, v_repere || v_ajout);
end $migration$;

revoke all on function private.budget_etat_calcule(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
