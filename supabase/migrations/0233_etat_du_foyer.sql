-- ═══════════════════════════════════════════════════════════════════════════
-- 0233 · L'ÉCRAN « AUJOURD'HUI » EN UNE LECTURE : LA CUISINE, LA LIGNE DU REPAS, POPOTE (parcours « Aujourd'hui », A5b)
--
-- `public.aujourdhui_etat(p_day, p_meal)` compose tout ce que l'écran dit, en codes et en nombres, par une seule
-- requête : la personne, sa série, sa ligne du repas, sa journée, la chose à faire, les quatre mondes et la
-- disponibilité de Popote. Le jour et le repas (Paris) viennent de la route, qui seule sait quel repas est celui du
-- moment ; l'instant, lui, est celui de la base (`public.maintenant()`) : une personne ne choisit pas sa date (B19).
-- Demander un autre jour ne fait que lire, sur ses propres données.
--  - `private.etat_monde_cuisine` : une session en cours, sinon en proposer une quand plus rien n'est prévu, sinon
--    en commencer une ; le jour proposé est celui de la semaine de la dernière session (dimanche par défaut) ;
--  - `private.case_du_repas` : la ligne du repas se lit sur MA case, jamais sur celle de l'autre ni sur une saisie
--    (l'ancienne appli note et annule sans saisie) ;
--  - `private.disponibilite_de_popote` : l'interface que le plan IA remplacera (corps seul, même signature) ; en
--    attendant, Popote est toujours disponible. `private.popote_disponible` l'enveloppe : une panne du plan IA ne casse
--    ni cet écran ni le dosage.
-- Le Budget garde sa tuile (0169), la semaine, le frigo et la chose à faire viennent de 0232.
--
-- Seul fait de l'autre membre rendu : qu'il a mangé le plat que j'ai prévu à ce repas, avec son prénom. Rien de sa
-- journée, de ses objectifs, de ses saisies.
--
-- `aujourdhui_etat` est `security definer` (le plan disait invoker) : `private` est fermé aux clients, comme pour
-- `public.budget_etat` (0169). Elle se borne elle-même à `auth.uid()` et à son foyer ; seul `authenticated`
-- l'exécute.
--
-- Règle provisoire : les états de cycle qui font une « session en cours » vivent dans
-- `private.etats_de_session_en_cours()` ; le parcours « Cuisiner » les reprendra.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves, en lecture seule, que rien n'appelle encore.
--
-- RETOUR ARRIÈRE :
--   drop function public.aujourdhui_etat(date, text), private.popote_disponible(uuid, timestamptz),
--     private.disponibilite_de_popote(uuid, timestamptz), private.etat_monde_cuisine(uuid, uuid, timestamptz, date, text),
--     private.case_du_repas(uuid, uuid, date, text), private.etats_de_session_en_cours();
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Cuisine : états de cycle qui comptent comme « session en cours » (provisoire, parcours « Cuisiner »).
create function private.etats_de_session_en_cours() returns text[]
language sql immutable parallel safe security invoker set search_path = pg_catalog as $$
  select array['selection', 'courses', 'pret', 'en_cuisine', 'dressage']::text[]
$$;

-- ── Ma case du repas ──────────────────────────────────────────────────────────────────────────────────────────
-- Toujours une ligne. Un plat est une barquette : une case prévue ou sautée sans barquette ne prévoit rien (un extra
-- « planifié » ne fait pas un plat) ; mangée sans barquette, c'est « autre chose ».
create function private.case_du_repas(p_person uuid, p_household uuid, p_day date, p_meal text)
returns table (state text, slot_id uuid, portion_id uuid)
language sql stable security invoker set search_path = public, pg_temp as $$
  select case
           when c.state = 'prevu' and c.portion_id is not null then 'planned'
           when c.state = 'mange' and c.portion_id is not null then 'eaten'
           when c.state = 'mange' then 'other_noted'
           else 'nothing_planned'
         end,
         c.id, c.portion_id
    from (select) as une_ligne
    left join public.meal_slot c
      on c.household_id = p_household and c.user_profile_id = p_person and c.day = p_day and c.meal = p_meal
$$;

-- ── La tuile Cuisiner ─────────────────────────────────────────────────────────────────────────────────────────
-- `suggested_day` : le prochain jour, aujourd'hui compris, qui tombe le même jour de la semaine (Paris) que la
-- dernière session du foyer ; dimanche quand le foyer n'en a jamais eu.
create function private.etat_monde_cuisine(p_person uuid, p_household uuid, p_now timestamptz, p_day date, p_meal text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with etat as (
    select case
             when exists (select 1 from public.cycle c
                           where c.household_id = p_household
                             and c.state = any (private.etats_de_session_en_cours())) then 'in_progress'
             when (select state from private.case_du_repas(p_person, p_household, p_day, p_meal)) = 'nothing_planned'
              and private.etat_monde_semaine(p_person, p_household, p_now, p_day, p_meal) ->> 'state' = 'nothing_planned'
               then 'suggest'
             else 'new_session'
           end as state
  ), habitude as (
    select coalesce(
             (select extract(isodow from c.cook_at at time zone 'Europe/Paris')::int
                from public.cycle c
               where c.household_id = p_household and c.cook_at is not null
               order by c.cook_at desc
               limit 1),
             7) as isodow
  )
  select jsonb_build_object('state', e.state, 'highlight', e.state = 'suggest',
                            'suggested_day', p_day + (h.isodow - extract(isodow from p_day)::int + 7) % 7)
    from etat e, habitude h
$$;

-- ── La disponibilité de Popote : l'interface avec le plan IA ──────────────────────────────────────────────────
-- Signature figée (un test la vérifie) : le plan IA ne remplace que le corps. Rend une ligne, n'élève jamais.
create function private.disponibilite_de_popote(p_household uuid, p_now timestamptz)
returns table (available boolean, back_at timestamptz)
language sql stable security invoker set search_path = public, pg_temp as $$
  select true, null::timestamptz            -- STUB : Popote est toujours disponible tant que P9 n'est pas livré
$$;

-- La seule porte vers la disponibilité (l'écran et le dosage) : quoi que fasse le plan IA, Popote reste disponible
-- et l'appelant répond. L'avertissement ne porte que le code d'erreur, rien du foyer. `others` n'attrape ni un
-- délai dépassé (`query_canceled` : le délai global tient) ni un `assert`, qu'il faut donc nommer.
create function private.popote_disponible(p_household uuid, p_now timestamptz)
returns table (available boolean, back_at timestamptz)
language plpgsql stable security invoker set search_path = public, pg_temp as $$
declare
  v_available boolean;
  v_back_at timestamptz;
begin
  begin
    select d.available, d.back_at into v_available, v_back_at
      from private.disponibilite_de_popote(p_household, p_now) d
     limit 1;
  exception when others or assert_failure then
    raise warning 'popote : la disponibilité a échoué (%), Popote reste disponible.', sqlstate;
    v_available := null;
  end;
  if v_available is null then
    return query select true, null::timestamptz;
  else
    return query select v_available, v_back_at;
  end if;
end $$;

-- ── L'écran entier ────────────────────────────────────────────────────────────────────────────────────────────
-- Rend null sans personne ou sans foyer ; refuse un jour absent ou un repas que l'écran ne connaît pas. `stable` :
-- toutes les lectures voient le même état de la base.
create function public.aujourdhui_etat(p_day date, p_meal text) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  p_now constant timestamptz := public.maintenant();
begin
  if p_day is null or not coalesce(p_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;
  if v_person is null or v_household is null then
    return null;
  end if;
  return (
    with membres as (
      select m.id, m.display_name, row_number() over (order by m.created_at, m.id) as rang
        from public.user_profile m
       where m.household_id = v_household
    ), ma_case as (
      select * from private.case_du_repas(v_person, v_household, p_day, p_meal)
    ), mon_plat as (
      select p.id as portion_id, p.recipe_id, p.label, r.id as image_id
        from ma_case c
        join public.portion p on p.id = c.portion_id
        left join public.recipe r on r.id = p.recipe_id and r.image_url is not null
       where c.state in ('planned', 'eaten')
      union all
      select null, null, x.label, null
        from ma_case c
        cross join lateral (select e.label
                              from public.meal_extra e
                             where e.meal_slot_id = c.slot_id
                             order by e.created_at, e.id
                             limit 1) x
       where c.state = 'other_noted'
    ), derniere_saisie as (
      select e.id, e.version, e.kind,
             exists (select 1 from public.meal_entry_line l where l.entry_id = e.id and l.estimated) as estimated
        from public.meal_entry e
       where e.person_id = v_person and e.household_id = v_household and e.day = p_day and e.meal = p_meal
         and e.finalisee and e.cancelled_at is null
       order by e.created_at desc, e.id desc
       limit 1
    ), l_autre as (
      -- Seulement quand mon plat est prévu : l'autre a mangé, à ce repas, la même recette, ou sans recette le même
      -- libellé. Ma case, prévue, n'est pas mangée : elle n'entre pas.
      select m.display_name
        from ma_case c
        join mon_plat mp on true
        join public.meal_slot o
          on o.household_id = v_household and o.day = p_day and o.meal = p_meal and o.state = 'mange'
        join public.portion op on op.id = o.portion_id
        join membres m on m.id = o.user_profile_id
       where c.state = 'planned'
         and (op.recipe_id = mp.recipe_id
              or (mp.recipe_id is null and op.recipe_id is null and op.label = mp.label))
       order by m.rang
       limit 1
    )
    select jsonb_build_object(
      'person', (select jsonb_build_object('first_name', m.display_name, 'color_slot', m.rang)
                   from membres m where m.id = v_person),
      'streak', (select jsonb_build_object('days', s.days, 'counts_today', s.counts_today)
                   from private.serie_de(v_person, p_day) s),
      'meal_row', (select jsonb_build_object(
                     'state', c.state,
                     'dish', (select jsonb_build_object('name', mp.label, 'short_name', private.nom_court(mp.label),
                                                        'image_id', mp.image_id, 'portion_id', mp.portion_id)
                                from mon_plat mp),
                     'last_entry', (select jsonb_build_object('id', d.id, 'version', d.version, 'kind', d.kind,
                                                              'estimated', d.estimated)
                                      from derniere_saisie d),
                     'other_ate_planned', (select jsonb_build_object('first_name', a.display_name) from l_autre a))
                     from ma_case c),
      'journey', (select jsonb_build_object(
                    'goals_set', j.goals_set,
                    'energy', jsonb_build_object('value', j.energy, 'goal', j.energy_goal),
                    'protein', jsonb_build_object('value', j.protein, 'goal', j.protein_goal))
                    from private.journee_de(v_person, p_day) j),
      'chore', private.chose_a_faire(v_person, v_household, p_now, p_day, p_meal),
      'worlds', jsonb_build_object(
        'week', private.etat_monde_semaine(v_person, v_household, p_now, p_day, p_meal),
        'fridge', private.etat_monde_frigo(v_person, v_household, p_now, p_day, p_meal),
        'budget', private.etat_monde_budget(v_person, v_household, p_now, p_day, p_meal),
        'kitchen', private.etat_monde_cuisine(v_person, v_household, p_now, p_day, p_meal)),
      'popote', (select jsonb_build_object('available', d.available, 'back_at', d.back_at)
                   from private.popote_disponible(v_household, p_now) d))
  );
end $$;

revoke all on function private.etats_de_session_en_cours(), private.case_du_repas(uuid, uuid, date, text),
  private.etat_monde_cuisine(uuid, uuid, timestamptz, date, text), private.disponibilite_de_popote(uuid, timestamptz),
  private.popote_disponible(uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.aujourdhui_etat(date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.aujourdhui_etat(date, text) to authenticated;
