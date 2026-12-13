-- ═══════════════════════════════════════════════════════════════════════════
-- 0287 · RATTRAPER UN REPAS (plan Semaine et Frigo, W13, MS7b ; spec § 5.3 ; critères 23, 31, 57 ; B2)
--
-- `public.repas_a_rattraper_de(p_person)` : les cartes de rattrapage d'un membre de mon foyer (moi par défaut), celles
-- de la bulle (`private.repas_a_rattraper`, 0273 : 7 jours au plus, jours marqués « je ne note pas » exclus), du plus
-- ancien au plus récent. Chaque carte dit ce qui était prévu : `kind` (`planned_portion`, `planned_other`, `away`,
-- `empty`), le plat et la part d'origine (`to_discard` : à jeter aujourd'hui ; `still_there` : encore là pour ce repas,
-- qu'aucun autre repas prévu ne prend). Une part partie depuis garde sa carte « Tu as mangé les lasagnes ? ».
--
-- `public.rattrape_un_repas(p_op, p_person, p_day, p_meal, p_slot_version, p_answer)` répond à une carte, pour moi ou
-- pour un membre de mon foyer. `p_meal` en code de l'API. Statut rendu, jamais une exception (convention de 0.4ter) :
-- `ok` (`outcome` `done` ou `already_done`, `day_complete`, `week`), `aucun_foyer`, `donnees_invalides`,
-- `cible_impossible`, `identifiant_deja_utilise`, `introuvable`, `semaine_changee`, `repas_note`, `plus_de_part`
-- (`dish_id`). Les refus `409` portent la semaine relue (`week`).
--  1. L'opération d'abord (`catch_up`, 0279) : la même, de moi, du même contenu : `already_done` ; sinon
--     `identifiant_deja_utilise`. Un refus annule le bloc, l'opération comprise.
--  2. La cible : une personne d'un autre foyer est `introuvable` ; un repas pas encore passé ou de plus de 7 jours,
--     `cible_impossible`.
--  3. Les verrous, dans l'ordre de 0272 : le repas de la personne, les parts (celle de la case et, pour « Oui, mangé »,
--     celles vivantes du même plat) triées, la case. Sous les verrous : une autre version de la case, `semaine_changee` ;
--     un repas déjà noté (ou une saisie vivante qui le dit), `repas_note`.
--  4. Les réponses :
--     - `eaten_planned` (« Oui, mangé ») : la part d'origine si elle est encore là, même à jeter (B2 : mangée ce
--       jour-là, jamais comptée jetée) ; sinon une part libre et bonne du même plat, sortie du congélateur (une part
--       encore congelée n'a pas été mangée) ; sinon `plus_de_part`. Jamais une part réservée par un autre repas, mangée
--       ou jetée. La saisie s'écrit par `private.ecrit_un_repas` (0286) : celle de la personne, notée par moi.
--     - `nothing` (« Rien ») : une saisie `nothing`, la case `saute`. La part bonne du frigo qu'elle portait attend sa
--       réponse (`part_fate_pending`, réservée sans limite de jour, D20) ; une part congelée reste libre ; une part à
--       jeter n'est plus liée.
--     - `skip` (« Je ne sais plus ») : `catchup_skipped`, le repas reste inconnu et le jour incomplet ; la part prévue
--       se libère par la règle 2, sauf à jeter : elle reste liée.
--     `day_complete` : les deux repas du jour sont notés (mangé, autre chose ou rien).
-- `release_offer` et `replacement_offers` (le devenir d'une part, « Et ta part de gratin ? ») viennent avec W13c.
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves que rien n'appelle encore ; les cases s'écrivent comme l'ancienne
-- appli les écrit.
--
-- Retour arrière :
--   drop function public.rattrape_un_repas(uuid, uuid, date, text, integer, text);
--   drop function public.repas_a_rattraper_de(uuid);
--   drop function private.jour_complet(uuid, uuid, date, timestamptz);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Un jour est complet quand ses deux repas sont notés : mangé, autre chose ou rien. « Je ne sais plus » ne le complète
-- jamais (critère 57).
create function private.jour_complet(p_household uuid, p_person uuid, p_day date, p_now timestamptz) returns boolean
language sql stable set search_path = public, pg_temp as $$
  select count(*) = 2
    from private.repas_effectifs(p_household, p_day, p_day, p_now) r
   where r.person_id = p_person and r.state in ('eaten', 'eaten_other', 'nothing_eaten')
$$;

create function public.repas_a_rattraper_de(p_person uuid default null) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_person constant uuid := coalesce(p_person, v_me);
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if not exists (select 1 from public.user_profile u where u.id = v_person and u.household_id = v_household) then
    return jsonb_build_object('status', 'introuvable');
  end if;
  return jsonb_build_object('status', 'ok', 'meals', (
    select coalesce(jsonb_agg(jsonb_build_object(
             'day', r.day, 'meal', private.repas_de_l_api(r.meal), 'slot_version', r.version,
             'kind', case when p.id is not null then 'planned_portion'
                          when r.state = 'away' then 'away'
                          when r.other_label is not null then 'planned_other'
                          else 'empty' end,
             'dish', case when p.id is not null then jsonb_build_object(
                            'dish_id', p.dish_id, 'short_name', private.nom_court(p.label), 'image_id', img.id) end,
             'portion', case when p.id is not null then jsonb_build_object(
                               'portion_id', p.id, 'version', p.version, 'to_discard', p.due_on <= v_today,
                               'still_there', r.portion_id is not null
                                              and not exists (select 1 from public.meal_slot o
                                                               where o.portion_id = p.id and o.state = 'prevu'
                                                                 and o.id <> r.slot_id)) end,
             'other_label', case when p.id is null then r.other_label end)
           order by r.day, r.meal = 'diner'), '[]')
      from private.repas_a_rattraper(v_person, v_now) r
      left join public.meal_slot s on s.id = r.slot_id
      left join public.portion p on p.id = s.portion_id
      left join public.recipe img on img.id = p.recipe_id and img.image_url is not null));
end $$;
comment on function public.repas_a_rattraper_de(uuid) is
  'Les cartes de rattrapage d''un membre de mon foyer (moi par défaut), du plus ancien repas au plus récent.';

create function public.rattrape_un_repas(
  p_op uuid, p_person uuid, p_day date, p_meal text, p_slot_version integer, p_answer text
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_meal constant text := private.repas_de_la_base(p_meal);
  v_contenu bytea;
  v_existing public.week_operation;
  v_planned uuid;
  v_slot public.meal_slot;
  v_portion public.portion;
  v_written jsonb;
  v_refusal jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_op is null or p_person is null or p_day is null or p_slot_version is null or p_slot_version < 0
     or not coalesce(p_answer in ('eaten_planned', 'nothing', 'skip'), false) then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  if v_meal is null then
    return jsonb_build_object('status', 'cible_impossible');
  end if;
  v_contenu := private.empreinte_d_envoi(jsonb_build_object(
    'person_id', p_person, 'day', p_day, 'meal', p_meal, 'slot_version', p_slot_version, 'answer', p_answer));

  begin
    insert into public.week_operation (id, household_id, person_id, kind, contenu, created_at)
    values (p_op, v_household, v_me, 'catch_up', v_contenu, v_now)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.week_operation o where o.id = p_op;
      if v_existing.person_id is distinct from v_me or v_existing.kind <> 'catch_up'
         or v_existing.contenu <> v_contenu then
        v_refusal := jsonb_build_object('status', 'identifiant_deja_utilise');
        raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
      end if;
      return jsonb_build_object('status', 'ok', 'outcome', 'already_done',
                                'day_complete', private.jour_complet(v_household, p_person, p_day, v_now),
                                'week', public.semaine_etat());
    end if;

    if not exists (select 1 from public.user_profile u where u.id = p_person and u.household_id = v_household) then
      v_refusal := jsonb_build_object('status', 'introuvable');
      raise exception 'introuvable' using errcode = 'PR001';
    end if;
    if private.fin_du_repas(p_day, v_meal) > v_now or p_day < v_today - 7 then
      v_refusal := jsonb_build_object('status', 'cible_impossible');
      raise exception 'cible_impossible' using errcode = 'PR001';
    end if;

    perform private.verrouille_le_repas(p_person, p_day, v_meal);
    -- Lue avant son verrou : une case changée depuis a une autre version, refusée plus bas.
    select s.portion_id into v_planned
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = p_person and s.day = p_day and s.meal = v_meal;
    perform 1
       from public.portion p
      where p.household_id = v_household
        and (p.id = v_planned
             or (p_answer = 'eaten_planned' and p.state in ('au_frais', 'decongelee')
                 and p.dish_id = (select o.dish_id from public.portion o where o.id = v_planned)))
      order by p.id
        for update;
    select * into v_slot
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = p_person and s.day = p_day and s.meal = v_meal
       for update;

    if (select r.version from private.repas_effectifs(v_household, p_day, p_day, v_now) r
         where r.person_id = p_person and r.meal = v_meal) <> p_slot_version then
      v_refusal := jsonb_build_object('status', 'semaine_changee');
      raise exception 'semaine_changee' using errcode = 'PR001';
    end if;
    -- Une saisie vivante sans case notée : un autre chemin a défait la case, la saisie dit toujours le repas.
    if exists (select 1 from private.repas_effectifs(v_household, p_day, p_day, v_now) r
                where r.person_id = p_person and r.meal = v_meal
                  and r.state in ('eaten', 'eaten_other', 'nothing_eaten'))
       or exists (select 1 from public.meal_entry e
                   where e.person_id = p_person and e.day = p_day and e.meal = v_meal
                     and e.kind in ('meal', 'nothing') and e.cancelled_at is null) then
      v_refusal := jsonb_build_object('status', 'repas_note');
      raise exception 'repas_note' using errcode = 'PR001';
    end if;

    if p_answer = 'eaten_planned' then
      if v_slot.portion_id is null then
        v_refusal := jsonb_build_object('status', 'cible_impossible');
        raise exception 'cible_impossible' using errcode = 'PR001';
      end if;
      select p.* into v_portion
        from public.portion p
       where p.id = v_slot.portion_id and p.state in ('au_frais', 'decongelee')
         and not exists (select 1 from public.meal_slot o
                          where o.portion_id = p.id and o.state = 'prevu' and o.id <> v_slot.id);
      if v_portion.id is null then
        select p.* into v_portion
          from public.portion p
         where p.household_id = v_household
           and p.dish_id = (select o.dish_id from public.portion o where o.id = v_slot.portion_id)
           and p.location = 'frigo' and p.state in ('au_frais', 'decongelee') and p.due_on > v_today
           and not exists (select 1 from private.parts_reservees(v_household, v_now) r where r.portion_id = p.id)
         order by case when p.for_user_id = p_person then 0 when p.for_user_id is null then 1 else 2 end,
                  p.due_on, p.id
         limit 1;
        if v_portion.id is null then
          v_refusal := jsonb_build_object('status', 'plus_de_part', 'dish_id',
                                          (select o.dish_id from public.portion o where o.id = v_slot.portion_id));
          raise exception 'plus_de_part' using errcode = 'PR001';
        end if;
        update public.meal_slot set portion_id = v_portion.id where id = v_slot.id;
      end if;
      v_written := private.ecrit_un_repas(
        p_person, v_me, gen_random_uuid(), p_day, v_meal, null,
        jsonb_build_array(jsonb_build_object('type', 'planned_dish', 'portion_id', v_portion.id)));
      -- Sous les verrous pris ici, la case et la part viennent d'être vérifiées : un refus serait un défaut.
      if v_written ->> 'status' <> 'ok' then
        raise exception 'rattrape_un_repas : écriture refusée (%)', v_written ->> 'status';
      end if;

    elsif p_answer = 'nothing' then
      select p.* into v_portion from public.portion p where p.id = v_slot.portion_id;
      insert into public.meal_entry (id, household_id, person_id, noted_by, day, meal, kind, prev_portion_id,
                                     prev_state, slot_created, finalisee, contenu)
      values (gen_random_uuid(), v_household, p_person, v_me, p_day, v_meal, 'nothing', v_slot.portion_id,
              v_slot.state, v_slot.id is null, true, v_contenu);
      if v_slot.id is null then
        insert into public.meal_slot (household_id, user_profile_id, day, meal, state)
        values (v_household, p_person, p_day, v_meal, 'saute')
        on conflict (household_id, user_profile_id, day, meal) do nothing;
        if not found then
          v_refusal := jsonb_build_object('status', 'semaine_changee');
          raise exception 'semaine_changee' using errcode = 'PR001';
        end if;
      else
        update public.meal_slot set state = 'saute', portion_id = null where id = v_slot.id;
      end if;
      -- D20 : la part bonne du frigo attend qu'on dise son devenir ; congelée, elle reste libre ; à jeter, déliée.
      if v_portion.location = 'frigo' and v_portion.state in ('au_frais', 'decongelee') and v_portion.due_on > v_today then
        insert into public.part_fate_pending (portion_id, household_id, person_id, day, meal, created_at)
        values (v_portion.id, v_household, p_person, p_day, v_meal, v_now)
        on conflict (portion_id) do update
          set person_id = excluded.person_id, day = excluded.day, meal = excluded.meal,
              created_at = excluded.created_at;
      end if;

    else
      if v_slot.id is null then
        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, catchup_skipped)
        values (v_household, p_person, p_day, v_meal, 'prevu', true)
        on conflict (household_id, user_profile_id, day, meal) do nothing;
        if not found then
          v_refusal := jsonb_build_object('status', 'semaine_changee');
          raise exception 'semaine_changee' using errcode = 'PR001';
        end if;
      else
        update public.meal_slot set catchup_skipped = true where id = v_slot.id;
      end if;
    end if;

    return jsonb_build_object('status', 'ok', 'outcome', 'done',
                              'day_complete', private.jour_complet(v_household, p_person, p_day, v_now),
                              'week', public.semaine_etat());
  -- `PR001` : un refus de cette fonction, dit dans `v_refusal` ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    null;
  end;
  if v_refusal ->> 'status' in ('semaine_changee', 'repas_note', 'plus_de_part') then
    return v_refusal || jsonb_build_object('week', public.semaine_etat());
  end if;
  return v_refusal;
end $$;
comment on function public.rattrape_un_repas(uuid, uuid, date, text, integer, text) is
  'Répond à une carte de rattrapage (oui, mangé ; rien ; je ne sais plus), pour moi ou un membre de mon foyer.';

revoke all on function private.jour_complet(uuid, uuid, date, timestamptz),
  public.repas_a_rattraper_de(uuid), public.rattrape_un_repas(uuid, uuid, date, text, integer, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.repas_a_rattraper_de(uuid), public.rattrape_un_repas(uuid, uuid, date, text, integer, text)
  to authenticated;
