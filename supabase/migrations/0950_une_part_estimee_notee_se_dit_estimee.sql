-- ═══════════════════════════════════════════════════════════════════════════
-- 0950 · UNE PART AUX VALEURS ESTIMÉES, NOTÉE, SE DIT ESTIMÉE
--        (verif-monde-semaine : Léa note « Lasagnes », un plat acheté aux valeurs estimées, par « Qu'as-tu
--        mangé ? » ; la ligne dit « Noté. » au lieu de « Estimé. »)
--
-- `public.aujourdhui_etat` (0752) disait la dernière saisie estimée d'après ses seules lignes `meal_entry_line`.
-- Un plat du stock ou le plat prévu ne pose pas de ligne : la saisie porte la part mangée (`meal_entry.portion_id`),
-- dont `values_estimated` dit si ses valeurs sont estimées. La part mangée en plus (`chosen_portion`) le disait déjà
-- par sa ligne, et le détail du jour par la part (0880). La saisie est estimée si une ligne ou sa part l'est.
--
-- La fonction change en place, comme en 0891 : une passe qui ne reconnaît pas son passage, ou le trouve deux fois,
-- lève.
--
-- NUMÉRO : tranche 0950-0959.
-- COMPATIBLE avec l'appli en ligne : même signature, même clé `last_entry.estimated` ; elle dit vrai plus souvent.
-- RETOUR ARRIÈRE : le même bloc, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  v_avant constant text :=
    $p$exists (select 1 from public.meal_entry_line l where l.entry_id = e.id and l.estimated) as estimated$p$;
  v_apres constant text :=
    $p$(exists (select 1 from public.meal_entry_line l where l.entry_id = e.id and l.estimated)
              or exists (select 1 from public.portion p where p.id = e.portion_id and p.values_estimated)) as estimated$p$;
  v_corps text := pg_get_functiondef('public.aujourdhui_etat(date, text)'::regprocedure);
begin
  if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
    raise exception 'public.aujourdhui_etat : le passage de la dernière saisie n''a pas été reconnu';
  end if;
  execute replace(v_corps, v_avant, v_apres);
end $migration$;
