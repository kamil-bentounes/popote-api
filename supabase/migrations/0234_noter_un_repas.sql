-- ═══════════════════════════════════════════════════════════════════════════
-- 0234 · NOTER UN REPAS : LE « MANGÉ » DU PLAT PRÉVU (parcours « Aujourd'hui », A7a1 ; contrat P3)
--
-- `public.note_un_repas(p_entry, p_day, p_meal, p_today_day, p_today_meal, p_habit, p_items)` écrit une saisie
-- (0230) et rend un statut, jamais une exception (convention de 0.4ter) : `ok`, `aucun_foyer`, `donnees_invalides`,
-- `cible_impossible`, `identifiant_deja_utilise`, `aucun_plat_prevu`, `repas_change`, `part_plus_disponible`.
-- `p_day`/`p_meal` sont la cible (codes de la base) ; `p_today_*` le moment de l'écran, que la route seule connaît :
-- le morceau rendu est toujours celui d'« Aujourd'hui », même quand la cible est hier. L'horloge est celle de la base
-- (`public.maintenant()`) : aucun instant n'entre (B19).
-- Cette tranche ne prend qu'une ligne `planned_dish` ; `stock_dish` (0235) et `food`/`free` (0236) remplaceront
-- `private.ligne_de_repas` et la fonction. Les habitudes arrivent avec A10 : d'ici là, toute habitude est refusée.
--
-- L'ordre, que les écritures suivantes (annuler, 0235, 0236) reprennent :
--  1. la cible : un repas de l'écran, ni futur ni de plus de 7 jours (jour de Paris) ;
--  2. les verrous, dans l'ordre de l'ancienne appli (`mange_une_part`) : la personne et le repas (verrou consultatif
--     propre à ce parcours), puis les parts triées par identifiant, puis ma case ;
--  3. la saisie provisoire (`addition`, pas finalisée) d'abord : un identifiant déjà pris, même invisible (autre
--     foyer), se voit avant tout effet. Même personne et même contenu : rejeu, y compris d'une saisie annulée ou d'une
--     pierre tombale (jamais une seconde consommation) ; sinon `identifiant_deja_utilise`, un seul statut pour une
--     autre personne, un autre foyer ou un autre contenu ;
--  4. la clé naturelle : un repas déjà noté (ma case mangée, ou une saisie de repas vivante) rend la ligne
--     `already_noted` sans erreur ; la saisie provisoire devient une pierre tombale (finie, puis annulée) : l'identifiant
--     reste pris, hors de la dernière saisie et de l'index unique ;
--  5. le plat prévu : ma case prévue porte la part de la ligne, encore à manger ; ma case passe à `mange` (le déclencheur
--     `tg_meal_slot_consomme` consomme la part). Jamais la case d'un autre membre (`mange_une_part` libère celles qui
--     réclament la part : ce parcours s'interdit de les toucher).
-- Un refus décidé après une écriture est levé dans un bloc à part (sous-transaction annulée), puis le morceau est relu
-- sur l'état propre et rendu avec le statut : la route n'a qu'une transaction, qu'elle annule en levant `Probleme`.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves que rien n'appelle encore.
--
-- RETOUR ARRIÈRE (après avoir retiré la route qui l'appelle) :
--   drop function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb),
--     private.morceau_d_aujourdhui(date, text), private.ligne_de_repas(jsonb), private.lignes_rendues(uuid, jsonb, text);
-- Les saisies écrites restent dans `meal_entry` (0230), que la lecture tolère.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Ce que les écritures rendent de l'écran : les clés de P1 qu'un repas noté change, lues comme P1 les lit.
create function private.morceau_d_aujourdhui(p_day date, p_meal text) returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  select jsonb_build_object(
           'meal_row', e -> 'meal_row', 'journey', e -> 'journey', 'streak', e -> 'streak', 'chore', e -> 'chore',
           'worlds', jsonb_build_object('fridge', e #> '{worlds,fridge}', 'week', e #> '{worlds,week}'))
    from public.aujourdhui_etat(p_day, p_meal) as e
$$;

-- Une ligne envoyée, normalisée (ses seules clés, l'identifiant en minuscules), ou null si elle n'est pas lisible. Des
-- `if` imbriqués : l'ordre d'évaluation d'un `and` n'est pas garanti, et lire les clés d'un non-objet lève.
create function private.ligne_de_repas(p_item jsonb) returns jsonb
language plpgsql immutable security invoker set search_path = pg_catalog as $$
begin
  if jsonb_typeof(p_item) is distinct from 'object' then
    return null;
  end if;
  if p_item ->> 'type' = 'planned_dish'
     and (select array_agg(k order by k) from jsonb_object_keys(p_item) as k) = array['portion_id', 'type'] then
    if jsonb_typeof(p_item -> 'portion_id') = 'string'
       and p_item ->> 'portion_id' ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
      return jsonb_build_object('type', 'planned_dish', 'portion_id', (p_item ->> 'portion_id')::uuid);
    end if;
  end if;
  return null;
end $$;

-- Chaque ligne avec son résultat et ses valeurs, celles de la base (la part du plat, dans le foyer), jamais celles du
-- client. Une part disparue depuis (rejeu) n'a plus de valeurs : null plutôt qu'un zéro inventé.
create function private.lignes_rendues(p_household uuid, p_lines jsonb, p_result text) returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  select jsonb_agg(jsonb_build_object('index', l.n - 1, 'result', p_result,
                                      'kcal', round(p.kcal)::int, 'protein_g', round(p.protein_g, 1)) order by l.n)
    from jsonb_array_elements(p_lines) with ordinality as l (value, n)
    left join public.portion p on p.id = (l.value ->> 'portion_id')::uuid and p.household_id = p_household
$$;

create function public.note_un_repas(
  p_entry uuid, p_day date, p_meal text, p_today_day date, p_today_meal text, p_habit uuid, p_items jsonb
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := (v_now at time zone 'Europe/Paris')::date;
  v_lines jsonb;
  v_contenu bytea;
  v_portion uuid;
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
     or (select count(*) from jsonb_array_elements(v_lines) l where l ->> 'type' = 'planned_dish') <> 1 then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  if p_day is null or not coalesce(p_meal in ('dejeuner', 'diner'), false)
     or p_day not between v_today - 7 and v_today then
    return jsonb_build_object('status', 'cible_impossible');
  end if;

  v_portion := (select (l ->> 'portion_id')::uuid from jsonb_array_elements(v_lines) l
                 where l ->> 'type' = 'planned_dish');
  v_contenu := sha256(convert_to(
    jsonb_build_object('day', p_day, 'meal', p_meal, 'habit_id', p_habit, 'items', v_lines)::text, 'UTF8'));

  perform pg_advisory_xact_lock(hashtext('repas'), hashtext(v_person::text || to_char(p_day, 'YYYY-MM-DD') || p_meal));

  begin
    -- Les parts d'abord (celle de la ligne et celle que porte ma case), puis ma case : l'ordre de `mange_une_part`.
    select s.portion_id into v_slot_portion
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = v_person and s.day = p_day and s.meal = p_meal;
    perform 1 from public.portion p
     where p.household_id = v_household and p.id in (v_portion, v_slot_portion)
     order by p.id
       for update;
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
        'lines', private.lignes_rendues(v_household, v_lines, 'already_noted'),
        'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
    end if;

    if v_slot_state = 'mange'
       or exists (select 1 from public.meal_entry e
                   where e.person_id = v_person and e.day = p_day and e.meal = p_meal
                     and e.kind = 'meal' and e.cancelled_at is null) then
      update public.meal_entry set finalisee = true where id = p_entry;
      update public.meal_entry set cancelled_at = v_now, version = 2 where id = p_entry;
      return jsonb_build_object(
        'status', 'ok', 'replay', false, 'outcome', 'already_done', 'entry', null,
        'lines', private.lignes_rendues(v_household, v_lines, 'already_noted'),
        'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
    end if;

    if v_slot_state is distinct from 'prevu' or v_slot_portion is null then
      raise exception 'aucun_plat_prevu' using errcode = 'PR001';
    end if;
    if v_slot_portion <> v_portion then
      raise exception 'repas_change' using errcode = 'PR001';
    end if;
    if not exists (select 1 from public.portion p where p.id = v_portion and p.state in ('au_frais', 'decongelee')) then
      raise exception 'part_plus_disponible' using errcode = 'PR001';
    end if;

    -- À l'heure habituelle du repas, ou maintenant si elle n'est pas encore passée.
    update public.meal_slot
       set state = 'mange', eaten_at = least(private.moment_du_repas(p_day, p_meal), v_now)
     where id = v_slot_id;
    update public.meal_entry
       set kind = 'meal', portion_id = v_portion, prev_portion_id = v_portion, prev_state = 'prevu', finalisee = true
     where id = p_entry;
    return jsonb_build_object(
      'status', 'ok', 'replay', false, 'outcome', 'done',
      'entry', jsonb_build_object('id', p_entry, 'version', 1, 'kind', 'meal', 'day', p_day,
                                  'meal', private.repas_de_l_api(p_meal)),
      'lines', private.lignes_rendues(v_household, v_lines, 'noted'),
      'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  -- `PR001` : un refus de cette fonction ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    get stacked diagnostics v_status = message_text;
  end;
  return jsonb_build_object('status', v_status, 'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
end $$;

revoke all on function private.morceau_d_aujourdhui(date, text), private.ligne_de_repas(jsonb),
  private.lignes_rendues(uuid, jsonb, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb) to authenticated;
