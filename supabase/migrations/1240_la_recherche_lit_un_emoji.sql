-- ═══════════════════════════════════════════════════════════════════════════
-- 1240 · LA RECHERCHE LIT UN EMOJI (issue #1720)
--
-- Trouvé par verif-monde-recettes le 18/12 : « gratin 🥔 » et « 🥔 » ne trouvaient pas « Gratin dauphinois 🥔 »,
-- que « gratin » trouve. Chaque mot cherché commence par « \m » (un début de mot), qui ne précède jamais un
-- caractère qui n'est pas une lettre ni un chiffre : un emoji ne se trouvait nulle part. Un mot qui ne commence
-- pas par une lettre ou un chiffre se cherche désormais partout dans le texte.
--
-- La fonction change en place, comme en 1111 : une passe qui ne reconnaît pas son passage, ou le trouve deux
-- fois, lève.
--
-- NUMÉRO : tranche 1240-1249, au-dessus de 1111 qui a écrit ce passage ; aucune migration plus haute ne le touche.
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
    [$p$     « st-jacques » trouve « saint-jacques ». */
  v_starts := array(select '\m' || array_to_string(array($p$,
     $p$     « st-jacques » trouve « saint-jacques ». Un mot qui ne commence pas par une lettre ou un chiffre (un emoji)
     se cherche sans début de mot, qui ne le précède jamais. */
  v_starts := array(select case when w ~ '^\w' then '\m' else '' end || array_to_string(array($p$]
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
