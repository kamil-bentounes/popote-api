-- ═══════════════════════════════════════════════════════════════════════════
-- 0457 · CHANGER OU RETIRER UNE LIGNE DU JOUR (plan Semaine et Frigo, W14, MS8b ; spec § 6 ; A-7, A-10 ; critère 8)
--
-- `public.change_une_ligne(p_line, p_version, p_amount, p_unit, …)` change la quantité d'une ligne notée par une
-- saisie, pour soi ou pour l'autre membre du foyer, jusqu'à 7 jours en arrière :
--  - la quantité se dit en grammes ou dans l'unité de la ligne (A-7 : `unit_g` garde les grammes d'une unité au jour
--    de la saisie), 5 kg au plus ;
--  - les valeurs suivent les grammes, à partir de la copie de la saisie : corriger l'aliment depuis ne change pas le
--    repas ; le libellé qui disait l'ancienne quantité dit la nouvelle (`private.quantite_dite`) ;
--  - le stock rend ce que la ligne avait pris, puis elle reprend sa nouvelle quantité (A-10) : la différence ;
--  - une part (la part mangée du repas, une part mangée en plus) ou une ligne sans grammes ne se change pas :
--    `ligne_non_modifiable`, comme une ligne écrite par l'ancienne appli.
-- `public.retire_une_ligne(p_line, p_line_version, …)` retire une ligne : la seule d'une saisie, ou la part mangée du
-- repas, annule la saisie entière (`public.annule_une_saisie`, ses refus compris) ; une autre ligne part seule, son
-- stock revient, et une part mangée en plus revient à son état d'avant, comme l'annulation l'aurait rendue. La réponse
-- dit ce qui est parti (`line` ou `entry`), la part revenue, et si sa date est passée depuis (`ask_discarded`).
--
-- Une ligne a la version de sa saisie quand c'est la part du repas, la sienne (A-7) sinon : retirer une ligne parmi
-- d'autres ne change pas la version de la saisie (`private.garde_la_saisie` ne la laisse monter qu'à l'annulation).
-- Chaque refus rend aussi le morceau d'« Aujourd'hui » à jour, comme l'annulation.
--
-- Verrous : ceux de l'annulation (0454), dans son ordre : le repas, la part, la case, puis les produits du stock dans
-- l'ordre de leurs identifiants. Deux téléphones qui changent la même ligne s'attendent ; le second trouve une autre
-- version.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves ; `private.extra_d_un_aliment` garde sa signature et ses
-- libellés (son suffixe passe par `private.quantite_dite`).
--
-- RETOUR ARRIÈRE :
--   drop function public.retire_une_ligne(uuid, integer, date, text),
--     public.change_une_ligne(uuid, integer, numeric, text, date, text), private.ligne_hors_saisie(uuid, uuid);
--   rejouer la définition de private.extra_d_un_aliment de 0236 (les droits restent), puis
--   drop function private.quantite_dite(numeric, text);
--   les lignes déjà changées le restent.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. La quantité dite dans un libellé ─────────────────────────────────────
-- « , 30 g » ou « × 2 pots » : ce qu'un libellé d'aliment ajoute à son nom (0236).
create function private.quantite_dite(p_amount numeric, p_unit text) returns text
language sql immutable parallel safe set search_path = pg_catalog as $$
  select case when p_unit = 'g' then ', ' || replace(trim_scale(p_amount)::text, '.', ',') || ' g'
              else ' × ' || p_amount || ' ' || btrim(p_unit)
                   || case when p_amount > 1 and btrim(p_unit) !~ '[sxz]$' then 's' else '' end end
$$;

create or replace function private.extra_d_un_aliment(p_line jsonb, p_food public.aliment) returns jsonb
language plpgsql immutable security invoker set search_path = pg_catalog as $$
declare
  v_amount constant numeric := (p_line #>> '{quantity,amount}')::numeric;
  v_unit constant text := p_line #>> '{quantity,unit}';
  v_grams numeric;
  v_quantity text;
begin
  if p_food.id is null then
    return null;
  end if;
  if v_unit = 'g' then
    v_grams := v_amount;
  elsif v_unit = p_food.unite then
    v_grams := v_amount * p_food.unite_g;
  else
    return null;
  end if;
  if v_grams > 5000 then
    return null;
  end if;
  v_quantity := private.quantite_dite(v_amount, v_unit);
  return jsonb_build_object(
    'label', left(btrim(p_food.label), 80 - char_length(v_quantity)) || v_quantity,
    'aliment_id', p_food.id, 'grams', v_grams, 'estimated', false,
    'kcal', round(p_food.kcal_100g * v_grams / 100),
    'protein_g', round(p_food.protein_100g * v_grams / 100, 1),
    'carb_g', round(p_food.carb_100g * v_grams / 100, 1),
    'fat_g', round(p_food.fat_100g * v_grams / 100, 1),
    'fiber_g', round(p_food.fiber_100g * v_grams / 100, 1));
end $$;

-- ── 2. Une ligne qu'aucune saisie vivante ne porte ──────────────────────────
-- Un extra du foyer, ou la part mangée d'un repas du foyer : une ligne qui se lit sans se changer (l'ancienne appli,
-- ou une part) ; rien du foyer sinon, d'un autre ou inconnue : la même réponse.
create function private.ligne_hors_saisie(p_line uuid, p_household uuid) returns text
language sql stable security invoker set search_path = public, pg_temp as $$
  select case when exists (select 1 from public.meal_extra x where x.id = p_line and x.household_id = p_household)
                or exists (select 1 from public.meal_slot s
                            where s.portion_id = p_line and s.household_id = p_household and s.state = 'mange')
              then 'ligne_non_modifiable' else 'introuvable' end
$$;

-- ── 3. Changer la quantité d'une ligne ──────────────────────────────────────
create function public.change_une_ligne(
  p_line uuid, p_version int, p_amount numeric, p_unit text, p_today_day date, p_today_meal text
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_household constant uuid := public.current_household();
  v_today constant date := private.jour_de_paris(public.maintenant());
  v_path constant jsonpath := '$.blocks.*.lines[*] ? (@.line_id == $id)';
  v_id constant jsonb := jsonb_build_object('id', p_line);
  v_line record;
  v_grams numeric;
  v_before text;
  v_after text;
  v_day jsonb;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;

  select e.person_id, e.day, e.meal, l.portion_id, l.amount, x.grams into v_line
    from public.meal_extra x
    join public.meal_entry_line l on l.extra_id = x.id
    join public.meal_entry e on e.id = l.entry_id
   where x.id = p_line and x.household_id = v_household
     and e.finalisee and e.cancelled_at is null and not e.tombstone;
  if not found then
    return jsonb_build_object('status', private.ligne_hors_saisie(p_line, v_household),
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;
  if v_line.portion_id is not null or v_line.amount is null or not coalesce(v_line.grams > 0, false) then
    return jsonb_build_object('status', 'ligne_non_modifiable',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;
  if v_line.day < v_today - 7 then
    return jsonb_build_object('status', 'cible_impossible',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;

  perform private.verrouille_le_repas(v_line.person_id, v_line.day, v_line.meal);
  perform 1 from public.meal_slot s
    where s.id = (select x.meal_slot_id from public.meal_extra x where x.id = p_line)
      for update;
  -- Relue sous les verrous : un autre téléphone l'a peut-être changée, retirée, ou a annulé sa saisie.
  select e.person_id, e.day, x.grams, x.aliment_id, l.version, l.amount, l.unit, l.unit_g into v_line
    from public.meal_extra x
    join public.meal_entry_line l on l.extra_id = x.id
    join public.meal_entry e on e.id = l.entry_id
   where x.id = p_line and e.cancelled_at is null
     for update of x, l;
  if not found then
    return jsonb_build_object('status', 'introuvable',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;
  if p_version is distinct from v_line.version then
    return jsonb_build_object(
      'status', 'version_perimee',
      'line', jsonb_path_query_first(public.jour_detail(v_line.person_id, v_line.day), v_path, v_id),
      'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;

  -- En grammes, ou dans l'unité de la ligne aux grammes de son jour : jamais celle de l'aliment d'aujourd'hui.
  v_grams := case when p_amount <= 0 then null
                  when p_unit = 'g' then p_amount
                  when p_unit = v_line.unit then p_amount * v_line.unit_g end;
  if v_grams is null or v_grams > 5000 then
    return jsonb_build_object('status', 'donnees_invalides',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;

  perform 1 from public.stock_item s
    where s.id in (select k.product_id from public.meal_line_stock k where k.extra_id = p_line)
       or (s.household_id = v_household and s.aliment_id = v_line.aliment_id)
    order by s.id
      for update;
  perform private.rend_le_stock(p_line);

  v_before := private.quantite_dite(v_line.amount, v_line.unit);
  v_after := private.quantite_dite(p_amount, p_unit);
  update public.meal_extra x
     set grams = v_grams,
         kcal = round(x.kcal * v_grams / x.grams),
         protein_g = round(x.protein_g * v_grams / x.grams, 1),
         carb_g = round(x.carb_g * v_grams / x.grams, 1),
         fat_g = round(x.fat_g * v_grams / x.grams, 1),
         fiber_g = round(x.fiber_g * v_grams / x.grams, 1),
         -- Le libellé qui finit par l'ancienne quantité (celui d'un aliment) dit la nouvelle ; un autre reste tel
         -- qu'il a été écrit.
         label = case when right(x.label, char_length(v_before)) = v_before
                      then left(left(x.label, char_length(x.label) - char_length(v_before)),
                                80 - char_length(v_after)) || v_after
                      else x.label end
   where x.id = p_line;
  update public.meal_entry_line l
     set amount = p_amount, unit = p_unit, unit_g = case when p_unit = 'g' then 1 else l.unit_g end,
         version = l.version + 1
   where l.extra_id = p_line;
  perform private.suit_le_stock(p_line, p_amount, p_unit);

  v_day := public.jour_detail(v_line.person_id, v_line.day);
  return jsonb_build_object('status', 'ok', 'line', jsonb_path_query_first(v_day, v_path, v_id),
                            'gauges', v_day -> 'gauges',
                            'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
end $$;
comment on function public.change_une_ligne(uuid, integer, numeric, text, date, text) is
  'S5 : la quantité d''une ligne notée change ; ses valeurs suivent sa copie, le stock la différence (A-7, A-10).';

-- ── 4. Retirer une ligne ────────────────────────────────────────────────────
create function public.retire_une_ligne(p_line uuid, p_line_version int, p_today_day date, p_today_meal text)
returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_household constant uuid := public.current_household();
  v_today constant date := private.jour_de_paris(public.maintenant());
  v_entry public.meal_entry;
  v_of_entry boolean;
  v_portion uuid;
  v_version int;
  v_alone boolean;
  v_cancelled jsonb;
  v_taken public.meal_entry_portion;
  v_back public.portion;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;

  -- Un extra d'une saisie, ou la part mangée du repas, qui a la version de la saisie qui l'a notée.
  select e.* into v_entry
    from public.meal_extra x
    join public.meal_entry_line l on l.extra_id = x.id
    join public.meal_entry e on e.id = l.entry_id
   where x.id = p_line and x.household_id = v_household
     and e.finalisee and e.cancelled_at is null and not e.tombstone;
  v_of_entry := not found;
  if v_of_entry then
    select e.* into v_entry
      from public.meal_entry e
      join public.meal_slot s
        on s.household_id = e.household_id and s.user_profile_id = e.person_id and s.day = e.day and s.meal = e.meal
     where e.portion_id = p_line and e.household_id = v_household and e.kind = 'meal'
       and e.finalisee and e.cancelled_at is null and not e.tombstone
       and s.state = 'mange' and s.portion_id = p_line
     order by e.created_at desc
     limit 1;
    if not found then
      return jsonb_build_object('status', private.ligne_hors_saisie(p_line, v_household),
                                'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
    end if;
  end if;
  if v_entry.day < v_today - 7 then
    return jsonb_build_object('status', 'cible_impossible',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;

  perform private.verrouille_le_repas(v_entry.person_id, v_entry.day, v_entry.meal);
  -- Relue sous le verrou du repas, que tout ce qui écrit une saisie prend : changée, retirée ou annulée entre-temps ?
  select * into v_entry from public.meal_entry e where e.id = v_entry.id and e.cancelled_at is null;
  if v_of_entry then
    v_portion := p_line;
    v_version := v_entry.version;
  else
    select l.portion_id, l.version into v_portion, v_version
      from public.meal_entry_line l where l.extra_id = p_line and l.entry_id = v_entry.id;
  end if;
  if v_entry.id is null or v_version is null then
    return jsonb_build_object('status', 'introuvable',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;
  if p_line_version is distinct from v_version then
    return jsonb_build_object('status', 'saisie_perimee',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;

  v_alone := v_of_entry or (v_entry.portion_id is null
                            and not exists (select 1 from public.meal_entry_line l
                                             where l.entry_id = v_entry.id and l.extra_id <> p_line));
  if v_alone then
    v_cancelled := public.annule_une_saisie(v_entry.id, v_entry.version, p_today_day, p_today_meal);
    if v_cancelled ->> 'status' <> 'ok' then
      return v_cancelled;
    end if;
  else
    if v_portion is not null then
      -- Mangée en plus : elle revient à son état d'avant si personne n'y a touché depuis, comme à l'annulation.
      select * into v_back from public.portion p
       where p.id = v_portion and p.household_id = v_household
         for update;
      select * into v_taken from public.meal_entry_portion m
       where m.entry_id = v_entry.id and m.portion_id = v_portion;
      if v_back.state is distinct from 'mangee' or v_back.version is distinct from v_taken.version_after then
        return jsonb_build_object('status', 'part_plus_disponible',
                                  'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
      end if;
      update public.portion p
         set state = case v_taken.before ->> 'location' when 'congelateur' then 'decongelee'
                          else v_taken.before ->> 'state' end
       where p.id = v_portion;
      delete from public.meal_entry_portion m where m.entry_id = v_entry.id and m.portion_id = v_portion;
    end if;
    perform 1 from public.meal_slot s
      where s.id = (select x.meal_slot_id from public.meal_extra x where x.id = p_line)
        for update;
    perform 1 from public.stock_item s
      where s.id in (select k.product_id from public.meal_line_stock k where k.extra_id = p_line)
      order by s.id
        for update;
    perform private.rend_le_stock(p_line);
    -- Sa ligne de saisie et ses prises de stock partent avec lui.
    delete from public.meal_extra x where x.id = p_line;
  end if;

  select * into v_back from public.portion p
   where p.id = v_portion and p.state in ('au_frais', 'decongelee');
  return jsonb_build_object(
    'status', 'ok',
    'removed', case when v_alone then 'entry' else 'line' end,
    'restored_portion', case when v_back.id is not null then jsonb_build_object(
                          'portion_id', v_back.id, 'dish_id', v_back.dish_id, 'version', v_back.version) end,
    'ask_discarded', coalesce(v_back.due_on <= v_today, false),
    'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
end $$;
comment on function public.retire_une_ligne(uuid, integer, date, text) is
  'S5 : une ligne notée part ; la seule d''une saisie, ou sa part mangée, annule la saisie (A-10, D23).';

-- ── 5. Les droits ───────────────────────────────────────────────────────────
revoke all on function private.quantite_dite(numeric, text), private.extra_d_un_aliment(jsonb, public.aliment),
  private.ligne_hors_saisie(uuid, uuid), public.change_une_ligne(uuid, integer, numeric, text, date, text),
  public.retire_une_ligne(uuid, integer, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.change_une_ligne(uuid, integer, numeric, text, date, text),
  public.retire_une_ligne(uuid, integer, date, text) to authenticated;
