-- ═══════════════════════════════════════════════════════════════════════════
-- 0936 · LE NOM DU FOYER GARDE LES EMOJIS COMPOSÉS (défaut verif-monde-foyer, tour 4)
--
-- « La cantine 👩‍🍳 » était refusé : 👩‍🍳, 👨‍👩‍👧 ou 🏳️‍🌈 sont des emojis liés par U+200D (le liant sans chasse),
-- que la classe des invisibles de 0303 compte avec U+200B à U+200F. Hors d'un emoji, ce liant reste un invisible
-- qui coupe un mot sans se voir : il n'est admis qu'entre deux emojis, après un emoji, son sélecteur U+FE0F ou
-- sa couleur de peau (U+1F3FB à U+1F3FF, dans le plan des emojis), et avant un emoji. Un emoji, ici : les
-- symboles U+2190 à U+2BFF (❄, ♀, ❤, ➡) et le plan U+1F000 à U+1FAFF ; jamais une lettre.
-- La règle est la même dans `household_name.py` (`shown_text.EMOJI_JOINER`) ; un test d'intégration aligne les
-- deux. Le nom d'un article de la liste de courses (0834) garde la classe stricte.
--
-- DROITS : inchangés.
-- COMPATIBLE avec l'appli en ligne : le domaine admet plus qu'avant, tout nom déjà gardé reste valide.
-- RETOUR ARRIÈRE (après avoir effacé les noms qui portent U+200D) :
--   alter domain public.nom_de_foyer drop constraint nom_de_foyer_forme;
--   alter domain public.nom_de_foyer add constraint nom_de_foyer_forme check (
--     char_length(value) between 1 and 40
--     and value = btrim(value)
--     and value !~ '[\u0001-\u001f\u007f-\u009f\u00ad\u061c\u2060\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]'
--     and value !~* '(https?:|www\.|://)');
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

alter domain public.nom_de_foyer drop constraint nom_de_foyer_forme;

alter domain public.nom_de_foyer add constraint nom_de_foyer_forme check (
  char_length(value) between 1 and 40
  and value = btrim(value)
  and regexp_replace(
        value, '(?<=[\u2190-\u2bff\ufe0f\U0001F000-\U0001FAFF])\u200d(?=[\u2190-\u2bff\U0001F000-\U0001FAFF])', '', 'g')
      !~ '[\u0001-\u001f\u007f-\u009f\u00ad\u061c\u2060\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]'
  and value !~* '(https?:|www\.|://)');
