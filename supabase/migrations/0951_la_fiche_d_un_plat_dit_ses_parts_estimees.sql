-- ═══════════════════════════════════════════════════════════════════════════
-- 0951 · LA FICHE D'UN PLAT DIT SES PARTS AUX VALEURS ESTIMÉES
--        (verif-monde-semaine : « Qu'as-tu mangé ? » récapitule des lasagnes achetées aux valeurs estimées
--        sans « environ » ni « estimé »)
--
-- La feuille « Qu'as-tu mangé ? » récapitule le plat choisi avec les valeurs de sa part, lues dans
-- `public.plat_detail` (0276, 0876, 0891). La part sait si ses valeurs sont estimées (`values_estimated`, 0270) ;
-- la fiche le rend désormais pour chaque part, à côté de `values_unknown`.
--
-- La fonction change en place, comme en 0891 : une passe qui ne reconnaît pas son passage, ou le trouve deux fois,
-- lève.
--
-- NUMÉRO : tranche 0950-0959.
-- COMPATIBLE avec l'appli en ligne : un champ de plus dans `GET /dishes/{id}`, que le schéma de la réponse annonce
--   dans la même livraison.
-- RETOUR ARRIÈRE : le même bloc, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  v_avant constant text := $p$'values_unknown', c.values_unknown)$p$;
  v_apres constant text := $p$'values_unknown', c.values_unknown, 'values_estimated', c.values_estimated)$p$;
  v_corps text := pg_get_functiondef('public.plat_detail(uuid)'::regprocedure);
begin
  if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
    raise exception 'public.plat_detail : le passage des valeurs d''une part n''a pas été reconnu';
  end if;
  execute replace(v_corps, v_avant, v_apres);
end $migration$;
