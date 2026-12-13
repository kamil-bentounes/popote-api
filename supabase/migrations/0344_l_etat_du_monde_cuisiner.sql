-- ═══════════════════════════════════════════════════════════════════════════
-- 0344 · L'ÉTAT DU MONDE CUISINER (plan Cuisiner, voie session, S5b ; spec § 5, K1)
--
-- `public.cuisiner_etat()` : l'entrée du monde en une lecture, une seule requête, codes seuls (aucun texte
-- rédigé), pour le foyer de l'appelant et à l'heure de la base (B19 : une personne ne choisit pas l'heure) :
--  - `sessions` : les sessions ouvertes du foyer (au menu, aux courses, prêtes, en cuisine, en pause, à ranger), en
--    cartes : les recettes retenues en vignettes, dans l'ordre du menu, les parts, le jour, l'avancement en cuisine
--    ou en pause (étapes faites ou passées, sur les étapes non retirées) et « Toujours d'actualité ? » (un menu, des
--    courses ou une session prête sans activité depuis 14 jours) ;
--  - `bubble` : la situation de la bulle, la première des huit dans l'ordre de la spec § 5 ; un minuteur qui sonne
--    passe avant tout, sinon la bulle parle de la première carte ;
--  - `ringing` : les minuteurs qui tournent et dont l'heure est passée, le premier échu d'abord.
-- Les cartes se rangent comme la bulle : par situation, puis par jour prévu (le jour de création sans jour prévu),
-- puis par création.
-- Le calcul vit dans `private.cuisiner_etat(foyer, heure)`, qu'un banc lit à l'heure qu'il veut ; la fonction du
-- client, `security definer` parce que `authenticated` ne voit pas `private`, ne fait que lui donner le foyer
-- (`current_household()`) et l'heure (`maintenant()`). Deux corps provisoires de `private` seront remplacés sans
-- toucher à la lecture :
--  - `private.cuisiner_articles_a_prendre(foyer)`, par les courses : le nombre d'articles à prendre de la liste du
--    foyer ; en attendant, les aliments distincts des recettes des sessions qui attendent leurs courses ;
--  - `private.cuisiner_barquettes_a_ranger(session)`, par le dressage : en attendant, les parts retenues.
--
-- VERROUS : aucun, des lectures.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_etat(), private.cuisiner_etat(uuid, timestamptz),
-- private.cuisiner_articles_a_prendre(uuid), private.cuisiner_barquettes_a_ranger(uuid);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_articles_a_prendre(p_household uuid) returns int
language sql stable set search_path = '' as $$
  select count(distinct i.food_id)::int
    from public.cook_session s
    join public.cook_session_recipe r on r.session_id = s.id and r.dropped_at is null
    join public.recipe_ingredient i on i.recipe_id = r.recipe_id
   where s.household_id = p_household and s.state = 'shopping'
$$;

create function private.cuisiner_barquettes_a_ranger(p_session uuid) returns int
language sql stable set search_path = '' as $$
  select coalesce(sum(r.servings), 0)::int
    from public.cook_session_recipe r
   where r.session_id = p_session and r.dropped_at is null
$$;

create function private.cuisiner_etat(p_household uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = '' as $$
  with open_session as materialized (
    select s.id, s.state, s.target_servings, s.day, s.created_on, s.last_activity_at,
           row_number() over (
             order by array_position(array['cooking', 'to_store', 'paused', 'ready', 'shopping', 'menu'], s.state),
                      coalesce(s.day, s.created_on), s.created_at, s.id) as rank
      from public.cook_session s
     where s.household_id = p_household
       and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
  ),
  card as (
    select s.*, retained.thumbnails, retained.servings,
           case when s.state in ('cooking', 'paused') then progress.current_step end as current_step
      from open_session s
     cross join lateral (
       select coalesce(jsonb_agg(jsonb_build_object(
                         'recipe_id', r.recipe_id,
                         'image_id', case when recipe.image_url is not null then r.recipe_id end)
                       order by r.position, r.recipe_id), '[]') as thumbnails,
              coalesce(sum(r.servings), 0) as servings
         from public.cook_session_recipe r
         left join public.recipe recipe on recipe.id = r.recipe_id
        where r.session_id = s.id and r.dropped_at is null
     ) retained
     cross join lateral (
       select jsonb_build_object('done', count(*) filter (where st.state in ('done', 'skipped')),
                                 'total', count(*) filter (where st.state <> 'dropped')) as current_step
         from public.cook_step_state st
        where st.session_id = s.id
     ) progress
  ),
  ringing as (
    select t.id, t.session_id, t.step_id, t.label_code, t.appliance, t.recipe_ids, t.ends_at
      from open_session s
      join public.cook_timer t on t.session_id = s.id
     where t.state = 'running' and t.ends_at <= p_now
  )
  select jsonb_build_object(
    'sessions', coalesce((
      select jsonb_agg(jsonb_build_object(
               'id', c.id, 'state', c.state, 'recipes', c.thumbnails, 'target_servings', c.target_servings,
               'retained_servings', c.servings, 'day', c.day, 'created_on', c.created_on,
               'current_step', c.current_step,
               'ask_still_current', c.state in ('menu', 'shopping', 'ready')
                                    and c.last_activity_at <= p_now - interval '14 days')
             order by c.rank)
        from card c), '[]'),
    'bubble', coalesce(
      (select jsonb_build_object('situation', 'ringing', 'session_id', r.session_id)
         from ringing r
        order by r.ends_at, r.id
        limit 1),
      (select jsonb_build_object('situation', c.state, 'session_id', c.id) || case c.state
                when 'cooking' then c.current_step
                when 'to_store' then jsonb_build_object('portions', private.cuisiner_barquettes_a_ranger(c.id))
                when 'paused' then jsonb_build_object('since', (
                  select p.from_at from public.cook_pause p where p.session_id = c.id and p.to_at is null))
                when 'shopping' then jsonb_build_object('to_buy', private.cuisiner_articles_a_prendre(p_household))
                when 'menu' then jsonb_build_object('servings', c.servings, 'target', c.target_servings)
                else '{}'
              end
         from card c
        where c.rank = 1),
      jsonb_build_object('situation', 'nothing')),
    'ringing', coalesce((
      select jsonb_agg(jsonb_build_object(
               'id', r.id, 'session_id', r.session_id, 'step_id', r.step_id, 'label_code', r.label_code,
               'appliance', r.appliance, 'recipe_ids', r.recipe_ids, 'ends_at', r.ends_at)
             order by r.ends_at, r.id)
        from ringing r), '[]'))
$$;

create function public.cuisiner_etat() returns jsonb
language sql volatile security definer set search_path = '' as $$
  select private.cuisiner_etat(public.current_household(), public.maintenant())
$$;

revoke all on function public.cuisiner_etat(), private.cuisiner_etat(uuid, timestamptz),
  private.cuisiner_articles_a_prendre(uuid), private.cuisiner_barquettes_a_ranger(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_etat() to authenticated;
