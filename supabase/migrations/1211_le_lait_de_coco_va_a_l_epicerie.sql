-- ═══════════════════════════════════════════════════════════════════════════
-- 1211 · LE LAIT DE COCO VA À L'ÉPICERIE
--        (vérification finale, verif-parcours tour 8 : « Lait de coco 30 cl » seul au rayon « Boissons », après
--        l'épicerie salée ; coché, il entrait d'ailleurs au placard)
--
-- CIQUAL range « Lait de coco ou Crème de coco » parmi les boissons sans alcool, et `private.cuisiner_rayon` (0970)
-- mène ce groupe aux boissons. Le lait et la crème de coco se vendent à l'épicerie, près des conserves et du riz :
-- un aliment des boissons qui commence par « lait de coco » ou « crème de coco » va désormais à l'épicerie salée.
-- La boisson et l'eau de coco restent aux boissons. Le reste de la fonction est celui de 0970, inchangé.
--
-- Le rayon se calcule à la lecture (`coalesce(l.aisle, private.cuisiner_rayon(…))`) : les lignes à venir changent de
-- rayon sans rattrapage ; un rayon choisi par le foyer, gardé sur la ligne, prime toujours.
--
-- NUMÉRO : tranche 1210-1219 (au-dessus de 0970, qui redéfinit `cuisiner_rayon` en dernier).
-- DROITS : inchangés (`create or replace` garde ceux de 0372 et 0376 : aucun rôle ne peut l'appeler).
-- VERROUS : aucun (lecture seule).
-- COMPATIBLE avec l'appli en ligne : même signature, même ensemble de rayons.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_rayon` de 0970.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_rayon(p_name text, p_group text, p_subgroup text) returns text
language sql immutable set search_path = '' as $$
  select case
    when p_name ilike '%surgel%' or p_group = 'glaces et sorbets' then 'frozen'
    when p_name ilike '%appertis%' and p_name not ilike '%rayon frais%' then
      case when p_subgroup = 'fruits' or p_group = 'produits laitiers et assimilés' then 'dry_sweet'
           else 'dry_savory' end
    when p_group is null and p_name ~* '^(farine|fécule|amidon|flocon)' then 'dry_savory'
    when p_group is null and p_name ~* '^(pâte|feuille de brick|khatfa)' then 'chilled'
    when p_subgroup = 'herbes' and p_name ilike '%séch%' then 'dry_savory'
    when p_subgroup in ('fruits', 'légumes', 'pommes de terre et autres tubercules', 'herbes') then 'produce'
    when p_subgroup in ('viandes crues', 'poissons crus', 'mollusques et crustacés crus') then 'butcher_fish'
    when p_subgroup in ('légumineuses', 'fruits à coque et graines oléagineuses') then 'dry_savory'
    when p_group in ('viandes, œufs, poissons et assimilés', 'produits laitiers et assimilés',
                     'entrées et plats composés')
      or p_subgroup in ('beurres', 'margarines') then 'chilled'
    when p_group in ('produits céréaliers', 'aides culinaires et ingrédients divers', 'matières grasses')
      then 'dry_savory'
    when p_group = 'produits sucrés' then 'dry_sweet'
    when p_group = 'eaux et autres boissons' and p_name ~* '^(lait|crème) de coco' then 'dry_savory'
    when p_group = 'eaux et autres boissons' then 'drinks'
    else 'other'
  end
$$;
