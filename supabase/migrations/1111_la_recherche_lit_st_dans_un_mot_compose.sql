-- ═══════════════════════════════════════════════════════════════════════════
-- 1111 · LA RECHERCHE LIT « ST » DANS UN MOT COMPOSÉ (issue #1644)
--
-- Trouvé par verif-monde-recettes le 17/12 : « st jacques » et « saint-jacques » trouvaient les deux recettes de
-- Saint-Jacques, « st-jacques » rien. 0945 ne lisait « st » qu'en mot cherché entier : « st-jacques » se
-- cherchait tel quel. Chaque partie d'un mot composé se lit désormais comme un mot : « st-jacques » trouve
-- « saint-jacques », « saint-jacques » trouve « st-jacques », « ste-maure » trouve « sainte-maure ».
--
-- La fonction change en place, passage par passage, comme en 0945 : une passe qui ne reconnaît pas son passage, ou
-- le trouve deux fois, lève.
--
-- NUMÉRO : tranche 1110-1119, au-dessus de 0945 qui a écrit ce passage ; aucune migration plus haute ne le touche.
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
    [$p$  /* « st » se cherche aussi comme « saint », « ste » comme « sainte » ; l'inverse en mot entier, pour un titre
     abrégé (« saint » trouve « st-jacques », pas « steak »). */
  v_starts := array(select '\m' || case rtrim(w, '.')
                                     when 'st' then '(?:st|saint)'
                                     when 'ste' then '(?:ste|sainte)'
                                     when 'saint' then '(?:saint|st\M)'
                                     when 'sainte' then '(?:sainte|ste\M)'
                                     else regexp_replace(w, '([]^$.*+?(){}|[\\])', '\\\1', 'g') end
                      from unnest(v_words) with ordinality t(w, ordinal) order by ordinal);$p$,
     $p$  /* « st » se cherche aussi comme « saint », « ste » comme « sainte » ; l'inverse en mot entier, pour un titre
     abrégé (« saint » trouve « st-jacques », pas « steak »). Chaque partie d'un mot composé se lit ainsi :
     « st-jacques » trouve « saint-jacques ». */
  v_starts := array(select '\m' || array_to_string(array(
                      select case rtrim(part, '.')
                               when 'st' then '(?:st|saint)'
                               when 'ste' then '(?:ste|sainte)'
                               when 'saint' then '(?:saint|st\M)'
                               when 'sainte' then '(?:sainte|ste\M)'
                               else regexp_replace(part, '([]^$.*+?(){}|[\\])', '\\\1', 'g') end
                        from unnest(string_to_array(w, '-')) with ordinality p(part, place) order by place), '-')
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
