-- ═══════════════════════════════════════════════════════════════════════════
-- 1321 · UN APPAREIL PLEIN FAIT ATTENDRE L'ÉTAPE QUI SE FAIT SEULE (vérification du monde Cuisiner, tour 7 :
--        spec Cuisiner § 11.3)
--
-- Robot cuiseur à une place, risotto 18 min puis velouté 25 min : le plan fait attendre le velouté à la minute 18,
-- mais `private.cuisiner_demarre_les_minuteurs` lançait son minuteur dès le potimarron coupé. Deux minuteurs
-- « Robot cuiseur » tournaient ensemble, et le velouté « cuisait » dans un robot occupé. Seule la panne
-- (`available`) était vue (0740).
--
-- Désormais une étape qui se fait seule ne reçoit son minuteur que si son appareil a la place : les places des
-- étapes dont le minuteur tourne encore (même quand il sonne : tant que personne n'a dit « Sorti », le plat est
-- dedans), plus celles des étapes prêtes avant elle dans l'ordre du plan, plus les siennes, tiennent dans les
-- places de l'appareil. « Sorti » relance la fonction et l'étape qui attendait démarre. Une étape qui demande plus
-- de places que l'appareil n'en a compte pour toutes ses places, sans quoi elle n'aurait jamais de minuteur. Un
-- appareil sans ligne dans la session (aucun équipage posé) reste sans limite, comme avant. Le reste est celui de
-- 0740.
--
-- NUMÉRO : tranche 1320-1329 de corr-monde-cuisine (copilot-pretes.log).
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : aucun de plus ; la fonction suit ceux de son appelant, qui tient la ligne de la session.
-- COMPATIBLE avec l'appli en ligne : même signature ; une étape sur un appareil plein attend sans minuteur, comme
--   sur un appareil en panne, et la cuisine la montre déjà ainsi.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_demarre_les_minuteurs` de 0740 (les minuteurs posés restent).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_demarre_les_minuteurs(p_session uuid, p_at timestamptz, p_by uuid)
returns void
language sql set search_path = '' as $$
  insert into public.cook_timer
    (session_id, step_id, kind, label_code, minutes, started_at, ends_at, appliance, recipe_ids, created_by)
  select ready.session_id, ready.step_id, 'step', ready.label_code, ready.duration_min, ready.at,
         ready.at + make_interval(mins => ready.duration_min), ready.appliance, ready.recipe_ids, p_by
    from (
      select st.session_id, st.step_id, st.label_code, st.duration_min, st.appliance, st.recipe_ids, done.at,
             a.places as capacity,
             sum(least(st.places, a.places))
               over (partition by st.appliance order by st.rank, st.step_id) as wanted
        from public.cook_step_state st
       cross join lateral (
         select greatest(p_at, max(d.done_at)) as at, count(*) as done
           from public.cook_step_state d
          where d.session_id = st.session_id and d.step_id = any (st.depends_on) and d.state = 'done'
       ) done
        left join public.cook_session_appliance a
          on a.session_id = st.session_id and a.appliance_code = st.appliance
       where st.session_id = p_session
         and st.nature = 'alone'
         and st.state = 'todo'
         and done.done = cardinality(st.depends_on)
         and not exists (select 1 from public.cook_timer t
                          where t.session_id = st.session_id and t.step_id = st.step_id and t.state = 'running')
         and a.available is distinct from false
    ) ready
   where ready.capacity is null
      or ready.wanted + (select coalesce(sum(least(busy.places, ready.capacity)), 0)
                           from public.cook_timer t
                           join public.cook_step_state busy
                             on busy.session_id = t.session_id and busy.step_id = t.step_id
                          where t.session_id = ready.session_id and t.state = 'running'
                            and t.appliance = ready.appliance) <= ready.capacity;
$$;
