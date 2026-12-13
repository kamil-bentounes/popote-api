-- ═══════════════════════════════════════════════════════════════════════════
-- 0403 · LE DOS DE LA CARTE (plan Cuisiner, voie session, S8b2 ; spec § 4.3, § 11.1)
--
--  - `public.recipe_step_ingredient` : les lignes d'ingrédients qu'une étape de recette demande, de sa recette
--    seulement. Lues avec la recette, posées et retirées par le foyer sur les siennes, comme les arcs entre
--    étapes ; le service les pose sur le catalogue. Un lien ne se réécrit pas : il se retire.
--  - `cook_step_state.ingredients` : « C'est parti ! » copie, pour chaque étape de recette, ses lignes dans
--    l'ordre de ses étapes d'origine puis de la recette, avec les parts de la session et celles de la recette.
--    Corriger la recette ensuite ne change pas une cuisine commencée, comme le texte des étapes.
--  - `private.cuisiner_carte` rend ces lignes, l'aliment lu à l'heure de la lecture ; l'API les met à l'échelle.
--
-- Choix pris seuls, écrits :
--  - Une étape fusionnée liste les lignes de chacune de ses recettes, chacune à ses parts, sans les additionner :
--    deux recettes ne disent pas les mêmes ingrédients avec les mêmes mots.
--  - Rien ne remplit encore les liens : une étape sans lien a un dos vide. L'ingestion et l'import les poseront.
--
-- COMPATIBLE avec l'appli en ligne : une table neuve, une colonne qui a sa valeur par défaut, une clé de plus
-- dans la carte, que l'API en ligne ignore.
-- RETOUR ARRIÈRE : recréer `public.cuisiner_lance_la_session` (0399) et `private.cuisiner_carte` (0346), puis
--   `alter table public.cook_step_state drop column ingredients;`
--   `drop table public.recipe_step_ingredient;` `drop function private.cuisiner_lien_meme_recette();`
--   (les liens posés partent avec).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.recipe_step_ingredient (
  step_id       uuid not null references public.recipe_step (id) on delete cascade,
  ingredient_id uuid not null references public.recipe_ingredient (id) on delete cascade,
  primary key (step_id, ingredient_id)
);
create index recipe_step_ingredient_par_ingredient on public.recipe_step_ingredient (ingredient_id);

-- Comme `tg_arc_meme_recette` : ce que le lien signifie, pour tous les rôles. `recipe_id` ne change jamais sur
-- une étape ni sur une ligne (`tg_rattachement_gele`) : le contrôle à l'écriture du lien suffit. Une étape ou
-- une ligne qui n'existe pas passe ici et la clé étrangère la refuse.
create function private.cuisiner_lien_meme_recette()
returns trigger
language plpgsql security definer set search_path = '' as $$
declare
  v_step_recipe uuid;
  v_ingredient_recipe uuid;
begin
  select s.recipe_id into v_step_recipe from public.recipe_step s where s.id = new.step_id;
  select i.recipe_id into v_ingredient_recipe from public.recipe_ingredient i where i.id = new.ingredient_id;
  if v_step_recipe <> v_ingredient_recipe then
    raise exception 'un lien relie une étape et une ligne de la même recette'
      using errcode = 'check_violation';
  end if;
  return new;
end $$;

create trigger recipe_step_ingredient_meme_recette before insert or update on public.recipe_step_ingredient
  for each row execute function private.cuisiner_lien_meme_recette();

alter table public.recipe_step_ingredient enable row level security;
alter table public.recipe_step_ingredient force row level security;

create policy recipe_step_ingredient_read on public.recipe_step_ingredient for select to authenticated
  using (exists (select 1 from public.recipe_step s where s.id = step_id)
         and exists (select 1 from public.recipe_ingredient i where i.id = ingredient_id));
create policy recipe_step_ingredient_insert_sienne on public.recipe_step_ingredient for insert to authenticated
  with check (exists (select 1 from public.recipe_step s join public.recipe r on r.id = s.recipe_id
                       where s.id = step_id and r.owner_household_id = (select public.current_household())));
create policy recipe_step_ingredient_delete_sienne on public.recipe_step_ingredient for delete to authenticated
  using (exists (select 1 from public.recipe_step s join public.recipe r on r.id = s.recipe_id
                  where s.id = step_id and r.owner_household_id = (select public.current_household())));

revoke all on table public.recipe_step_ingredient
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select, insert, delete on table public.recipe_step_ingredient to authenticated, service_role;
revoke all on function private.cuisiner_lien_meme_recette()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

alter table public.cook_step_state
  add column ingredients jsonb not null default '[]' check (jsonb_typeof(ingredients) = 'array');

create or replace function public.cuisiner_lance_la_session(p_session uuid, p_plan_version text, p_inputs_version text)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_session public.cook_session;
  v_other uuid;
  v_plan public.cook_plan;
  v_copied int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_plan_version is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_household);
  select * into v_session from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.started_at is not null then
    return private.cuisiner_statut_de_session('replay', p_session)
           || jsonb_build_object('started_at', v_session.started_at);
  end if;
  if v_session.state <> 'ready' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  select s.id into v_other from public.cook_session s
   where s.household_id = v_household and s.state in ('cooking', 'paused', 'to_store');
  if found then
    return jsonb_build_object('status', 'autre_session_en_cuisine', 'id', v_other);
  end if;
  if v_session.plan_version is distinct from p_plan_version or p_inputs_version is distinct from p_plan_version then
    return jsonb_build_object('status', 'plan_perime');
  end if;
  select * into v_plan from public.cook_plan p where p.id = v_session.current_plan_id;
  if v_plan.no_plan_reason is not null then
    return jsonb_build_object('status', 'aucun_plan');
  end if;

  -- Une seule instruction lit les textes et les lignes, et les copie : une étape sans texte ne copie rien.
  with step as (
    select plan.step, plan.rank,
           case when plan.step ->> 'label_code' is null then (
             select rs.text
               from public.recipe_step rs
              where rs.recipe_id = split_part(plan.step -> 'origin_step_ids' ->> 0, ':', 1)::uuid
                and rs.ordinal = split_part(plan.step -> 'origin_step_ids' ->> 0, ':', 2)::int)
           end as text,
           case when plan.step ->> 'label_code' is null then (
             select coalesce(jsonb_agg(jsonb_build_object(
                      'recipe_id', ri.recipe_id, 'text', ri.raw_text, 'food_id', ri.food_id,
                      'quantity', ri.qty::text, 'unit', ri.unit,
                      'servings', sr.servings, 'recipe_servings', r.yield_servings)
                    order by origin.position, ri.ordinal), '[]')
               from jsonb_array_elements_text(plan.step -> 'origin_step_ids') with ordinality origin(ref, position)
               join public.recipe_step rs
                 on rs.recipe_id = split_part(origin.ref, ':', 1)::uuid
                and rs.ordinal = split_part(origin.ref, ':', 2)::int
               join public.recipe_step_ingredient l on l.step_id = rs.id
               join public.recipe_ingredient ri on ri.id = l.ingredient_id
               join public.recipe r on r.id = ri.recipe_id
               join public.cook_session_recipe sr on sr.session_id = p_session and sr.recipe_id = ri.recipe_id)
           else '[]' end as ingredients
      from jsonb_array_elements(v_plan.steps) with ordinality plan(step, rank)
  )
  -- Un plan posé avant 0399 n'a ni places ni lien : une place, et ses dépendances seules le tiennent.
  insert into public.cook_step_state
    (session_id, step_id, recipe_ids, origin_step_ids, rank, label_code, text, nature, duration_min, appliance,
     temperature, depends_on, cook_index, places, link_before, link_kind, link_max_gap, ingredients)
  select p_session, st.step ->> 'id',
         array(select jsonb_array_elements_text(st.step -> 'recipe_ids'))::uuid[],
         array(select jsonb_array_elements_text(st.step -> 'origin_step_ids')),
         st.rank, st.step ->> 'label_code', st.text, st.step ->> 'nature', (st.step ->> 'duration')::int,
         st.step ->> 'appliance', (st.step ->> 'temperature')::int,
         array(select jsonb_array_elements_text(st.step -> 'depends_on')),
         (st.step ->> 'cook')::int, coalesce((st.step ->> 'places')::int, 1), st.step -> 'link' ->> 'before',
         st.step -> 'link' ->> 'kind', (st.step -> 'link' ->> 'max_gap')::int, st.ingredients
    from step st
   where not exists (select 1 from step missing where missing.step ->> 'label_code' is null and missing.text is null);
  get diagnostics v_copied = row_count;
  if v_copied = 0 then
    return jsonb_build_object('status', 'plan_perime');
  end if;

  update public.cook_session s
     set state = 'cooking', started_at = public.maintenant(),
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session
  returning s.started_at into v_session.started_at;
  update public.cook_plan p set origin_at = v_session.started_at where p.id = v_plan.id;
  perform private.cuisiner_demarre_les_minuteurs(p_session, v_session.started_at, auth.uid());
  return private.cuisiner_statut_de_session('ok', p_session) || jsonb_build_object('started_at', v_session.started_at);
end $$;

create or replace function private.cuisiner_carte(p_step public.cook_step_state)
returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
    'step_id', p_step.step_id,
    'nature', p_step.nature,
    'label_code', p_step.label_code,
    'text', p_step.text,
    'duration_min', p_step.duration_min,
    'appliance', p_step.appliance,
    'temperature', p_step.temperature,
    'recipe_ids', to_jsonb(p_step.recipe_ids),
    'ingredients', (
      select coalesce(jsonb_agg((line.value - 'food_id') || jsonb_build_object(
               'food', case when f.id is not null then jsonb_build_object('id', f.id, 'name', f.name) end)
             order by line.position), '[]')
        from jsonb_array_elements(p_step.ingredients) with ordinality line(value, position)
        left join public.food f on f.id = (line.value ->> 'food_id')::uuid),
    -- « Passer » remet l'étape à plus tard : permis seulement si aucune étape à faire ne l'attend.
    'passable', not exists (
      select 1 from public.cook_step_state o
       where o.session_id = p_step.session_id and o.state = 'todo' and p_step.step_id = any (o.depends_on)
    ));
$$;
