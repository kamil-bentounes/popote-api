-- ═══════════════════════════════════════════════════════════════════════════
-- 0893 · UNE CONSERVE VA À L'ÉPICERIE
--        (vérification finale, verif-parcours : « Maïs doux, appertisé, égoutté » aux fruits et légumes, puis au frigo)
--
-- `private.cuisiner_rayon` (0372) rangeait un aliment par son sous-groupe CIQUAL avant de lire son nom : le maïs,
-- le thon ou les pêches en boîte allaient au rayon frais de leur famille. Le rangement suit le rayon (0374, 0381,
-- 0780 : fruits et légumes, boucherie et frais vont au frigo), la boîte finissait donc au frigo.
--
-- Un nom « appertisé » va désormais à l'épicerie : sucrée pour les fruits et les desserts lactés (crème dessert,
-- gâteau de riz), salée pour le reste. La semi-conserve (anchois, œufs de poisson) se vend et se garde au frais :
-- elle ne change pas, ni « Crème dessert, rayon frais ou appertisée », la moyenne des deux. Le surgelé passe
-- toujours en premier.
--
-- Le rayon se calcule à la lecture (`coalesce(l.aisle, private.cuisiner_rayon(…))`) : une ligne à venir change de
-- rayon sans rattrapage ; un rayon choisi par le foyer, gardé sur la ligne, prime toujours.
--
-- NUMÉRO : tranche 0890-0899.
-- COMPATIBLE avec l'appli en ligne : même signature, même ensemble de rayons.
-- RETOUR ARRIÈRE : remettre le corps de 0372.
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
    when p_group = 'eaux et autres boissons' then 'drinks'
    else 'other'
  end
$$;

revoke all on function private.cuisiner_rayon(text, text, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
