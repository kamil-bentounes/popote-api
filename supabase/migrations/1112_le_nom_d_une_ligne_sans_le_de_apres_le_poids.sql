-- ═══════════════════════════════════════════════════════════════════════════
-- 1112 · LE NOM D'UNE LIGNE SANS LE « DE » QUI SUIT LE POIDS DU CONTENANT
--
-- Trouvé par verif-monde-cuisine le 17/12 : « 1 boîte (400 g) de tomates concassées », à confirmer, faisait la ligne
-- « De tomates concassées » sur la liste de courses. `private.cuisiner_nom_d_une_ligne` (0981) ôtait le « de » de
-- tête avant les parenthèses : après « 1 boîte », le texte commençait par « (400 g) », le « de » restait. Les
-- parenthèses partent désormais avant lui (« 2 pots (125 g) d'yaourt » → « Yaourt »).
--
-- Le corps de 0981, seul l'ordre des remplacements change.
--
-- NUMÉRO : tranche 1110-1119 ; aucune migration plus haute ne touche la fonction.
-- VERROUS : aucun (une fonction remplacée) ; ses droits ne changent pas (à personne).
-- COMPATIBLE avec l'appli en ligne : même signature ; seuls des noms de lignes à confirmer changent.
-- RETOUR ARRIÈRE : rejouer la fonction de 0981.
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
             '|c\.? ?[àa]\.? ?(s|c|soupe|caf[ée])\.?|cuill?[eè]?re?s?( [àa] (soupe|caf[ée]))?|c[àa][sc]'
             '|pinc[ée]es?|poign[ée]es?|verres?|bols?|tasses?|sachets?|gousses?|brins?|bouquets?|feuilles?'
             '|filets?|traits?|noix|noisettes?|tranches?|rondelles?|louches?|pots?|bo[îi]tes?|conserves?'
             '|paquets?|bouteilles?|bocal|bocaux)(?=[ ,;]|$)[,;]?)?' end || ' *', '', 'i'),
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
