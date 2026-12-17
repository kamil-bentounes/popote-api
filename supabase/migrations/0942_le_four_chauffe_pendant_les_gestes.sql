-- ═══════════════════════════════════════════════════════════════════════════
-- 0942 · LE FOUR CHAUFFE PENDANT LES GESTES (issue #1525)
--
-- Trouvé par verif-monde-recettes le 17/12 : la quiche lorraine écrit « Préchauffer le four » en étape 1 (12 min sans
-- toi), puis 17 min de gestes, puis 48 min de cuisson. La fiche disait « 1 h 17 en tout » : sans arc écrit, chaque
-- étape attend celle d'avant, et les gestes attendaient que le four soit chaud. On prépare pendant qu'il chauffe :
-- « 1 h 05 en tout ».
--
-- `private.temps_en_tout` suit la nouvelle règle de `_parents` (`domain/recipes/servings.py`) : sans arc, une étape
-- attend celle d'avant, mais un préchauffage (le verbe « préchauffer », avec son appareil) n'est pas « celle d'avant »
-- ; il attend lui-même l'étape qui le précède, et seule la première étape suivante qui se sert du même appareil
-- l'attend en plus. « Faire chauffer » ne change rien : le lait ou l'huile qu'on chauffe servent souvent à l'étape
-- suivante. Puis `recipe.in_all_min` est recalculé pour chaque recette dont le temps change (celles qui préchauffent
-- sans arc écrit).
--
-- NUMÉRO : tranche 0940-0949. 0723 a créé la fonction ; aucune migration ne l'a changée depuis.
-- VERROUS : `row exclusive` sur les recettes qui préchauffent, le temps de leur écriture (une centaine) ;
--   `lock_timeout` de 3 s. Le rattrapage suspend la garde de la classe B et la version de la fiche, comme 0723 (le
--   temps en tout n'est pas une correction d'un foyer, et une correction en cours ne doit pas devenir périmée).
-- DROITS : `private.temps_en_tout`, à personne, redit ici.
-- COMPATIBLE avec l'appli en ligne : même signature ; seule la valeur de `in_all_min` change.
-- RETOUR ARRIÈRE : rejouer `private.temps_en_tout` de 0723 (avec son `revoke`), puis le rattrapage ci-dessous.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

/* `_cooked_alone` de `domain/recipes/servings.py`, à la recette écrite : `round` arrondit la demie vers le haut, comme
   `rounded_minutes`. Les étapes sont numérotées de 1 à n dans l'ordre de la recette ; `v_parents[i]` liste celles
   que l'étape i attend, `v_arcs[i]` celles que ses arcs écrits disent (nul sans arc). */
create or replace function private.temps_en_tout(p_recipe uuid)
returns numeric
language plpgsql
stable
set search_path = ''
as $$
declare
  v_minutes int[];
  v_occupying boolean[];
  v_arcs jsonb[];
  v_preheats text[];
  v_appliances text[];
  v_parents jsonb[];
  v_heating jsonb := '{}';
  v_previous int;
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
    select s.id, s.load_type, s.duration_min, s.verb, s.appliance_type,
           row_number() over (order by s.ordinal)::int as position
      from public.recipe_step s
     where s.recipe_id = p_recipe
  )
  select array_agg(greatest(1, round(s.duration_min))::int order by s.position),
         array_agg(s.load_type in ('actif', 'bloquant') order by s.position),
         array_agg((select jsonb_agg(b.position order by b.position)
                      from public.recipe_step_dependency d
                      join steps b on b.id = d.before_id
                     where d.after_id = s.id)
                   order by s.position),
         array_agg(case when s.verb = 'préchauffer' then s.appliance_type end order by s.position),
         array_agg(s.appliance_type order by s.position),
         count(*)
    into v_minutes, v_occupying, v_arcs, v_preheats, v_appliances, v_count
    from steps s
  having bool_and(s.load_type is not null and s.duration_min is not null);
  if coalesce(v_count, 0) = 0 then
    return null;
  end if;

  -- `v_heating` : l'appareil qui préchauffe, et la position de son préchauffage.
  v_parents := array_fill(null::jsonb, array[v_count]);
  for v_step in 1 .. v_count loop
    v_before := case when v_previous is null then '[]'::jsonb else jsonb_build_array(v_previous) end;
    if v_preheats[v_step] is not null then
      v_parents[v_step] := coalesce(v_arcs[v_step], v_before);
      v_heating := v_heating || jsonb_build_object(v_preheats[v_step], v_step);
      continue;
    end if;
    v_preheat := (v_heating ->> v_appliances[v_step])::int;
    if v_preheat is not null then
      v_heating := v_heating - v_appliances[v_step];
      v_before := v_before || jsonb_build_array(v_preheat);
    end if;
    v_parents[v_step] := coalesce(v_arcs[v_step], v_before);
    v_previous := v_step;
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
      v_start := case when v_occupying[v_step] then greatest(v_ready, v_cook_free) else v_ready end;
      if v_best is null or v_start < v_best_start then
        v_best := v_step;
        v_best_start := v_start;
      end if;
    end loop;
    if v_best is null then
      return null;
    end if;
    v_ends[v_best] := v_best_start + v_minutes[v_best];
    if v_occupying[v_best] then
      v_cook_free := v_ends[v_best];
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
         where id in (select recipe_id from public.recipe_step where verb = 'préchauffer')) t
 where t.id = r.id and t.minutes is distinct from r.in_all_min;
alter table public.recipe enable trigger recipe_version;
alter table public.recipe enable trigger class_b_guard;
