-- ═══════════════════════════════════════════════════════════════════════════
-- 0284 · SORTIR ET CONGELER DES PARTS CHOISIES (plan Semaine et Frigo, W15b, MS10b ; spec § 4.6, § 9 et § 10 ; B3,
-- D10 ; critères 12, 14, 45, 50 et 60)
--
-- Deux gestes de la fiche d'un plat, bâtis comme « Jeter » (0283) et sur ses étapes : le geste et son rejeu
-- (`private.ouvre_un_geste`), les verrous (`private.verrouille_les_parts`), l'avant (`private.avant_des_parts`,
-- `private.note_les_parts`), l'annulation (`public.annule_un_geste`, 30 s). Chacun a un cœur `private` et une enveloppe
-- `public` `security definer` qui ajoute le plat relu (`public.plat_detail`) ; statut rendu, jamais une exception.
-- Sous les verrous, une part absente du plat ou d'une autre version refuse tout (`parts_changees`) ; puis une part que
-- le geste ne peut pas prendre refuse tout aussi (`part_non_eligible`, `parts[{portion_id, reason}]`, triées).
--
-- `public.sort_des_parts(p_gesture, p_dish, p_parts)` (§ 4.6) : une part bonne du congélateur, pas à son dernier jour
-- (`take_out_too_late`, critère 60 : sortie, elle a encore ses deux jours) ; sinon `eaten`, `discarded`, `to_discard`,
-- `not_frozen`. Elle passe au frigo, `decongelee`, sortie aujourd'hui, à manger le lendemain au plus tard ; elle garde
-- son repas. `offers` : « Sortie ! Je la mets à demain midi ? » (l'acceptation passe par `meal-changes`).
--
-- `public.congele_des_parts(p_gesture, p_dish, p_parts, p_release_planned)` (B3) : ce que `private.refus_de_congeler`
-- (0275) permet, « à vérifier » compris, et jamais une part déjà sortie, même remise « au frais » (`taken_out`). Elle
-- passe au congélateur pour 90 jours ; sa question « Et ta part ? » (D20) a sa réponse. `p_release_planned` est la
-- réponse à « Je les retire de lundi soir ? » : oui, les cases `prevu` qui la portaient la lâchent (`released_meals`) ;
-- non, elle garde son repas, et « à sortir » la rappellera. Son contenu entre dans l'empreinte du geste.
--
-- L'annulation (0283) rend l'avant : une part sortie revient au congélateur avec sa date (seule exception à D5), une part
-- congelée revient au frigo, au frais. Les repas lâchés ne reprennent pas la part.
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves que rien n'appelle encore ; les parts changent de lieu comme
-- l'ancienne appli les déplace, et ses déclencheurs posent ce qu'elle lit (`expires_at`, le journal).
--
-- Retour arrière :
--   drop function public.congele_des_parts(uuid, uuid, jsonb, boolean), public.sort_des_parts(uuid, uuid, jsonb),
--     private.congele_les_parts(uuid, uuid, uuid, uuid, jsonb, boolean, timestamptz),
--     private.sort_les_parts(uuid, uuid, uuid, uuid, jsonb, timestamptz), private.offres_de_repas(uuid, uuid, uuid[], timestamptz),
--     private.parts_ont_change(uuid, uuid, jsonb), private.refus_de_sortir(text, text, date, date);
--   les parts sorties ou congelées le restent.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Ce que les deux gestes partagent ─────────────────────────────────────────────────────────────────────
-- Sous les verrous : une part envoyée n'est plus du plat du foyer, ou plus à la version lue.
create function private.parts_ont_change(p_household uuid, p_dish uuid, p_parts jsonb) returns boolean
language sql stable set search_path = public, pg_temp as $$
  select exists (select 1
                   from private.parts_du_geste(p_parts) c
                   left join public.portion p
                     on p.id = c.portion_id and p.household_id = p_household and p.dish_id = p_dish
                  where p.id is null or p.version <> c.version)
$$;

-- ── 2. Sortir ───────────────────────────────────────────────────────────────────────────────────────────────
-- § 4.6 : une part bonne du congélateur, qui aurait encore ses deux jours une fois sortie. Null : elle sort.
create function private.refus_de_sortir(p_location text, p_state text, p_due_on date, p_today date) returns text
language sql stable set search_path = pg_catalog as $$
  select case
    when p_state = 'mangee' then 'eaten'
    when p_state = 'jetee' then 'discarded'
    when p_due_on <= p_today then 'to_discard'
    when p_location <> 'congelateur' then 'not_frozen'
    when p_due_on < p_today + g.sortie then 'take_out_too_late' end
    from private.durees_de_garde() g
$$;

-- « Sortie ! Je la mets à demain midi ? » : chaque part sortie qu'aucun repas ne réserve, dans l'ordre des identifiants,
-- reçoit un repas encore vide de demain de la personne qui l'a sortie, dans l'ordre du jour ; une case ne porte qu'une
-- part, donc une part de plus que de repas vides n'a pas d'offre.
create function private.offres_de_repas(p_person uuid, p_household uuid, p_ids uuid[], p_now timestamptz) returns jsonb
language sql stable set search_path = public, pg_temp as $$
  with libres as (
    select l.id, row_number() over (order by l.id) as rang
      from (select unnest(p_ids) except select r.portion_id from private.parts_reservees(p_household, p_now) r) l (id)
  ), vides as (
    select v.day, v.meal, v.version, row_number() over (order by v.day, v.meal = 'diner') as rang
      from private.repas_vides(p_person, private.jour_de_paris(p_now) + 1, 1, p_now) v
  )
  select coalesce(jsonb_agg(jsonb_build_object('portion_id', l.id, 'day', v.day, 'meal', private.repas_de_l_api(v.meal),
                                               'person_id', p_person, 'slot_version', v.version)
                            order by l.rang), '[]')
    from libres l
    join vides v on v.rang = l.rang
$$;

create function private.sort_les_parts(p_person uuid, p_household uuid, p_gesture uuid, p_dish uuid, p_parts jsonb,
                                       p_now timestamptz) returns jsonb
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_ids constant uuid[] := private.identifiants_du_geste(p_parts);
  v_today constant date := private.jour_de_paris(p_now);
  v_replay jsonb;
  v_ineligible jsonb;
  v_before jsonb;
  v_refusal jsonb;
begin
  if p_gesture is null or p_dish is null or v_ids is null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;

  begin
    v_replay := private.ouvre_un_geste(p_person, p_household, p_gesture, 'take_out',
                                       private.empreinte_d_envoi(jsonb_build_object('dish', p_dish, 'parts', p_parts)), p_now);
    if v_replay is not null then
      return v_replay || case when v_replay ->> 'status' = 'ok' then '{"offers": []}'::jsonb else '{}' end;
    end if;

    if not exists (select 1 from public.portion p where p.household_id = p_household and p.dish_id = p_dish) then
      v_refusal := jsonb_build_object('status', 'introuvable');
      raise exception 'introuvable' using errcode = 'PR001';
    end if;

    perform private.verrouille_les_parts(p_household, v_ids);
    if private.parts_ont_change(p_household, p_dish, p_parts) then
      v_refusal := jsonb_build_object('status', 'parts_changees');
      raise exception 'parts_changees' using errcode = 'PR001';
    end if;
    select jsonb_agg(jsonb_build_object('portion_id', p.id, 'reason', r.reason) order by p.id)
      into v_ineligible
      from public.portion p
     cross join lateral (select private.refus_de_sortir(p.location, p.state, p.due_on, v_today) as reason) r
     where p.id = any(v_ids) and r.reason is not null;
    if v_ineligible is not null then
      v_refusal := jsonb_build_object('status', 'part_non_eligible', 'parts', v_ineligible);
      raise exception 'part_non_eligible' using errcode = 'PR001';
    end if;

    v_before := private.avant_des_parts(v_ids);
    update public.portion p
       set location = 'frigo', state = 'decongelee', taken_out_on = v_today, due_on = v_today + g.sortie
      from private.durees_de_garde() g
     where p.id = any(v_ids);
    perform private.note_les_parts(p_gesture, v_ids, v_before);

    return jsonb_build_object('status', 'ok', 'outcome', 'done', 'gesture_id', p_gesture,
                              'undo_until', p_now + private.fenetre_annuler_un_geste(),
                              'offers', private.offres_de_repas(p_person, p_household, v_ids, p_now));
  -- `PR001` : un refus de cette fonction, dit dans `v_refusal` ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    null;
  end;
  return v_refusal;
end $$;

create function public.sort_des_parts(p_gesture uuid, p_dish uuid, p_parts jsonb) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_result jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_result := private.sort_les_parts(v_me, v_household, p_gesture, p_dish, p_parts, public.maintenant());
  if v_result ->> 'status' in ('ok', 'parts_changees', 'part_non_eligible') then
    return v_result || jsonb_build_object('dish', public.plat_detail(p_dish));
  end if;
  return v_result;
end $$;
comment on function public.sort_des_parts(uuid, uuid, jsonb) is
  'Sort du congélateur des parts choisies d''un plat, tout ou rien ; propose un repas de demain aux parts sans repas.';

-- ── 3. Congeler ─────────────────────────────────────────────────────────────────────────────────────────────
create function private.congele_les_parts(p_person uuid, p_household uuid, p_gesture uuid, p_dish uuid, p_parts jsonb,
                                          p_release_planned boolean, p_now timestamptz) returns jsonb
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_ids constant uuid[] := private.identifiants_du_geste(p_parts);
  v_today constant date := private.jour_de_paris(p_now);
  v_replay jsonb;
  v_ineligible jsonb;
  v_before jsonb;
  v_released jsonb := '[]';
  v_refusal jsonb;
begin
  if p_gesture is null or p_dish is null or v_ids is null or p_release_planned is null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;

  begin
    v_replay := private.ouvre_un_geste(p_person, p_household, p_gesture, 'freeze',
                                       private.empreinte_d_envoi(jsonb_build_object(
                                         'dish', p_dish, 'parts', p_parts, 'release_planned', p_release_planned)), p_now);
    if v_replay is not null then
      return v_replay || case when v_replay ->> 'status' = 'ok' then '{"released_meals": []}'::jsonb else '{}' end;
    end if;

    if not exists (select 1 from public.portion p where p.household_id = p_household and p.dish_id = p_dish) then
      v_refusal := jsonb_build_object('status', 'introuvable');
      raise exception 'introuvable' using errcode = 'PR001';
    end if;

    perform private.verrouille_les_parts(p_household, v_ids);
    if private.parts_ont_change(p_household, p_dish, p_parts) then
      v_refusal := jsonb_build_object('status', 'parts_changees');
      raise exception 'parts_changees' using errcode = 'PR001';
    end if;
    -- `refus_de_congeler` lit l'état : une part sortie que l'ancienne appli a remise « au frais » garde son jour de sortie.
    select jsonb_agg(jsonb_build_object('portion_id', p.id, 'reason', r.reason) order by p.id)
      into v_ineligible
      from public.portion p
     cross join lateral (
       select coalesce(private.refus_de_congeler(p.location, p.state, p.due_on, p.recipe_id, p.cooked_on, v_today),
                       case when p.taken_out_on is not null then 'taken_out' end) as reason) r
     where p.id = any(v_ids) and r.reason is not null;
    if v_ineligible is not null then
      v_refusal := jsonb_build_object('status', 'part_non_eligible', 'parts', v_ineligible);
      raise exception 'part_non_eligible' using errcode = 'PR001';
    end if;

    v_before := private.avant_des_parts(v_ids);
    if p_release_planned then
      v_released := private.lache_les_cases(p_household, v_ids);
    end if;
    delete from public.part_fate_pending f where f.portion_id = any(v_ids);
    update public.portion p
       set location = 'congelateur', frozen_at = p_now, due_on = v_today + g.congelateur
      from private.durees_de_garde() g
     where p.id = any(v_ids);
    perform private.note_les_parts(p_gesture, v_ids, v_before);

    return jsonb_build_object('status', 'ok', 'outcome', 'done', 'gesture_id', p_gesture,
                              'undo_until', p_now + private.fenetre_annuler_un_geste(), 'released_meals', v_released);
  -- `PR001` : un refus de cette fonction, dit dans `v_refusal` ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    null;
  end;
  return v_refusal;
end $$;

create function public.congele_des_parts(p_gesture uuid, p_dish uuid, p_parts jsonb, p_release_planned boolean)
returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_result jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_result := private.congele_les_parts(v_me, v_household, p_gesture, p_dish, p_parts, p_release_planned,
                                        public.maintenant());
  if v_result ->> 'status' in ('ok', 'parts_changees', 'part_non_eligible') then
    return v_result || jsonb_build_object('dish', public.plat_detail(p_dish));
  end if;
  return v_result;
end $$;
comment on function public.congele_des_parts(uuid, uuid, jsonb, boolean) is
  'Congèle des parts choisies d''un plat pour 90 jours, tout ou rien ; lâche leurs repas prévus si on le demande.';

revoke all on function private.parts_ont_change(uuid, uuid, jsonb), private.refus_de_sortir(text, text, date, date),
  private.offres_de_repas(uuid, uuid, uuid[], timestamptz),
  private.sort_les_parts(uuid, uuid, uuid, uuid, jsonb, timestamptz),
  private.congele_les_parts(uuid, uuid, uuid, uuid, jsonb, boolean, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.sort_des_parts(uuid, uuid, jsonb), public.congele_des_parts(uuid, uuid, jsonb, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.sort_des_parts(uuid, uuid, jsonb), public.congele_des_parts(uuid, uuid, jsonb, boolean)
  to authenticated;
