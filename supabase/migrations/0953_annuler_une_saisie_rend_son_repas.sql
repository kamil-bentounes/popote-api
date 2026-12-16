-- ═══════════════════════════════════════════════════════════════════════════
-- 0953 · ANNULER « MANGER EN PLUS » REND À LA PART SON REPAS ENCORE LIBRE (spec Semaine et Frigo § 10 ;
--        verif-monde-semaine : la poêlée de son samedi soir mangée en plus mercredi midi, puis « Annuler », le samedi
--        soir de Sam restait vide)
--
-- Manger en plus une part prévue ailleurs la retire des repas qui la portaient (`private.prend_la_part_des_autres`,
-- 0450) ; annuler rendait la part, libre, et ces repas restaient vides. Comme pour un geste du frigo (0952), la part
-- reprend ses repas d'avant **s'ils sont encore libres**, sinon l'écran le dit.
--
--  1. `private.ecrit_un_repas` note, pour chaque part choisie, les repas prévus qu'elle quitte (personne, jour, repas
--     de la base) et l'avis laissé à l'autre membre, dans `meal_entry_portion.meals` (`private.repas_quittes` les lit).
--  2. `public.annule_une_saisie` et `public.retire_une_ligne` verrouillent le repas de la saisie et ces repas ensemble,
--     dans l'ordre de 0272 (`private.verrouille_la_saisie` : par `private.verrouille_le_repas`, trié par personne,
--     jour et repas ; puis les parts ; puis les cases).
--  3. Une fois une part rendue (l'annulation, ou le retrait de sa seule ligne dans le détail du jour),
--     `private.rend_les_repas_quittes` lui rend chaque repas noté encore libre (même règle que 0952 : pas de case, ou
--     une case prévue sans part, sans « je ne mange pas là » et sans autre chose de prévu) où elle est encore bonne
--     (`due_on > day`, la règle de 0450 : une part sortie du congélateur n'a plus que quelques jours). La case partie
--     entre-temps renaît, et l'avis « on a pris ta part » de ce repas s'efface. Les autres repas sont les
--     `lost_meals` de la réponse (jour, repas de l'API, personne ; le déjeuner et le dîner seulement, comme à la
--     saisie). Ceux de l'annulation sont gardés sur la saisie : rejouée, elle rend la même réponse.
--
-- Chaque fonction est reprise de sa définition en place, ses passages remplacés, chacun reconnu une fois (0709).
--
-- NUMÉRO : tranche 0950-0959.
-- DROITS : ceux des fonctions redéfinies sont redits.
-- COMPATIBLE avec l'appli en ligne : un champ de plus dans la réponse d'une annulation et d'un retrait de ligne, que
--   le schéma annonce dans la même livraison ; une saisie écrite avant 0953 n'a pas de repas notés : sa part revient libre, comme avant.
-- RETOUR ARRIÈRE : remettre les passages d'avant (inverser les remplacements ci-dessous) ; supprimer les trois
--   fonctions privées ;
--   `alter table public.meal_entry drop column lost_meals` ;
--   `alter table public.meal_entry_portion drop column meals`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.meal_entry_portion add column meals jsonb not null default '[]';
comment on column public.meal_entry_portion.meals is
  'Les repas prévus que la part a quittés à la saisie : [{person_id, day, meal, notice_id}], meal tel que la base le '
  'nomme, notice_id l''avis laissé à l''autre membre (nul pour soi-même ou hors du midi et du soir).';
alter table public.meal_entry add column lost_meals jsonb;
comment on column public.meal_entry.lost_meals is
  'Les repas que ses parts avaient quittés et que son annulation ne leur a pas rendus ; nul tant qu''elle n''est pas annulée.';

create function private.repas_quittes(p_entry uuid, p_portion uuid default null) returns jsonb
language sql stable set search_path = public, pg_temp as $$
  select coalesce(jsonb_agg(m || jsonb_build_object('portion_id', ep.portion_id)), '[]')
    from public.meal_entry_portion ep
   cross join jsonb_array_elements(ep.meals) m
   where ep.entry_id = p_entry and (p_portion is null or ep.portion_id = p_portion)
$$;
comment on function private.repas_quittes(uuid, uuid) is
  'Les repas que les parts mangées par la saisie (ou la seule p_portion) ont quittés : '
  '[{portion_id, person_id, day, meal, notice_id}].';

create function private.verrouille_la_saisie(p_entry public.meal_entry, p_meals jsonb) returns void
language sql volatile set search_path = public, pg_temp as $$
  select private.verrouille_le_repas(r.person_id, r.day, r.meal)
    from (select p_entry.person_id as person_id, p_entry.day as day, p_entry.meal as meal
          union
          select r.person_id, r.day, r.meal
            from jsonb_to_recordset(p_meals) as r (person_id uuid, day date, meal text)) r
   order by r.person_id, r.day, r.meal
$$;
comment on function private.verrouille_la_saisie(public.meal_entry, jsonb) is
  'Le verrou du repas de la saisie et de ceux que ses parts ont quittés, dans l''ordre de 0272.';

create function private.rend_les_repas_quittes(p_household uuid, p_meals jsonb, p_by uuid) returns jsonb
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_lost jsonb;
begin
  perform 1
     from public.meal_slot s
     join jsonb_to_recordset(p_meals) as r (person_id uuid, day date, meal text)
       on s.user_profile_id = r.person_id and s.day = r.day and s.meal = r.meal
    where s.household_id = p_household
    order by s.id
      for update of s;

  -- Le repas d'un membre parti du foyer depuis n'est plus à rendre.
  with repas as (
    select r.*, p.due_on
      from jsonb_to_recordset(p_meals) as r (portion_id uuid, person_id uuid, day date, meal text, notice_id uuid)
      join public.portion p on p.id = r.portion_id
      join public.user_profile u on u.id = r.person_id and u.household_id = p_household
  ), libres as (
    select r.*, s.id as slot_id
      from repas r
      left join public.meal_slot s
        on s.household_id = p_household and s.user_profile_id = r.person_id and s.day = r.day and s.meal = r.meal
     where r.due_on > r.day
       and (s.id is null
            or (s.state = 'prevu' and s.portion_id is null and not s.away
                and not exists (select 1 from public.meal_extra x where x.meal_slot_id = s.id and x.planifie)))
  ), rattachees as (
    update public.meal_slot s set portion_id = l.portion_id
      from libres l
     where s.id = l.slot_id
  ), nees as (
    insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, set_by)
    select p_household, l.person_id, l.day, l.meal, 'prevu', l.portion_id, p_by
      from libres l
     where l.slot_id is null
  ), avis as (
    delete from public.portion_taken_notice n
     using libres l
     where n.id = l.notice_id
  )
  select coalesce(jsonb_agg(jsonb_build_object('day', r.day, 'meal', private.repas_de_l_api(r.meal),
                                               'person_id', r.person_id)
                            order by r.day, r.meal = 'diner', r.person_id), '[]')
    into v_lost
    from repas r
   where r.meal in ('dejeuner', 'diner')
     and not exists (select 1 from libres l where l.person_id = r.person_id and l.day = r.day and l.meal = r.meal);
  return v_lost;
end $$;
comment on function private.rend_les_repas_quittes(uuid, jsonb, uuid) is
  'Chaque part rendue reprend les repas notés encore libres où elle est encore bonne (la case partie renaît, posée '
  'par p_by ; l''avis du repas s''efface) ; rend les autres, du midi et du soir : [{day, meal de l''API, person_id}]. '
  'Les repas sont déjà verrouillés (private.verrouille_la_saisie), les parts rendues.';

do $migration$
declare
  v_remplacements constant text[][] := array[
    -- private.ecrit_un_repas
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     $a$  v_version_after int;
$a$,
     $r$  v_version_after int;
  -- Les repas prévus que quitte la part mangée : son annulation les lui rend s'ils sont encore libres (0953).
  v_meals jsonb;
$r$],
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     $a$      v_lost := v_lost || private.prend_la_part_des_autres(v_part.id, p_for, v_slot_id, v_now);
$a$,
     $r$      select coalesce(jsonb_agg(jsonb_build_object('person_id', s.user_profile_id, 'day', s.day, 'meal', s.meal)
                                order by s.day, s.meal, s.user_profile_id), '[]')
        into v_meals
        from public.meal_slot s
       where s.portion_id = v_part.id and s.state = 'prevu' and s.id is distinct from v_slot_id;
      v_lost := v_lost || private.prend_la_part_des_autres(v_part.id, p_for, v_slot_id, v_now);
      -- L'avis que l'autre membre vient d'en recevoir : un au plus par repas, posé à cet instant.
      select coalesce(jsonb_agg(m || jsonb_build_object('notice_id', n.id)), '[]')
        into v_meals
        from jsonb_array_elements(v_meals) m
        left join public.portion_taken_notice n
          on n.household_id = v_household and n.owner_id = (m ->> 'person_id')::uuid and n.taken_by = p_for
         and n.dish_id = v_part.dish_id and n.day = (m ->> 'day')::date and n.meal = m ->> 'meal'
         and n.created_at = v_now;
$r$],
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     $a$      insert into public.meal_entry_portion (entry_id, portion_id, before, version_after)
$a$,
     $r$      insert into public.meal_entry_portion (entry_id, portion_id, before, version_after, meals)
$r$],
    ['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
     $a$              v_version_after);
$a$,
     $r$              v_version_after, v_meals);
$r$],
    -- public.annule_une_saisie
    ['public.annule_une_saisie(uuid, int, date, text)',
     $a$  v_extra uuid;
$a$,
     $r$  v_extra uuid;
  v_meals jsonb;
  v_lost jsonb;
$r$],
    ['public.annule_une_saisie(uuid, int, date, text)',
     $a$  perform private.verrouille_le_repas(v_entry.person_id, v_entry.day, v_entry.meal);
$a$,
     $r$  v_meals := private.repas_quittes(p_entry);
  perform private.verrouille_la_saisie(v_entry, v_meals);
$r$],
    ['public.annule_une_saisie(uuid, int, date, text)',
     $a$      v_restored := v_entry.restored_planned;
$a$,
     $r$      v_restored := v_entry.restored_planned;
      v_lost := v_entry.lost_meals;
$r$],
    ['public.annule_une_saisie(uuid, int, date, text)',
     $a$       where m.entry_id = p_entry and p.id = m.portion_id;
$a$,
     $r$       where m.entry_id = p_entry and p.id = m.portion_id;
      -- Relus sous les verrous : le retrait d'une ligne a pu rendre une part, et ses repas, entre-temps.
      v_lost := private.rend_les_repas_quittes(v_household, private.repas_quittes(p_entry), auth.uid());
$r$],
    ['public.annule_une_saisie(uuid, int, date, text)',
     $a$         set cancelled_at = v_now, version = version + 1, restored_planned = v_restored
$a$,
     $r$         set cancelled_at = v_now, version = version + 1, restored_planned = v_restored, lost_meals = v_lost
$r$],
    ['public.annule_une_saisie(uuid, int, date, text)',
     $a$      'restored_planned', v_restored,
$a$,
     $r$      'restored_planned', v_restored,
      'lost_meals', coalesce(v_lost, '[]'),
$r$],
    -- public.retire_une_ligne
    ['public.retire_une_ligne(uuid, int, date, text)',
     $a$  v_back public.portion;
$a$,
     $r$  v_back public.portion;
  v_lost jsonb := '[]';
$r$],
    ['public.retire_une_ligne(uuid, int, date, text)',
     $a$  perform private.verrouille_le_repas(v_entry.person_id, v_entry.day, v_entry.meal);
$a$,
     $r$  perform private.verrouille_la_saisie(v_entry, private.repas_quittes(v_entry.id));
$r$],
    ['public.retire_une_ligne(uuid, int, date, text)',
     $a$      return v_cancelled;
    end if;
$a$,
     $r$      return v_cancelled;
    end if;
    v_lost := v_cancelled -> 'lost_meals';
$r$],
    ['public.retire_une_ligne(uuid, int, date, text)',
     $a$       where p.id = v_portion;
      delete from public.meal_entry_portion m$a$,
     $r$       where p.id = v_portion;
      v_lost := private.rend_les_repas_quittes(v_household, private.repas_quittes(v_entry.id, v_portion), auth.uid());
      delete from public.meal_entry_portion m$r$],
    ['public.retire_une_ligne(uuid, int, date, text)',
     $a$    'ask_discarded', coalesce(v_back.due_on <= v_today, false),
$a$,
     $r$    'ask_discarded', coalesce(v_back.due_on <= v_today, false),
    'lost_meals', v_lost,
$r$]
  ];
  v_fonction text;
  v_corps text;
  v_avant text;
begin
  foreach v_fonction in array array['private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)',
                                    'public.annule_une_saisie(uuid, int, date, text)',
                                    'public.retire_une_ligne(uuid, int, date, text)'] loop
    v_corps := pg_get_functiondef(v_fonction::regprocedure);
    for i in 1 .. array_length(v_remplacements, 1) loop
      continue when v_remplacements[i][1] <> v_fonction;
      v_avant := v_remplacements[i][2];
      if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
        raise exception '% : le passage % n''a pas été reconnu', v_fonction, i;
      end if;
      v_corps := replace(v_corps, v_avant, v_remplacements[i][3]);
    end loop;
    execute v_corps;
  end loop;
end $migration$;

revoke all on function private.repas_quittes(uuid, uuid), private.verrouille_la_saisie(public.meal_entry, jsonb),
  private.rend_les_repas_quittes(uuid, jsonb, uuid),
  private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.annule_une_saisie(uuid, int, date, text), public.retire_une_ligne(uuid, int, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.annule_une_saisie(uuid, int, date, text), public.retire_une_ligne(uuid, int, date, text)
  to authenticated;
