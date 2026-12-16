-- ═══════════════════════════════════════════════════════════════════════════
-- 0954 · LA CARTE D'UN PLAT DIT L'URGENCE DE SES PARTS BONNES ; LES PARTS CHOISIES NE VIDENT PAS UN REPAS POUR RIEN
-- (spec Semaine § 8, § 9 ; vu à la vérification du monde Semaine)
--
-- La carte d'un plat (`private.lieux_du_frigo`, 0452) compte ses parts bonnes (« 2 parts ») et ses parts à jeter à
-- part (« 1 à jeter ») ; son mot d'urgence était celui de la part la plus pressée, à jeter comprise : « 2 parts ·
-- à jeter · 1 à jeter » faisait croire les deux parts à jeter. Le mot est désormais celui de la plus pressée des
-- parts bonnes (« 2 parts · encore 4 jours · 1 à jeter ») ; « à jeter » seulement quand toutes le sont.
--
-- Les parts qu'un geste prend par défaut (`public.selection_de_parts`, 0276) se départagent mieux :
--  - « En manger » : deux parts prévues sur des repas qui finissent au même moment, celle du repas de l'appelant
--    d'abord (il mange la sienne, plutôt que de vider le repas de l'autre) ;
--  - « Jeter », « Congeler », « Il y en a moins » vident le repas d'une part prévue (§ 9) : à date égale, une part
--    libre passe avant une part prévue.
--
-- Les deux fonctions changent en place, passage par passage, comme en 0876 : une passe qui ne reconnaît pas son
-- passage, ou le trouve deux fois, lève.
--
-- COMPATIBLE : mêmes champs, mêmes signatures ; seuls l'ordre des parts choisies et le mot d'une carte qui a des parts
-- à jeter changent. L'appli en ligne n'appelle aucune des deux.
--
-- RETOUR ARRIÈRE : le même bloc, colonnes inversées.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  -- Chaque ligne : la fonction, le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    ['private.lieux_du_frigo(uuid, timestamptz)',
     $p$order by v.due_on, v.id))[1],$p$,
     $p$order by v.a_jeter, v.due_on, v.id))[1],$p$],
    ['public.selection_de_parts(uuid, text, integer)',
     $p$                        case when p_gesture = 'eat' then planned_until end desc,
                        due_on, portion_id) as rang$p$,
     $p$                        case when p_gesture = 'eat' then planned_until end desc,
                        case when p_gesture = 'eat' then (planned_on ->> 'person_id')::uuid is distinct from v_person end,
                        due_on,
                        case when p_gesture in ('discard', 'freeze', 'remove') then planned_on is not null end,
                        portion_id) as rang$p$]
  ];
  v_fonction regprocedure;
  v_corps text;
  v_avant text;
begin
  foreach v_fonction in array
    array['private.lieux_du_frigo(uuid, timestamptz)', 'public.selection_de_parts(uuid, text, integer)']::regprocedure[]
  loop
    v_corps := pg_get_functiondef(v_fonction);
    for i in 1 .. array_length(v_remplacements, 1) loop
      continue when v_remplacements[i][1]::regprocedure <> v_fonction;
      v_avant := v_remplacements[i][2];
      if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
        raise exception '% : le passage % n''a pas été reconnu', v_fonction, i;
      end if;
      v_corps := replace(v_corps, v_avant, v_remplacements[i][3]);
    end loop;
    execute v_corps;
  end loop;
end $migration$;
