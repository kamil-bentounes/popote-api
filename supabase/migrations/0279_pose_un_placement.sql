-- ═══════════════════════════════════════════════════════════════════════════
-- 0279 · POSER UN PLACEMENT, RÉPONDRE À LA BULLE (plan Semaine et Frigo, W11c, MS5b ; spec § 5.1 ; B1, D11, D12)
--
-- `public.pose_un_placement(p_op, p_assignments, p_fresh_cursor)` pose chaque part sur sa case, ou ne pose rien. Statut
-- rendu, jamais une exception (convention de 0.4ter) : `ok` (`outcome` `done` ou `already_done`), `aucun_foyer`,
-- `donnees_invalides`, `identifiant_deja_utilise`, `semaine_changee`. L'heure est celle de la base, jamais du client.
--  1. L'opération d'abord : l'identifiant du client est la trace du rejeu (D12). Déjà là, même personne, même sorte, même
--     contenu (les affectations et le curseur) : `already_done`, sans rien relire ni écrire ; sinon
--     `identifiant_deja_utilise`, un seul statut, que l'identifiant soit d'un autre foyer ou d'un autre contenu.
--  2. Les verrous, dans l'ordre de 0272 : les repas visés (`private.verrouille_le_repas`, la clé de `note_un_repas`) triés
--     par personne, jour et repas ; puis les parts, celles posées et celles que portent les cases visées, triées ; puis
--     les cases existantes, triées. Deux placements qui se croisent s'attendent, jamais `40P01`.
--  3. B1 : tout ce qui a changé depuis la proposition refuse l'envoi entier, avant la moindre écriture : un repas qui
--     n'est plus « rien de prévu » à la version lue (0 sans case), passé (`fin_du_repas`), hors d'aujourd'hui à
--     aujourd'hui + 6 ou d'un convive hors du foyer ; une part d'une autre version, plus vivante, réservée (une autre
--     case, un devenir en attente), dont la date tombe le jour du repas ou avant (donc aussi une part à jeter), ou
--     congelée sur un repas de ce jour. Le bloc est annulé (l'opération comprise : un refus ne garde pas l'identifiant),
--     puis la fonction relit sur l'état propre la semaine et les faits du placement, dont la route refait la proposition.
--  4. L'écriture : une case par affectation, créée (`on conflict do nothing` : une case née entre-temps d'une écriture qui
--     ne prend pas la clé du repas compte zéro ligne, donc `semaine_changee`, jamais `23505`) ou remplie à sa version ;
--     `set_by` est la personne connectée. Puis la réponse aux parts neuves.
--
-- `public.repond_au_placement(p_op, p_choice, p_fresh_cursor)` : « Je change » (`adjust`), « Je le fais » (`manual`).
-- N'écrit que l'opération et la réponse aux parts neuves ; même rejeu.
--
-- La réponse aux parts neuves (`private.repond_aux_parts_neuves`) avance `placement_state.answered_at` jusqu'au curseur
-- rendu par la lecture, borné par la plus récente part du foyer et par l'heure de la base : un client ne masque jamais
-- une part à venir par une date lointaine, ni ne recule une réponse plus récente. Sans curseur, rien ne change.
--
-- Le contenu d'une opération est le SHA-256 du `jsonb` envoyé, le curseur en secondes : le texte d'un `jsonb` ne
-- dépend ni de l'ordre des clés ni du fuseau de la session.
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves que rien n'appelle encore ; les cases s'écrivent comme l'ancienne
-- appli les écrit (`prevu` et une part).
--
-- Retour arrière :
--   drop function public.repond_au_placement(uuid, text, timestamptz);
--   drop function public.pose_un_placement(uuid, jsonb, timestamptz);
--   drop function private.repond_aux_parts_neuves(uuid, timestamptz, timestamptz);
--   drop function private.affectations(jsonb);
--   drop function private.empreinte_d_envoi(jsonb);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.empreinte_d_envoi(p_contenu jsonb) returns bytea
language sql immutable parallel safe set search_path = pg_catalog as $$
  select sha256(convert_to(p_contenu::text, 'UTF8'))
$$;

-- Une valeur illisible (un jour, un identifiant) lève une `data_exception`, que l'appelant traduit en `donnees_invalides`.
create function private.affectations(p_assignments jsonb)
returns table (day date, meal text, person_id uuid, portion_id uuid, portion_version int, slot_version int)
language sql immutable set search_path = pg_catalog as $$
  select a.day, a.meal, a.person_id, a.portion_id, a.portion_version, a.slot_version
    from jsonb_to_recordset(p_assignments)
      as a (day date, meal text, person_id uuid, portion_id uuid, portion_version int, slot_version int)
$$;

create function private.repond_aux_parts_neuves(p_household uuid, p_cursor timestamptz, p_now timestamptz) returns void
language sql volatile set search_path = public, pg_temp as $$
  insert into public.placement_state as s (household_id, answered_at)
  select p_household, least(p_cursor, max(p.created_at), p_now)
    from public.portion p
   where p.household_id = p_household and p_cursor is not null
  having max(p.created_at) is not null
  on conflict (household_id) do update set answered_at = greatest(s.answered_at, excluded.answered_at)
$$;

create function public.pose_un_placement(p_op uuid, p_assignments jsonb, p_fresh_cursor timestamptz) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_valid boolean;
  v_count int;
  v_written int;
  v_contenu bytea;
  v_existing public.week_operation;
  v_meal record;
  v_status text;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_op is null or jsonb_typeof(p_assignments) is distinct from 'array' then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  begin
    select count(*), count(*) = count(distinct (a.person_id, a.day, a.meal)) and count(*) = count(distinct a.portion_id)
           and coalesce(bool_and(a.day is not null and a.meal in ('dejeuner', 'diner') and a.person_id is not null
                                 and a.portion_id is not null and a.portion_version is not null
                                 and a.slot_version is not null), true)
      into v_count, v_valid
      from private.affectations(p_assignments) a;
  exception when data_exception then
    v_valid := false;
  end;
  if not v_valid then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  v_contenu := private.empreinte_d_envoi(jsonb_build_object(
    'assignments', p_assignments, 'fresh_cursor', extract(epoch from p_fresh_cursor)));

  begin
    insert into public.week_operation (id, household_id, person_id, kind, contenu, created_at)
    values (p_op, v_household, v_person, 'placement', v_contenu, v_now)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.week_operation o where o.id = p_op;
      if v_existing.person_id is distinct from v_person or v_existing.kind <> 'placement'
         or v_existing.contenu <> v_contenu then
        raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
      end if;
      return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'week', public.semaine_etat());
    end if;

    for v_meal in
      select a.person_id, a.day, a.meal
        from private.affectations(p_assignments) a
        join public.user_profile u on u.id = a.person_id and u.household_id = v_household
       order by a.person_id, a.day, a.meal
    loop
      perform private.verrouille_le_repas(v_meal.person_id, v_meal.day, v_meal.meal);
    end loop;
    perform 1
       from public.portion p
      where p.household_id = v_household
        and p.id in (select a.portion_id from private.affectations(p_assignments) a
                     union all
                     select s.portion_id
                       from private.affectations(p_assignments) a
                       join public.meal_slot s
                         on s.household_id = v_household and s.user_profile_id = a.person_id and s.day = a.day
                        and s.meal = a.meal)
      order by p.id
        for update;
    perform 1
       from public.meal_slot s
       join private.affectations(p_assignments) a
         on s.user_profile_id = a.person_id and s.day = a.day and s.meal = a.meal
      where s.household_id = v_household
      order by s.id
        for update of s;

    if exists (
      with repas as (
        select * from private.repas_effectifs(v_household, v_today, v_today + 6, v_now)
      ), reservees as (
        select r.portion_id from private.parts_reservees(v_household, v_now) r
      )
      select 1
        from private.affectations(p_assignments) a
        left join repas r on r.person_id = a.person_id and r.day = a.day and r.meal = a.meal
        left join public.portion p on p.id = a.portion_id and p.household_id = v_household
       where r.person_id is null or r.state <> 'nothing_planned' or r.passed or r.version <> a.slot_version
          or p.id is null or p.version <> a.portion_version or p.state not in ('au_frais', 'decongelee')
          or a.day >= p.due_on
          or (p.location = 'congelateur' and p.state = 'au_frais' and a.day = v_today)
          or p.id in (select v.portion_id from reservees v)
    ) then
      raise exception 'semaine_changee' using errcode = 'PR001';
    end if;

    update public.meal_slot s
       set state = 'prevu', portion_id = a.portion_id, away = false, set_by = v_person
      from private.affectations(p_assignments) a
     where s.household_id = v_household and s.user_profile_id = a.person_id and s.day = a.day and s.meal = a.meal
       and s.version = a.slot_version;
    get diagnostics v_written = row_count;
    insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, set_by)
    select v_household, a.person_id, a.day, a.meal, 'prevu', a.portion_id, v_person
      from private.affectations(p_assignments) a
     where a.slot_version = 0
    on conflict (household_id, user_profile_id, day, meal) do nothing;
    get diagnostics v_count = row_count;
    if v_written + v_count <> jsonb_array_length(p_assignments) then
      raise exception 'semaine_changee' using errcode = 'PR001';
    end if;

    perform private.repond_aux_parts_neuves(v_household, p_fresh_cursor, v_now);
    return jsonb_build_object('status', 'ok', 'outcome', 'done', 'week', public.semaine_etat());
  -- `PR001` : un refus de cette fonction ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    get stacked diagnostics v_status = message_text;
  end;
  if v_status = 'semaine_changee' then
    return jsonb_build_object('status', v_status, 'week', public.semaine_etat(), 'facts', public.placement_etat(null));
  end if;
  return jsonb_build_object('status', v_status);
end $$;
comment on function public.pose_un_placement(uuid, jsonb, timestamptz) is
  'Pose chaque part sur sa case, ou rien si la semaine a changé depuis la proposition (B1) ; l''identifiant est la trace du rejeu.';

create function public.repond_au_placement(p_op uuid, p_choice text, p_fresh_cursor timestamptz) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_contenu bytea;
  v_existing public.week_operation;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_op is null or not coalesce(p_choice in ('adjust', 'manual'), false) then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  v_contenu := private.empreinte_d_envoi(jsonb_build_object(
    'choice', p_choice, 'fresh_cursor', extract(epoch from p_fresh_cursor)));

  insert into public.week_operation (id, household_id, person_id, kind, contenu, created_at)
  values (p_op, v_household, v_person, 'placement_answer', v_contenu, v_now)
  on conflict (id) do nothing;
  if not found then
    select * into v_existing from public.week_operation o where o.id = p_op;
    if v_existing.person_id is distinct from v_person or v_existing.kind <> 'placement_answer'
       or v_existing.contenu <> v_contenu then
      return jsonb_build_object('status', 'identifiant_deja_utilise');
    end if;
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'week', public.semaine_etat());
  end if;

  perform private.repond_aux_parts_neuves(v_household, p_fresh_cursor, v_now);
  return jsonb_build_object('status', 'ok', 'outcome', 'done', 'week', public.semaine_etat());
end $$;
comment on function public.repond_au_placement(uuid, text, timestamptz) is
  'Répond à la bulle du placement (« Je change », « Je le fais ») : la trace du rejeu et la réponse aux parts neuves.';

revoke all on function private.empreinte_d_envoi(jsonb), private.affectations(jsonb),
  private.repond_aux_parts_neuves(uuid, timestamptz, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.pose_un_placement(uuid, jsonb, timestamptz),
  public.repond_au_placement(uuid, text, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.pose_un_placement(uuid, jsonb, timestamptz),
  public.repond_au_placement(uuid, text, timestamptz) to authenticated;
