-- ═══════════════════════════════════════════════════════════════════════════
-- 0941 · LA RECHERCHE CHERCHE EN DÉBUT DE MOT (issue #1476)
--
-- Trouvé par verif-monde-recettes le 16/12 : « oeufs » rangeait « Boeuf bourguignon » et « Burrito bœuf & cheddar »
-- en tête, avant « Nouilles sautées aux œufs ». Un mot cherché se trouvait n'importe où dans un mot (`strpos`), et
-- son singulier (0940) n'était ancré qu'en fin de mot : « oeuf » trouvait « boeuf », et comptait comme un mot du
-- titre pour l'ordre. Un mot se cherche désormais en début de mot (`\m`) : « choco », la recherche partie à une
-- pause de la frappe, trouve encore « chocolat » ; son singulier, en mot entier.
--
-- La fonction change en place, passage par passage, comme en 0960 : une passe qui ne reconnaît pas son passage,
-- ou le trouve deux fois, lève.
--
-- NUMÉRO : tranche 0940-0949, avant 0960 qui change aussi la fonction. Les passages de l'une et de l'autre ne se
--   recoupent pas : sur une pile neuve (0940, 0941, 0960) comme sur l'essai (0960 puis 0941), la fonction est la
--   même.
-- VERROUS : aucun (une fonction remplacée) ; ses droits ne changent pas.
-- COMPATIBLE avec l'appli en ligne : la même fonction (mêmes paramètres, mêmes colonnes rendues).
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_recettes` de 0940 (avec ses `revoke` et `grant`), puis 0960.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  -- Chaque ligne : le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    [$p$  v_singulars text[];$p$,
     $p$  v_starts text[];
  v_singulars text[];$p$],
    [$p$  /* « oeufs » trouve « 1 oeuf, battu » : le mot sans son s ou son x final, en fin de mot (« pois » ne trouve pas
     « poivre »). Les caractères des motifs sont échappés : le mot cherché n'est pas un motif. */
  v_singulars := array(select case when char_length(w) > 3 and w ~ '[sx]$'
                                   then regexp_replace(left(w, -1), '([]^$.*+?(){}|[\\])', '\\\1', 'g') || '\M' end
                         from unnest(v_words) w);$p$,
     $p$  /* Un mot se cherche en début de mot : « oeuf » ne trouve pas « boeuf », « choco » trouve « chocolat ».
     « oeufs » trouve aussi « 1 oeuf, battu » : le mot sans son s ou son x final, en mot entier (« pois » ne trouve
     pas « poivre »). Les caractères des motifs sont échappés : le mot cherché n'est pas un motif. */
  v_starts := array(select '\m' || regexp_replace(w, '([]^$.*+?(){}|[\\])', '\\\1', 'g')
                      from unnest(v_words) with ordinality t(w, ordinal) order by ordinal);
  v_singulars := array(select case when char_length(w) > 3 and w ~ '[sx]$'
                                   then '\m' || regexp_replace(left(w, -1), '([]^$.*+?(){}|[\\])', '\\\1', 'g')
                                        || '\M' end
                         from unnest(v_words) with ordinality t(w, ordinal) order by ordinal);$p$],
    [$p$           (select count(*) from unnest(v_words, v_singulars) t(w, singular)
             where strpos(r.comparable_title, w) > 0 or r.comparable_title ~ singular)$p$,
     $p$           (select count(*) from unnest(v_starts, v_singulars) t(word_start, singular)
             where r.comparable_title ~ word_start or r.comparable_title ~ singular)$p$],
    [$p$       and not exists (select 1 from unnest(v_words, v_singulars) t(w, singular)
                        where strpos(r.comparable_title, w) = 0 and strpos(r.comparable_ingredients, w) = 0
                          and not coalesce(r.comparable_title ~ singular or r.comparable_ingredients ~ singular,
                                           false))$p$,
     $p$       and not exists (select 1 from unnest(v_starts, v_singulars) t(word_start, singular)
                        where not coalesce(r.comparable_title ~ word_start or r.comparable_ingredients ~ word_start
                                           or r.comparable_title ~ singular or r.comparable_ingredients ~ singular,
                                           false))$p$]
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
