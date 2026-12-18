-- ═══════════════════════════════════════════════════════════════════════════
-- 1291 · LE NOM D'UNE LIGNE SANS LA MESURE ABRÉGÉE
--
-- Trouvé par verif-banc le 18/12 (tour 4, T4-7) : jow écrit « 1 cuil. à café Piment doux », « 1/4 gou. Ail » ; à
-- confirmer, la ligne de courses s'appelait « Cuil. à café Piment doux ». `private.cuisiner_nom_d_une_ligne` (1112)
-- ne lisait ni le point de « cuil. », ni « c-a-soupe », ni les abréviations de jow (« tran. », « gou. », « bou. »,
-- « pinc. »), ni « flûte », « branche », « botte », « dose », « briquette », et faisait « Garni » d'« 1 bouquet garni » :
-- ses mesures reprennent désormais celles de `domain/recipes/ingredient_line.py` (`_MEASURE`, `_NAMED_WITH_A_UNIT`),
-- que la lecture d'une recette retire déjà.
--
-- La quantité de la ligne ne change pas : « 1 cuil. à café » se compte avec le poids que la recette en donne, puis se
-- range au pas d'achat de la liste (50 g), comme pour une épice reconnue.
--
-- Le corps de 1112, seules les mesures changent.
--
-- NUMÉRO : tranche 1290-1299 ; aucune migration plus haute ne touche la fonction.
-- VERROUS : aucun (une fonction remplacée) ; ses droits ne changent pas (à personne).
-- COMPATIBLE avec l'appli en ligne : même signature ; seuls des noms de lignes à confirmer changent.
-- RETOUR ARRIÈRE : rejouer la fonction de 1112.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_nom_d_une_ligne(p_raw text, p_with_unit boolean) returns text
language sql immutable parallel safe set search_path = '' as $$
  with written as (
    select btrim(regexp_replace(p_raw, '\s+', ' ', 'g')) as text
  ),
  named as (
    select w.text,
           btrim(regexp_replace(regexp_replace(ltrim(regexp_replace(regexp_replace(regexp_replace(regexp_replace(
             w.text,
             '^([0-9]+ [0-9]+/[0-9]+|[0-9]+ ?[½⅓⅔¼¾⅛]|[0-9]+/[0-9]+|[½⅓⅔¼¾⅛]'
             '|[0-9]+([.,][0-9]+)? ?(à|-) ?[0-9]+([.,][0-9]+)?|[0-9]+([.,][0-9]+)?) ?'
             || case when p_with_unit then '' else
             '((g|gr|gramm?es?|kg|kilos?|kilogramm?es?|mg|ml|cl|dl|l|litres?|centilitres?|millilitres?'
             '|c[.-]? ?[àa][.-]? ?(s|c|soupe|caf[ée])\.?|cuill?([eè]?re?s?)?\.?( ?[àa] (soupe|caf[ée]))?|c[àa]?[sc]'
             '|pinc[ée]es?|poign[ée]es?|verres?|fl[ûu]tes?|bols?|tasses?|sachets?|gousses?|brins?|branches?'
             '|bouquets?(?! garnis?)|bottes?|feuilles?|filets?|traits?|noix|noisettes?|tranches?|rondelles?|louches?|doses?'
             '|briquettes?|(tran|gou|bou|pinc)\.'
             '|pots?|bo[îi]tes?|conserves?|paquets?|bouteilles?|bocal|bocaux)(?=[ ,;]|$)[,;]?)?' end || ' *', '', 'i'),
             '\([^()]*\)', '', 'g'),
             '\([^()]*\)', '', 'g'),
             '[()]', '', 'g')),
             '^(de |du |des |d[''’] ?)', '', 'i'),
             ' *[,;].*$', '')) as name
      from written w
  ),
  spaced as (
    select n.text, btrim(regexp_replace(n.name, ' {2,}', ' ', 'g')) as name from named n
  )
  select left(coalesce(nullif(upper(left(s.name, 1)) || substr(s.name, 2), ''), nullif(s.text, ''),
                       'Ingrédient à confirmer'), 80)
    from spaced s
$$;
