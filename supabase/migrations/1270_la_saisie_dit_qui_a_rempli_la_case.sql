-- ═══════════════════════════════════════════════════════════════════════════
-- 1270 · UNE SAISIE DIT QUI A REMPLI LA CASE
-- (vérification finale, verif-banc tour 4, T4-43 : Léa rattrape les repas de Sam pendant que Sam répond lui-même à
-- la carte ; le refus de Léa disait « Vendredi 11 soir vient de changer. », sans dire que c'était Sam)
--
-- `meal_slot.set_by` dit qui a rempli la case (0271), et l'écran nomme l'autre membre quand la case a changé sous
-- ses yeux (spec Semaine et Frigo § 5.2). Seuls les changements du plan l'écrivaient (`change_un_repas`,
-- `pose_un_placement`…) : noter un repas, pour soi ou pour l'autre, laissait l'auteur d'avant, ou rien.
--
-- Désormais, la saisie l'écrit aussi :
--  - `private.ecrit_un_repas` (« Noter », et « Oui, mangé » du rattrapage) : celui qui note (`p_by`), à chaque case
--    qu'elle crée ou passe à « mangé », repas comme reste de la journée ;
--  - `public.rattrape_un_repas` (« Rien ») : celui qui répond (`v_me`). « Je ne sais plus » ne remplit pas la case :
--    son auteur ne change pas.
--
-- Les fonctions changent en place, comme en 0990 : un passage pas reconnu, ou trouvé deux fois, lève.
--
-- NUMÉRO : au-dessus de 1241, la plus haute sur main ; tranche 1270-1279 (règle des tranches du 17/12).
-- DROITS : `create or replace` garde ceux des fonctions ; ceux de `private.ecrit_un_repas` sont redits.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes réponses ; seul `set_by` des cases notées change.
-- RETOUR ARRIÈRE : le même bloc, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  -- Chaque ligne : la fonction, le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     $a$        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at)
        values (v_household, p_for, p_day, p_meal, 'mange', v_eaten_at)
$a$,
     $r$        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at, set_by)
        values (v_household, p_for, p_day, p_meal, 'mange', v_eaten_at, p_by)
$r$],
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     $a$        update public.meal_slot set state = 'mange', eaten_at = v_eaten_at where id = v_slot_id;
$a$,
     $r$        update public.meal_slot set state = 'mange', eaten_at = v_eaten_at, set_by = p_by where id = v_slot_id;
$r$],
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     $a$        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at, portion_id)
        values (v_household, p_for, p_day, p_meal, 'mange', v_eaten_at, v_portion)
$a$,
     $r$        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at, portion_id, set_by)
        values (v_household, p_for, p_day, p_meal, 'mange', v_eaten_at, v_portion, p_by)
$r$],
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     $a$           set state = 'mange', eaten_at = v_eaten_at, portion_id = v_portion
$a$,
     $r$           set state = 'mange', eaten_at = v_eaten_at, portion_id = v_portion, set_by = p_by
$r$],
    ['public.rattrape_un_repas(uuid, uuid, date, text, integer, text, text)',
     $a$        insert into public.meal_slot (household_id, user_profile_id, day, meal, state)
        values (v_household, p_person, p_day, v_meal, 'saute')
$a$,
     $r$        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, set_by)
        values (v_household, p_person, p_day, v_meal, 'saute', v_me)
$r$],
    ['public.rattrape_un_repas(uuid, uuid, date, text, integer, text, text)',
     $a$        update public.meal_slot set state = 'saute', portion_id = null where id = v_slot.id;
$a$,
     $r$        update public.meal_slot set state = 'saute', portion_id = null, set_by = v_me where id = v_slot.id;
$r$]
  ];
  v_fonction regprocedure;
  v_corps text;
  v_avant text;
begin
  foreach v_fonction in array array['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
                                    'public.rattrape_un_repas(uuid, uuid, date, text, integer, text, text)']::regprocedure[]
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

revoke all on function private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
