-- ═══════════════════════════════════════════════════════════════════════════
-- 0894 · UN ALIMENT DIT SON NOM DE TOUS LES JOURS
--        (vérification finale, verif-monde-cuisine : « Avec ce qui reste : Oignon, cru », « Oeuf », « Levure
--        chimique ou Poudre à lever », « Beurre à 82% MG » sur la liste)
--
-- 1. `private.cuisiner_nom_d_un_aliment` (0751), le nom d'une ligne de la liste et de ce qu'elle range au placard,
--    s'arrêtait à la première virgule. Il retire désormais aussi, dans cet ordre :
--    - les parenthèses, avant de couper : « Crêpe ou Galette complète (oeuf, jambon, fromage) » ;
--    - la coupe se fait à « , » suivi d'une espace, pour ne pas couper « 1,2% » en deux ;
--    - le taux qui finit le nom (« à 82% MG », « environ 15% MG », « à 50-63% MG », « T55 ») ;
--    - l'autre nom qui suit « ou », quand il en est un : deux noms d'un mot (« Citron ou Lime ») ou, après un nom
--      de deux mots au moins, un nom à majuscule (« Levure chimique ou Poudre à lever »). Une alternative qui ne
--      change qu'un mot (« Riz thaï ou basmati », « Farine de blé tendre ou froment ») reste : elle ne dit pas
--      un seul aliment, ou pas sans perdre le mot qui le distingue ;
--    - « oe » s'écrit « œ » dans œuf, bœuf et cœur, et pas ailleurs (« Moelle »).
--    Mesuré sur le référentiel : 538 noms courts changent. Deux aliments d'un même nom court sur la liste gardent
--    toujours leur nom entier (0751).
-- 2. `public.cuisiner_entrees_du_menu` (0723) rend `everyday_name` pour chaque aliment : l'API en tire la
--    raison « Avec ce qui reste », où le nom entier se lisait. `name` reste le nom entier, que la lecture des
--    envies et le type de plat comparent.
--
-- NUMÉRO : tranche 0890-0899.
-- DROITS : inchangés (`create or replace` les garde).
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; une clé de plus dans les entrées du menu, que l'API
--   d'avant ignore ; des noms plus courts sur la liste, ce que 0751 a déjà fait.
-- RETOUR ARRIÈRE : remettre le corps de `private.cuisiner_nom_d_un_aliment` de 0751, et le même bloc qu'en 2,
--   remplacements inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_nom_d_un_aliment(p_name text) returns text
language sql immutable parallel safe set search_path = '' as $$
  with head as (
    select regexp_replace(
             btrim(split_part(regexp_replace(regexp_replace(p_name, '\s*\([^()]*\)', '', 'g'),
                                             '\s*\([^()]*\)', '', 'g'), ', ', 1)),
             '\s+((à|environ)\s+)?[0-9]+([.,][0-9]+)?([-–][0-9]+([.,][0-9]+)?|\s*à\s*[0-9]+([.,][0-9]+)?)?\s*%\s*'
             '(MG|de MG|de matière grasse)$|\s+T[0-9]+$',
             '') as name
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
  )
  select coalesce(nullif(btrim(regexp_replace(regexp_replace(c.name,
           '\m([BbCc]?)oe(u[fr]s?)\M', '\1œ\2', 'g'), '\mOe(u[fr]s?)\M', 'Œ\1', 'g')), ''), p_name)
    from chosen c
$$;

do $migration$
declare
  v_fonction constant regprocedure := 'public.cuisiner_entrees_du_menu(uuid)';
  v_avant constant text := $p$'name', f.name, 'contains', to_jsonb(a.contains)$p$;
  v_corps text := pg_get_functiondef(v_fonction);
begin
  if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
    raise exception '% : le passage des aliments n''a pas été reconnu', v_fonction;
  end if;
  execute replace(v_corps, v_avant,
    $p$'name', f.name, 'everyday_name', private.cuisiner_nom_d_un_aliment(f.name), 'contains', to_jsonb(a.contains)$p$);
end $migration$;
