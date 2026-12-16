-- ═══════════════════════════════════════════════════════════════════════════
-- 0923 — Le four pris se rend, et la panne ne suit pas le foyer (défauts du test du monde Cuisiner,
-- popote-api #1418 ; spec § 10.1, § 11.4)
--
--  - `cook_session_appliance.out_since` : l'heure de « Le four est pris ». Une panne n'est pas un choix du
--    plan : la session suivante, qui s'ouvre sur les choix de la dernière (§ 10.1), rallume l'appareil
--    (l'API lit `out_since`). Nul pour un appareil là, ou éteint au plan.
--  - `public.cuisiner_signale_une_panne` date la panne ; le reste du corps est celui de 0396.
--  - `public.cuisiner_rend_un_appareil` : « Le four est libre » (ou « Je rallume le four ») remet en cuisine un
--    appareil pris, et le plan se refait (`replan_reason` `retour`). Seul un appareil pris se rend : un appareil
--    éteint au plan rend `appareil_introuvable`, comme un appareil que la session n'a pas.
--  - `public.cuisiner_appareils_pris` : pour la cuisine, que les deux téléphones relisent, les appareils pris et
--    les recettes qui les attendent (« Sans le four, le poulet attend. »), chacune avec `removable` : vrai si
--    aucune de ses étapes n'est commencée, la règle de `cuisiner_retire_une_recette` (0400), qui la retire.
--    Une étape qui attend l'appareil est à faire, sans minuteur qui tourne : un plat déjà au four n'attend pas.
--
-- COMPATIBLE avec l'appli en ligne : une colonne nullable, une valeur de plus permise à `replan_reason`, deux
-- fonctions neuves ; une panne d'avant reste éteinte d'office à la session suivante.
--
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_signale_une_panne` de 0396, puis
--   `drop function public.cuisiner_rend_un_appareil(uuid, text), public.cuisiner_appareils_pris(uuid);`,
--   `drop trigger cook_session_appliance_recalcul_retour on public.cook_session_appliance;`, rendre à `cook_job_replan_reason_check` sa liste de 0400 (une fois retirés les travaux `retour`), et
--   `alter table public.cook_session_appliance drop column out_since;`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.cook_session_appliance
  add column out_since timestamptz,
  add constraint cook_session_appliance_panne_eteinte check (out_since is null or not available);
comment on column public.cook_session_appliance.out_since is
  'L''heure de « Le four est pris » en cuisine ; nul pour un appareil là ou éteint au plan.';

alter table public.cook_job drop constraint cook_job_replan_reason_check;
alter table public.cook_job add constraint cook_job_replan_reason_check
  check (replan_reason in ('ecart', 'passee', 'ratee', 'depart', 'arrivee', 'panne', 'retour', 'reprise',
                           'rallonge', 'retiree', 'perimee'));

create constraint trigger cook_session_appliance_recalcul_retour
  after update of available on public.cook_session_appliance
  deferrable initially deferred for each row
  when (not old.available and new.available)
  execute function private.tg_cuisiner_met_en_file_un_recalcul('retour');

create or replace function public.cuisiner_signale_une_panne(p_session uuid, p_appliance text)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_available boolean;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_appliance is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  select a.available into v_available from public.cook_session_appliance a
   where a.session_id = p_session and a.appliance_code = p_appliance for update;
  if not found then
    return jsonb_build_object('status', 'appareil_introuvable');
  end if;
  if v_state not in ('cooking', 'paused') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  if not v_available then
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'appliance', p_appliance);
  end if;

  update public.cook_session_appliance a
     set available = false, out_since = v_now
   where a.session_id = p_session and a.appliance_code = p_appliance;
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = v_now,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'appliance', p_appliance);
end $$;

create function public.cuisiner_rend_un_appareil(p_session uuid, p_appliance text)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_appliance public.cook_session_appliance;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_appliance is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  select * into v_appliance from public.cook_session_appliance a
   where a.session_id = p_session and a.appliance_code = p_appliance for update;
  if not found or not v_appliance.available and v_appliance.out_since is null then
    return jsonb_build_object('status', 'appareil_introuvable');
  end if;
  if v_state not in ('cooking', 'paused') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  if v_appliance.available then
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'appliance', p_appliance);
  end if;

  update public.cook_session_appliance a
     set available = true, out_since = null
   where a.session_id = p_session and a.appliance_code = p_appliance;
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = v_now,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'appliance', p_appliance);
end $$;

create function public.cuisiner_appareils_pris(p_session uuid)
returns jsonb
language sql stable security definer set search_path = '' as $$
  with kitchen as (
    select s.id from public.cook_session s
     where s.id = p_session and s.household_id = public.current_household() and s.state in ('cooking', 'paused')
  ), cards as (
    select array(
      select c.step_id from kitchen, private.cuisiner_cartes_en_cours(kitchen.id, public.maintenant()) c
    ) as step_ids
  ), started as (
    select distinct unnest(st.recipe_ids) as recipe_id
      from kitchen
      join public.cook_step_state st on st.session_id = kitchen.id
     cross join cards
     where st.state = 'done'
        or st.step_id = any (cards.step_ids)
        or exists (select 1 from public.cook_timer t
                    where t.session_id = kitchen.id and t.step_id = st.step_id and t.state = 'running')
  )
  select coalesce(jsonb_agg(jsonb_build_object(
           'appliance', a.appliance_code,
           'out_since', a.out_since,
           'waiting_recipes', (
             select coalesce(jsonb_agg(jsonb_build_object(
                      'recipe_id', r.recipe_id,
                      'removable', r.recipe_id not in (select started.recipe_id from started))
                      order by r.position), '[]'::jsonb)
               from public.cook_session_recipe r
              where r.session_id = kitchen.id and r.dropped_at is null
                and exists (select 1 from public.cook_step_state st
                             where st.session_id = kitchen.id and st.state = 'todo'
                               and st.appliance = a.appliance_code and r.recipe_id = any (st.recipe_ids)
                               and not exists (select 1 from public.cook_timer t
                                                where t.session_id = kitchen.id and t.step_id = st.step_id
                                                  and t.state = 'running')))
         ) order by a.out_since, a.appliance_code), '[]'::jsonb)
    from kitchen
    join public.cook_session_appliance a on a.session_id = kitchen.id
   where a.out_since is not null
$$;

revoke all on function public.cuisiner_rend_un_appareil(uuid, text), public.cuisiner_appareils_pris(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_rend_un_appareil(uuid, text), public.cuisiner_appareils_pris(uuid)
  to authenticated;
