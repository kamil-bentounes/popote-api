-- ═══════════════════════════════════════════════════════════════════════════
-- 1140 · LE VOISIN CUIT SE DIT CUIT
--        (vérification finale, verif-parcours tour 7 : « Pas trouvé › Remplacer » de lentilles vertes sèches disait
--        « Pas de lentille verte ? Lentille verte, 800 g : ça marche pareil. », puis la ligne « Lentille verte 800 g »)
--
-- La table des voisins (0622) échange aussi le sec ou le cru et le cuit, à leur rendement de cuisson : lentilles,
-- riz, pâtes. Le nom de tous les jours (`private.cuisiner_nom_d_un_aliment`) ne gardait que les mots que la table
-- échange à poids égal (0884) : les deux états d'une famille portaient le même nom, et la ligne remplacée par
-- 800 g de lentilles cuites se lisait comme 800 g de lentilles sèches, quatre fois le besoin.
-- Le corps de 1130 est repris entier ; il garde en plus le « cuit » d'un état de cuisson, accordé comme le
-- référentiel l'écrit : « Lentille verte, bouillie/cuite à l'eau » → « Lentille verte cuite », « Riz blanc, cuit, non
-- salé » → « Riz blanc cuit », « Pâtes sèches standard, cuites » → « Pâtes sèches cuites ». Le sec garde son nom.
-- Le « cuit » accordé à un autre nom (« Lapin, viande cuite ») et le « pré-cuit » ne sont pas repris.
-- Mesuré sur le référentiel : 390 aliments changent de nom court (273 noms), tous cuits ; aucun autre ne change.
-- Le rayon ne change pas : les lentilles cuites en boîte sont à l'épicerie salée, comme les conserves (0893). Les
-- lignes déjà rangées au placard gardent le nom écrit au cochage.
--
-- NUMÉRO : tranche 1140-1149 (au-dessus de 1130, qui retouche la fonction ; règle du superviseur du 16/12 17:10).
-- DROITS : inchangés (`create or replace` garde ceux de 0751 et l'exécution par `authenticated` de 0898).
-- COMPATIBLE avec l'appli en ligne : même signature ; un aliment cuit dit « cuit » sur la liste, au placard, dans
--   « Remplacer » et sur la fiche d'une recette.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_nom_d_un_aliment` de 1130 (`create or replace`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_nom_d_un_aliment(p_name text) returns text
language sql immutable parallel safe set search_path = '' as $$
  with unbracketed as (
    select regexp_replace(regexp_replace(p_name, '\s*\([^()]*\)', '', 'g'), '\s*\([^()]*\)', '', 'g') as name
  ),
  head as (
    select regexp_replace(
             btrim(split_part(u.name, ', ', 1)),
             '\s+((à|environ)\s+)?[0-9]+([.,][0-9]+)?([-–][0-9]+([.,][0-9]+)?|\s*à\s*[0-9]+([.,][0-9]+)?)?\s*%\s*'
             '(MG|de MG|de matière grasse)$|\s+T[0-9]+$'
             '|\s+à\s+(moins de\s+)?[0-9]+\s*%\s*(de\s+)?cacao(\s+minimum)?$',
             '') as name
      from unbracketed u
  ),
  alternative as (
    select h.name, m.parts[1] as first, split_part(m.parts[2], ' ou ', 1) as other
      from head h
      left join lateral regexp_match(h.name, '^(.*?) ou (.*)$') as m (parts) on true
  ),
  chosen as (
    select case when a.first is not null
                 and ((strpos(a.first, ' ') = 0 and strpos(a.other, ' ') = 0)
                      or (strpos(a.first, ' ') > 0 and left(a.other, 1) <> lower(left(a.other, 1))))
                then a.first
                when a.first is not null and strpos(a.first, ' ') = 0
                 and a.other ~ '^[[:upper:]]\S* (de|du|des|d'')[ [:alpha:]]'
                then a.first || coalesce(substring(a.other from '\s(?:au|aux|à)\s.*$'), '')
                else a.name end as name
      from alternative a
  ),
  -- Des mots de la table que le magasin ne dit pas.
  plain as (
    select regexp_replace(regexp_replace(regexp_replace(regexp_replace(c.name,
             '\s+(standard|vierge extra)$', ''),
             '\s+de blé tendre ou froment\M', ''),
             '^Crème de lait$', 'Crème'),
             '^Sucre blanc$', 'Sucre') as name
      from chosen c
  ),
  -- Ce qui se dit en l'achetant : le mot entier (« surgelé », « bio », « label rouge »), ou le « cuit » qui ouvre
  -- l'état de cuisson (« cuite au four », « bouillie/cuite à l'eau » → « cuite »). « Précuit », « pré-cuite » sont
  -- d'autres états ; « viande cuite » s'accorde à un autre nom que celui de l'aliment.
  bought as (
    select string_agg(' ' || kept.said, '' order by part.rank) as said
      from unbracketed u,
           unnest(string_to_array(u.name, ',')) with ordinality as part (said, rank)
           cross join lateral (
             select coalesce((regexp_match(btrim(part.said), '^(surgel[ée]e?s?|bio|label rouge)$', 'i'))[1],
                             (regexp_match(btrim(part.said), '^(?:[^\s/]+/)?(cuite?s?)\M', 'i'))[1]) as said
           ) kept
     where part.rank > 1 and kept.said is not null
  )
  select coalesce(nullif(btrim(regexp_replace(regexp_replace(p.name,
           '\m([BbCc]?)oe(u[fr]s?)\M', '\1œ\2', 'g'), '\mOe(u[fr]s?)\M', 'Œ\1', 'g')), ''), p_name)
         || coalesce(b.said, '')
    from plain p, bought b
$$;
