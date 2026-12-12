-- ═══════════════════════════════════════════════════════════════════════════
-- 0241 · LES HABITUDES DE LA PERSONNE (parcours « Aujourd'hui », A10b ; contrat P6)
--
-- Une habitude, c'est ce que la personne mange d'ordinaire (« Mon dessert : 2 pots de fromage blanc, 40 g de
-- granola »), qu'elle reprend en un appui et que le dosage (A10d) ajuste au reste du jour.
-- `habit` : à la personne, son nom unique pour elle (comparé par `nom_comparable`), ses usages. `habit_item` : de 1 à 6
-- lignes, chacune un instantané de l'aliment à l'enregistrement (nom, mode, unité, poids d'une pièce) et sa quantité
-- habituelle, dans le domaine du dosage : au gramme (unité « g »), un multiple de 5 de 5 à 200 ; sinon, de 1 à 20
-- pièces ; jamais plus de 5 000 g, ce qu'une ligne de repas porte au plus (0236). L'instantané fait qu'une ligne ne
-- se relit jamais « 2 g » quand l'aliment change : le dosage la dira obsolète.
-- Données de santé au sens large : RLS par PERSONNE (l'autre membre du foyer ne lit rien), cascade avec le profil,
-- export de la personne. `authenticated` n'a que `select` : seules les fonctions `security definer` y écrivent.
--
-- `public.enregistre_une_habitude(...)` : les aliments sont de mon foyer, gardés (`for key share`) jusqu'à leur copie,
-- et le total habituel tient en 10 000 kcal (arrondi par ligne, comme la journée l'additionne). Une ligne fautive est
-- désignée par son rang ; rien n'est écrit. Rien n'est écrit en double :
--  - le même `id` : l'habitude si elle est à moi et du même contenu, sinon `identifiant_deja_utilise` ; l'`id` d'une
--    habitude de quelqu'un d'autre rend le même statut, et rien d'elle ;
--  - un nom déjà pris : l'existante si elle a le même contenu, sinon `habitude_existe` avec l'existante.
-- Le contenu : le nom comparable et les lignes dans l'ordre (aliment, quantité). Deux enregistrements simultanés du
-- même nom : l'index unique fait attendre le second, qui relit la première une fois validée. Les six lignes au plus
-- sont une contrainte de la ligne (`position` de 0 à 5, dans la clé), qui tient sans verrou.
--
-- `note_un_repas` : la définition de 0237, à trois changements près. Une habitude reprise doit être à moi
-- (`donnees_invalides` sinon, pour une inconnue comme pour celle d'un autre) ; la saisie la porte ; un repas noté
-- (pas un rejeu, pas une pierre tombale, pas un refus) compte un usage de plus. `meal_entry.habit_id` reste sans clé
-- étrangère : la garde de 0230 le fige une fois la saisie finalisée, un `set null` y buterait, et une habitude ne
-- disparaît qu'avec sa personne, dont les saisies partent avec elle.
--
-- COMPATIBLE avec l'appli en ligne : deux tables neuves, une fonction neuve, `note_un_repas` garde sa signature et sa
-- réponse (une habitude y était refusée), `export_my_data()` gagne une clé. Un aliment retiré par l'ancienne appli
-- détache la ligne (`set null`), qui garde son nom.
--
-- RETOUR ARRIÈRE :
--   `create or replace public.export_my_data()` avec la définition d'avant (sans la clé `habits`) ;
--   rejouer la définition de `public.note_un_repas` de 0237, avec ses droits ;
--   drop function public.enregistre_une_habitude(uuid, text, uuid[], numeric[]);
--   drop table public.habit_item, public.habit;
-- Les saisies gardent l'identifiant de leur habitude, qui ne désigne plus rien.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Les tables ───────────────────────────────────────────────────────────
create table public.habit (
  id            uuid primary key,
  household_id  uuid not null references public.household (id) on delete cascade,
  person_id     uuid not null references public.user_profile (id) on delete cascade,
  name          text not null check (char_length(name) between 1 and 80 and name = btrim(name)
                                     and name !~ '[[:cntrl:]]' and public.nom_comparable(name) <> ''),
  times_used    int not null default 0 check (times_used >= 0),
  last_used_at  timestamptz,
  created_at    timestamptz not null default now()
);
create unique index habit_nom_unique on public.habit (person_id, public.nom_comparable(name));

create table public.habit_item (
  habit_id        uuid not null references public.habit (id) on delete cascade,
  position        smallint not null check (position between 0 and 5),
  food_id         uuid references public.aliment (id) on delete set null,
  name            text not null check (char_length(name) between 1 and 80),
  mode            text not null check (mode in ('gram', 'unit')),
  unit_label      text not null check (char_length(btrim(unit_label)) between 1 and 20),
  unit_g          numeric not null check (unit_g >= 1 and unit_g <= 5000),
  usual_quantity  numeric not null,
  primary key (habit_id, position),
  -- Le domaine du dosage (`domain/dosage.py`), que la fonction d'écriture contrôle avant : ce qui la contournerait bute ici.
  constraint habit_item_quantite_du_dosage check (
    case mode
      when 'gram' then usual_quantity between 5 and 200 and usual_quantity % 5 = 0
      else usual_quantity between 1 and 20 and usual_quantity % 1 = 0 and usual_quantity * unit_g <= 5000
    end)
);
-- La clé étrangère `set null` vers `aliment` : sans index, chaque aliment retiré parcourrait toutes les lignes.
create index habit_item_aliment on public.habit_item (food_id) where food_id is not null;

-- ── 2. Les droits : la personne lit les siennes, personne n'écrit ───────────
alter table public.habit enable row level security;
alter table public.habit force row level security;
alter table public.habit_item enable row level security;
alter table public.habit_item force row level security;

create policy habit_lecture on public.habit for select to authenticated
  using (person_id = (select auth.uid()));
create policy habit_item_lecture on public.habit_item for select to authenticated
  using (exists (select 1 from public.habit h where h.id = habit_id and h.person_id = (select auth.uid())));

revoke all on table public.habit, public.habit_item
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.habit, public.habit_item to authenticated;

-- ── 3. Enregistrer une habitude ─────────────────────────────────────────────
create function public.enregistre_une_habitude(p_id uuid, p_name text, p_food_ids uuid[], p_quantities numeric[])
 returns jsonb
 language plpgsql
 volatile
 security definer
 set search_path = public, pg_temp
as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_name constant text := btrim(p_name);
  v_lines jsonb;
  v_fault jsonb;
  v_habit public.habit;
  v_created boolean;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or v_name is null or char_length(v_name) not between 1 and 80 or v_name ~ '[[:cntrl:]]'
     or public.nom_comparable(v_name) = ''
     or array_ndims(p_food_ids) is distinct from 1 or array_ndims(p_quantities) is distinct from 1
     or cardinality(p_food_ids) not between 1 and 6 or cardinality(p_quantities) <> cardinality(p_food_ids)
     or array_position(p_food_ids, null) is not null or array_position(p_quantities, null) is not null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;

  -- Gardés jusqu'à leur copie : un aliment retiré entre la lecture et l'écriture casserait la clé étrangère.
  perform 1 from public.aliment a
    where a.household_id = v_household and a.id = any(p_food_ids)
    order by a.id
      for key share;

  -- Chaque ligne avec son aliment de mon foyer (null sinon), son mode et ses grammes.
  select jsonb_agg(jsonb_build_object(
           'index', l.n - 1, 'food_id', l.food_id, 'quantity', l.quantity, 'known', a.id is not null,
           'name', btrim(a.label), 'mode', m.mode, 'unit_label', a.unite, 'unit_g', a.unite_g,
           'grams', case m.mode when 'gram' then l.quantity else l.quantity * a.unite_g end,
           'kcal', round(a.kcal_100g * case m.mode when 'gram' then l.quantity else l.quantity * a.unite_g end / 100))
         order by l.n)
    into v_lines
    from unnest(p_food_ids, p_quantities) with ordinality as l (food_id, quantity, n)
    left join public.aliment a on a.id = l.food_id and a.household_id = v_household
    cross join lateral (select case when lower(btrim(a.unite)) = 'g' then 'gram' else 'unit' end as mode) m;

  select jsonb_build_object(
           'status', case when not (x ->> 'known')::boolean then 'aliment_inconnu' else 'quantite_hors_domaine' end,
           'index', (x ->> 'index')::int)
    into v_fault
    from jsonb_array_elements(v_lines) x
   where not (x ->> 'known')::boolean
      or not case x ->> 'mode'
               when 'gram' then (x ->> 'quantity')::numeric between 5 and 200 and (x ->> 'quantity')::numeric % 5 = 0
               else (x ->> 'quantity')::numeric between 1 and 20 and (x ->> 'quantity')::numeric % 1 = 0
                    and (x ->> 'grams')::numeric <= 5000
             end
   order by (x ->> 'index')::int
   limit 1;
  if v_fault is not null then
    return v_fault;
  end if;
  if (select sum((x ->> 'kcal')::numeric) from jsonb_array_elements(v_lines) x) > 10000 then
    return jsonb_build_object('status', 'energie_hors_domaine');
  end if;

  insert into public.habit (id, household_id, person_id, name, created_at)
  values (p_id, v_household, v_person, v_name, public.maintenant())
  on conflict do nothing
  returning * into v_habit;
  v_created := v_habit.id is not null;

  if v_created then
    insert into public.habit_item (habit_id, position, food_id, name, mode, unit_label, unit_g, usual_quantity)
    select p_id, (x ->> 'index')::smallint, (x ->> 'food_id')::uuid, x ->> 'name', x ->> 'mode', x ->> 'unit_label',
           (x ->> 'unit_g')::numeric, (x ->> 'quantity')::numeric
      from jsonb_array_elements(v_lines) x;
  else
    select * into v_habit from public.habit h where h.id = p_id;
    if not found then
      select * into v_habit from public.habit h
       where h.person_id = v_person and public.nom_comparable(h.name) = public.nom_comparable(v_name);
      if not found then
        -- L'habitude qui a fait buter l'`insert` a disparu depuis : la requête se rejoue.
        raise exception 'habitude disparue pendant l''enregistrement' using errcode = '40001';
      end if;
    elsif v_habit.person_id <> v_person then
      return jsonb_build_object('status', 'identifiant_deja_utilise');
    end if;

    -- `jsonb` compare les nombres par leur valeur : 40 et 40.0 sont la même quantité.
    if (public.nom_comparable(v_habit.name),
        (select jsonb_agg(jsonb_build_array(i.food_id, i.usual_quantity) order by i.position)
           from public.habit_item i where i.habit_id = v_habit.id))
       is distinct from
       (public.nom_comparable(v_name),
        (select jsonb_agg(jsonb_build_array(x -> 'food_id', x -> 'quantity') order by (x ->> 'index')::int)
           from jsonb_array_elements(v_lines) x)) then
      if v_habit.id = p_id then
        return jsonb_build_object('status', 'identifiant_deja_utilise');
      end if;
      return jsonb_build_object('status', 'habitude_existe', 'habit_id', v_habit.id);
    end if;
  end if;

  return jsonb_build_object('status', 'ok', 'created', v_created, 'habit_id', v_habit.id);
end;
$$;

revoke all on function public.enregistre_une_habitude(uuid, text, uuid[], numeric[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.enregistre_une_habitude(uuid, text, uuid[], numeric[]) to authenticated;

-- ── 4. Noter un repas par une habitude ──────────────────────────────────────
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
  v_slot_created boolean;
  v_extras jsonb;
  v_noted boolean;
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
  if p_entry is null or v_lines is null or v_lines @> '[null]'
     or (p_habit is not null
         and not exists (select 1 from public.habit h where h.id = p_habit and h.person_id = v_person))
     or (select count(*) from jsonb_array_elements(v_lines) l
          where l ->> 'type' in ('planned_dish', 'stock_dish')) > 1 then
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

    insert into public.meal_entry (id, household_id, person_id, day, meal, kind, habit_id, contenu)
    values (p_entry, v_household, v_person, p_day, p_meal, 'addition', p_habit, v_contenu)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.meal_entry e where e.id = p_entry;
      if v_existing.person_id is distinct from v_person or v_existing.contenu <> v_contenu then
        raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
      end if;
      return jsonb_build_object(
        'status', 'ok', 'replay', true, 'outcome', 'already_done',
        -- Une pierre tombale n'a jamais été rendue ; une saisie annulée depuis, si.
        'entry', case when not v_existing.tombstone
                      then jsonb_build_object('id', v_existing.id, 'version', v_existing.version,
                                              'kind', v_existing.kind, 'day', v_existing.day,
                                              'meal', private.repas_de_l_api(v_existing.meal)) end,
        'lines', private.lignes_rendues(v_household, p_entry, v_lines, 'already_noted', 'already_noted',
                                        coalesce(v_existing.portion_id, v_portion)),
        'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
    end if;

    -- Les aliments de mon foyer, gardés jusqu'à leur copie, puis la copie de chaque ligne `food` ou `free`, à sa place.
    perform 1 from public.aliment a
      where a.household_id = v_household
        and a.id in (select (l ->> 'food_id')::uuid from jsonb_array_elements(v_lines) l where l ->> 'type' = 'food')
      order by a.id
        for key share;
    select coalesce(jsonb_agg(jsonb_build_object('id', gen_random_uuid(), 'index', l.n - 1)
                              || case l.value ->> 'type'
                                   when 'food' then private.extra_d_un_aliment(l.value, a)
                                   else jsonb_build_object('label', l.value -> 'label', 'aliment_id', null,
                                                           'grams', l.value -> 'grams', 'kcal', l.value -> 'kcal',
                                                           'protein_g', l.value -> 'protein_g', 'carb_g', 0,
                                                           'fat_g', 0, 'fiber_g', 0,
                                                           'estimated', l.value -> 'estimated') end
                              order by l.n), '[]')
      into v_extras
      from jsonb_array_elements(v_lines) with ordinality as l (value, n)
      left join public.aliment a
        on l.value ->> 'type' = 'food' and a.id = (l.value ->> 'food_id')::uuid and a.household_id = v_household
     where l.value ->> 'type' in ('food', 'free');
    if v_extras @> '[null]' then
      raise exception 'donnees_invalides' using errcode = 'PR001';
    end if;

    v_noted := v_slot_state is not distinct from 'mange'
               or exists (select 1 from public.meal_entry e
                           where e.person_id = v_person and e.day = p_day and e.meal = p_meal
                             and e.kind = 'meal' and e.cancelled_at is null);
    if v_noted then
      if v_dish is not null then
        raise exception 'repas_deja_note' using errcode = 'PR001';
      end if;
      if v_extras = '[]' then
        update public.meal_entry set finalisee = true, tombstone = true where id = p_entry;
        update public.meal_entry set cancelled_at = v_now, version = 2 where id = p_entry;
        return jsonb_build_object(
          'status', 'ok', 'replay', false, 'outcome', 'already_done', 'entry', null,
          'lines', private.lignes_rendues(v_household, p_entry, v_lines, 'already_noted', 'already_noted', v_portion),
          'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
      end if;
      -- Une saisie de repas vivante sans case (retirée par un autre chemin) : les extras n'auraient nulle part où aller.
      if v_slot_id is null then
        raise exception 'repas_change' using errcode = 'PR001';
      end if;
      update public.meal_entry set finalisee = true where id = p_entry;
    else
      if v_portion is not null then
        if v_slot_state is distinct from 'prevu' or v_slot_portion is null then
          raise exception 'aucun_plat_prevu' using errcode = 'PR001';
        end if;
        if v_slot_portion <> v_portion then
          raise exception 'repas_change' using errcode = 'PR001';
        end if;
        if not exists (select 1 from public.portion p where p.id = v_portion and p.state in ('au_frais', 'decongelee')) then
          raise exception 'part_plus_disponible' using errcode = 'PR001';
        end if;
      elsif v_dish is not null then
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

      -- À l'heure habituelle du repas, ou maintenant si elle n'est pas encore passée. Le déclencheur consomme la part ;
      -- un repas que seuls des aliments décrivent n'en porte aucune.
      v_slot_created := v_slot_id is null;
      if v_slot_created then
        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at, portion_id)
        values (v_household, v_person, p_day, p_meal, 'mange', least(private.moment_du_repas(p_day, p_meal), v_now),
                v_portion)
        on conflict on constraint meal_slot_unique do nothing
        returning id into v_slot_id;
        if v_slot_id is null then
          raise exception 'repas_change' using errcode = 'PR001';
        end if;
      else
        update public.meal_slot
           set state = 'mange', eaten_at = least(private.moment_du_repas(p_day, p_meal), v_now), portion_id = v_portion
         where id = v_slot_id;
      end if;
      update public.meal_entry
         set kind = 'meal', portion_id = v_portion, prev_portion_id = v_slot_portion, prev_state = v_slot_state,
             slot_created = v_slot_created, finalisee = true
       where id = p_entry;
    end if;

    insert into public.meal_extra (id, household_id, meal_slot_id, label, aliment_id, grams, kcal, protein_g, carb_g,
                                   fat_g, fiber_g, planifie)
    select (x ->> 'id')::uuid, v_household, v_slot_id, x ->> 'label', (x ->> 'aliment_id')::uuid,
           (x ->> 'grams')::numeric, (x ->> 'kcal')::numeric, (x ->> 'protein_g')::numeric, (x ->> 'carb_g')::numeric,
           (x ->> 'fat_g')::numeric, (x ->> 'fiber_g')::numeric, false
      from jsonb_array_elements(v_extras) x;
    insert into public.meal_entry_line (entry_id, extra_id, item_index, estimated)
    select p_entry, (x ->> 'id')::uuid, (x ->> 'index')::smallint, (x ->> 'estimated')::boolean
      from jsonb_array_elements(v_extras) x;

    update public.habit set times_used = times_used + 1, last_used_at = v_now where id = p_habit;

    return jsonb_build_object(
      'status', 'ok', 'replay', false,
      'outcome', case when v_noted and v_portion is not null then 'partly_done' else 'done' end,
      'entry', jsonb_build_object('id', p_entry, 'version', 1, 'kind', case when v_noted then 'addition' else 'meal' end,
                                  'day', p_day, 'meal', private.repas_de_l_api(p_meal)),
      'lines', private.lignes_rendues(v_household, p_entry, v_lines,
                                      case when v_noted then 'already_noted' else 'noted' end, 'noted', v_portion),
      'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  -- `PR001` : un refus de cette fonction ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    get stacked diagnostics v_status = message_text;
  end;
  return jsonb_build_object('status', v_status, 'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
end $$;

revoke all on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb) to authenticated;

-- ── 5. L'export de la personne connaît ses habitudes ────────────────────────
-- Les siennes seulement, avec leurs lignes dans l'ordre. `export_my_data` est `security definer`.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'habits\', (select coalesce(jsonb_agg(jsonb_build_object(\'id\', h.id, \'name\', h.name,\n'
    || E'                        \'times_used\', h.times_used, \'last_used_at\', h.last_used_at,\n'
    || E'                        \'created_at\', h.created_at,\n'
    || E'                        \'items\', (select coalesce(jsonb_agg(jsonb_build_object(\'position\', i.position,\n'
    || E'                                       \'food_id\', i.food_id, \'name\', i.name, \'mode\', i.mode,\n'
    || E'                                       \'unit_label\', i.unit_label, \'unit_g\', i.unit_g,\n'
    || E'                                       \'usual_quantity\', i.usual_quantity) order by i.position), \'[]\'::jsonb)\n'
    || E'                                    from public.habit_item i where i.habit_id = h.id))\n'
    || E'                        order by h.created_at, h.id), \'[]\'::jsonb)\n'
    || E'                      from public.habit h where h.person_id = auth.uid())\n';
begin
  if v_corps not like '%''habits''%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%''habits''%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
