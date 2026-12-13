-- ═══════════════════════════════════════════════════════════════════════════
-- 0341 · LES ENTRÉES DU PLAN, LUES AUSSI PAR LA PERSONNE (plan Cuisiner, voie session, S7c ; spec § 10.1, § 10.3)
--
-- `POST …/plans` refuse, avant la file, un menu qu'aucun calcul ne planifierait (trop gros, appareil absent ou trop
-- petit, étapes en boucle, durées manquantes) : la route lit pour cela les entrées que le travailleur lira.
--  - `public.cuisiner_entrees_de_la_session(p_session)` (`authenticated`) : les entrées d'une session, sous la forme
--    que `cuisiner_lit_les_entrees` rendait (session, époque, menu, cuisiniers, appareils) ; nulle pour une session
--    absente. Elle s'exécute avec les droits de qui l'appelle : la personne n'y lit, par la RLS, que les sessions et
--    les recettes de son foyer ; le travailleur l'appelle depuis `cuisiner_lit_les_entrees`, `security definer`.
--    `stable` : elle lit dans l'instantané de l'instruction qui l'appelle, où l'époque rendue est celle des entrées.
--  - `public.cuisiner_lit_les_entrees` la reprend, à l'identique de ce qu'elle rendait : une seule définition des
--    entrées pour la route et pour le calcul.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, et une lecture du travailleur qui rend la même chose.
-- RETOUR ARRIÈRE : recréer `public.cuisiner_lit_les_entrees(uuid, integer)` avec sa définition de 0338, puis
-- `drop function public.cuisiner_entrees_de_la_session(uuid);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.cuisiner_entrees_de_la_session(p_session uuid) returns jsonb
language sql stable security invoker set search_path = '' as $$
  select jsonb_build_object(
           'session_id', s.id,
           'epoch', s.inputs_epoch,
           'menu', coalesce((
             select jsonb_agg(jsonb_build_object(
                      'recipe_id', m.recipe_id,
                      'servings', m.servings,
                      'recipe', (
                        select jsonb_build_object(
                                 'yield_servings', r.yield_servings,
                                 'steps', coalesce((
                                   select jsonb_agg(jsonb_build_object(
                                            'rank', st.ordinal,
                                            'load_type', st.load_type,
                                            'minutes', st.duration_min,
                                            'scale_rule', st.scale_rule,
                                            'appliance', st.appliance_type,
                                            'temperature', st.temperature_c,
                                            'chained', st.chained,
                                            'depends_on', coalesce((
                                              select jsonb_agg(b.ordinal order by b.ordinal)
                                                from public.recipe_step_dependency d
                                                join public.recipe_step b on b.id = d.before_id
                                                                         and b.recipe_id = st.recipe_id
                                               where d.after_id = st.id), '[]'::jsonb),
                                            'food', st.food_id,
                                            'gesture', st.verb,
                                            'cut', st.cut) order by st.ordinal)
                                     from public.recipe_step st
                                    where st.recipe_id = r.id), '[]'::jsonb))
                          from public.recipe r
                         where r.id = m.recipe_id)) order by m.position, m.recipe_id)
               from public.cook_session_recipe m
              where m.session_id = s.id and m.dropped_at is null), '[]'::jsonb),
           'cooks', coalesce((
             select jsonb_agg(c.rank order by c.rank)
               from public.cook_session_cook c
              where c.session_id = s.id and c.present and c.departed_at is null), '[]'::jsonb),
           'appliances', coalesce((
             select jsonb_object_agg(a.appliance_code, a.places)
               from public.cook_session_appliance a
              where a.session_id = s.id and a.available), '{}'::jsonb))
    from public.cook_session s
   where s.id = p_session
$$;

create or replace function public.cuisiner_lit_les_entrees(p_job uuid, p_attempt int) returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_current boolean;
  v_inputs jsonb;
begin
  select s.inputs_epoch = j.inputs_epoch, public.cuisiner_entrees_de_la_session(s.id)
    into v_current, v_inputs
    from public.cook_job j
    join public.cook_session s on s.id = j.session_id
   where j.id = p_job and j.state = 'running' and j.attempts = p_attempt;
  if not found then
    return jsonb_build_object('status', 'perime');
  end if;
  if not v_current then
    update public.cook_job j
       set state = 'superseded', locked_until = null, finished_at = pg_catalog.now()
     where j.id = p_job and j.state = 'running' and j.attempts = p_attempt;
    return jsonb_build_object('status', 'superseded');
  end if;
  return jsonb_build_object('status', 'ok', 'inputs', v_inputs);
end $$;

revoke all on function public.cuisiner_entrees_de_la_session(uuid), public.cuisiner_lit_les_entrees(uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_entrees_de_la_session(uuid) to authenticated;
grant execute on function public.cuisiner_lit_les_entrees(uuid, integer) to popote_api;
