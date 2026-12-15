-- ═══════════════════════════════════════════════════════════════════════════
-- 0861 · « ANNULER » N'EST OFFERT QUE S'IL RÉUSSIT (spec § 11.2 ; critères 14, 31)
--
-- L'écran offrait « Annuler » sous un « Fait » que la base refusait déjà d'annuler (l'étape d'après donnée à
-- un cuisinier) : le bouton échouait à coup sûr. La règle de 0348 sort dans une fonction, que l'annulation et
-- la lecture de la cuisine partagent.
--
--  - `private.cuisiner_etapes_dependantes(p_session, p_step)` : les étapes qui en dépendent, même de loin.
--  - `private.cuisiner_fait_annulable(p_session, p_step, p_cards)` : l'étape est faite et aucune étape qui en
--    dépend n'est finie ni l'une des cartes en cours `p_cards`.
--  - `private.cuisiner_annule_le_fait` : redite avec elles, même comportement.
--  - `public.cuisiner_faits_annulables(p_session)` : les clés des « Fait » de la personne qu'« Annuler »
--    réussirait à `maintenant()` ; vide hors de la cuisson ou hors du foyer. Lue avec la cuisine.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves, et une fonction redite sans changer ce qu'elle rend.
-- RETOUR ARRIÈRE : redire `private.cuisiner_annule_le_fait` de 0348, puis
--   `drop function public.cuisiner_faits_annulables(uuid),
--   private.cuisiner_fait_annulable(uuid, text, text[]), private.cuisiner_etapes_dependantes(uuid, text);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_etapes_dependantes(p_session uuid, p_step text)
returns text[]
language sql stable set search_path = '' as $$
  with recursive dependent (step_id) as (
    select st.step_id from public.cook_step_state st
     where st.session_id = p_session and p_step = any (st.depends_on)
    union
    select st.step_id from public.cook_step_state st
      join dependent d on d.step_id = any (st.depends_on)
     where st.session_id = p_session
  )
  select coalesce(array_agg(d.step_id), '{}') from dependent d
$$;

-- Une étape donnée à un cuisinier, même pas commencée, a peut-être déjà été lue : elle ne se reprend pas.
create function private.cuisiner_fait_annulable(p_session uuid, p_step text, p_cards text[])
returns boolean
language sql stable set search_path = '' as $$
  select exists (
    select 1 from public.cook_step_state st
     where st.session_id = p_session and st.step_id = p_step and st.state = 'done'
  ) and not exists (
    select 1 from public.cook_step_state st
     where st.session_id = p_session
       and st.step_id = any (private.cuisiner_etapes_dependantes(p_session, p_step))
       and (st.state in ('done', 'skipped') or st.step_id = any (p_cards))
  )
$$;

create or replace function private.cuisiner_annule_le_fait(p_session uuid, p_step text, p_at timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
begin
  if not private.cuisiner_fait_annulable(
    p_session, p_step, array(select c.step_id from private.cuisiner_cartes_en_cours(p_session, p_at) c)
  ) then
    return jsonb_build_object('status', 'annulation_impossible');
  end if;

  update public.cook_step_state st
     set state = 'todo', done_at = null, done_by = null
   where st.session_id = p_session and st.step_id = p_step;
  update public.cook_timer t
     set state = 'cancelled'
   where t.session_id = p_session and t.state = 'running'
     and t.step_id = any (private.cuisiner_etapes_dependantes(p_session, p_step));
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'step_id', p_step, 'cancelled_at', p_at);
end $$;

create function public.cuisiner_faits_annulables(p_session uuid)
returns uuid[]
language sql stable security definer set search_path = '' as $$
  with cooking as (
    select s.id from public.cook_session s
     where s.id = p_session and s.household_id = public.current_household() and s.state = 'cooking'
  ), cards as (
    select array(
      select c.step_id from cooking, private.cuisiner_cartes_en_cours(cooking.id, public.maintenant()) c
    ) as step_ids
  )
  select coalesce(array_agg(g.key order by g.at, g.key), '{}')
    from cooking
    join public.cook_gesture g on g.session_id = cooking.id
   cross join cards
   where g.person_id = auth.uid() and g.kind = 'done' and g.cancelled_at is null
     and private.cuisiner_fait_annulable(cooking.id, g.target_id, cards.step_ids)
$$;

revoke all on function private.cuisiner_etapes_dependantes(uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function private.cuisiner_fait_annulable(uuid, text, text[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.cuisiner_faits_annulables(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_faits_annulables(uuid) to authenticated;
