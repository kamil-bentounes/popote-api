-- ═══════════════════════════════════════════════════════════════════════════
-- 0520 · L'ÉCOUTE EN MAINS LIBRES ET LE RETOUR EN CUISINE (plan Cuisiner, A17, critères 52 et 16 ; spec § 11.4, § 11.5)
--
--  - Un seul appareil à la fois écoute en mains libres par session (critère 52). L'appareil est la session de
--    connexion (`login_session.id`) qui fait la requête, jamais un identifiant donné par le client.
--    `public.cuisiner_prend_l_ecoute(p_session, p_device)` prend l'écoute pour 60 s, ou la prolonge : l'écran la
--    reprend toutes les 20 s tant qu'il écoute. Un autre appareil qui écoute encore rend `mains_libres_prises` avec
--    la personne qui écoute (« … écoute déjà sur son téléphone. »).
--    `public.cuisiner_rend_l_ecoute(p_session, p_device)` la rend ; rendre celle d'un autre ne fait rien.
--    `public.cuisiner_qui_ecoute(p_session, p_device)` dit qui écoute (nul : personne), pour la cuisine lue.
--  - `public.cuisiner_cuisine` rend aussi `my_absent_cook_id` : le cuisinier du téléphone quand il n'est pas en
--    cuisine (parti, ou décoché au départ). « Je suis là ! » se dit alors depuis son propre téléphone par
--    `POST …/cooks/{my_absent_cook_id}/arrivals` (0396) : `my_cook_id` est nul une fois parti (0406).
--
-- Choix pris seuls, écrits :
--  - L'écoute ne vaut que pendant la cuisson ou la pause, et seulement tant que le bail court, que la session de
--    connexion qui la tient est vivante et que sa personne est du foyer : une déconnexion, un départ du foyer ou
--    un écran fermé sans rendre l'écoute la libèrent au plus tard 60 s après, sans rien à purger.
--  - Rendre l'écoute marche dans tout état de la session : un écran qui se ferme après la fin la rend sans refus.
--  - Prendre l'écoute n'est pas un geste de cuisine ni un changement de la session : ni l'époque des entrées du
--    plan, ni l'heure du dernier geste, ni la `version` (l'`ETag` de la session) ne bougent. La garde de 0330
--    avance la version à toute modification : elle la garde quand seule l'écoute change, sans quoi la reprise
--    de toutes les 20 s périmerait l'`ETag` de la session sans cesse.
--  - Pas de clé étrangère de `hands_free_device` vers `login_session` : la suppression d'une session attendrait
--    alors la ligne de la cuisine sous un verrou de personne, l'ordre inverse de celui de ces fonctions.
--
-- VERROUS : la ligne de la session seule (`for update`) : deux appareils qui la prennent en même temps se suivent,
-- le second voit l'écoute du premier. La session de connexion est lue sans verrou : sa fin libère l'écoute à la
-- lecture.
--
-- DROITS : les trois fonctions publiques, `security definer`, à `authenticated` seul ; l'aide privée et la garde, à
-- personne.
-- La colonne neuve suit les droits de `cook_session` (`select` à `authenticated` sous la RLS du foyer).
-- COMPATIBLE avec l'appli en ligne : une colonne nulle par défaut (pas de réécriture), des fonctions neuves, et une
-- clé de plus dans la cuisine rendue, que l'ancienne ignore ; signature, statuts et droits de
-- `public.cuisiner_cuisine` inchangés.
-- RETOUR ARRIÈRE :
--   drop function public.cuisiner_qui_ecoute(uuid, uuid), public.cuisiner_rend_l_ecoute(uuid, uuid),
--     public.cuisiner_prend_l_ecoute(uuid, uuid), private.cuisiner_l_ecoute(uuid, uuid, timestamptz);
--   `create or replace` de `public.cuisiner_cuisine` avec sa définition de 0406, et de
--     `private.cuisiner_garde_la_session` avec celle de 0330 ;
--   update public.cook_session set hands_free_device = null where hands_free_device is not null;
--   alter table public.cook_session drop column hands_free_until;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.cook_session add column hands_free_until timestamptz;

create or replace function private.cuisiner_garde_la_session() returns trigger
language plpgsql set search_path = '' as $$
begin
  if tg_op = 'INSERT' then
    if new.state <> 'menu' then
      raise exception 'une session naît au menu, pas en %', new.state using errcode = 'check_violation';
    end if;
    new.version := 1;
    return new;
  end if;
  if new.household_id is distinct from old.household_id or new.created_on is distinct from old.created_on then
    raise exception 'le foyer et le jour de création d''une session ne changent pas' using errcode = 'check_violation';
  end if;
  if new.state <> old.state and not exists (
       select 1 from public.cook_session_transition t where t.from_state = old.state and t.to_state = new.state) then
    raise exception 'transition de session interdite : % -> %', old.state, new.state using errcode = 'check_violation';
  end if;
  if (new.hands_free_device, new.hands_free_until) is distinct from (old.hands_free_device, old.hands_free_until)
     and to_jsonb(new) - array['hands_free_device', 'hands_free_until']
         = to_jsonb(old) - array['hands_free_device', 'hands_free_until'] then
    return new;
  end if;
  new.version := old.version + 1;
  return new;
end $$;

-- L'appareil qui écoute la session du foyer et sa personne, ou aucune ligne.
create function private.cuisiner_l_ecoute(p_session uuid, p_household uuid, p_now timestamptz)
returns table (device uuid, person_id uuid)
language sql stable set search_path = '' as $$
  select s.hands_free_device, l.person_id
    from public.cook_session s
    join public.login_session l on l.id = s.hands_free_device
    join public.user_profile p on p.id = l.person_id and p.household_id = s.household_id
   where s.id = p_session and s.household_id = p_household
     and s.state in ('cooking', 'paused') and s.hands_free_until > p_now
     and l.revoked_at is null and l.expires_at > pg_catalog.now() and l.absolute_expires_at > pg_catalog.now();
$$;

create function public.cuisiner_prend_l_ecoute(p_session uuid, p_device uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_listener record;
  v_renewed boolean;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_device is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform 1 from public.login_session l
   where l.id = p_device and l.person_id = v_person and l.revoked_at is null
     and l.expires_at > pg_catalog.now() and l.absolute_expires_at > pg_catalog.now();
  if not found then
    return jsonb_build_object('status', 'session_inconnue');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state not in ('cooking', 'paused') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  select * into v_listener from private.cuisiner_l_ecoute(p_session, v_household, v_now);
  v_renewed := found;
  if v_renewed and v_listener.device <> p_device then
    return jsonb_build_object('status', 'mains_libres_prises',
                              'listener', jsonb_build_object('person_id', v_listener.person_id, 'mine', false));
  end if;

  update public.cook_session s
     set hands_free_device = p_device, hands_free_until = v_now + interval '60 seconds'
   where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'outcome', case when v_renewed then 'renewed' else 'taken' end,
                            'expires_at', v_now + interval '60 seconds');
end $$;

create function public.cuisiner_rend_l_ecoute(p_session uuid, p_device uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_device uuid;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_device is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  -- Morte ou vivante, la session de connexion doit être celle de la personne : personne ne rend l'écoute d'un autre.
  perform 1 from public.login_session l where l.id = p_device and l.person_id = v_person;
  if not found then
    return jsonb_build_object('status', 'session_inconnue');
  end if;
  select s.hands_free_device into v_device from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_device is distinct from p_device then
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done');
  end if;

  update public.cook_session s set hands_free_device = null, hands_free_until = null where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'outcome', 'released');
end $$;

create function public.cuisiner_qui_ecoute(p_session uuid, p_device uuid)
returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_listener record;
begin
  if v_person is null or v_household is null then
    return null;
  end if;
  select * into v_listener from private.cuisiner_l_ecoute(p_session, v_household, public.maintenant());
  if not found then
    return null;
  end if;
  return jsonb_build_object('person_id', v_listener.person_id,
                            'mine', v_listener.device = p_device and v_listener.person_id = v_person);
end $$;

create or replace function public.cuisiner_cuisine(p_session uuid, p_cook uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_reader constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_rank int;
  v_cook uuid;
  v_in_the_kitchen boolean;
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
  select c.id, c.present and c.departed_at is null into v_cook, v_in_the_kitchen
    from public.cook_session_cook c
   where c.session_id = p_session and c.rank = v_rank;
  return jsonb_build_object('status', 'ok',
                            'kitchen', private.cuisiner_cuisine(p_session, v_rank, v_reader, v_now)
                                       || jsonb_build_object('finished', private.cuisiner_bilan(p_session),
                                                             'forced_finish',
                                                             private.cuisiner_reste_a_finir(p_session, v_now),
                                                             'my_cook_id',
                                                             case when v_in_the_kitchen then v_cook end,
                                                             'my_absent_cook_id',
                                                             case when not v_in_the_kitchen then v_cook end),
                            'server_now', v_now);
end $$;

revoke all on function private.cuisiner_garde_la_session(),
                       private.cuisiner_l_ecoute(uuid, uuid, timestamptz),
                       public.cuisiner_prend_l_ecoute(uuid, uuid),
                       public.cuisiner_rend_l_ecoute(uuid, uuid),
                       public.cuisiner_qui_ecoute(uuid, uuid),
                       public.cuisiner_cuisine(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_prend_l_ecoute(uuid, uuid),
                          public.cuisiner_rend_l_ecoute(uuid, uuid),
                          public.cuisiner_qui_ecoute(uuid, uuid),
                          public.cuisiner_cuisine(uuid, uuid)
  to authenticated;
