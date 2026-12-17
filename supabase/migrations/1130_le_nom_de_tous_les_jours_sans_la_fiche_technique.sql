-- ═══════════════════════════════════════════════════════════════════════════
-- 1130 · LE NOM DE TOUS LES JOURS SANS LA FICHE TECHNIQUE
--        (vérification finale, verif-monde-cuisine tour 4 : menu de 40 parts, la liste et le placard disaient
--        « Chocolat noir à moins de 70% de cacao », « Tahin ou Purée de sésame », « Farine de blé tendre ou
--        froment », « Sucre blanc », « Huile d'olive vierge extra »)
--
-- `private.cuisiner_nom_d_un_aliment` (corps de 0900, passage de 0981) est reprise entière. Elle ôte en plus :
-- - le taux de cacao qui finit le nom, comme celui de matière grasse (« à moins de 70% de cacao », « à 70% cacao
--   minimum ») ;
-- - l'autre nom après « ou » quand le premier tient en un mot et que l'autre est un nom à majuscule suivi de son
--   complément (« Tahin ou Purée de sésame », « Tapioca ou Perles du Japon ») : c'est un synonyme. Le complément
--   commun qui le suit reste (« Taboulé ou Salade de couscous au poulet » → « Taboulé au poulet »). Un autre nom
--   suivi d'un qualificatif (« Crêpe ou Galette complète ») ne dit peut-être pas le même aliment : il reste ;
-- - des mots de la table que le magasin ne dit pas, à côté de ceux de 0981 : « vierge extra », « de blé tendre ou
--   froment » (la farine de tous les jours), « blanc » du sucre.
-- Mesuré sur le référentiel : 21 aliments changent de nom court (15 noms). Deux aliments d'un même nom court sur la
-- liste gardent toujours leur nom entier (0751). Les lignes déjà rangées au placard gardent le nom écrit au cochage.
--
-- NUMÉRO : tranche 1130-1139 (au-dessus de 0981, qui retouche la fonction ; règle du superviseur du 16/12 17:10).
-- DROITS : inchangés (`create or replace` garde ceux de 0751 et l'exécution par `authenticated` de 0898).
-- COMPATIBLE avec l'appli en ligne : même signature ; des noms plus courts sur la liste, au placard et dans « Avec ce
--   qui reste ».
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_nom_d_un_aliment` de 0900 (`create or replace`), puis le passage de
--   0981 qui la concerne.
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
  bought as (
    select string_agg(' ' || btrim(part.said), '' order by part.rank) as said
      from unbracketed u,
           unnest(string_to_array(u.name, ',')) with ordinality as part (said, rank)
     where part.rank > 1 and btrim(part.said) ~* '^(surgel[ée]e?s?|bio|label rouge)$'
  )
  select coalesce(nullif(btrim(regexp_replace(regexp_replace(p.name,
           '\m([BbCc]?)oe(u[fr]s?)\M', '\1œ\2', 'g'), '\mOe(u[fr]s?)\M', 'Œ\1', 'g')), ''), p_name)
         || coalesce(b.said, '')
    from plain p, bought b
$$;
