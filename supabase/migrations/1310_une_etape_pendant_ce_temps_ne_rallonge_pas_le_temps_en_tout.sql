-- ═══════════════════════════════════════════════════════════════════════════
-- 1310 · UNE ÉTAPE « PENDANT CE TEMPS » NE RALLONGE PAS LE TEMPS EN TOUT (issue #1796)
--
-- Trouvé par verif-monde-recettes le 18/12 (tour 10) : les recettes écrites en sous-étapes (HelloFresh surtout)
-- disaient « 1 h 57 en tout » pour 50 minutes annoncées. « Pendant ce temps, coupez les tomates » se coupait après la
-- cuisson, et « Enfournez le temps de réaliser l'étape 2 » attendait la fin du four. Le plan les fait déjà pendant
-- (`domain/plan/scaling.py`) ; la fiche (`_parents` de `domain/recipes/servings.py`) et `recipe.in_all_min` non.
--
--  - `private.se_fait_pendant(texte, texte d'avant)` : l'étape se fait pendant celle d'avant. Elle s'ouvre sur
--    « Pendant ce temps », « En attendant » ou « Pendant que… », ou l'étape d'avant laisse « le temps de réaliser
--    (faire, préparer) » la suite. La règle de `meanwhile_steps` (`domain/recipes/step_reading.py`).
--  - `private.temps_en_tout` (1190) : une étape écrite pendant celle d'avant attend ce qu'attendait celle-ci, et
--    l'étape qui suit les attend toutes deux. Une recette gardée écrit aussi en arc la chaîne par défaut
--    (`private.enchaine_les_etapes`, 0943) : un arc vers la seule étape d'avant se lit comme la chaîne, comme au plan.
--  - `recipe.in_all_min` est recalculé pour chaque recette qui a une telle étape.
--
-- NUMÉRO : tranche libre 1310-1319 (note du 18/12 dans copilot-pretes.log, règle du superviseur du 17/12 17:10) :
--   1190 a changé en dernier `private.temps_en_tout`, au-dessus de la tranche 0940-0949 de ce chantier.
-- VERROUS : `row exclusive` sur les recettes qui ont une étape « pendant », le temps de leur écriture ;
--   `lock_timeout` de 3 s. Le rattrapage suspend la garde de la classe B et la version de la fiche, comme 0942 (le
--   temps en tout n'est pas une correction d'un foyer, et une correction en cours ne doit pas devenir périmée).
-- DROITS : les deux fonctions privées, à personne.
-- COMPATIBLE avec l'appli en ligne : même signature ; seule la valeur de `in_all_min` change.
-- RETOUR ARRIÈRE : rejouer `private.temps_en_tout` de 1190 (avec son `revoke`), le rattrapage ci-dessous, puis
--   `drop function private.se_fait_pendant(text, text);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

/* `meanwhile_steps` de `domain/recipes/step_reading.py`, pour une étape et celle d'avant (nulle pour la première) ;
   `public.nom_comparable` retire accents et casse, comme `_fold`. */
create function private.se_fait_pendant(p_text text, p_before text)
returns boolean
language sql
immutable
set search_path = ''
as $$
  select p_before is not null
         and (coalesce(public.nom_comparable(p_text) ~ '^\W*(pendant\s+ce\s+temps|en\s+attendant|pendant\s+que?)\M',
                       false)
              or public.nom_comparable(p_before) ~ '\mle\s+temps\s+de\s+(realiser|faire|preparer)\M')
$$;
revoke all on function private.se_fait_pendant(text, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* 1190, plus les étapes écrites pendant celle d'avant (`v_meanwhile`) : `_parents` puis `_cooked_alone` de
   `domain/recipes/servings.py`, à la recette écrite. `round` arrondit la demie vers le haut, comme `rounded_minutes`.
   Les étapes sont numérotées de 1 à n dans l'ordre de la recette ; `v_parents[i]` liste celles que l'étape i attend,
   `v_arcs[i]` celles que ses arcs écrits disent (nul sans arc). */
create or replace function private.temps_en_tout(p_recipe uuid)
returns numeric
language plpgsql
stable
set search_path = ''
as $$
declare
  v_minutes int[];
  v_hands int[];
  v_occupying boolean[];
  v_arcs jsonb[];
  v_preheats text[];
  v_appliances text[];
  v_meanwhile boolean[];
  v_parents jsonb[];
  v_heating jsonb := '{}';
  v_together jsonb := '[]';  -- l'étape d'avant, suivie de celles écrites pendant elle
  v_waited jsonb := '[]';  -- ce qu'attendait la première d'entre elles
  v_arc jsonb;
  v_during boolean;
  v_before jsonb;
  v_preheat int;
  v_ends int[];
  v_count int;
  v_cook_free int := 0;
  v_best int;
  v_best_start int;
  v_start int;
  v_ready int;
  v_parent int;
  v_waiting boolean;
begin
  with steps as (
    select s.id, s.load_type, s.duration_min, s.hands_min, s.verb, s.appliance_type,
           private.se_fait_pendant(s.text, lag(s.text) over (order by s.ordinal)) as meanwhile,
           row_number() over (order by s.ordinal)::int as position
      from public.recipe_step s
     where s.recipe_id = p_recipe
  )
  select array_agg(greatest(1, round(s.duration_min))::int order by s.position),
         -- `greatest` ignore un nul : sans le `case`, chaque étape aurait une minute de gestes.
         array_agg(case when s.hands_min is null then 0 else greatest(1, round(s.hands_min))::int end
                   order by s.position),
         array_agg(s.load_type in ('actif', 'bloquant') order by s.position),
         array_agg((select jsonb_agg(b.position order by b.position)
                      from public.recipe_step_dependency d
                      join steps b on b.id = d.before_id
                     where d.after_id = s.id)
                   order by s.position),
         array_agg(case when s.verb = 'préchauffer' then s.appliance_type end order by s.position),
         array_agg(s.appliance_type order by s.position),
         array_agg(s.meanwhile order by s.position),
         count(*)
    into v_minutes, v_hands, v_occupying, v_arcs, v_preheats, v_appliances, v_meanwhile, v_count
    from steps s
  having bool_and(s.load_type is not null and s.duration_min is not null);
  if coalesce(v_count, 0) = 0 then
    return null;
  end if;

  -- `v_heating` : l'appareil qui préchauffe, et la position de son préchauffage.
  v_parents := array_fill(null::jsonb, array[v_count]);
  for v_step in 1 .. v_count loop
    -- Sans étape d'avant, `v_together -> -1` est nul, et aucun arc ne vaut `[null]`.
    v_arc := case when v_arcs[v_step] = jsonb_build_array(v_together -> -1) then null else v_arcs[v_step] end;
    v_during := v_meanwhile[v_step] and jsonb_array_length(v_together) > 0 and v_arc is null;
    v_before := case when v_during then v_waited else v_together end;
    if v_preheats[v_step] is not null then
      v_parents[v_step] := coalesce(v_arc, v_before);
      v_heating := v_heating || jsonb_build_object(v_preheats[v_step], v_step);
      continue;
    end if;
    v_preheat := (v_heating ->> v_appliances[v_step])::int;
    if v_preheat is not null then
      v_heating := v_heating - v_appliances[v_step];
    end if;
    v_parents[v_step] := coalesce(v_arc, case when v_preheat is null then v_before
                                              else v_before || jsonb_build_array(v_preheat) end);
    if v_during then
      v_together := v_together || jsonb_build_array(v_step);
    else
      v_waited := coalesce(v_arc, v_before);
      v_together := jsonb_build_array(v_step);
    end if;
  end loop;

  v_ends := array_fill(null::int, array[v_count]);
  for v_round in 1 .. v_count loop
    v_best := null;
    for v_step in 1 .. v_count loop
      continue when v_ends[v_step] is not null;
      v_ready := 0;
      v_waiting := false;
      for v_parent in select value::int from jsonb_array_elements_text(v_parents[v_step]) loop
        if v_ends[v_parent] is null then
          v_waiting := true;
          exit;
        end if;
        v_ready := greatest(v_ready, v_ends[v_parent]);
      end loop;
      continue when v_waiting;
      v_start := case when v_occupying[v_step] or v_hands[v_step] > 0 then greatest(v_ready, v_cook_free)
                      else v_ready end;
      if v_best is null or v_start < v_best_start then
        v_best := v_step;
        v_best_start := v_start;
      end if;
    end loop;
    if v_best is null then
      return null;
    end if;
    v_ends[v_best] := v_best_start + v_hands[v_best] + v_minutes[v_best];
    if v_occupying[v_best] then
      v_cook_free := v_ends[v_best];
    elsif v_hands[v_best] > 0 then
      v_cook_free := v_best_start + v_hands[v_best];
    end if;
  end loop;
  return (select max(e) from unnest(v_ends) e);
end $$;
revoke all on function private.temps_en_tout(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

alter table public.recipe disable trigger class_b_guard;
alter table public.recipe disable trigger recipe_version;
update public.recipe r set in_all_min = t.minutes
  from (select id, private.temps_en_tout(id) as minutes
          from public.recipe
         where id in (select s.recipe_id
                        from (select recipe_id,
                                     private.se_fait_pendant(text, lag(text) over (partition by recipe_id
                                                                                  order by ordinal)) as meanwhile
                                from public.recipe_step) s
                       where s.meanwhile)) t
 where t.id = r.id and t.minutes is distinct from r.in_all_min;
alter table public.recipe enable trigger recipe_version;
alter table public.recipe enable trigger class_b_guard;
