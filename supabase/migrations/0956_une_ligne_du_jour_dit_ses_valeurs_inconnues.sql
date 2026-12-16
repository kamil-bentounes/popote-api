-- ═══════════════════════════════════════════════════════════════════════════
-- 0956 · UNE LIGNE DU JOUR DIT QUE LES VALEURS DE SA PART SONT INCONNUES
--        (verif-monde-semaine : « Poêlée express 0 kcal · 0 g de protéines » dans le détail d'un jour, sans
--        rien dire, pour une part d'une recette sans valeurs)
--
-- 0891 a donné `values_unknown` à la part et à la fiche du plat ; le détail d'un jour (`public.jour_detail`,
-- 0880) rendait encore ses zéros comme des valeurs. Chaque ligne le dit désormais : la part mangée du repas
-- d'après elle, une part mangée en plus d'après la part de sa ligne de saisie, toute autre ligne faux. Les
-- gestes sur une ligne (0457, 0790) relisent la ligne dans `jour_detail` : ils le rendent aussi.
--
-- La fonction change en place, passage par passage, comme en 0891 : une passe qui ne reconnaît pas son
-- passage, ou le trouve deux fois, lève.
--
-- NUMÉRO : tranche 0950-0959.
-- COMPATIBLE avec l'appli en ligne : un champ de plus dans chaque ligne de `GET /days/{day}`, que le schéma de
--   la réponse annonce dans la même livraison ; même signature.
-- RETOUR ARRIÈRE : le même bloc, colonnes inversées.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  v_fonction constant regprocedure := 'public.jour_detail(uuid, date)';
  -- Chaque ligne : le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    [$p$'estimated', p.values_estimated,$p$,
     $p$'estimated', p.values_estimated, 'values_unknown', p.values_unknown,$p$],
    [$p$'estimated', coalesce(l.estimated, false), 'entry_id', l.entry_id,$p$,
     $p$'estimated', coalesce(l.estimated, false), 'values_unknown', coalesce(lp.values_unknown, false),
               'entry_id', l.entry_id,$p$],
    [$p$left join public.meal_entry_line l on l.extra_id = x.id$p$,
     $p$left join public.meal_entry_line l on l.extra_id = x.id
        left join public.portion lp on lp.id = l.portion_id$p$]
  ];
  v_corps text := pg_get_functiondef(v_fonction);
  v_avant text;
begin
  for i in 1 .. array_length(v_remplacements, 1) loop
    v_avant := v_remplacements[i][1];
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception '% : le passage % n''a pas été reconnu', v_fonction, i;
    end if;
    v_corps := replace(v_corps, v_avant, v_remplacements[i][2]);
  end loop;
  execute v_corps;
end $migration$;
