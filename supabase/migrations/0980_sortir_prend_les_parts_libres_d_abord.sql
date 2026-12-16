-- ═══════════════════════════════════════════════════════════════════════════
-- 0980 · « SORTIR » PREND LES PARTS LIBRES DU CONGÉLATEUR AVANT CELLES QUI VIDERAIENT UN REPAS
-- (spec Semaine § 9 ; vu à la vérification du monde Semaine, tour 2)
--
-- 0954 fait passer, à date égale, une part libre avant une part prévue pour « Jeter », « Congeler » et « Il y en a
-- moins », qui vident le repas d'une part prévue. « Sortir » le fait aussi (la part sortie doit être mangée avant le
-- repas qui la prévoyait) mais n'y était pas : 49 parts de chili congelées le même jour, dont 7 prévues, « Sortir
-- 2 parts » prenait les deux plus petits identifiants, deux prévues, et vidait les deux repas de dimanche.
--
-- La fonction change en place, comme en 0954 : un passage pas reconnu, ou trouvé deux fois, lève.
--
-- COMPATIBLE : mêmes champs, même signature ; seul l'ordre des parts que « Sortir » choisit change. L'appli en ligne
-- ne l'appelle pas.
--
-- RETOUR ARRIÈRE : le même bloc, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  v_fonction constant regprocedure := 'public.selection_de_parts(uuid, text, integer)';
  v_avant constant text := $p$case when p_gesture in ('discard', 'freeze', 'remove') then planned_on is not null end,$p$;
  v_apres constant text :=
    $p$case when p_gesture in ('discard', 'freeze', 'take_out', 'remove') then planned_on is not null end,$p$;
  v_corps text := pg_get_functiondef(v_fonction);
begin
  if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
    raise exception '% : le passage n''a pas été reconnu', v_fonction;
  end if;
  execute replace(v_corps, v_avant, v_apres);
end $migration$;
