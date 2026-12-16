-- ═══════════════════════════════════════════════════════════════════════════
-- 0989 · LE PLAT DU STOCK PREND EN DERNIER UNE PART PRÉVUE AILLEURS ; ANNULER LUI REND SES REPAS ENCORE LIBRES
-- (décision n° 27 : D14, D21 ; spec Semaine et Frigo § 10 ; verif-parcours : Léa rattrape son mercredi midi par
-- « Je le dis », Popote au repos, raccourci « Riz sauté chili » ; sa seule part est sortie pour jeudi midi : 409
-- `part_plus_disponible` à chaque « Réessayer »)
--
-- Les raccourcis du rattrapage sont les plats du frigo, parts prévues comprises. `ecrit_un_repas` ne prenait pour un
-- plat du stock (`stock_dish`) aucune part qu'une autre case prévue porte : le plat offert était refusé tant que sa
-- seule part restait prévue ailleurs. D14 laisse pourtant manger toute part bonne du foyer, même prévue pour l'autre
-- ou pour un autre jour, et D21 dit ce que perd le repas qui la portait.
--
--  1. Un plat du stock prend une part prévue ailleurs **en dernier recours** : une part libre passe d'abord, même
--     dressée pour l'autre ou en attente de son devenir. Le repas qui la portait la perd ; l'autre membre en est averti
--     (`private.prend_la_part_des_autres`, comme pour une part choisie).
--  2. La saisie garde les repas que sa part a quittés, et l'avis laissé (`meal_entry.portion_meals`, même forme que
--     `private.repas_quittes`). Une part prévue deux fois, mangée par « Mangé », y est aussi.
--  3. `public.annule_une_saisie` verrouille ces repas avec celui de la saisie (l'ordre de 0953) ; une fois la part
--     rendue, `private.rend_les_repas_quittes` lui rend chaque repas encore libre, efface l'avis, et dit les autres
--     dans `lost_meals`. `public.retire_une_ligne`, qui annule la saisie quand on retire sa part, les verrouille de même.
--
-- Chaque fonction est reprise de sa définition en place, ses passages remplacés, chacun reconnu une fois (0709).
--
-- NUMÉRO : au-dessus de 0953, qui a retouché ces trois fonctions (une migration qui reprend une fonction passe après
--   la dernière qui l'a retouchée) ; tranche 0980-0989.
-- DROITS : ceux des fonctions redéfinies sont redits.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes statuts, mêmes champs de réponse ; une saisie écrite
--   avant 0989 n'a pas de repas notés : sa part revient libre, comme avant.
-- RETOUR ARRIÈRE : remettre les passages d'avant (inverser les remplacements ci-dessous) ;
--   `alter table public.meal_entry drop column portion_meals`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.meal_entry add column portion_meals jsonb not null default '[]';
comment on column public.meal_entry.portion_meals is
  'Les repas prévus que la part du repas (portion_id) a quittés à la saisie : [{portion_id, person_id, day, meal, '
  'notice_id}], meal tel que la base le nomme, notice_id l''avis laissé à l''autre membre (nul pour soi-même ou hors '
  'du midi et du soir).';

do $migration$
declare
  -- Chaque ligne : la fonction, le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    -- private.ecrit_un_repas
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     $a$        -- après le jour du repas n'y était pas. La part dressée pour l'autre se prend en dernier, comme au placement et
        -- dans les plats offerts (`plats_pour_un_repas`).
$a$,
     $r$        -- après le jour du repas n'y était pas. La part dressée pour l'autre se prend en dernier, comme au placement et
        -- dans les plats offerts (`plats_pour_un_repas`). Celle qu'un autre repas prévu porte se prend en tout dernier
        -- recours : ce repas la perd (D14, D21).
$r$],
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     $a$           and not coalesce(p.cooked_on > p_day, false)
           and not exists (select 1 from public.meal_slot s
                            where s.portion_id = p.id and s.state = 'prevu' and s.id is distinct from v_slot_id)
         -- Une part qui attend la réponse d'un autre membre se prend, mais en dernier (D20).
         order by p.due_on > v_today desc,
$a$,
     $r$           and not coalesce(p.cooked_on > p_day, false)
         -- Une part qui attend la réponse d'un autre membre se prend, mais en dernier (D20).
         order by p.due_on > v_today desc,
                  exists (select 1 from public.meal_slot s
                           where s.portion_id = p.id and s.state = 'prevu' and s.id is distinct from v_slot_id),
$r$],
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     $a$      if v_portion is not null then
        v_lost := private.prend_la_part_des_autres(v_portion, p_for, v_slot_id, v_now);
      end if;
$a$,
     $r$      if v_portion is not null then
        select coalesce(jsonb_agg(jsonb_build_object('portion_id', v_portion, 'person_id', s.user_profile_id,
                                                     'day', s.day, 'meal', s.meal)
                                  order by s.day, s.meal, s.user_profile_id), '[]')
          into v_meals
          from public.meal_slot s
         where s.portion_id = v_portion and s.state = 'prevu' and s.id is distinct from v_slot_id;
        v_lost := private.prend_la_part_des_autres(v_portion, p_for, v_slot_id, v_now);
        -- L'avis que l'autre membre vient d'en recevoir : un au plus par repas, posé à cet instant.
        update public.meal_entry e
           set portion_meals = (select coalesce(jsonb_agg(m || jsonb_build_object('notice_id', n.id)), '[]')
                                  from jsonb_array_elements(v_meals) m
                                  join public.portion p on p.id = v_portion
                                  left join public.portion_taken_notice n
                                    on n.household_id = v_household and n.owner_id = (m ->> 'person_id')::uuid
                                   and n.taken_by = p_for and n.dish_id = p.dish_id and n.day = (m ->> 'day')::date
                                   and n.meal = m ->> 'meal' and n.created_at = v_now)
         where e.id = p_entry;
      end if;
$r$],
    -- public.annule_une_saisie
    ['public.annule_une_saisie(uuid, integer, date, text)',
     $a$  v_meals := private.repas_quittes(p_entry);
$a$,
     $r$  v_meals := private.repas_quittes(p_entry) || v_entry.portion_meals;
$r$],
    ['public.annule_une_saisie(uuid, integer, date, text)',
     $a$        update public.meal_slot
           set state = coalesce(v_entry.prev_state, 'prevu'),
               portion_id = case when v_restored then v_entry.prev_portion_id end
         where id = v_slot.id
        returning * into v_slot;
      else
$a$,
     $r$        update public.meal_slot
           set state = coalesce(v_entry.prev_state, 'prevu'),
               portion_id = case when v_restored then v_entry.prev_portion_id end
         where id = v_slot.id
        returning * into v_slot;
        -- Rendue, la part du repas reprend ceux qu'elle avait quittés, s'ils sont encore libres.
        v_lost := v_lost || private.rend_les_repas_quittes(v_household, v_entry.portion_meals, auth.uid());
      else
$r$],
    -- public.retire_une_ligne
    ['public.retire_une_ligne(uuid, integer, date, text)',
     $a$  perform private.verrouille_la_saisie(v_entry, private.repas_quittes(v_entry.id));
$a$,
     $r$  perform private.verrouille_la_saisie(v_entry, private.repas_quittes(v_entry.id) || v_entry.portion_meals);
$r$]
  ];
  v_fonction text;
  v_corps text;
  v_avant text;
begin
  foreach v_fonction in array array['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
                                    'public.annule_une_saisie(uuid, integer, date, text)',
                                    'public.retire_une_ligne(uuid, integer, date, text)'] loop
    v_corps := pg_get_functiondef(v_fonction::regprocedure);
    for i in 1 .. array_length(v_remplacements, 1) loop
      continue when v_remplacements[i][1] <> v_fonction;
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
revoke all on function public.annule_une_saisie(uuid, int, date, text), public.retire_une_ligne(uuid, int, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.annule_une_saisie(uuid, int, date, text), public.retire_une_ligne(uuid, int, date, text)
  to authenticated;
