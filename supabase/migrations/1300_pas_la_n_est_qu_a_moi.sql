-- ═══════════════════════════════════════════════════════════════════════════
-- 1300 · « PAS LÀ » ET « RESTO » NE SONT QU'À LA PERSONNE QUI LES A DITS
--
-- Trouvé par la vérification du monde Semaine le 18/12 (tour 8) : demain midi, Sam seul est « pas là », Léa n'a rien
-- de prévu ; la tuile Semaine de Léa disait « Demain : poulet basquaise, puis pas là ». `private.etat_monde_semaine`
-- (0459, puis 1292) retient à un repas ce que le plus de membres font, « pas là » et « Resto » compris : seul à un
-- repas, celui d'un autre devenait le mien. Un plat reste celui du foyer ; « pas là » et un repas « autre chose »
-- (« Resto ») ne comptent plus que pour la personne qui les a dits. Un repas où l'autre seul n'est pas là ne fait
-- plus un repas de ma tuile : elle passe au suivant.
--
-- La fonction change en place, comme en 1292 : une passe qui ne reconnaît pas son passage, ou le trouve deux fois,
-- lève.
--
-- NUMÉRO : tranche 1300-1309 ; 1292, au-dessous, est la dernière à remplacer la fonction.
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
    [$p$where r.state in ('planned', 'away')$p$,
     $p$where r.state in ('planned', 'away') and (r.plan_kind = 'portion' or r.person_id = p_person)$p$]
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
