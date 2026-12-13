-- ═══════════════════════════════════════════════════════════════════════════
-- 0406 · LE CUISINIER DU TÉLÉPHONE (plan Cuisiner, voie session, S11a ; spec § 11.4, critère 16)
--
-- `public.cuisiner_cuisine` rend `my_cook_id` : le cuisinier que le téléphone qui lit fait agir, le sien ou le
-- cuisinier sans compte qu'il a ajouté (`p_cook`), tant qu'il est dans la cuisine. « Je m'en vais »
-- (`POST …/cooks/{cook_id}/departures`, 0396) se dit alors depuis son propre téléphone : la cuisine lue ne
-- nommait que les autres.
--
-- Choix pris seul, écrit : `my_cook_id` est nul pour une personne hors de l'équipage et pour un cuisinier parti
-- (`present` faux ou `departed_at` posé, comme les entrées du recalcul) : l'écran n'offre « Je m'en vais » qu'à
-- qui cuisine.
--
-- COMPATIBLE avec l'appli en ligne : une clé de plus dans la cuisine rendue, que l'ancienne ignore ; signature,
-- statuts et droits inchangés.
-- RETOUR ARRIÈRE : `create or replace` de `public.cuisiner_cuisine` avec sa définition de 0391.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.cuisiner_cuisine(p_session uuid, p_cook uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_reader constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_rank int;
  v_my_cook uuid;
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
  select c.id into v_my_cook
    from public.cook_session_cook c
   where c.session_id = p_session and c.rank = v_rank and c.present and c.departed_at is null;
  return jsonb_build_object('status', 'ok',
                            'kitchen', private.cuisiner_cuisine(p_session, v_rank, v_reader, v_now)
                                       || jsonb_build_object('finished', private.cuisiner_bilan(p_session),
                                                             'forced_finish',
                                                             private.cuisiner_reste_a_finir(p_session, v_now),
                                                             'my_cook_id', v_my_cook),
                            'server_now', v_now);
end $$;

revoke all on function public.cuisiner_cuisine(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_cuisine(uuid, uuid) to authenticated;
