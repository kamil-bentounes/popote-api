-- ═══════════════════════════════════════════════════════════════════════════
-- 0282 · DÉPLACER UN REPAS (plan Semaine et Frigo, W12c, MS6b ; spec § 5.2 « Déplacer » ; critères 5 et 18)
--
-- `public.deplace_un_repas(p_op, p_from, p_to)` glisse une carte sur un autre repas, pour chacun de ses convives, ou ne
-- déplace rien. `p_from` et `p_to` : `{day, meal, persons: [{person_id, slot_version}]}`, `meal` en code de l'API
-- (`lunch`, `dinner`), les mêmes personnes des deux côtés (une carte à deux se déplace pour les deux), chacune avec la
-- version lue de sa case au départ et à l'arrivée. Statut rendu, jamais une exception (convention de 0.4ter) : `ok`
-- (`outcome` `done` ou `already_done`, `meals` [départ, arrivée], `consequences`, `week`), `aucun_foyer`,
-- `donnees_invalides`, `cible_impossible`, `identifiant_deja_utilise`, `introuvable`, `repas_passe`, `semaine_changee`,
-- `repas_note` (`person_ids`), `trop_tard` (`dish_id`, `due_on`). Les refus `409` portent la semaine relue (`week`).
--  1. L'opération, comme au changement (0281) : déjà là, même personne, même sorte, même contenu : `already_done`, sans
--     rien relire ni écrire ; sinon `identifiant_deja_utilise`. Un refus annule le bloc, l'opération comprise.
--  2. Les deux repas : le même deux fois, ou au-delà d'aujourd'hui + 6, `cible_impossible` ; l'un des deux passé,
--     `repas_passe` ; un convive d'un autre foyer, `introuvable`.
--  3. Les verrous, dans l'ordre de 0272 : les repas des convives (départ et arrivée ensemble) triés, puis les parts de
--     ces cases triées, puis les cases triées. Sous les verrous : une version qui n'est plus celle lue refuse tout
--     (`semaine_changee`, critère 18) ; l'un des repas, au départ ou à l'arrivée, noté ou « pas là », rien ne bouge
--     (`repas_note`, avec qui : « Pas possible pour Léa. ») ; rien de prévu au départ, `cible_impossible`.
--  4. L'échange : pour chaque convive, ce qui est prévu au départ (sa part, ou ses extras planifiés « Autre chose ») passe
--     à l'arrivée, et ce qui était prévu à l'arrivée passe au départ. Une part qui ne sera plus bonne le jour où elle
--     arrive refuse tout (`trop_tard`, la plus proche de sa date). Ce qui a été mangé « en plus » reste à son repas.
--  5. L'écriture : les cases restent `prevu`, réécrites à leur version ou créées (`on conflict do nothing`, 0 ligne :
--     `semaine_changee`), jamais supprimées ; puis les extras planifiés changent de case, ce qui fait monter la version
--     des deux (0271) après qu'elle a été vérifiée.
--
-- `consequences` : `take_out_needed` (`dish_id`, `day`, `meal`, `take_out_on`) pour une part congelée qui change de jour
-- et arrive après aujourd'hui (critère 5 : « à sortir lundi soir ») ; arrivée aujourd'hui, elle est permise, « encore
-- congelée ». Le même jour, la veille ne change pas : rien à redire.
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves que rien n'appelle encore ; les cases et les extras planifiés
-- s'écrivent comme l'ancienne appli les écrit (`prevu`, une part ou un `meal_extra` `planifie`).
--
-- Retour arrière :
--   drop function public.deplace_un_repas(uuid, jsonb, jsonb);
--   drop function private.convives_du_deplacement(jsonb, jsonb);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Une personne d'un seul côté a une version nulle de l'autre ; une valeur illisible lève une `data_exception`, que
-- l'appelant traduit en `donnees_invalides`.
create function private.convives_du_deplacement(p_from jsonb, p_to jsonb)
returns table (person_id uuid, from_version int, to_version int)
language sql immutable set search_path = pg_catalog as $$
  select coalesce(f.person_id, t.person_id), f.slot_version, t.slot_version
    from jsonb_to_recordset(p_from -> 'persons') as f (person_id uuid, slot_version int)
    full join jsonb_to_recordset(p_to -> 'persons') as t (person_id uuid, slot_version int) on t.person_id = f.person_id
$$;

create function public.deplace_un_repas(p_op uuid, p_from jsonb, p_to jsonb) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_from_day date;
  v_to_day date;
  v_from_meal text;
  v_to_meal text;
  v_valid boolean;
  v_meals jsonb;
  v_contenu bytea;
  v_existing public.week_operation;
  v_meal record;
  v_guests jsonb;
  v_consequences jsonb;
  v_written int;
  v_created int;
  v_refusal jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_op is null or jsonb_typeof(p_from) is distinct from 'object' or jsonb_typeof(p_to) is distinct from 'object'
     or p_from ->> 'meal' is null or p_to ->> 'meal' is null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  begin
    v_from_day := (p_from ->> 'day')::date;
    v_to_day := (p_to ->> 'day')::date;
    -- `bool_and` ignore une ligne nulle : chaque ligne vaut faux plutôt que nul.
    select count(*) > 0 and count(*) = count(distinct c.person_id)
           and bool_and(coalesce(c.from_version >= 0 and c.to_version >= 0, false))
      into v_valid
      from private.convives_du_deplacement(p_from, p_to) c;
  exception when data_exception then
    v_valid := false;
  end;
  if not v_valid or v_from_day is null or v_to_day is null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  v_from_meal := private.repas_de_la_base(p_from ->> 'meal');
  v_to_meal := private.repas_de_la_base(p_to ->> 'meal');
  if v_from_meal is null or v_to_meal is null or (v_from_day = v_to_day and v_from_meal = v_to_meal) then
    return jsonb_build_object('status', 'cible_impossible');
  end if;
  v_meals := jsonb_build_array(jsonb_build_object('day', v_from_day, 'meal', p_from ->> 'meal'),
                               jsonb_build_object('day', v_to_day, 'meal', p_to ->> 'meal'));
  v_contenu := private.empreinte_d_envoi(jsonb_build_object('from', p_from, 'to', p_to));

  begin
    insert into public.week_operation (id, household_id, person_id, kind, contenu, created_at)
    values (p_op, v_household, v_me, 'meal_move', v_contenu, v_now)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.week_operation o where o.id = p_op;
      if v_existing.person_id is distinct from v_me or v_existing.kind <> 'meal_move'
         or v_existing.contenu <> v_contenu then
        v_refusal := jsonb_build_object('status', 'identifiant_deja_utilise');
        raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
      end if;
      return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'meals', v_meals, 'consequences', '[]'::jsonb,
                                'week', public.semaine_etat());
    end if;

    if exists (select 1 from private.convives_du_deplacement(p_from, p_to) c
                where not exists (select 1 from public.user_profile u
                                   where u.id = c.person_id and u.household_id = v_household)) then
      v_refusal := jsonb_build_object('status', 'introuvable');
      raise exception 'introuvable' using errcode = 'PR001';
    end if;
    if private.fin_du_repas(v_from_day, v_from_meal) <= v_now or private.fin_du_repas(v_to_day, v_to_meal) <= v_now then
      v_refusal := jsonb_build_object('status', 'repas_passe');
      raise exception 'repas_passe' using errcode = 'PR001';
    end if;
    if greatest(v_from_day, v_to_day) > v_today + 6 then
      v_refusal := jsonb_build_object('status', 'cible_impossible');
      raise exception 'cible_impossible' using errcode = 'PR001';
    end if;

    for v_meal in
      select c.person_id, m.day, m.meal
        from private.convives_du_deplacement(p_from, p_to) c
       cross join (values (v_from_day, v_from_meal), (v_to_day, v_to_meal)) as m (day, meal)
       order by c.person_id, m.day, m.meal
    loop
      perform private.verrouille_le_repas(v_meal.person_id, v_meal.day, v_meal.meal);
    end loop;
    perform 1
       from public.portion p
      where p.household_id = v_household
        and p.id in (select s.portion_id
                       from public.meal_slot s
                       join private.convives_du_deplacement(p_from, p_to) c on c.person_id = s.user_profile_id
                      where s.household_id = v_household
                        and (s.day, s.meal) in ((v_from_day, v_from_meal), (v_to_day, v_to_meal)))
      order by p.id
        for update;
    perform 1
       from (select s.id
               from public.meal_slot s
               join private.convives_du_deplacement(p_from, p_to) c on c.person_id = s.user_profile_id
              where s.household_id = v_household
                and (s.day, s.meal) in ((v_from_day, v_from_meal), (v_to_day, v_to_meal))
              order by s.id
                for update of s) as s;

    -- Ce que chaque convive a, lu une fois sous les verrous : l'écriture réécrit le départ avant de poser l'arrivée.
    select jsonb_agg(jsonb_build_object(
             'person_id', c.person_id, 'from_version', c.from_version, 'to_version', c.to_version,
             'from_read', a.version, 'to_read', b.version, 'from_state', a.state, 'to_state', b.state,
             'from_portion', a.portion_id, 'to_portion', b.portion_id) order by c.person_id)
      into v_guests
      from private.convives_du_deplacement(p_from, p_to) c
      join private.repas_effectifs(v_household, v_from_day, v_from_day, v_now) a
        on a.person_id = c.person_id and a.meal = v_from_meal
      join private.repas_effectifs(v_household, v_to_day, v_to_day, v_now) b
        on b.person_id = c.person_id and b.meal = v_to_meal;

    if exists (select 1
                 from jsonb_to_recordset(v_guests) as g (from_version int, to_version int, from_read int, to_read int)
                where g.from_read <> g.from_version or g.to_read <> g.to_version) then
      v_refusal := jsonb_build_object('status', 'semaine_changee');
      raise exception 'semaine_changee' using errcode = 'PR001';
    end if;
    select jsonb_build_object('status', 'repas_note', 'person_ids', jsonb_agg(g.person_id order by g.person_id))
      into v_refusal
      from jsonb_to_recordset(v_guests) as g (person_id uuid, from_state text, to_state text)
     where g.from_state in ('eaten', 'eaten_other', 'nothing_eaten', 'away')
        or g.to_state in ('eaten', 'eaten_other', 'nothing_eaten', 'away')
    having count(*) > 0;
    if v_refusal is not null then
      raise exception 'repas_note' using errcode = 'PR001';
    end if;
    if exists (select 1 from jsonb_to_recordset(v_guests) as g (from_state text) where g.from_state = 'nothing_planned') then
      v_refusal := jsonb_build_object('status', 'cible_impossible');
      raise exception 'cible_impossible' using errcode = 'PR001';
    end if;
    select jsonb_build_object('status', 'trop_tard', 'dish_id', p.dish_id, 'due_on', p.due_on)
      into v_refusal
      from jsonb_to_recordset(v_guests) as g (from_portion uuid, to_portion uuid)
     cross join lateral (values (g.from_portion, v_to_day), (g.to_portion, v_from_day)) as m (portion_id, day)
      join public.portion p on p.id = m.portion_id
     where p.due_on <= m.day
     order by p.due_on, p.id
     limit 1;
    if v_refusal is not null then
      raise exception 'trop_tard' using errcode = 'PR001';
    end if;

    select coalesce(jsonb_agg(jsonb_build_object('code', 'take_out_needed', 'dish_id', k.dish_id, 'day', k.day,
                                                 'meal', k.meal, 'take_out_on', k.day - 1)
                              order by k.day, k.meal = 'dinner', k.dish_id), '[]')
      into v_consequences
      from (select distinct p.dish_id, m.day, m.meal
              from jsonb_to_recordset(v_guests) as g (from_portion uuid, to_portion uuid)
             cross join lateral (values (g.from_portion, v_to_day, p_to ->> 'meal'),
                                        (g.to_portion, v_from_day, p_from ->> 'meal')) as m (portion_id, day, meal)
              join public.portion p on p.id = m.portion_id
             where v_from_day <> v_to_day and m.day > v_today
               and p.location = 'congelateur' and p.state = 'au_frais') as k;

    update public.meal_slot s
       set state = 'prevu', portion_id = m.portion_id, away = false, set_by = v_me
      from jsonb_to_recordset(v_guests) as g (person_id uuid, from_version int, to_version int, from_portion uuid,
                                              to_portion uuid)
     cross join lateral (values (v_from_day, v_from_meal, g.from_version, g.to_portion),
                                (v_to_day, v_to_meal, g.to_version, g.from_portion)) as m (day, meal, version, portion_id)
     where s.household_id = v_household and s.user_profile_id = g.person_id and s.day = m.day and s.meal = m.meal
       and s.version = m.version;
    get diagnostics v_written = row_count;
    insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, away, set_by)
    select v_household, g.person_id, v_to_day, v_to_meal, 'prevu', g.from_portion, false, v_me
      from jsonb_to_recordset(v_guests) as g (person_id uuid, to_version int, from_portion uuid)
     where g.to_version = 0
    on conflict (household_id, user_profile_id, day, meal) do nothing;
    get diagnostics v_created = row_count;
    if v_written + v_created <> 2 * jsonb_array_length(v_guests) then
      v_refusal := jsonb_build_object('status', 'semaine_changee');
      raise exception 'semaine_changee' using errcode = 'PR001';
    end if;

    update public.meal_extra e
       set meal_slot_id = case e.meal_slot_id when m.from_slot then m.to_slot else m.from_slot end
      from (select a.id as from_slot, b.id as to_slot
              from jsonb_to_recordset(v_guests) as g (person_id uuid)
              join public.meal_slot a
                on a.household_id = v_household and a.user_profile_id = g.person_id
               and a.day = v_from_day and a.meal = v_from_meal
              join public.meal_slot b
                on b.household_id = v_household and b.user_profile_id = g.person_id
               and b.day = v_to_day and b.meal = v_to_meal) as m
     where e.planifie and e.meal_slot_id in (m.from_slot, m.to_slot);

    return jsonb_build_object('status', 'ok', 'outcome', 'done', 'meals', v_meals, 'consequences', v_consequences,
                              'week', public.semaine_etat());
  -- `PR001` : un refus de cette fonction, dit dans `v_refusal` ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    null;
  end;
  if v_refusal ->> 'status' in ('semaine_changee', 'repas_note') then
    return v_refusal || jsonb_build_object('week', public.semaine_etat());
  end if;
  return v_refusal;
end $$;
comment on function public.deplace_un_repas(uuid, jsonb, jsonb) is
  'Glisse une carte sur un autre repas pour chacun de ses convives, en échangeant avec ce qui s''y trouvait, ou rien ; l''identifiant est la trace du rejeu.';

revoke all on function private.convives_du_deplacement(jsonb, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.deplace_un_repas(uuid, jsonb, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.deplace_un_repas(uuid, jsonb, jsonb) to authenticated;
