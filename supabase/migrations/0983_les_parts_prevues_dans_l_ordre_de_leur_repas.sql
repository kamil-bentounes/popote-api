-- ═══════════════════════════════════════════════════════════════════════════
-- 0983 · À DATE ÉGALE, LES PARTS PRÉVUES SE LISENT DANS L'ORDRE DE LEUR REPAS ; LES GESTES QUI VIDENT UN REPAS
--        PRENNENT CELLE DU REPAS LE PLUS LOINTAIN
-- (spec Semaine et Frigo § 9 ; vu à la vérification du monde Semaine, tour 3)
--
-- Quatre parts de ratatouille, toutes à manger avant le 19, prévues ce soir, demain soir et deux fois samedi midi :
--  - la fiche du plat (`public.plat_detail`) les départageait par identifiant : « prévue ce soir », « prévue samedi
--    midi », « prévue demain soir »… L'ordre changeait d'un plat à l'autre. À date égale, les parts libres viennent
--    d'abord (celles que les gestes prennent d'abord, 0954, 0980), puis les prévues dans l'ordre de leur repas ;
--  - « Jeter », « Congeler », « Il y en a moins » et « Sortir » vident le repas de la part prévue qu'ils prennent
--    (§ 9). Après les parts libres, ils prenaient le plus petit identifiant : « Congeler 2 » vidait le repas de ce
--    soir. Ils prennent désormais la part du repas le plus lointain d'abord, comme « En manger », ce qui laisse le
--    temps de prévoir autre chose et garde le repas qu'on va manger.
--
-- Les deux fonctions changent en place, comme en 0954 et 0980 : un passage pas reconnu, ou trouvé deux fois, lève.
--
-- NUMÉRO : tranche 0980-0989 ; 0989 ne touche ni l'une ni l'autre.
-- COMPATIBLE : mêmes champs, mêmes signatures ; seul l'ordre des parts change.
-- RETOUR ARRIÈRE : le même bloc, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  -- Chaque ligne : la fonction, le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    ['public.plat_detail(uuid)',
     $p$order by d.due_on, d.portion_id)$p$,
     $p$order by d.due_on, d.planned_until nulls first, d.portion_id)$p$],
    ['public.selection_de_parts(uuid, text, integer)',
     $p$case when p_gesture in ('discard', 'freeze', 'take_out', 'remove') then planned_on is not null end,$p$,
     $p$case when p_gesture in ('discard', 'freeze', 'take_out', 'remove') then planned_on is not null end,
                        case when p_gesture in ('discard', 'freeze', 'take_out', 'remove') then planned_until end desc,$p$]
  ];
  v_fonction regprocedure;
  v_corps text;
  v_avant text;
begin
  for i in 1 .. array_length(v_remplacements, 1) loop
    v_fonction := v_remplacements[i][1]::regprocedure;
    v_corps := pg_get_functiondef(v_fonction);
    v_avant := v_remplacements[i][2];
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception '% : le passage n''a pas été reconnu', v_fonction;
    end if;
    execute replace(v_corps, v_avant, v_remplacements[i][3]);
  end loop;
end $migration$;
