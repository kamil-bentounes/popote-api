-- ═══════════════════════════════════════════════════════════════════════════
-- 1290 · UN MOT COMPOSÉ TROUVE AUSSI LES MOTS SÉPARÉS
--
-- Trouvé par verif-banc le 18/12 (tour 4, T4-4) : « pommes de terre » trouvait « Purée de pommes-de-terre » et
-- « Gratin de pommes de terre », « pommes-de-terre » le seul titre au trait d'union ; de même « saint-jacques » ne
-- trouvait pas « Coquilles St Jacques ». Depuis 1111, les parties d'un mot composé se lisent une à une, mais se
-- recollent par un trait d'union : elles se recollent désormais par un trait d'union ou une espace.
--
-- La fonction change en place, comme en 1240 : une passe qui ne reconnaît pas son passage, ou le trouve deux
-- fois, lève.
--
-- NUMÉRO : tranche 1290-1299, au-dessus de 1240 qui a écrit le dernier ce passage ; aucune migration plus haute ne
--   le touche.
-- VERROUS : aucun (une fonction remplacée) ; ses droits ne changent pas.
-- COMPATIBLE avec l'appli en ligne : la même fonction (mêmes paramètres, mêmes colonnes rendues).
-- RETOUR ARRIÈRE : rejouer ce bloc en échangeant, dans chaque ligne, le passage d'avant et son remplaçant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  -- Chaque ligne : le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    [$p$     « st-jacques » trouve « saint-jacques ». Un mot$p$,
     $p$     « st-jacques » trouve « saint-jacques », et « pommes-de-terre » « pommes de terre ». Un mot$p$],
    [$p$ order by place), '-')$p$,
     $p$ order by place), '[- ]')$p$]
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
