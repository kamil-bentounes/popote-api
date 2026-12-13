-- ═══════════════════════════════════════════════════════════════════════════
-- 0286 · NOTER POUR UN MEMBRE DU FOYER (plan Semaine et Frigo, W13, MS7a ; amendements A-1, A-2, A-8)
--
-- `private.ecrit_un_repas(p_for, p_by, …)` : le corps de `note_un_repas` (0241) pour une personne visée (`p_for`, un
-- membre du foyer de qui note, sinon `introuvable`), écrit par `p_by` (`meal_entry.noted_by`). Trois changements :
--  - le verrou du repas, les parts, la case et le « déjà noté » sont ceux de la personne VISÉE ; l'habitude reprise est
--    celle de qui note (son raccourci, pas celui de l'autre) ;
--  - un rejeu exige aussi le même auteur : le même identifiant envoyé par l'autre n'est pas le même envoi ;
--  - A-1 : une part à jeter ne se mange pas. `planned_dish` la refuse (`part_non_eligible`), sauf sur un repas passé
--    où elle était prévue (le rattrapage, B2 : « Tu l'as mangée mercredi soir ? ») ; `stock_dish` ne la choisit jamais,
--    et refuse quand le plat n'a plus que des parts à jeter. Un repas noté « rien » (`nothing`) est noté : aucune ligne
--    ne s'y ajoute (`repas_deja_note`).
-- `public.note_un_repas` en devient l'enveloppe (`p_for = p_by = moi`), signature et réponses inchangées ;
-- `public.note_un_repas_pour(p_person, …)` note pour un membre du foyer. Le morceau d'« Aujourd'hui » rendu est celui de
-- qui note : c'est son écran. Le moment courant reste donné par la route, qui lit l'horloge de l'appli.
--
-- `meal_entry` (table neuve d'« Aujourd'hui ») : `noted_by` (qui a noté ; nul quand ce profil part, la saisie restant
-- à sa personne), `kind` gagne `nothing` (« rien mangé », annulable, un repas noté comme `meal`), `meal` gagne
-- `collation` (A-8 ; rien n'y écrit encore). La garde fige `noted_by` comme les parts : il ne se perd que si le profil
-- a disparu.
--
-- `public.annule_une_saisie` annule aussi la saisie d'un membre de mon foyer (A-2) : verrou, case et « dernière saisie »
-- de sa personne ; le repas mangé se défait par `private.rend_le_repas_mange`, le cœur de `annule_mange` (0129) sans
-- sa garde « ma case », que `annule_mange` garde. Une saisie `nothing` rend à la case ce qu'elle portait (son état, sa
-- part si elle est encore là et qu'aucune autre case prévue ne la prend) et retire le devenir de cette part qui
-- attendait sa réponse.
--
-- COMPATIBLE avec l'appli en ligne : une colonne nullable remplie pour l'existant, des contraintes relâchées, une
-- fonction neuve ; `note_un_repas` et `annule_une_saisie` gardent signature et réponses pour la personne elle-même.
--
-- RETOUR ARRIÈRE (avant qu'une saisie `nothing` ou `collation` existe ; sinon les annuler d'abord) :
--   rejouer `public.note_un_repas` de 0241, `public.annule_une_saisie` et `private.garde_la_saisie` de 0238,
--   `public.annule_mange` de 0129, avec leurs droits ;
--   drop function private.rend_le_repas_mange(uuid);
--   drop function public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb);
--   drop function private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb);
--   drop index public.meal_entry_un_repas_vivant;
--   create unique index meal_entry_un_repas_vivant on public.meal_entry (person_id, day, meal)
--     where kind = 'meal' and cancelled_at is null;
--   alter table public.meal_entry drop constraint meal_entry_kind_check, drop constraint meal_entry_meal_check,
--     add constraint meal_entry_kind_check check (kind in ('meal', 'addition')),
--     add constraint meal_entry_meal_check check (meal in ('dejeuner', 'diner')),
--     drop column noted_by;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. La saisie : qui l'a notée, « rien », la collation ────────────────────
alter table public.meal_entry
  add column noted_by uuid references public.user_profile (id) on delete set null;
comment on column public.meal_entry.noted_by is
  'Qui a noté (la personne, ou un membre de son foyer) ; nul quand ce profil part.';
-- La clé étrangère `set null` : sans index, chaque profil supprimé parcourrait toutes les saisies.
create index meal_entry_noted_by on public.meal_entry (noted_by) where noted_by is not null;
-- Avant la garde redéfinie, qui fige `noted_by`.
update public.meal_entry set noted_by = person_id;

alter table public.meal_entry
  drop constraint meal_entry_kind_check,
  add constraint meal_entry_kind_check check (kind in ('meal', 'addition', 'nothing')),
  drop constraint meal_entry_meal_check,
  add constraint meal_entry_meal_check check (meal in ('dejeuner', 'diner', 'collation'));

-- Un repas noté vivant par personne, jour et repas : « mangé » ou « rien ».
drop index public.meal_entry_un_repas_vivant;
create unique index meal_entry_un_repas_vivant on public.meal_entry (person_id, day, meal)
  where kind in ('meal', 'nothing') and cancelled_at is null;

create or replace function private.garde_la_saisie() returns trigger
language plpgsql set search_path = '' as $$
begin
  if (new.id, new.household_id, new.person_id, new.day, new.meal, new.created_at, new.contenu)
     is distinct from (old.id, old.household_id, old.person_id, old.day, old.meal, old.created_at, old.contenu) then
    raise exception 'saisie_figee' using errcode = '42501';
  end if;
  -- Qui a noté ne se perd que parce que son profil a disparu (clé étrangère `set null`).
  if new.noted_by is distinct from old.noted_by
     and (new.noted_by is not null or exists (select 1 from public.user_profile u where u.id = old.noted_by)) then
    raise exception 'saisie_figee' using errcode = '42501';
  end if;
  if old.finalisee then
    if not new.finalisee
       or (new.kind, new.slot_created, new.prev_state, new.habit_id, new.tombstone)
          is distinct from (old.kind, old.slot_created, old.prev_state, old.habit_id, old.tombstone) then
      raise exception 'finalisation_figee' using errcode = '42501';
    end if;
    -- Une part ne se perd que parce qu'elle a disparu (clé étrangère `set null`) : jamais remplacée, jamais retirée à la main.
    if (new.portion_id is distinct from old.portion_id
        and (new.portion_id is not null or exists (select 1 from public.portion p where p.id = old.portion_id)))
       or (new.prev_portion_id is distinct from old.prev_portion_id
           and (new.prev_portion_id is not null or exists (select 1 from public.portion p where p.id = old.prev_portion_id))) then
      raise exception 'finalisation_figee' using errcode = '42501';
    end if;
  end if;
  if new.cancelled_at is distinct from old.cancelled_at then
    if old.cancelled_at is not null or new.cancelled_at is null or not old.finalisee
       or new.version <> old.version + 1 then
      raise exception 'annulation_interdite' using errcode = '42501';
    end if;
  elsif new.version <> old.version then
    raise exception 'version_figee' using errcode = '42501';
  elsif new.restored_planned is distinct from old.restored_planned then
    raise exception 'annulation_figee' using errcode = '42501';
  end if;
  return new;
end $$;

revoke all on function private.garde_la_saisie()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. Écrire un repas pour une personne du foyer ───────────────────────────
-- Rend la réponse de `note_un_repas` sans le morceau d'« Aujourd'hui », que chaque enveloppe ajoute pour son écran.
-- `security invoker` et fermée à tout rôle : seules les fonctions `security definer` de ce plan l'appellent.
create function private.ecrit_un_repas(
  p_for uuid, p_by uuid, p_entry uuid, p_day date, p_meal text, p_habit uuid, p_items jsonb
) returns jsonb
language plpgsql volatile security invoker set search_path = public, pg_temp as $$
declare
  v_household constant uuid := (select u.household_id from public.user_profile u where u.id = p_by);
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_lines jsonb;
  v_dish jsonb;
  v_contenu bytea;
  v_portion uuid;
  v_eligible boolean;
  v_locked uuid[];
  v_slot_id uuid;
  v_slot_state text;
  v_slot_portion uuid;
  v_slot_created boolean;
  v_eaten_at timestamptz;
  v_extras jsonb;
  v_noted boolean;
  v_existing public.meal_entry;
  v_status text;
begin
  if v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if not exists (select 1 from public.user_profile u where u.id = p_for and u.household_id = v_household) then
    return jsonb_build_object('status', 'introuvable');
  end if;

  if jsonb_typeof(p_items) = 'array' then
    if jsonb_array_length(p_items) between 1 and 20 then
      select jsonb_agg(private.ligne_de_repas(i.value) order by i.n) into v_lines
        from jsonb_array_elements(p_items) with ordinality as i (value, n);
    end if;
  end if;
  if p_entry is null or v_lines is null or v_lines @> '[null]'
     or (p_habit is not null
         and not exists (select 1 from public.habit h where h.id = p_habit and h.person_id = p_by))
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

  perform private.verrouille_le_repas(p_for, p_day, p_meal);

  begin
    -- Les parts d'abord (celle de la ligne, celles du plat du stock et celle que porte la case), puis la case : l'ordre
    -- de `mange_une_part`.
    select s.portion_id into v_slot_portion
      from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = p_for and s.day = p_day and s.meal = p_meal;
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
     where s.household_id = v_household and s.user_profile_id = p_for and s.day = p_day and s.meal = p_meal
       for update;

    insert into public.meal_entry (id, household_id, person_id, noted_by, day, meal, kind, habit_id, contenu)
    values (p_entry, v_household, p_for, p_by, p_day, p_meal, 'addition', p_habit, v_contenu)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.meal_entry e where e.id = p_entry;
      if v_existing.person_id is distinct from p_for or v_existing.noted_by is distinct from p_by
         or v_existing.contenu <> v_contenu then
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
                                        coalesce(v_existing.portion_id, v_portion)));
    end if;

    -- Les aliments du foyer, gardés jusqu'à leur copie, puis la copie de chaque ligne `food` ou `free`, à sa place.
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

    -- « Rien mangé » est une réponse entière : rien ne s'y ajoute, il s'annule d'abord.
    if exists (select 1 from public.meal_entry e
                where e.person_id = p_for and e.day = p_day and e.meal = p_meal
                  and e.kind = 'nothing' and e.cancelled_at is null) then
      raise exception 'repas_deja_note' using errcode = 'PR001';
    end if;
    v_noted := v_slot_state is not distinct from 'mange'
               or exists (select 1 from public.meal_entry e
                           where e.person_id = p_for and e.day = p_day and e.meal = p_meal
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
          'lines', private.lignes_rendues(v_household, p_entry, v_lines, 'already_noted', 'already_noted', v_portion));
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
        -- A-1 : à jeter, elle ne se mange plus ; seul le repas passé où elle était prévue la reconnaît mangée (B2).
        if private.fin_du_repas(p_day, p_meal) > v_now
           and exists (select 1 from public.portion p where p.id = v_portion and p.due_on <= v_today) then
          raise exception 'part_non_eligible' using errcode = 'PR001';
        end if;
      elsif v_dish is not null then
        -- Les parts du plat que je peux prendre, bonnes d'abord : une part à jeter n'est jamais prise (A-1), mais si
        -- elle seule reste, le refus le dit (`part_non_eligible`) plutôt que de dire le plat parti.
        select p.id, p.due_on > v_today into v_portion, v_eligible
          from public.portion p
         where p.id = any(v_locked)
           and p.label = v_dish ->> 'label' and p.recipe_id is not distinct from (v_dish ->> 'recipe_id')::uuid
           and p.location = v_dish ->> 'location' and p.state = v_dish ->> 'state'
           and (p.id = v_slot_portion or p.for_user_id = p_for or p.for_user_id is null)
           and not exists (select 1 from public.meal_slot s
                            where s.portion_id = p.id and s.state = 'prevu' and s.id is distinct from v_slot_id)
         order by p.due_on > v_today desc,
                  case when p.id = v_slot_portion then 0 when p.for_user_id = p_for then 1 else 2 end,
                  p.expires_at, p.id
         limit 1;
        if v_portion is null then
          raise exception 'part_plus_disponible' using errcode = 'PR001';
        end if;
        if not v_eligible then
          raise exception 'part_non_eligible' using errcode = 'PR001';
        end if;
      end if;

      -- À l'heure habituelle du repas, ou maintenant si elle n'est pas encore passée (D17 : les 12 h et 19 h ne datent
      -- que `eaten_at`). Le déclencheur consomme la part ; un repas que seuls des aliments décrivent n'en porte aucune.
      v_eaten_at := least(private.moment_du_repas(p_day, p_meal), v_now);
      v_slot_created := v_slot_id is null;
      if v_slot_created then
        insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at, portion_id)
        values (v_household, p_for, p_day, p_meal, 'mange', v_eaten_at, v_portion)
        on conflict on constraint meal_slot_unique do nothing
        returning id into v_slot_id;
        if v_slot_id is null then
          raise exception 'repas_change' using errcode = 'PR001';
        end if;
      else
        update public.meal_slot
           set state = 'mange', eaten_at = v_eaten_at, portion_id = v_portion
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
                                      case when v_noted then 'already_noted' else 'noted' end, 'noted', v_portion));
  -- `PR001` : un refus de cette fonction ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    get stacked diagnostics v_status = message_text;
  end;
  return jsonb_build_object('status', v_status);
end $$;
comment on function private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb) is
  'Le corps de note_un_repas pour un membre du foyer de qui note (A-2), sans le morceau d''« Aujourd''hui ».';

revoke all on function private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Les enveloppes ───────────────────────────────────────────────────────
-- Les refus d'avant l'écriture (aucun foyer, envoi illisible, cible, personne) se rendent sans l'écran, comme en 0241.
create or replace function public.note_un_repas(
  p_entry uuid, p_day date, p_meal text, p_today_day date, p_today_meal text, p_habit uuid, p_items jsonb
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
begin
  return public.note_un_repas_pour(auth.uid(), p_entry, p_day, p_meal, p_today_day, p_today_meal, p_habit, p_items);
end $$;

create function public.note_un_repas_pour(
  p_person uuid, p_entry uuid, p_day date, p_meal text, p_today_day date, p_today_meal text, p_habit uuid,
  p_items jsonb
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_result jsonb;
begin
  if v_me is null or public.current_household() is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;
  v_result := private.ecrit_un_repas(p_person, v_me, p_entry, p_day, p_meal, p_habit, p_items);
  if v_result ->> 'status' in ('aucun_foyer', 'introuvable', 'donnees_invalides', 'cible_impossible') then
    return v_result;
  end if;
  return v_result || jsonb_build_object('today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
end $$;
comment on function public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb) is
  'Note un repas pour un membre de mon foyer (A-2) ; le morceau d''« Aujourd''hui » rendu est le mien.';

revoke all on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb),
  public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.note_un_repas(uuid, date, text, date, text, uuid, jsonb),
  public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb) to authenticated;

-- ── 4. Annuler la saisie d'un membre du foyer ───────────────────────────────
-- Le cœur de `annule_mange` (0129), sans sa garde « ma case » : la case, verrouillée par l'appelant avec sa part,
-- redevient prévue, et la part mangée est rendue là où elle était, si aucune AUTRE case « mangé » ne la porte.
create function private.rend_le_repas_mange(p_slot uuid) returns jsonb
language plpgsql volatile security invoker set search_path = public, pg_temp as $$
declare
  c record;
  p record;
  v_etat text;
  v_lieu text;
  rendue boolean := false;
begin
  select s.id, s.household_id, s.portion_id into c from public.meal_slot s where s.id = p_slot;
  update public.meal_slot set state = 'prevu', eaten_at = null where id = c.id;

  if c.portion_id is not null then
    select * into p from public.portion where id = c.portion_id and household_id = c.household_id;
    if found and p.state = 'mangee'
       and not exists (select 1 from public.meal_slot o
                       where o.portion_id = c.portion_id and o.id <> c.id and o.state = 'mange') then
      -- Au congélateur, une part est toujours `au_frais` : jamais `decongelee`, même si la colonne dit autre chose.
      v_etat := case
        when p.location = 'congelateur' then 'au_frais'
        else coalesce(
          p.etat_avant_mangee,
          case when exists (select 1 from public.portion_event e where e.portion_id = p.id and e.kind = 'decongelee')
               then 'decongelee' else 'au_frais' end)
        end;
      update public.portion set state = v_etat where id = p.id;
      v_lieu := p.location;
      rendue := true;
    end if;
  end if;

  -- « Autre chose » : sans barquette, les extras sont le repas lui-même ; remis à « planifié », ils ne comptent plus.
  if c.portion_id is null then
    update public.meal_extra set planifie = true where meal_slot_id = c.id and not planifie;
  end if;

  return jsonb_build_object('portion_id', c.portion_id, 'rendue', rendue, 'location', v_lieu, 'state', v_etat);
end $$;

revoke all on function private.rend_le_repas_mange(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- La définition de 0129, son cœur en moins.
create or replace function public.annule_mange(p_case uuid)
returns jsonb
language plpgsql security definer set search_path = public, pg_temp
as $$
declare
  foyer uuid := public.current_household();
  moi uuid := auth.uid();
  v_pid uuid;
  c record;
begin
  if foyer is null or moi is null then
    raise exception 'Aucun foyer.' using errcode = 'no_data_found';
  end if;
  if p_case is null then
    raise exception 'Il faut dire quel repas on remet à « prévu ».' using errcode = 'invalid_parameter_value';
  end if;

  -- La barquette d'abord (comme `mange_une_part`), puis la case : on lit son identifiant sans verrou, on verrouille
  -- la barquette, on verrouille la case et on vérifie que la case n'a pas changé de barquette entre-temps.
  select s.portion_id into v_pid from public.meal_slot s where s.id = p_case and s.household_id = foyer;
  if not found then
    raise exception 'Ce repas n’est pas dans ton foyer.' using errcode = 'no_data_found';
  end if;
  if v_pid is not null then
    perform 1 from public.portion where id = v_pid and household_id = foyer for update;
  end if;

  select s.id, s.user_profile_id, s.state, s.portion_id into c
  from public.meal_slot s where s.id = p_case and s.household_id = foyer for update;
  if not found then
    raise exception 'Ce repas n’est pas dans ton foyer.' using errcode = 'no_data_found';
  end if;
  if c.portion_id is distinct from v_pid then
    raise exception 'Ce repas vient de changer : réessaie.' using errcode = 'object_not_in_prerequisite_state';
  end if;
  if c.user_profile_id <> moi then
    raise exception 'Ce n’est pas ton repas : seule la personne qui l’a mangé peut le remettre à « prévu ».'
      using errcode = 'insufficient_privilege';
  end if;
  if c.state <> 'mange' then
    raise exception 'Ce repas n’est pas noté mangé : rien à remettre.'
      using errcode = 'object_not_in_prerequisite_state';
  end if;

  return private.rend_le_repas_mange(c.id);
end $$;

revoke all on function public.annule_mange(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.annule_mange(uuid) to authenticated;

create or replace function public.annule_une_saisie(p_entry uuid, p_version int, p_today_day date, p_today_meal text)
returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_entry public.meal_entry;
  v_slot public.meal_slot;
  v_restored boolean;
  v_replay boolean := false;
  v_status text;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;

  select * into v_entry from public.meal_entry e
   where e.id = p_entry and e.household_id = v_household and e.finalisee and not e.tombstone;
  if not found then
    return jsonb_build_object('status', 'saisie_introuvable');
  end if;
  if v_entry.day < v_today - 7 then
    return jsonb_build_object('status', 'cible_impossible');
  end if;

  perform private.verrouille_le_repas(v_entry.person_id, v_entry.day, v_entry.meal);

  begin
    perform 1 from public.portion p
      where p.household_id = v_household and p.id in (v_entry.portion_id, v_entry.prev_portion_id)
      order by p.id
        for update;
    select * into v_slot from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = v_entry.person_id and s.day = v_entry.day
       and s.meal = v_entry.meal
       for update;
    -- Relue sous les verrous : une annulation concurrente l'a peut-être annulée, une part disparue l'a peut-être changée.
    select * into v_entry from public.meal_entry e where e.id = p_entry for update;

    if v_entry.cancelled_at is not null then
      if p_version is distinct from v_entry.version - 1 then
        raise exception 'saisie_perimee' using errcode = 'PR001';
      end if;
      v_replay := true;
      v_restored := v_entry.restored_planned;
    else
      if p_version is distinct from v_entry.version then
        raise exception 'saisie_perimee' using errcode = 'PR001';
      end if;
      if exists (select 1 from public.meal_entry e
                  where e.person_id = v_entry.person_id and e.household_id = v_household and e.day = v_entry.day
                    and e.meal = v_entry.meal and e.finalisee and e.cancelled_at is null
                    and (e.created_at, e.id) > (v_entry.created_at, v_entry.id)) then
        raise exception 'saisie_non_derniere' using errcode = 'PR001';
      end if;

      delete from public.meal_extra x
       using public.meal_entry_line l
       where l.entry_id = p_entry and x.id = l.extra_id and x.meal_slot_id = v_slot.id;

      if v_entry.kind = 'addition' then
        v_restored := true;
      elsif v_entry.kind = 'nothing' then
        -- La part attendait sa réponse parce que le repas était noté « rien » : elle n'attend plus.
        delete from public.part_fate_pending f
         where f.portion_id = v_entry.prev_portion_id and f.person_id = v_entry.person_id
           and f.day = v_entry.day and f.meal = v_entry.meal;
        if v_slot.state = 'saute' and v_slot.portion_id is null then
          v_restored := exists (select 1 from public.portion p
                                 where p.id = v_entry.prev_portion_id and p.state in ('au_frais', 'decongelee')
                                   and not exists (select 1 from public.meal_slot o
                                                    where o.portion_id = p.id and o.state = 'prevu'
                                                      and o.id <> v_slot.id));
          update public.meal_slot
             set state = coalesce(v_entry.prev_state, 'prevu'),
                 portion_id = case when v_restored then v_entry.prev_portion_id end
           where id = v_slot.id
          returning * into v_slot;
        else
          -- Un autre chemin a déjà rempli le repas : il n'y a plus rien à défaire.
          v_restored := coalesce(v_slot.state <> 'saute' and v_slot.portion_id = v_entry.prev_portion_id, false);
        end if;
      elsif v_slot.state = 'mange' and v_slot.portion_id is not distinct from v_entry.portion_id then
        if v_entry.portion_id is not null
           and not exists (select 1 from public.portion p
                            where p.id = v_entry.portion_id and p.state = 'mangee'
                              and not exists (select 1 from public.meal_slot o
                                               where o.portion_id = p.id and o.state = 'mange' and o.id <> v_slot.id))
        then
          raise exception 'part_plus_disponible' using errcode = 'PR001';
        end if;
        perform private.rend_le_repas_mange(v_slot.id);
        v_restored := exists (select 1 from public.portion p
                               where p.id = v_entry.prev_portion_id and p.state in ('au_frais', 'decongelee')
                                 and not exists (select 1 from public.meal_slot o
                                                  where o.portion_id = p.id and o.state = 'prevu'
                                                    and o.id <> v_slot.id));
        update public.meal_slot
           set state = coalesce(v_entry.prev_state, 'prevu'),
               portion_id = case when v_restored then v_entry.prev_portion_id end
         where id = v_slot.id
        returning * into v_slot;
      else
        -- Un autre chemin a défait le repas, remis un autre plat ou retiré la case : il n'y a plus rien à défaire.
        v_restored := coalesce(v_slot.state <> 'mange' and v_slot.portion_id = v_entry.prev_portion_id, false);
      end if;

      if v_entry.slot_created and v_slot.state = 'prevu' and v_slot.portion_id is null
         and not exists (select 1 from public.meal_extra x where x.meal_slot_id = v_slot.id) then
        delete from public.meal_slot where id = v_slot.id;
      end if;
      update public.meal_entry
         set cancelled_at = v_now, version = version + 1, restored_planned = v_restored
       where id = p_entry
      returning * into v_entry;
    end if;

    return jsonb_build_object(
      'status', 'ok', 'replay', v_replay,
      'entry', jsonb_build_object('id', v_entry.id, 'version', v_entry.version, 'kind', v_entry.kind,
                                  'day', v_entry.day, 'meal', private.repas_de_l_api(v_entry.meal), 'cancelled', true),
      'restored_planned', v_restored,
      'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  -- `PR001` : un refus de cette fonction ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    get stacked diagnostics v_status = message_text;
  end;
  return jsonb_build_object('status', v_status, 'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
end $$;

revoke all on function public.annule_une_saisie(uuid, int, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.annule_une_saisie(uuid, int, date, text) to authenticated;
