-- ═══════════════════════════════════════════════════════════════════════════
-- 0407 · « IL ME MANQUE UN INGRÉDIENT » (plan Cuisiner, voie session, S11c ; spec § 11.2 « Un souci », § 9.4)
--
--  - `public.cook_gesture.kind` admet `missing`, `replace`, `without` et `drop_recipe`.
--  - `public.cuisiner_signale_un_manque(p_session, p_key, p_step, p_food, p_choice, p_replacement)` : en
--    cuisine, sur une étape gardée dont une recette demande l'aliment (ou le remplaçant qu'elle a noté) :
--      · sans choix, ce qu'on peut faire : le voisin sûr de « Pas trouvé » (0379), qui respecte les allergies
--        du foyer, et sa quantité ; continuer sans, si l'aliment est mineur dans chaque recette qui le compte ;
--        retirer ses recettes, si aucune de leurs étapes n'est commencée. Rien n'est écrit, sauf quand il n'y a
--        rien de tout cela : le manque est noté et la cuisine continue ;
--      · `replace` : chaque recette de la session note le voisin proposé, autant que l'aliment demandé ;
--        reprendre l'aliment d'origine oublie le remplacement ;
--      · `without` : la session ne demande plus l'aliment (`cook_need_override`) ;
--      · `drop_recipe` : ses recettes quittent le menu comme « Retirer une recette » (0400) en cuisine, et le
--        plan est recalculé.
--    Rejouable avec sa clé comme « Fait ».
--
-- Choix pris seuls, écrits :
--  - L'étape où le manque est dit n'est pas commencée si elle n'est qu'en main : on ne la mène pas sans
--    l'ingrédient. Finie ou au minuteur, elle l'est.
--  - Le choix vaut pour toute la session, comme « Pas trouvé » : chaque recette gardée qui demande l'aliment,
--    même hors de l'étape, est remplacée, faite sans ou retirée (`recipe_ids` les nomme).
--  - Remplacer et faire sans ne touchent pas au plan : ni époque avancée, ni recalcul.
--  - La fiche de rangement du placard (C7) ne lit pas encore les remplacements ni les « sans » : voie C.
--
-- VERROUS (A4) : la ligne de la session, puis toutes ses étapes par `step_id`, comme « Raté ».
--
-- COMPATIBLE avec l'appli en ligne : une contrainte élargie et une fonction neuve.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_signale_un_manque(uuid, uuid, text, uuid, text, uuid);` ;
--   puis, une fois retirés les gestes neufs (`delete from public.cook_gesture where kind in ('missing',
--   'replace', 'without', 'drop_recipe')`), rendre à la contrainte `cook_gesture_kind_check` sa liste
--   `('done', 'out', 'plus5', 'skip', 'pause', 'redo', 'drop')`. Les remplacements, les « sans » et les recettes
--   retirées restent.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.cook_gesture drop constraint cook_gesture_kind_check;
alter table public.cook_gesture add constraint cook_gesture_kind_check
  check (kind in ('done', 'out', 'plus5', 'skip', 'pause', 'redo', 'drop',
                  'missing', 'replace', 'without', 'drop_recipe')) not valid;
alter table public.cook_gesture validate constraint cook_gesture_kind_check;

create function public.cuisiner_signale_un_manque(p_session uuid, p_key uuid, p_step text, p_food uuid,
                                                  p_choice text, p_replacement uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_kind constant text := coalesce(p_choice, 'missing');
  v_target constant text := concat_ws(' ', p_step, p_food, p_replacement);
  v_state text;
  v_step public.cook_step_state;
  v_recipes uuid[];
  v_replacement jsonb;
  v_can_continue_without boolean;
  v_can_drop_recipe boolean;
  v_outcome text;
  v_finished jsonb;
  v_result jsonb;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_key is null or p_step is null or p_food is null
     or p_choice not in ('replace', 'without', 'drop_recipe')
     or coalesce(p_choice = 'replace', false) <> (p_replacement is not null) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  v_result := private.cuisiner_geste_rejoue(p_session, p_key, v_person, v_kind, v_target);
  if v_result is not null then
    return v_result;
  end if;
  if v_state <> 'cooking' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  select * into v_step from public.cook_step_state st where st.session_id = p_session and st.step_id = p_step;
  if not found or v_step.state = 'dropped'
     or not exists (select 1 from public.cook_session_recipe r
                     where r.session_id = p_session and r.dropped_at is null
                       and r.recipe_id = any (v_step.recipe_ids)) then
    return jsonb_build_object('status', 'plan_perime');
  end if;

  -- Les recettes gardées qui demandent l'aliment : écrit dans la recette et pas remplacé, ou noté en remplaçant.
  select array_agg(r.recipe_id order by r.position) into v_recipes
    from public.cook_session_recipe r
   where r.session_id = p_session and r.dropped_at is null
     and (exists (select 1 from public.recipe_ingredient i
                   where i.recipe_id = r.recipe_id and i.food_id = p_food
                     and not exists (select 1 from public.cook_substitution c
                                      where c.session_id = p_session and c.recipe_id = r.recipe_id
                                        and c.from_food_id = p_food))
          or exists (select 1 from public.cook_substitution c
                      where c.session_id = p_session and c.recipe_id = r.recipe_id and c.to_food_id = p_food));
  if not coalesce(v_recipes && v_step.recipe_ids, false) then
    return jsonb_build_object('status', 'ingredient_hors_etape');
  end if;

  select jsonb_build_object(
           'food_id', candidate.food_id, 'name', candidate.name,
           'quantities', (select jsonb_agg(jsonb_build_object('amount', q.amount, 'unit', q.unit)
                                           order by array_position(array['g', 'cl', 'piece'], q.unit))
                            from (select t.unit, sum(t.amount) as amount
                                    from private.cuisiner_a_remplacer(v_household, p_food, array[p_session]) t
                                   group by t.unit) q))
    into v_replacement
    from private.cuisiner_remplacants(v_household, p_food, array[p_session]) candidate
   order by candidate.preference, candidate.food_id
   limit 1;
  -- Un ingrédient sans quantité n'est pas un besoin : rien ne le compte.
  v_can_continue_without := not exists (
    select 1 from private.cuisiner_a_remplacer(v_household, p_food, array[p_session]) t
     where not private.cuisiner_ingredient_mineur(t.recipe_id, t.from_food_id));
  v_can_drop_recipe := not exists (
    select 1 from public.cook_step_state st
     where st.session_id = p_session and st.recipe_ids && v_recipes
       and (st.state = 'done'
            or (st.step_id <> p_step
                and st.step_id in (select c.step_id from private.cuisiner_cartes_en_cours(p_session, v_now) c))
            or exists (select 1 from public.cook_timer t
                        where t.session_id = p_session and t.step_id = st.step_id and t.state = 'running')));

  if p_choice is null then
    if v_replacement is not null or v_can_continue_without or v_can_drop_recipe then
      v_outcome := 'options';
    else
      v_outcome := 'noted';
    end if;
  elsif p_choice = 'replace' then
    if not exists (select 1 from private.cuisiner_remplacants(v_household, p_food, array[p_session]) candidate
                    where candidate.food_id = p_replacement) then
      return jsonb_build_object('status', 'remplacant_refuse');
    end if;
    with target as (
      select * from private.cuisiner_a_remplacer(v_household, p_food, array[p_session])
    ),
    restored as (
      delete from public.cook_substitution c
       using target t
       where t.from_food_id = p_replacement
         and c.session_id = t.session_id and c.recipe_id = t.recipe_id and c.from_food_id = t.from_food_id
    )
    insert into public.cook_substitution (session_id, recipe_id, from_food_id, to_food_id, to_amount, to_unit)
    select t.session_id, t.recipe_id, t.from_food_id, p_replacement, t.amount, t.unit
      from target t
     where t.from_food_id <> p_replacement
    on conflict (session_id, recipe_id, from_food_id)
    do update set to_food_id = excluded.to_food_id, to_amount = excluded.to_amount, to_unit = excluded.to_unit;
    v_outcome := 'replaced';
  elsif p_choice = 'without' then
    if not v_can_continue_without then
      return jsonb_build_object('status', 'ingredient_majeur');
    end if;
    insert into public.cook_need_override (session_id, food_id, mode)
    values (p_session, p_food, 'without')
    on conflict (session_id, food_id) do update set mode = 'without';
    v_outcome := 'without';
  else
    if not v_can_drop_recipe then
      return jsonb_build_object('status', 'recette_commencee');
    end if;
    perform private.cuisiner_laisse_tomber(p_session, v_recipes, v_now);
    perform private.cuisiner_demarre_les_minuteurs(p_session, v_now, v_person);
    update public.cook_session s set inputs_epoch = s.inputs_epoch + 1 where s.id = p_session;
    if exists (select 1 from public.cook_session_recipe r where r.session_id = p_session and r.dropped_at is null)
    then
      v_finished := private.cuisiner_finit_la_cuisson(p_session, v_now);
    else
      v_finished := private.cuisiner_clot_la_cuisine(p_session, v_now, v_now, '{}');
    end if;
    perform private.cuisiner_met_en_file_un_recalcul(p_session, 'retiree');
    v_outcome := 'recipe_dropped';
  end if;

  v_result := jsonb_build_object(
    'status', 'ok',
    'outcome', v_outcome,
    'step_id', p_step,
    'food_id', p_food,
    'replacement', v_replacement,
    'allergies_known', private.allergies_connues(v_household),
    'can_continue_without', v_can_continue_without,
    'can_drop_recipe', v_can_drop_recipe,
    'recipe_ids', to_jsonb(v_recipes),
    'state', (select s.state from public.cook_session s where s.id = p_session),
    'finished', v_finished);
  if v_outcome <> 'options' then
    update public.cook_session s
       set last_gesture_at = v_now,
           last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
     where s.id = p_session;
    insert into public.cook_gesture (session_id, key, person_id, kind, target_id, at, result)
    values (p_session, p_key, v_person, v_kind, v_target, v_now, v_result);
  end if;
  return v_result;
end $$;
comment on function public.cuisiner_signale_un_manque(uuid, uuid, text, uuid, text, uuid) is
  '« Il me manque un ingrédient » : ce qu''on peut faire, puis remplacer, faire sans ou retirer ses recettes.';

revoke all on function public.cuisiner_signale_un_manque(uuid, uuid, text, uuid, text, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_signale_un_manque(uuid, uuid, text, uuid, text, uuid) to authenticated;
