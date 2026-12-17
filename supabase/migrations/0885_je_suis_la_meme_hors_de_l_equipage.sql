-- ═══════════════════════════════════════════════════════════════════════════
-- 0885 · « JE SUIS LÀ ! » MÊME HORS DE L'ÉQUIPAGE (vérification finale, verif-parcours : Léa, laissée éteinte dans
--        « Qui cuisine ? », lit « Tu n'es pas en cuisine. » sans aucun moyen d'entrer ; spec § 10.1, § 11.4)
--
-- `public.cuisiner_pose_l_equipage` (0340, 0895) n'écrit que les cuisiniers allumés : un membre du foyer éteint n'a
-- aucune ligne dans `cook_session_cook`, donc ni `my_cook_id` ni `my_absent_cook_id` (0922), et
-- `public.cuisiner_change_de_presence` (0396) ne peut pas le faire arriver, faute d'un cuisinier à nommer.
--
-- `public.cuisiner_arrive(p_session)`, `security definer`, appelée par la personne (`authenticated`) depuis son
-- propre téléphone ; elle rend un statut, jamais une exception pour un refus. Pendant la cuisson ou la pause :
--  - la personne a déjà son cuisinier dans la session : il revient en cuisine, comme par
--    `public.cuisiner_change_de_presence` ; déjà là, `already_done` sans rien écrire ;
--  - sinon elle entre dans l'équipage, au rang qui suit le dernier, ajoutée par elle-même. Quatre cuisiniers au
--    plus par session, partis compris (la garde de 0330) : `equipage_complet`.
-- Dans les deux cas l'époque des entrées avance et le recalcul est mis en file (`arrivee`) : une ligne insérée ne
-- déclenche pas le trigger d'arrivée de 0400, qui suit `present` ; pour un retour, il n'en ajoute pas un second.
-- Rend `{status: ok, outcome, cook_id, present: true, state}` comme `cuisiner_change_de_presence`, ou
-- `session_introuvable` (aussi pour un autre foyer), `session_etat_incompatible` (avec `state`), `aucun_foyer`.
-- L'arrivée ne reprend pas une pause : « Reprendre » reste un geste à part.
--
-- Choix pris seul, écrit : l'équipage gagne la personne, comme si elle avait été allumée ; la session suivante, qui
-- s'ouvre sur les choix de celle-ci, la compte parmi les cuisiniers.
--
-- VERROUS : le foyer (`public.verrou_du_foyer`, que la garde de `cook_session_cook` prend aussi), puis la ligne de la
-- session, puis celle du cuisinier, dans l'ordre de `public.cuisiner_change_de_presence` : deux appuis de la même
-- personne se suivent, et le second voit le cuisinier écrit par le premier.
--
-- NUMÉRO : tranche 0880-0889.
-- COMPATIBLE avec l'appli en ligne : une fonction neuve que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_arrive(uuid);` (les cuisiniers entrés restent dans l'équipage).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.cuisiner_arrive(p_session uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_cook public.cook_session_cook;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_household);
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state not in ('cooking', 'paused') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  select * into v_cook from public.cook_session_cook c
   where c.session_id = p_session and c.person_id = v_person for update;
  if found and v_cook.present and v_cook.departed_at is null then
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'cook_id', v_cook.id, 'present', true,
                              'state', v_state);
  end if;

  if found then
    update public.cook_session_cook c set present = true, departed_at = null where c.id = v_cook.id;
  else
    if (select count(*) from public.cook_session_cook c where c.session_id = p_session) >= 4 then
      return jsonb_build_object('status', 'equipage_complet');
    end if;
    insert into public.cook_session_cook (session_id, person_id, added_by, rank)
    select p_session, v_person, v_person, coalesce(max(c.rank), 0) + 1
      from public.cook_session_cook c where c.session_id = p_session
    returning * into v_cook;
  end if;
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = v_now,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  perform private.cuisiner_met_en_file_un_recalcul(p_session, 'arrivee');
  return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'cook_id', v_cook.id, 'present', true,
                            'state', v_state);
end $$;

revoke all on function public.cuisiner_arrive(uuid) from public, anon, authenticated, service_role, popote_api,
  popote_internal;
grant execute on function public.cuisiner_arrive(uuid) to authenticated;
