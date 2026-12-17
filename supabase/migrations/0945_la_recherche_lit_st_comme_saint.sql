-- ═══════════════════════════════════════════════════════════════════════════
-- 0945 · LA RECHERCHE LIT « ST » COMME « SAINT » (issue #1608)
--
-- Trouvé par verif-monde-recettes le 17/12 : « saint jacques » trouvait les deux recettes de Saint-Jacques,
-- « st jacques » rien. « st » (ou « st. ») se cherche aussi comme « saint », « ste » comme « sainte » ; et l'inverse,
-- en mot entier, pour un titre écrit en abrégé : « saint » trouve « st-jacques », pas « steak ». « st » tapé reste un
-- début de mot : il trouve encore « steak ».
--
-- La fonction change en place, passage par passage, comme en 0941 : une passe qui ne reconnaît pas son passage, ou
-- le trouve deux fois, lève.
--
-- NUMÉRO : tranche 0940-0949. Le passage changé est celui de 0941, que 0960 ne touche pas : sur une pile neuve comme
--   sur l'essai (0960 appliquée avant 0941), la fonction est la même.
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
    [$p$  v_starts := array(select '\m' || regexp_replace(w, '([]^$.*+?(){}|[\\])', '\\\1', 'g')
                      from unnest(v_words) with ordinality t(w, ordinal) order by ordinal);$p$,
     $p$  /* « st » se cherche aussi comme « saint », « ste » comme « sainte » ; l'inverse en mot entier, pour un titre
     abrégé (« saint » trouve « st-jacques », pas « steak »). */
  v_starts := array(select '\m' || case rtrim(w, '.')
                                     when 'st' then '(?:st|saint)'
                                     when 'ste' then '(?:ste|sainte)'
                                     when 'saint' then '(?:saint|st\M)'
                                     when 'sainte' then '(?:sainte|ste\M)'
                                     else regexp_replace(w, '([]^$.*+?(){}|[\\])', '\\\1', 'g') end
                      from unnest(v_words) with ordinality t(w, ordinal) order by ordinal);$p$]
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
