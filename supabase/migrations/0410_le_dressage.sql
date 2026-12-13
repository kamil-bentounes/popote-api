-- ═══════════════════════════════════════════════════════════════════════════
-- 0410 · LE DRESSAGE (plan Cuisiner, voie C, C6 ; spec § 12.1, § 12.3 ; A3, A22, T6)
--
-- À la fin de la cuisine, chaque recette de la session se dresse en barquettes.
--  - `cook_dressing_recipe` : une ligne par recette de la session, posée à « C'est cuit ! » par
--    `private.cuisiner_prepare_le_dressage` (le corps que 0390 attendait). `recipe_id` sans clé étrangère, comme
--    `cook_session_recipe` (A3). `containers` part des parts cuisinées ; `split` (`{person_id: barquettes}`)
--    prime sur le partage égal ; `weighed_g` est le poids pesé. Une recette laissée tomber a sa ligne, `cooked`
--    faux : elle ne se dresse pas.
--  - `snapshot` gèle ce que le calcul des valeurs (R1) lit : le titre, les parts cuisinées et celles de la
--    recette, et chaque ligne d'ingrédient avec son aliment, ses nutriments et son rendement de cuisson. Les
--    valeurs et le poids estimé s'en dérivent en Python, à chaque lecture, sans recopier R1 en SQL : corriger la
--    recette ou l'aliment plus tard ne change pas une barquette.
--  - Les écritures du dressage, et la version qu'elles avancent, viennent avec leurs routes (0411).
--  - `public.cuisiner_cibles_du_dressage(p_session, p_person)` rend les objectifs du jour des membres du foyer de
--    la session au seul `popote_api` (A22) : le calcul les lit, la route ne les reçoit jamais. Dans `public` :
--    `popote_api` n'a pas l'usage du schéma `private`, comme pour les fonctions du travailleur des plans (0337).
--  - Les sessions déjà à ranger reçoivent leur dressage ici.
--
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves ; la fin de la cuisine remplit la table.
-- RETOUR ARRIÈRE : rejouer la définition de `private.cuisiner_prepare_le_dressage` de 0390, puis
--   `drop function public.cuisiner_cibles_du_dressage(uuid, uuid); drop table public.cook_dressing_recipe;`. Les
--   rendements de cuisson sont une graine (`seed/conversions.json`) : `delete from public.food_yield_factor;`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.cook_dressing_recipe (
  session_id uuid not null references public.cook_session (id) on delete cascade,
  recipe_id  uuid not null,
  cooked     boolean not null,
  containers int not null check (containers between 1 and 40),
  split      jsonb check (jsonb_typeof(split) = 'object'),
  weighed_g  int check (weighed_g between 1 and 50000),
  snapshot   jsonb not null check (jsonb_typeof(snapshot) = 'object'),
  primary key (session_id, recipe_id)
);
comment on table public.cook_dressing_recipe is
  'Le dressage d''une recette d''une session à ranger ; `snapshot` gèle les entrées du calcul des valeurs.';
comment on column public.cook_dressing_recipe.split is
  '`{person_id: barquettes}`, dont la somme fait `containers` ; nul : à parts égales.';

alter table public.cook_dressing_recipe enable row level security;
alter table public.cook_dressing_recipe force row level security;
create policy cook_dressing_recipe_lecture on public.cook_dressing_recipe for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));

revoke all on table public.cook_dressing_recipe
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.cook_dressing_recipe to authenticated;

-- Sous le verrou de la session que prend la fin de la cuisine ; une recette déjà posée garde sa ligne.
create or replace function private.cuisiner_prepare_le_dressage(p_session uuid) returns void
language plpgsql set search_path = '' as $$
begin
  insert into public.cook_dressing_recipe (session_id, recipe_id, cooked, containers, snapshot)
  select r.session_id, r.recipe_id, coalesce(r.cooked, false), r.servings,
         jsonb_build_object(
           'title', coalesce(r.title_copy, recipe.title),
           'servings', r.servings,
           'recipe_servings', recipe.yield_servings,
           'lines', coalesce((
             select jsonb_agg(jsonb_build_object(
                      'food_id', i.food_id, 'ciqual_subgroup', f.ciqual_subgroup, 'qty', i.qty, 'unit', i.unit,
                      'state', i.state, 'grams_reference', i.grams_reference, 'confidence', i.confidence,
                      'nutrients', f.nutrients, 'cooking_yield', y.factor) order by i.ordinal)
               from public.recipe_ingredient i
               left join public.food f on f.id = i.food_id
               left join public.food_yield_factor y on y.food_id = i.food_id
              where i.recipe_id = r.recipe_id), '[]'::jsonb))
    from public.cook_session_recipe r
    left join public.recipe recipe on recipe.id = r.recipe_id
   where r.session_id = p_session
  on conflict (session_id, recipe_id) do nothing;
end $$;

create function public.cuisiner_cibles_du_dressage(p_session uuid, p_person uuid)
returns table (person_id uuid, kcal numeric, protein_g numeric)
language sql stable security definer set search_path = '' as $$
  select t.user_profile_id, t.kcal, t.protein_g
    from public.cook_session s
    join public.user_profile member on member.household_id = s.household_id
    join public.nutrition_target_courante t on t.user_profile_id = member.id
   where s.id = p_session
     and exists (select 1 from public.user_profile caller
                  where caller.id = p_person and caller.household_id = s.household_id);
$$;

revoke all on function private.cuisiner_prepare_le_dressage(uuid), public.cuisiner_cibles_du_dressage(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_cibles_du_dressage(uuid, uuid) to popote_api;

select private.cuisiner_prepare_le_dressage(s.id) from public.cook_session s where s.state = 'to_store';
