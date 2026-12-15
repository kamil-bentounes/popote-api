-- ═══════════════════════════════════════════════════════════════════════════
-- 0709 · LE RESTE DE LA JOURNÉE SE NOTE (plan Semaine et Frigo, A-8 ; spec § 6, « + Ajouter » sous chaque bloc)
--
-- Le détail d'un jour (0456) montre trois blocs : midi, soir, et le reste de la journée (`rest`, les cases
-- `petit_dejeuner` et `collation`). Ce dernier se lisait sans pouvoir s'écrire : l'API accepte désormais `meal: "rest"`,
-- rangé en `collation`.
--  - `private.ecrit_un_repas` : le reste ne prend que des aliments et des lignes libres (un plat, une part ou un devenir
--    en font une cible impossible, comme avant pour « En manger une ») ; chaque saisie s'y ajoute (`addition`), dans
--    une case mangée à 16 h (l'heure de la collation de l'ancienne appli) ou maintenant si 16 h n'est pas passée. Une
--    case que l'ancienne appli y a laissée sautée ou prévue vide devient mangée ; prévue avec un plat, elle n'est pas à
--    cette saisie (`repas_change`). La saisie garde l'état d'avant (`prev_state`, `slot_created`).
--  - `public.annule_une_saisie` : la saisie qui avait fait manger la case la rend, une fois vide, à cet état d'avant
--    (supprimée si elle l'avait posée).
--  - Les deux rendent `meal: "rest"` pour une saisie de `collation` (`private.repas_de_l_api`, que d'autres lecteurs
--    suivent pour le midi et le soir seuls, ne change pas).
--  - `private.moment_du_repas` donne 16 h à la `collation` (nulle jusqu'ici ; `private.repas_effectifs` ne rend que le
--    midi et le soir : la tuile Semaine n'en voit rien).
--  - `public.ia_valide_le_bloc` (0708) note un récapitulatif du reste de la journée (`target.meal = 'rest'`).
--
-- Chaque fonction est reprise de sa définition en place, ses passages remplacés, chacun reconnu une fois.
--
-- DROITS : ceux des fonctions redéfinies sont redits.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; elle n'envoie jamais `collation` (sa route refuse `rest`), et
-- le midi et le soir s'écrivent et s'annulent comme avant.
-- RETOUR ARRIÈRE : remettre `private.ecrit_un_repas` de 0671, `public.annule_une_saisie` de 0454,
--   `private.moment_du_repas` de 0286 et `public.ia_valide_le_bloc` de 0708 ; les saisies du reste déjà écrites
--   restent lisibles dans le jour, mais ne s'annulent plus en rendant leur case.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.moment_du_repas(p_day date, p_meal text)
returns timestamptz
language sql immutable parallel safe set search_path = pg_catalog as $$
  select (p_day + case p_meal when 'dejeuner' then time '12:00' when 'diner' then time '19:00'
                              when 'collation' then time '16:00' end)
         at time zone 'Europe/Paris'
$$;

do $migration$
declare
  v_remplacements constant text[][] := array[
    -- private.ecrit_un_repas
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     'not coalesce(p_meal in (''dejeuner'', ''diner''), false)',
     E'not (coalesce(p_meal in (''dejeuner'', ''diner''), false)\n'
     || E'              -- Le reste de la journée (A-8) ne prend que des aliments et des lignes libres.\n'
     || E'              or (p_meal = ''collation'' and p_part_fate is null and not p_replaces_planned\n'
     || E'                  and not exists (select 1 from jsonb_array_elements(v_lines) l\n'
     || E'                                   where l ->> ''type'' not in (''food'', ''free''))))'],
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     E'    if v_noted then\n      if v_dish is not null then\n',
     E'    if p_meal = ''collation'' then\n'
     || E'      -- Le reste de la journée (A-8) : chaque saisie s''y ajoute, dans une case mangée. Celle que l''ancienne appli a\n'
     || E'      -- laissée sautée ou prévue vide le devient ; prévue avec un plat, elle n''est pas à cette saisie.\n'
     || E'      v_eaten_at := least(private.moment_du_repas(p_day, p_meal), v_now);\n'
     || E'      v_slot_created := v_slot_id is null;\n'
     || E'      if v_slot_created then\n'
     || E'        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at)\n'
     || E'        values (v_household, p_for, p_day, p_meal, ''mange'', v_eaten_at)\n'
     || E'        on conflict on constraint meal_slot_unique do nothing\n'
     || E'        returning id into v_slot_id;\n'
     || E'        if v_slot_id is null then\n'
     || E'          raise exception ''repas_change'' using errcode = ''PR001'';\n'
     || E'        end if;\n'
     || E'      elsif v_slot_state <> ''mange'' then\n'
     || E'        if v_slot_portion is not null\n'
     || E'           or exists (select 1 from public.meal_extra x where x.meal_slot_id = v_slot_id and x.planifie) then\n'
     || E'          raise exception ''repas_change'' using errcode = ''PR001'';\n'
     || E'        end if;\n'
     || E'        update public.meal_slot set state = ''mange'', eaten_at = v_eaten_at where id = v_slot_id;\n'
     || E'      end if;\n'
     || E'      -- L''état d''avant, que l''annulation rend quand la case n''a plus rien.\n'
     || E'      update public.meal_entry\n'
     || E'         set prev_state = v_slot_state, slot_created = v_slot_created, finalisee = true\n'
     || E'       where id = p_entry;\n'
     || E'    elsif v_noted then\n      if v_dish is not null then\n'],
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     '''meal'', private.repas_de_l_api(v_existing.meal))',
     E'''meal'', case v_existing.meal when ''collation'' then ''rest''\n'
     || '                                                      else private.repas_de_l_api(v_existing.meal) end)'],
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     '''day'', p_day, ''meal'', private.repas_de_l_api(p_meal))',
     E'''day'', p_day, ''meal'', case p_meal when ''collation'' then ''rest''\n'
     || '                                                               else private.repas_de_l_api(p_meal) end)'],
    -- public.annule_une_saisie
    ['public.annule_une_saisie(uuid, int, date, text)',
     E'      if v_entry.slot_created and v_slot.state = ''prevu''',
     E'      -- A-8 : la case du reste de la journée que cette saisie avait fait manger revient, vide, à son état d''avant ;\n'
     || E'      -- posée par elle, elle s''en va.\n'
     || E'      if v_entry.meal = ''collation'' and v_slot.state = ''mange''\n'
     || E'         and (v_entry.slot_created or v_entry.prev_state <> ''mange'')\n'
     || E'         and not exists (select 1 from public.meal_extra x where x.meal_slot_id = v_slot.id) then\n'
     || E'        if v_entry.slot_created then\n'
     || E'          delete from public.meal_slot where id = v_slot.id;\n'
     || E'        else\n'
     || E'          update public.meal_slot set state = v_entry.prev_state, eaten_at = null where id = v_slot.id;\n'
     || E'        end if;\n'
     || E'      end if;\n'
     || E'      if v_entry.slot_created and v_slot.state = ''prevu'''],
    ['public.annule_une_saisie(uuid, int, date, text)',
     '''meal'', private.repas_de_l_api(v_entry.meal)',
     E'''meal'', case v_entry.meal when ''collation'' then ''rest''\n'
     || '                                                       else private.repas_de_l_api(v_entry.meal) end'],
    -- public.ia_valide_le_bloc
    ['public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text)',
     'when ''lunch'' then ''dejeuner'' when ''dinner'' then ''diner'' end',
     'when ''lunch'' then ''dejeuner'' when ''dinner'' then ''diner'' when ''rest'' then ''collation'' end']
  ];
  v_fonction text;
  v_corps text;
  v_avant text;
begin
  foreach v_fonction in array array['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
                                    'public.annule_une_saisie(uuid, int, date, text)',
                                    'public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text)'] loop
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

revoke all on function private.moment_du_repas(date, text),
  private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.annule_une_saisie(uuid, int, date, text),
  public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.annule_une_saisie(uuid, int, date, text),
  public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text) to authenticated;
