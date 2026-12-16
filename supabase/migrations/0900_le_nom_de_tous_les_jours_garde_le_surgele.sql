-- ═══════════════════════════════════════════════════════════════════════════
-- 0900 · LE NOM DE TOUS LES JOURS GARDE LE SURGELÉ
--        (main rouge : `tests/db/courses-pas-trouve.test.ts`, cinq tests de « Remplacer » et des voisins)
--
-- `private.cuisiner_nom_d_un_aliment` a deux corps écrits en parallèle :
-- - 0884 garde ce qui se dit en l'achetant et que la table des voisins échange à poids égal : « surgelé » (et ses
--   accords), « bio », « label rouge » (« Oignon, surgelé, cru » → « Oignon surgelé »). La ligne remplacée change
--   donc de nom, comme le veut la spec (§ 9.4) ;
-- - 0894, parti du corps de 0751, retire les parenthèses, le taux final et l'autre nom après « ou », et écrit œ.
--   En le remplaçant, il a perdu le « surgelé » de 0884 : « Épinard, surgelé, cru » redevenait « Épinard », comme
--   l'épinard frais qu'il remplace.
-- Le corps ci-dessous est celui de 0894, suivi des mots que 0884 garde, lus comme lui entre deux virgules, dans le
-- nom sans ses parenthèses : « Oeuf, cru, bio » → « Œuf bio ».
--
-- NUMÉRO : tranche 0900-0909.
-- DROITS : inchangés (`create or replace` garde ceux de 0751 : la fonction à personne).
-- COMPATIBLE avec l'appli en ligne : même signature ; un nom de liste plus long pour un aliment surgelé, bio ou label
--   rouge, comme après 0884.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_nom_d_un_aliment` de 0894 (`create or replace`).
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
             '(MG|de MG|de matière grasse)$|\s+T[0-9]+$',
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
                then a.first else a.name end as name
      from alternative a
  ),
  bought as (
    select string_agg(' ' || btrim(part.said), '' order by part.rank) as said
      from unbracketed u,
           unnest(string_to_array(u.name, ',')) with ordinality as part (said, rank)
     where part.rank > 1 and btrim(part.said) ~* '^(surgel[ée]e?s?|bio|label rouge)$'
  )
  select coalesce(nullif(btrim(regexp_replace(regexp_replace(c.name,
           '\m([BbCc]?)oe(u[fr]s?)\M', '\1œ\2', 'g'), '\mOe(u[fr]s?)\M', 'Œ\1', 'g')), ''), p_name)
         || coalesce(b.said, '')
    from chosen c, bought b
$$;
