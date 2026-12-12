-- ═══════════════════════════════════════════════════════════════════════════
-- 0348 · ANNULER UN « FAIT » (plan Cuisiner, voie session, S8c2 ; spec § 11.2, K11 ; critères 14, 31)
--
--  - `public.cook_gesture.cancelled_at` : l'heure où un « Fait » a été annulé ; nulle tant qu'il tient.
--  - `private.cuisiner_annule_le_fait(p_session, p_step, p_at)` : rend l'étape à faire si aucune étape qui en
--    dépend, même de loin, n'est finie ni donnée à un cuisinier ; arrête les minuteurs de ces étapes et avance
--    l'époque des entrées du plan. Sous les verrous de l'appelant.
--  - `public.cuisiner_annule_un_fait(p_session, p_key)` : l'annulation en ligne, à `maintenant()`, du « Fait » que
--    la personne a envoyé sous cette clé. Une annulation déjà faite rend la même réponse, sans rien écrire. Un
--    refus nomme le cuisinier de l'étape (`cook_id`) si la personne peut encore agir pour lui.
--
-- VERROUS (A4) : la ligne de la session, puis toutes ses étapes par `step_id`, puis les minuteurs.
--
-- COMPATIBLE avec l'appli en ligne : une colonne nulle et des fonctions neuves.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_annule_un_fait(uuid, uuid),
--   private.cuisiner_annule_le_fait(uuid, text, timestamptz);`
--   puis `alter table public.cook_gesture drop column cancelled_at;`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.cook_gesture add column cancelled_at timestamptz;

create function private.cuisiner_annule_le_fait(p_session uuid, p_step text, p_at timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_step public.cook_step_state;
  v_dependents text[];
begin
  select * into v_step from public.cook_step_state st where st.session_id = p_session and st.step_id = p_step;

  with recursive dependent (step_id) as (
    select st.step_id from public.cook_step_state st
     where st.session_id = p_session and p_step = any (st.depends_on)
    union
    select st.step_id from public.cook_step_state st
      join dependent d on d.step_id = any (st.depends_on)
     where st.session_id = p_session
  )
  select coalesce(array_agg(d.step_id), '{}') into v_dependents from dependent d;

  -- Une étape donnée à un cuisinier, même pas commencée, a peut-être déjà été lue : elle ne se reprend pas.
  if v_step.state is distinct from 'done'
     or exists (select 1 from public.cook_step_state st
                 where st.session_id = p_session and st.step_id = any (v_dependents)
                   and st.state in ('done', 'skipped'))
     or exists (select 1 from private.cuisiner_cartes_en_cours(p_session, p_at) c
                 where c.step_id = any (v_dependents)) then
    return jsonb_build_object('status', 'annulation_impossible');
  end if;

  update public.cook_step_state st
     set state = 'todo', done_at = null, done_by = null
   where st.session_id = p_session and st.step_id = p_step;
  update public.cook_timer t
     set state = 'cancelled'
   where t.session_id = p_session and t.state = 'running' and t.step_id = any (v_dependents);
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'step_id', p_step, 'cancelled_at', p_at);
end $$;

create function public.cuisiner_annule_un_fait(p_session uuid, p_key uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_gesture public.cook_gesture;
  v_result jsonb;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_key is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  select * into v_gesture from public.cook_gesture g
   where g.session_id = p_session and g.key = p_key and g.kind = 'done';
  if not found then
    return jsonb_build_object('status', 'geste_introuvable');
  end if;
  if v_gesture.person_id is distinct from v_person then
    return jsonb_build_object('status', 'geste_d_un_autre_compte');
  end if;
  if v_gesture.cancelled_at is not null then
    return jsonb_build_object('status', 'ok', 'step_id', v_gesture.target_id,
                              'cancelled_at', v_gesture.cancelled_at);
  end if;
  if v_state <> 'cooking' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  v_result := private.cuisiner_annule_le_fait(p_session, v_gesture.target_id, v_now);
  if v_result ->> 'status' = 'ok' then
    update public.cook_gesture g set cancelled_at = v_now where g.session_id = p_session and g.key = p_key;
  elsif v_result ->> 'status' = 'annulation_impossible' then
    -- Le cuisinier de l'étape, pour lui montrer sa cuisine, s'il est encore celui de la personne.
    v_result := v_result || jsonb_build_object('cook_id',
      (select c.id from public.cook_step_state st
         join public.cook_session_cook c on c.session_id = st.session_id and c.rank = st.cook_index
        where st.session_id = p_session and st.step_id = v_gesture.target_id
          and private.cuisiner_rang_du_cuisinier(p_session, c.id, v_person) is not null));
  end if;
  return v_result;
end $$;

revoke all on function private.cuisiner_annule_le_fait(uuid, text, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.cuisiner_annule_un_fait(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_annule_un_fait(uuid, uuid) to authenticated;
