-- ═══════════════════════════════════════════════════════════════════════════
-- 1292 · LA TUILE SEMAINE DIT MON PLAT, À ÉGALITÉ
--
-- Trouvé par verif-banc le 18/12 (tour 4, T4-37) : ce soir, Sam a la soupe potimarron, Léa la brioche perdue ; la
-- tuile Semaine de Sam disait « Ce soir : brioche perdue ». `private.etat_monde_semaine` (0459) retient à un repas
-- ce que le plus de membres font ; à égalité, un plat, puis « Resto », puis « pas là » (amendement de 0459), puis le
-- libellé, sans regarder la personne qui lit. Avant le libellé, son repas passe désormais en premier.
--
-- La fonction change en place, comme en 1240 : une passe qui ne reconnaît pas son passage, ou le trouve deux fois,
-- lève.
--
-- NUMÉRO : tranche 1290-1299 ; aucune migration au-dessus de 0459 ne remplace la fonction.
-- VERROUS : aucun (une fonction remplacée) ; ses droits ne changent pas.
-- COMPATIBLE avec l'appli en ligne : mêmes paramètres, même forme rendue.
-- RETOUR ARRIÈRE : rejouer ce bloc en échangeant, dans chaque ligne, le passage d'avant et son remplaçant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  -- Chaque ligne : le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    [$p$select private.moment_du_repas(r.day, r.meal) as moment, r.day,$p$,
     $p$select r.person_id, private.moment_du_repas(r.day, r.meal) as moment, r.day,$p$],
    [$p$min(label) as label, count(*) as people$p$,
     $p$min(label) as label, count(*) as people, bool_or(person_id = p_person) as mine$p$],
    [$p$array['portion', 'other', 'away'], kind), label, cle$p$,
     $p$array['portion', 'other', 'away'], kind), mine desc, label, cle$p$]
  ];
  v_fonction constant regprocedure :=
    'private.etat_monde_semaine(uuid, uuid, timestamptz, date, text)'::regprocedure;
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
