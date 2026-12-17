-- ═══════════════════════════════════════════════════════════════════════════
-- 0944 · LA LISTE NE MONTRE DU CATALOGUE QUE CE QUI SE PLANIFIE (issue #1548)
--
-- Trouvé par verif-monde-recettes le 17/12 : « Brochettes en bonbon », ingérée non planifiable (l'ingestion ne sait
-- pas en ordonner les étapes, `worker/src/ingere.ts`), paraissait en tête de la liste avec « 1 min pour toi », se
-- retenait au menu et donnait un plan faux (« Seul : 1 min »). L'ingestion promet qu'une telle recette n'apparaît
-- pas à la sélection ; le menu proposé l'écartait déjà, la liste non. Une recette du foyer reste listée, planifiable
-- ou non : le foyer l'a écrite ou reprise, et « Je choisis » la retient (0720).
--
-- La fonction change en place, passage par passage, comme en 0941 : une passe qui ne reconnaît pas son passage, ou
-- le trouve deux fois, lève.
--
-- NUMÉRO : tranche 0940-0949. Le passage changé n'est touché ni par 0941 ni par 0960 : sur une pile neuve comme sur
--   l'essai (0960 appliquée avant 0941), la fonction est la même.
-- VERROUS : aucun (une fonction remplacée) ; ses droits ne changent pas.
-- COMPATIBLE avec l'appli en ligne : la même fonction (mêmes paramètres, mêmes colonnes rendues). Une recette du
--   catalogue déjà retenue par une session y reste (`cuisiner_entrees_du_menu`, 0720).
-- RETOUR ARRIÈRE : rejouer ce bloc en échangeant, dans chaque ligne, le passage d'avant et son remplaçant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  -- Chaque ligne : le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    [$p$     where (r.owner_household_id = v_household or (r.owner_household_id is null and r.yield_servings >= 1))$p$,
     $p$     where (r.owner_household_id = v_household
            or (r.owner_household_id is null and r.yield_servings >= 1 and r.plannable))$p$]
  ];
  v_fonction constant regprocedure := 'public.cuisiner_recettes(text, text[], jsonb, integer)'::regprocedure;
  v_corps text := pg_get_functiondef(v_fonction);
  v_avant text;
begin
  for i in 1 .. array_length(v_remplacements, 1) loop
    v_avant := v_remplacements[i][1];
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception '% : le passage % n''a pas été reconnu', v_fonction, i;
    end if;
    v_corps := replace(v_corps, v_avant, v_remplacements[i][2]);
  end loop;
  execute v_corps;
end $migration$;
