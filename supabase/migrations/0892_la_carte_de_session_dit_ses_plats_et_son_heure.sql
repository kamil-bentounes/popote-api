-- ═══════════════════════════════════════════════════════════════════════════
-- 0892 · LA CARTE D'UNE SESSION DIT SES PLATS ET SON HEURE
--        (vérification finale, monde Cuisiner : deux cartes « Session du 16 déc. » ; une vignette sans photo vide)
--
-- Les cartes de `private.cuisiner_etat` (0344) disent deux choses de plus :
--  - chaque vignette, le titre du plat (celui que la session a gardé, sinon celui de la recette) : sans photo,
--    l'écran en montre l'initiale (spec Cuisiner § 7.1) ;
--  - chaque session, l'instant où elle est née : deux sessions nées le même jour, sans jour prévu, se distinguent
--    par leur heure.
-- Le reste de la lecture ne change pas.
--
-- NUMÉRO : tranche 0890-0899.
-- VERROUS : aucun, une fonction remplacée.
-- COMPATIBLE avec l'appli en ligne : même signature, deux champs de plus dans `GET /cooking/state`, que le
--   schéma de la réponse annonce dans la même livraison.
-- RETOUR ARRIÈRE : rejouer la définition de `private.cuisiner_etat` de 0344.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_etat(p_household uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = '' as $$
  with open_session as materialized (
    select s.id, s.state, s.target_servings, s.day, s.created_on, s.created_at, s.last_activity_at,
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
                         'title', coalesce(r.title_copy, recipe.title),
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
               'created_at', c.created_at,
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
