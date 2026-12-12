-- ═══════════════════════════════════════════════════════════════════════════
-- 0281 · CHANGER UN REPAS (plan Semaine et Frigo, W12b, MS6a ; spec § 5.2 ; critères 4 et 18)
--
-- `public.change_un_repas(p_op, p_day, p_meal, p_persons)` écrit la feuille d'un repas pour chaque convive envoyé, ou
-- n'écrit rien. `p_meal` en code de l'API (`lunch`, `dinner`) ; `p_persons` : `[{person_id, slot_version, plan}]`, avec
-- `plan` = `{kind: portion, dish_id, portion_id?}` (« Un autre plat », « Pour qui ? »), `{kind: other, label}`
-- (« Autre chose »), `{kind: away}` (« Je ne mange pas là ») ou `{kind: empty}` (« Vider », ou retirer quelqu'un de la
-- carte). Statut rendu, jamais une exception (convention de 0.4ter) : `ok` (`outcome` `done` ou `already_done`, `meals`,
-- `consequences`, `week`), `aucun_foyer`, `donnees_invalides`, `cible_impossible`, `identifiant_deja_utilise`,
-- `introuvable`, `repas_passe`, `semaine_changee`, `repas_note` (`person_ids`), `plus_de_part` (`person_ids`, `dish_id`),
-- `trop_tard` (`dish_id`, `due_on`). Les refus `409` portent la semaine relue (`week`). L'heure est celle de la base.
--  1. L'opération d'abord, comme au placement (0279) : déjà là, même personne, même sorte, même contenu : `already_done`,
--     sans rien relire ni écrire, sans conséquences (elles ont été dites au premier envoi) ; sinon
--     `identifiant_deja_utilise`. Un refus annule le bloc, l'opération comprise.
--  2. La cible : un convive d'un autre foyer est `introuvable` ; un repas passé, `repas_passe` (le repas du moment ne
--     l'est jamais : « Ce midi » jusqu'à 15 h, quand le midi passe) ; au-delà d'aujourd'hui + 6, `cible_impossible`.
--  3. Les verrous, dans l'ordre de 0272 : les repas des convives triés ; les parts (celles des cases visées, celles
--     données, celles des plats demandés) triées ; les cases visées triées. Puis, sous les verrous : une version qui
--     n'est plus celle de la case (un extra « Resto » posé par l'ancienne appli la fait monter, 0271) refuse tout
--     (`semaine_changee`, critère 18) ; un repas noté, `repas_note` ; vider un repas où rien n'est prévu,
--     `cible_impossible`.
--  4. Les parts : chaque convive d'un plat en reçoit une, distincte, libre (aucun autre repas ni devenir en attente ne la
--     réserve : les cases visées sont réécrites, leurs parts sont donc libres), vivante, bonne le jour du repas. La part
--     qu'il a déjà, si elle est de ce plat ; sinon comme au placement et à `plats_pour_un_repas` (0280). Une part
--     donnée doit l'être aussi. Aucune : `plus_de_part` ; seulement des parts qui ne seront plus bonnes ce jour-là (pas
--     encore à jeter) : `trop_tard`. Une part à jeter ne se pose jamais.
--  5. L'écriture : la case reste `prevu`, créée (`on conflict do nothing`, 0 ligne : `semaine_changee`) ou réécrite à sa
--     version, jamais supprimée (sa version repartirait de 1, et les extras « en plus » partiraient avec). Ses extras
--     planifiés sont remplacés par le libellé d'« Autre chose » ; ceux mangés « en plus » restent.
--
-- `consequences`, en codes : `part_released` (`person_id`, `dish_id` : la part qu'avait un convive n'est plus prévue),
-- `part_stays_in_fridge` ou `part_stays_in_freezer` (la même chose, pour « Je ne mange pas là »), `take_out_needed`
-- (`dish_id`, `day`, `meal`, `take_out_on` : une part congelée posée sur un repas d'après aujourd'hui se sort la veille ;
-- posée sur un repas d'aujourd'hui, elle reste permise, « encore congelée »).
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves que rien n'appelle encore ; les cases et les extras planifiés
-- s'écrivent comme l'ancienne appli les écrit (`prevu`, une part ou un `meal_extra` `planifie`).
--
-- Retour arrière :
--   drop function public.change_un_repas(uuid, date, text, jsonb);
--   drop function private.convives_du_repas(jsonb);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Une valeur illisible (un identifiant, une version) lève une `data_exception`, que l'appelant traduit en
-- `donnees_invalides`. Le libellé est rendu sans ses espaces du bord.
create function private.convives_du_repas(p_persons jsonb)
returns table (person_id uuid, slot_version int, kind text, dish_id uuid, portion_id uuid, label text)
language sql immutable set search_path = pg_catalog as $$
  select c.person_id, c.slot_version, c.plan ->> 'kind', (c.plan ->> 'dish_id')::uuid, (c.plan ->> 'portion_id')::uuid,
         btrim(c.plan ->> 'label')
    from jsonb_to_recordset(p_persons) as c (person_id uuid, slot_version int, plan jsonb)
$$;

create function public.change_un_repas(p_op uuid, p_day date, p_meal text, p_persons jsonb) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_meal constant text := private.repas_de_la_base(p_meal);
  v_meals jsonb;
  v_valid boolean;
  v_contenu bytea;
  v_existing public.week_operation;
  v_slots uuid[];
  v_guest record;
  v_portion public.portion;
  v_late date;
  v_chosen uuid[] := '{}';
  v_assignments jsonb := '[]';
  v_missing jsonb := '[]';
  v_missing_dish uuid;
  v_consequences jsonb;
  v_written int;
  v_created int;
  v_refusal jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_op is null or p_day is null or jsonb_typeof(p_persons) is distinct from 'array' then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  begin
    select count(*) > 0 and count(*) = count(distinct c.person_id)
           and count(c.portion_id) = count(distinct c.portion_id)
           -- `bool_and` ignore une ligne nulle : chaque ligne vaut faux plutôt que nul.
           and bool_and(coalesce(c.person_id is not null and c.slot_version >= 0 and case c.kind
                 when 'portion' then c.dish_id is not null
                 when 'other' then char_length(c.label) between 1 and 80 and c.label !~ '[[:cntrl:]]'
                 when 'away' then true
                 when 'empty' then true
                 else false
               end, false))
      into v_valid
      from private.convives_du_repas(p_persons) c;
  exception when data_exception then
    v_valid := false;
  end;
  if not v_valid then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  if v_meal is null then
    return jsonb_build_object('status', 'cible_impossible');
  end if;
  v_meals := jsonb_build_array(jsonb_build_object('day', p_day, 'meal', p_meal));
  v_contenu := private.empreinte_d_envoi(jsonb_build_object('day', p_day, 'meal', p_meal, 'persons', p_persons));

  begin
    insert into public.week_operation (id, household_id, person_id, kind, contenu, created_at)
    values (p_op, v_household, v_me, 'meal_change', v_contenu, v_now)
    on conflict (id) do nothing;
    if not found then
      select * into v_existing from public.week_operation o where o.id = p_op;
      if v_existing.person_id is distinct from v_me or v_existing.kind <> 'meal_change'
         or v_existing.contenu <> v_contenu then
        v_refusal := jsonb_build_object('status', 'identifiant_deja_utilise');
        raise exception 'identifiant_deja_utilise' using errcode = 'PR001';
      end if;
      return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'meals', v_meals, 'consequences', '[]'::jsonb,
                                'week', public.semaine_etat());
    end if;

    if exists (select 1 from private.convives_du_repas(p_persons) c
                where not exists (select 1 from public.user_profile u
                                   where u.id = c.person_id and u.household_id = v_household)) then
      v_refusal := jsonb_build_object('status', 'introuvable');
      raise exception 'introuvable' using errcode = 'PR001';
    end if;
    -- Un jour d'avant aujourd'hui finit avant maintenant : la fin du repas suffit à l'écarter.
    if private.fin_du_repas(p_day, v_meal) <= v_now then
      v_refusal := jsonb_build_object('status', 'repas_passe');
      raise exception 'repas_passe' using errcode = 'PR001';
    end if;
    if p_day > v_today + 6 then
      v_refusal := jsonb_build_object('status', 'cible_impossible');
      raise exception 'cible_impossible' using errcode = 'PR001';
    end if;

    for v_guest in select c.person_id from private.convives_du_repas(p_persons) c order by c.person_id loop
      perform private.verrouille_le_repas(v_guest.person_id, p_day, v_meal);
    end loop;
    perform 1
       from public.portion p
      where p.household_id = v_household
        and (p.id in (select c.portion_id from private.convives_du_repas(p_persons) c)
             or p.id in (select s.portion_id
                           from public.meal_slot s
                           join private.convives_du_repas(p_persons) c on c.person_id = s.user_profile_id
                          where s.household_id = v_household and s.day = p_day and s.meal = v_meal)
             or (p.dish_id in (select c.dish_id from private.convives_du_repas(p_persons) c)
                 and p.state in ('au_frais', 'decongelee')))
      order by p.id
        for update;
    select coalesce(array_agg(s.id order by s.id), '{}')
      into v_slots
      from (select s.id
              from public.meal_slot s
              join private.convives_du_repas(p_persons) c on c.person_id = s.user_profile_id
             where s.household_id = v_household and s.day = p_day and s.meal = v_meal
             order by s.id
               for update of s) as s;

    if exists (select 1
                 from private.convives_du_repas(p_persons) c
                 left join private.repas_effectifs(v_household, p_day, p_day, v_now) r
                   on r.person_id = c.person_id and r.meal = v_meal
                where r.version is distinct from c.slot_version) then
      v_refusal := jsonb_build_object('status', 'semaine_changee');
      raise exception 'semaine_changee' using errcode = 'PR001';
    end if;
    select jsonb_build_object('status', 'repas_note', 'person_ids', jsonb_agg(r.person_id order by r.person_id))
      into v_refusal
      from private.convives_du_repas(p_persons) c
      join private.repas_effectifs(v_household, p_day, p_day, v_now) r on r.person_id = c.person_id and r.meal = v_meal
     where r.state in ('eaten', 'eaten_other', 'nothing_eaten')
    having count(*) > 0;
    if v_refusal is not null then
      raise exception 'repas_note' using errcode = 'PR001';
    end if;
    if exists (select 1
                 from private.convives_du_repas(p_persons) c
                 join private.repas_effectifs(v_household, p_day, p_day, v_now) r
                   on r.person_id = c.person_id and r.meal = v_meal
                where c.kind = 'empty' and r.state = 'nothing_planned') then
      v_refusal := jsonb_build_object('status', 'cible_impossible');
      raise exception 'cible_impossible' using errcode = 'PR001';
    end if;

    -- Les parts données d'abord : aucun autre convive ne les prend.
    for v_guest in
      select c.person_id, c.slot_version, c.kind, c.dish_id, c.portion_id, r.portion_id as current_portion
        from private.convives_du_repas(p_persons) c
        join private.repas_effectifs(v_household, p_day, p_day, v_now) r
          on r.person_id = c.person_id and r.meal = v_meal
       order by c.portion_id is null, c.person_id
    loop
      v_portion := null;
      if v_guest.kind = 'portion' then
        select p.* into v_portion
          from public.portion p
         where p.household_id = v_household and p.dish_id = v_guest.dish_id
           and p.id = coalesce(v_guest.portion_id, p.id) and p.id <> all (v_chosen)
           and p.state in ('au_frais', 'decongelee') and p.due_on > p_day
           and not exists (select 1 from private.parts_reservees(v_household, v_now) v
                            where v.portion_id = p.id and (v.slot_id is null or v.slot_id <> all (v_slots)))
         order by p.id is distinct from v_guest.current_portion,
                  p.location = 'congelateur' and p.state = 'au_frais' and p_day = v_today,
                  case when p.for_user_id = v_guest.person_id then 0 when p.for_user_id is null then 1 else 2 end,
                  case when p.state = 'decongelee' then 0 when p.location = 'congelateur' then 2 else 1 end,
                  case when p.location = 'congelateur' and p.state = 'au_frais' then private.jour_de_paris(p.frozen_at)
                       else p.due_on end,
                  p.id
         limit 1;
        if v_portion.id is null then
          -- Une part qui ne sera plus bonne ce jour-là, sans être déjà à jeter : la phrase dit sa date.
          select max(p.due_on) into v_late
            from public.portion p
           where p.household_id = v_household and p.dish_id = v_guest.dish_id
             and p.id = coalesce(v_guest.portion_id, p.id) and p.id <> all (v_chosen)
             and p.state in ('au_frais', 'decongelee') and p.due_on > v_today
             and not exists (select 1 from private.parts_reservees(v_household, v_now) v
                              where v.portion_id = p.id and (v.slot_id is null or v.slot_id <> all (v_slots)));
          if v_late is not null then
            v_refusal := jsonb_build_object('status', 'trop_tard', 'dish_id', v_guest.dish_id, 'due_on', v_late);
            raise exception 'trop_tard' using errcode = 'PR001';
          end if;
          v_missing := v_missing || to_jsonb(v_guest.person_id);
          v_missing_dish := coalesce(v_missing_dish, v_guest.dish_id);
          continue;
        end if;
        v_chosen := v_chosen || v_portion.id;
      end if;
      v_assignments := v_assignments || jsonb_build_object(
        'person_id', v_guest.person_id, 'slot_version', v_guest.slot_version, 'portion_id', v_portion.id,
        'away', v_guest.kind = 'away');
    end loop;
    if jsonb_array_length(v_missing) > 0 then
      v_refusal := jsonb_build_object('status', 'plus_de_part', 'person_ids', v_missing, 'dish_id', v_missing_dish);
      raise exception 'plus_de_part' using errcode = 'PR001';
    end if;

    -- Les conséquences se lisent avant l'écriture : la part qu'avait chaque convive, et où elle est.
    with avant as (
      select c.person_id, c.kind, r.portion_id
        from private.convives_du_repas(p_persons) c
        join private.repas_effectifs(v_household, p_day, p_day, v_now) r
          on r.person_id = c.person_id and r.meal = v_meal
    ), apres as (
      select a.person_id, a.portion_id
        from jsonb_to_recordset(v_assignments) as a (person_id uuid, portion_id uuid)
    ), consequences as (
      select 0 as rank, b.person_id::text as tie,
             jsonb_build_object(
               'code', case when b.kind <> 'away' then 'part_released'
                            when p.location = 'congelateur' and p.state = 'au_frais' then 'part_stays_in_freezer'
                            else 'part_stays_in_fridge' end,
               'person_id', b.person_id, 'dish_id', p.dish_id) as consequence
        from avant b
        join public.portion p on p.id = b.portion_id
       where not exists (select 1 from apres a where a.portion_id = b.portion_id)
      union
      select 1, p.dish_id::text,
             jsonb_build_object('code', 'take_out_needed', 'dish_id', p.dish_id, 'day', p_day, 'meal', p_meal,
                                'take_out_on', p_day - 1)
        from apres a
        join avant b on b.person_id = a.person_id
        join public.portion p on p.id = a.portion_id
       where a.portion_id is distinct from b.portion_id
         and p.location = 'congelateur' and p.state = 'au_frais' and p_day > v_today
    )
    select coalesce(jsonb_agg(k.consequence order by k.rank, k.tie), '[]')
      into v_consequences
      from consequences k;

    update public.meal_slot s
       set state = 'prevu', portion_id = a.portion_id, away = a.away, set_by = v_me
      from jsonb_to_recordset(v_assignments) as a (person_id uuid, slot_version int, portion_id uuid, away boolean)
     where s.household_id = v_household and s.user_profile_id = a.person_id and s.day = p_day and s.meal = v_meal
       and s.version = a.slot_version;
    get diagnostics v_written = row_count;
    insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, away, set_by)
    select v_household, a.person_id, p_day, v_meal, 'prevu', a.portion_id, a.away, v_me
      from jsonb_to_recordset(v_assignments) as a (person_id uuid, slot_version int, portion_id uuid, away boolean)
     where a.slot_version = 0
    on conflict (household_id, user_profile_id, day, meal) do nothing;
    get diagnostics v_created = row_count;
    if v_written + v_created <> jsonb_array_length(v_assignments) then
      v_refusal := jsonb_build_object('status', 'semaine_changee');
      raise exception 'semaine_changee' using errcode = 'PR001';
    end if;

    -- Après la case : un extra fait monter sa version, que la mise à jour ci-dessus vient de vérifier.
    delete from public.meal_extra e
     using public.meal_slot s, private.convives_du_repas(p_persons) c
     where e.meal_slot_id = s.id and e.planifie
       and s.household_id = v_household and s.user_profile_id = c.person_id and s.day = p_day and s.meal = v_meal;
    insert into public.meal_extra (household_id, meal_slot_id, label, planifie)
    select v_household, s.id, c.label, true
      from public.meal_slot s
      join private.convives_du_repas(p_persons) c on c.person_id = s.user_profile_id
     where s.household_id = v_household and s.day = p_day and s.meal = v_meal and c.kind = 'other';

    return jsonb_build_object('status', 'ok', 'outcome', 'done', 'meals', v_meals, 'consequences', v_consequences,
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
comment on function public.change_un_repas(uuid, date, text, jsonb) is
  'Écrit la feuille d''un repas pour chaque convive, ou rien (part, autre chose, pas là, vider) ; l''identifiant est la trace du rejeu.';

revoke all on function private.convives_du_repas(jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.change_un_repas(uuid, date, text, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.change_un_repas(uuid, date, text, jsonb) to authenticated;
