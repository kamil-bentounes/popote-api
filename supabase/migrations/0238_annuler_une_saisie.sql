-- ═══════════════════════════════════════════════════════════════════════════
-- 0238 · ANNULER UNE SAISIE PRÉCISE (parcours « Aujourd'hui », A8 ; contrat P3 « annuler »)
--
-- `public.annule_une_saisie(saisie, version, jour et repas de l'écran)` défait exactement ce qu'une saisie a écrit :
--  - un ajout : ses extras, sur ma case seulement ; la case garde son plat ;
--  - un repas : ses extras, puis la case telle qu'elle était avant lui. La part consommée est rendue par
--    `annule_mange` (0129), puis la case reprend la part qu'elle portait (`prev_portion_id`) si celle-ci est encore au
--    frigo ou au congélateur et qu'aucune autre case prévue ne la réclame ; sinon elle revient sans plat. Un repas
--    sauté redevient sauté ; une case créée par la saisie s'en va si rien d'autre ne l'occupe.
-- `restored_planned` dit si la case porte de nouveau un plat prévu : faux quand le plat d'avant n'est plus là, et quand
-- il n'y en avait pas. Un ajout ne retire jamais le plat prévu : vrai. Il est gardé dans la saisie (posé avec
-- l'annulation, figé ensuite par la garde) : la seconde annulation, depuis un autre téléphone, rend la même réponse.
--
-- Seule la dernière saisie vivante du repas s'annule (l'ordre de `derniere_saisie`, 0233) : le dessert avant le plat.
-- Si un autre chemin (l'ancienne appli, la semaine) a déjà défait le repas ou mis un autre plat sur la case, la saisie
-- s'annule sans toucher à la case : il n'y a plus rien à défaire, et une saisie vivante empêcherait de noter ce repas.
--
-- Refus : `saisie_introuvable` (inconnue, d'une autre personne ou d'un autre foyer, ou une pierre tombale : la même
-- réponse), `cible_impossible` (un repas de plus de 7 jours), `saisie_perimee` (une autre version),
-- `saisie_non_derniere`, `part_plus_disponible` (la part consommée n'est plus « mangée » par ma seule case : la rendre
-- prendrait celle de quelqu'un ; vérifié sous verrou avant `annule_mange`, qui remettrait la case à « prévu » sans la
-- rendre). Un refus annule la sous-transaction ; les trois derniers rendent le morceau de l'écran relu.
--
-- Verrous, dans l'ordre de `note_un_repas` et de `mange_une_part` : la personne et le repas, les parts (consommée et
-- d'avant, triées), ma case, la saisie, puis les extras (jamais un extra avant la case : `retire_un_extra` prend la
-- case d'abord).
--
-- COMPATIBLE avec l'appli en ligne : une colonne vide par défaut et une fonction que rien n'appelle encore.
--
-- RETOUR ARRIÈRE : `drop function public.annule_une_saisie(uuid, int, date, text);`, rejouer la définition de
-- `private.garde_la_saisie` de 0237 avec ses droits, puis `alter table public.meal_entry drop column restored_planned;`.
-- Les saisies déjà annulées restent annulées.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.meal_entry add column restored_planned boolean;

create or replace function private.garde_la_saisie() returns trigger
language plpgsql set search_path = '' as $$
begin
  if (new.id, new.household_id, new.person_id, new.day, new.meal, new.created_at, new.contenu)
     is distinct from (old.id, old.household_id, old.person_id, old.day, old.meal, old.created_at, old.contenu) then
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

create function public.annule_une_saisie(p_entry uuid, p_version int, p_today_day date, p_today_meal text)
returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := (v_now at time zone 'Europe/Paris')::date;
  v_entry public.meal_entry;
  v_slot public.meal_slot;
  v_restored boolean;
  v_replay boolean := false;
  v_status text;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;

  select * into v_entry from public.meal_entry e
   where e.id = p_entry and e.person_id = v_person and e.household_id = v_household and e.finalisee
     and not e.tombstone;
  if not found then
    return jsonb_build_object('status', 'saisie_introuvable');
  end if;
  if v_entry.day < v_today - 7 then
    return jsonb_build_object('status', 'cible_impossible');
  end if;

  perform pg_advisory_xact_lock(hashtext('repas'),
                                hashtext(v_person::text || to_char(v_entry.day, 'YYYY-MM-DD') || v_entry.meal));

  begin
    perform 1 from public.portion p
      where p.household_id = v_household and p.id in (v_entry.portion_id, v_entry.prev_portion_id)
      order by p.id
        for update;
    select * into v_slot from public.meal_slot s
     where s.household_id = v_household and s.user_profile_id = v_person and s.day = v_entry.day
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
                  where e.person_id = v_person and e.household_id = v_household and e.day = v_entry.day
                    and e.meal = v_entry.meal and e.finalisee and e.cancelled_at is null
                    and (e.created_at, e.id) > (v_entry.created_at, v_entry.id)) then
        raise exception 'saisie_non_derniere' using errcode = 'PR001';
      end if;

      delete from public.meal_extra x
       using public.meal_entry_line l
       where l.entry_id = p_entry and x.id = l.extra_id and x.meal_slot_id = v_slot.id;

      if v_entry.kind = 'addition' then
        v_restored := true;
      elsif v_slot.state = 'mange' and v_slot.portion_id is not distinct from v_entry.portion_id then
        if v_entry.portion_id is not null
           and not exists (select 1 from public.portion p
                            where p.id = v_entry.portion_id and p.state = 'mangee'
                              and not exists (select 1 from public.meal_slot o
                                               where o.portion_id = p.id and o.state = 'mange' and o.id <> v_slot.id))
        then
          raise exception 'part_plus_disponible' using errcode = 'PR001';
        end if;
        perform public.annule_mange(v_slot.id);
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
