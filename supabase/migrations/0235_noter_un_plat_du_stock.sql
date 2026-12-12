-- ═══════════════════════════════════════════════════════════════════════════
-- 0235 · NOTER UN REPAS : UN PLAT DU STOCK (parcours « Aujourd'hui », A7a2 ; contrat P3/P4)
--
-- `public.note_un_repas` (0234) prend aussi une ligne `stock_dish` : un plat désigné comme l'écran regroupe les parts
-- (recette, libellé, lieu, état), dont le serveur choisit la part. Toujours une seule ligne de plat par saisie.
--  · Le choix : une part du plat, de mon foyer, encore à manger, qu'aucune autre case prévue ne réclame (ni celle d'un
--    autre membre, ni la mienne d'un autre repas : ce parcours n'écrit que la case qu'il note), et qui m'est destinée
--    ou n'est destinée à personne, sauf si c'est celle que ma case porte déjà. Ordre : la part de ma case, la mienne,
--    celle de personne, puis la plus pressée, puis l'identifiant. Aucune : `part_plus_disponible`.
--  · Les verrous gardent l'ordre de 0234 : toutes les parts du plat (et celle de ma case) triées par identifiant,
--    puis ma case. Le choix ne se fait que parmi les parts verrouillées.
--  · Ma case, créée si elle n'existe pas (`slot_created`), passe à `mange` avec la part choisie ; ce qu'elle portait
--    reste dans la saisie (`prev_portion_id`, `prev_state`) pour l'annulation (A8). Une case apparue entre-temps par
--    un autre chemin : `repas_change`.
--  · Sur un repas déjà noté, un plat du stock est refusé (`repas_deja_note`) : il n'écrase pas la case et ne consomme
--    aucune part qu'on ne saurait rendre.
-- `private.lignes_rendues` prend la part mangée en paramètre : celle d'un plat du stock n'est connue qu'ici.
--
-- COMPATIBLE avec l'appli en ligne : rien ne l'appelle encore ; la signature de `note_un_repas` ne change pas.
--
-- RETOUR ARRIÈRE : rejouer les définitions de `private.ligne_de_repas`, `private.lignes_rendues(uuid, jsonb, text)` et
-- `public.note_un_repas` de 0234 (avec leurs droits), puis
--   drop function private.lignes_rendues(uuid, jsonb, text, uuid);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Une ligne envoyée, normalisée (ses seules clés, les identifiants en minuscules), ou null si elle n'est pas lisible.
-- Des `if` imbriqués : l'ordre d'évaluation d'un `and` n'est pas garanti, et lire les clés d'un non-objet lève.
create or replace function private.ligne_de_repas(p_item jsonb) returns jsonb
language plpgsql immutable security invoker set search_path = pg_catalog as $$
declare
  v_uuid constant text := '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';
  v_keys text[];
  v_dish jsonb;
begin
  if jsonb_typeof(p_item) is distinct from 'object' then
    return null;
  end if;
  v_keys := (select array_agg(k order by k) from jsonb_object_keys(p_item) as k);
  if p_item ->> 'type' = 'planned_dish' and v_keys = array['portion_id', 'type'] then
    if jsonb_typeof(p_item -> 'portion_id') = 'string' and p_item ->> 'portion_id' ~* v_uuid then
      return jsonb_build_object('type', 'planned_dish', 'portion_id', (p_item ->> 'portion_id')::uuid);
    end if;
  elsif p_item ->> 'type' = 'stock_dish' and v_keys = array['dish', 'type']
        and jsonb_typeof(p_item -> 'dish') = 'object' then
    v_dish := p_item -> 'dish';
    if (select array_agg(k order by k) from jsonb_object_keys(v_dish) as k)
         = array['label', 'location', 'recipe_id', 'state']
       and jsonb_typeof(v_dish -> 'label') = 'string' and v_dish ->> 'label' <> ''
       and v_dish ->> 'location' in ('frigo', 'congelateur')
       and v_dish ->> 'state' in ('au_frais', 'decongelee')
       and (jsonb_typeof(v_dish -> 'recipe_id') = 'null'
            or (jsonb_typeof(v_dish -> 'recipe_id') = 'string' and v_dish ->> 'recipe_id' ~* v_uuid)) then
      return jsonb_build_object('type', 'stock_dish', 'dish', jsonb_build_object(
        'recipe_id', (v_dish ->> 'recipe_id')::uuid, 'label', v_dish ->> 'label',
        'location', v_dish ->> 'location', 'state', v_dish ->> 'state'));
    end if;
  end if;
  return null;
end $$;

-- Chaque ligne avec son résultat et ses valeurs, celles de la base, jamais celles du client : la ligne de plat rend la
-- part mangée (dans le foyer). Une part disparue depuis (rejeu) n'a plus de valeurs : null plutôt qu'un zéro inventé.
drop function private.lignes_rendues(uuid, jsonb, text);
create function private.lignes_rendues(p_household uuid, p_lines jsonb, p_result text, p_dish_portion uuid)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  select jsonb_agg(jsonb_build_object('index', l.n - 1, 'result', p_result,
                                      'kcal', round(p.kcal)::int, 'protein_g', round(p.protein_g, 1)) order by l.n)
    from jsonb_array_elements(p_lines) with ordinality as l (value, n)
    left join public.portion p
      on l.value ->> 'type' in ('planned_dish', 'stock_dish') and p.id = p_dish_portion and p.household_id = p_household
$$;

create or replace function public.note_un_repas(
  p_entry uuid, p_day date, p_meal text, p_today_day date, p_today_meal text, p_habit uuid, p_items jsonb
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := (v_now at time zone 'Europe/Paris')::date;
  v_lines jsonb;
  v_dish jsonb;
  v_contenu bytea;
  v_portion uuid;
  v_locked uuid[];
  v_slot_id uuid;
  v_slot_state text;
  v_slot_portion uuid;
  v_existing public.meal_entry;
  v_status text;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;

  if jsonb_typeof(p_items) = 'array' then
    if jsonb_array_length(p_items) between 1 and 20 then
      select jsonb_agg(private.ligne_de_repas(i.value) order by i.n) into v_lines
        from jsonb_array_elements(p_items) with ordinality as i (value, n);
    end if;
  end if;
  if p_entry is null or p_habit is not null or v_lines is null or v_lines @> '[null]'
     or (select count(*) from jsonb_array_elements(v_lines) l
          where l ->> 'type' in ('planned_dish', 'stock_dish')) <> 1 then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  if p_day is null or not coalesce(p_meal in ('dejeuner', 'diner'), false)
     or p_day not between v_today - 7 and v_today then
    return jsonb_build_object('status', 'cible_impossible');
  end if;

  -- Le plat prévu désigne sa part ; celui du stock désigne un groupe de parts, dont la part sera choisie sous verrou.
  v_portion := (select (l ->> 'portion_id')::uuid from jsonb_array_elements(v_lines) l
                 where l ->> 'type' = 'planned_dish');
  v_dish := (select l -> 'dish' from jsonb_array_elements(v_lines) l where l ->> 'type' = 'stock_dish');
  v_contenu := sha256(convert_to(
    jsonb_build_object('day', p_day, 'meal', p_meal, 'habit_id', p_habit, 'items', v_lines)::text, 'UTF8'));

  perform pg_advisory_xact_lock(hashtext('repas'), hashtext(v_person::text || to_char(p_day, 'YYYY-MM-DD') || p_meal));

  begin
    -- Les parts d'abord (celle de la ligne, celles du plat du stock et celle que porte ma case), puis ma case : l'ordre
    -- de `mange_une_part`.
    select s.portion_id into v_slot_portion
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = v_person and s.day = p_day and s.meal = p_meal;
    select coalesce(array_agg(p.id), '{}') into v_locked
      from (select p.id from public.portion p
             where p.household_id = v_household
               and (p.id in (v_portion, v_slot_portion)
                    or (p.label = v_dish ->> 'label' and p.recipe_id is not distinct from (v_dish ->> 'recipe_id')::uuid
                        and p.location = v_dish ->> 'location' and p.state = v_dish ->> 'state'))
             order by p.id
               for update) p;
    select s.id, s.state, s.portion_id into v_slot_id, v_slot_state, v_slot_portion
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = v_person and s.day = p_day and s.meal = p_meal
       for update;

    insert into public.meal_entry (id, household_id, person_id, day, meal, kind, contenu)
    values (p_entry, v_household, v_person, p_day, p_meal, 'addition', v_contenu)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.meal_entry e where e.id = p_entry;
      if v_existing.person_id is distinct from v_person or v_existing.contenu <> v_contenu then
        raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
      end if;
      return jsonb_build_object(
        'status', 'ok', 'replay', true, 'outcome', 'already_done',
        -- Une pierre tombale est une saisie annulée qui n'a jamais rien écrit : elle n'a jamais été rendue.
        'entry', case when not (v_existing.cancelled_at is not null and v_existing.kind = 'addition'
                                and v_existing.portion_id is null and v_existing.prev_state is null
                                and not v_existing.slot_created
                                and not exists (select 1 from public.meal_entry_line l where l.entry_id = p_entry))
                      then jsonb_build_object('id', v_existing.id, 'version', v_existing.version,
                                              'kind', v_existing.kind, 'day', v_existing.day,
                                              'meal', private.repas_de_l_api(v_existing.meal)) end,
        'lines', private.lignes_rendues(v_household, v_lines, 'already_noted',
                                        coalesce(v_existing.portion_id, v_portion)),
        'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
    end if;

    if v_slot_state = 'mange'
       or exists (select 1 from public.meal_entry e
                   where e.person_id = v_person and e.day = p_day and e.meal = p_meal
                     and e.kind = 'meal' and e.cancelled_at is null) then
      if v_dish is not null then
        raise exception 'repas_deja_note' using errcode = 'PR001';
      end if;
      update public.meal_entry set finalisee = true where id = p_entry;
      update public.meal_entry set cancelled_at = v_now, version = 2 where id = p_entry;
      return jsonb_build_object(
        'status', 'ok', 'replay', false, 'outcome', 'already_done', 'entry', null,
        'lines', private.lignes_rendues(v_household, v_lines, 'already_noted', v_portion),
        'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
    end if;

    if v_dish is null then
      if v_slot_state is distinct from 'prevu' or v_slot_portion is null then
        raise exception 'aucun_plat_prevu' using errcode = 'PR001';
      end if;
      if v_slot_portion <> v_portion then
        raise exception 'repas_change' using errcode = 'PR001';
      end if;
      if not exists (select 1 from public.portion p where p.id = v_portion and p.state in ('au_frais', 'decongelee')) then
        raise exception 'part_plus_disponible' using errcode = 'PR001';
      end if;
    else
      v_portion := (
        select p.id from public.portion p
         where p.id = any(v_locked)
           and p.label = v_dish ->> 'label' and p.recipe_id is not distinct from (v_dish ->> 'recipe_id')::uuid
           and p.location = v_dish ->> 'location' and p.state = v_dish ->> 'state'
           and (p.id = v_slot_portion or p.for_user_id = v_person or p.for_user_id is null)
           and not exists (select 1 from public.meal_slot s
                            where s.portion_id = p.id and s.state = 'prevu' and s.id is distinct from v_slot_id)
         order by case when p.id = v_slot_portion then 0 when p.for_user_id = v_person then 1 else 2 end,
                  p.expires_at, p.id
         limit 1);
      if v_portion is null then
        raise exception 'part_plus_disponible' using errcode = 'PR001';
      end if;
    end if;

    -- À l'heure habituelle du repas, ou maintenant si elle n'est pas encore passée. Le déclencheur consomme la part.
    if v_slot_id is null then
      insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at, portion_id)
      values (v_household, v_person, p_day, p_meal, 'mange', least(private.moment_du_repas(p_day, p_meal), v_now),
              v_portion)
      on conflict on constraint meal_slot_unique do nothing;
      if not found then
        raise exception 'repas_change' using errcode = 'PR001';
      end if;
    else
      update public.meal_slot
         set state = 'mange', eaten_at = least(private.moment_du_repas(p_day, p_meal), v_now), portion_id = v_portion
       where id = v_slot_id;
    end if;
    update public.meal_entry
       set kind = 'meal', portion_id = v_portion, prev_portion_id = v_slot_portion, prev_state = v_slot_state,
           slot_created = v_slot_id is null, finalisee = true
     where id = p_entry;
    return jsonb_build_object(
      'status', 'ok', 'replay', false, 'outcome', 'done',
      'entry', jsonb_build_object('id', p_entry, 'version', 1, 'kind', 'meal', 'day', p_day,
                                  'meal', private.repas_de_l_api(p_meal)),
      'lines', private.lignes_rendues(v_household, v_lines, 'noted', v_portion),
      'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  -- `PR001` : un refus de cette fonction ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    get stacked diagnostics v_status = message_text;
  end;
  return jsonb_build_object('status', v_status, 'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
end $$;

revoke all on function private.ligne_de_repas(jsonb), private.lignes_rendues(uuid, jsonb, text, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb) to authenticated;
