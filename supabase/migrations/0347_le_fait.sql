-- ═══════════════════════════════════════════════════════════════════════════
-- 0347 · « FAIT » SUR LA CARTE EN COURS (plan Cuisiner, voie session, S8c1 ; spec § 11.2, K11 ; critères 14, 32, 45)
--
--  - `private.cuisiner_rang_du_cuisinier(p_session, p_cook, p_person)` : le rang du cuisinier qu'une personne peut
--    faire agir, le sien (`p_cook` nul) ou un cuisinier sans compte qu'elle a ajouté (A14) ; nul sinon.
--    `public.cuisiner_cuisine` le lit aussi.
--  - `private.cuisiner_fait(p_session, p_cook, p_step, p_by, p_at)` : marque faite l'étape si elle est la carte en
--    cours du cuisinier, démarre les minuteurs qu'elle libère, avance l'époque des entrées du plan (T3 : un
--    recalcul lu avant ce geste ne se pose plus) et l'heure du dernier geste. Sous les verrous de l'appelant.
--  - `public.cuisiner_fait(p_session, p_key, p_cook, p_step)` : le geste en ligne, à `maintenant()`. Une clé déjà
--    vue rend son résultat gardé, à la personne d'origine seule, avant tout autre contrôle ; un refus ne garde rien.
--
-- VERROUS (A4) : la ligne de la session, puis toutes ses étapes par `step_id`, puis les minuteurs qu'il crée.
-- Deux « Fait » de la même session s'écrivent l'un après l'autre.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves ; `public.cuisiner_cuisine` garde sa signature et ses
-- réponses.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_fait(uuid, uuid, uuid, text),
--   private.cuisiner_fait(uuid, int, text, uuid, timestamptz);`, puis `create or replace` de
--   `public.cuisiner_cuisine` avec sa définition de 0346, puis
--   `drop function private.cuisiner_rang_du_cuisinier(uuid, uuid, uuid);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_rang_du_cuisinier(p_session uuid, p_cook uuid, p_person uuid)
returns int
language sql stable set search_path = '' as $$
  select c.rank
    from public.cook_session_cook c
   where c.session_id = p_session
     and case when p_cook is null then c.person_id = p_person
              else c.id = p_cook and (c.person_id = p_person or (c.person_id is null and c.added_by = p_person))
         end;
$$;

create or replace function public.cuisiner_cuisine(p_session uuid, p_cook uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_reader constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_rank int;
begin
  if v_reader is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform 1 from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  v_rank := private.cuisiner_rang_du_cuisinier(p_session, p_cook, v_reader);
  -- Un cuisinier inconnu reçoit le même refus qu'un cuisinier d'un autre : rien ne dit lequel existe.
  if p_cook is not null and v_rank is null then
    return jsonb_build_object('status', 'geste_d_un_autre_compte');
  end if;
  return jsonb_build_object('status', 'ok',
                            'kitchen', private.cuisiner_cuisine(p_session, v_rank, v_reader, v_now),
                            'server_now', v_now);
end $$;

create function private.cuisiner_fait(p_session uuid, p_cook int, p_step text, p_by uuid, p_at timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_owner int;
begin
  perform 1 from private.cuisiner_cartes_en_cours(p_session, p_at) c
   where c.cook_index = p_cook and c.step_id = p_step;
  if not found then
    select st.cook_index into v_owner from public.cook_step_state st
     where st.session_id = p_session and st.step_id = p_step;
    -- L'étape d'un autre cuisinier lui reste ; toute autre étape veut dire que l'écran lisait un autre plan.
    if v_owner is distinct from p_cook and v_owner is not null then
      return jsonb_build_object('status', 'etape_deja_prise');
    end if;
    return jsonb_build_object('status', 'plan_perime');
  end if;

  update public.cook_step_state st
     set state = 'done', done_at = p_at, done_by = p_by
   where st.session_id = p_session and st.step_id = p_step;
  perform private.cuisiner_demarre_les_minuteurs(p_session, p_at, p_by);
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1, last_gesture_at = p_at,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'step_id', p_step, 'done_at', p_at);
end $$;

create function public.cuisiner_fait(p_session uuid, p_key uuid, p_cook uuid, p_step text)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_gesture public.cook_gesture;
  v_rank int;
  v_result jsonb;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_key is null or p_step is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  select * into v_gesture from public.cook_gesture g where g.session_id = p_session and g.key = p_key;
  if found then
    if v_gesture.person_id is distinct from v_person then
      return jsonb_build_object('status', 'geste_d_un_autre_compte');
    end if;
    if v_gesture.kind <> 'done' or v_gesture.target_id <> p_step then
      return jsonb_build_object('status', 'identifiant_pris');
    end if;
    return v_gesture.result;
  end if;

  if v_state <> 'cooking' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  v_rank := private.cuisiner_rang_du_cuisinier(p_session, p_cook, v_person);
  if v_rank is null then
    return jsonb_build_object('status', 'geste_d_un_autre_compte');
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  v_result := private.cuisiner_fait(p_session, v_rank, p_step, v_person, v_now);
  if v_result ->> 'status' = 'ok' then
    insert into public.cook_gesture (session_id, key, person_id, kind, target_id, at, result)
    values (p_session, p_key, v_person, 'done', p_step, v_now, v_result);
  end if;
  return v_result;
end $$;

revoke all on function private.cuisiner_rang_du_cuisinier(uuid, uuid, uuid),
                       private.cuisiner_fait(uuid, int, text, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.cuisiner_fait(uuid, uuid, uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_fait(uuid, uuid, uuid, text) to authenticated;
