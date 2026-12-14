-- ═══════════════════════════════════════════════════════════════════════════
-- 0622 · « REMPLACER » : DU CRU AU CUIT, ET LE RÉGIME DU FOYER (spec Cuisiner § 4.7, § 9.4 ; plan évaluations,
--         jeu `remplacer` ; amendement n° 14 ; questions #1063, #1081)
--
-- La table des voisins (0379) ne remplaçait qu'un aliment par lui-même sous une autre présentation, 1 pour 1, et ne
-- savait rien du régime végétarien.
-- 1. `private.cuisiner_voisins()` gagne `weight` : le poids d'un même aliment dans sa famille. Les présentations
--    d'avant pèsent 1 ; une famille neuve lie le sec ou le cru au cuit, au rendement de cuisson du référentiel
--    (`seed/conversions.json`, Bognár 2002) : 200 g de riz cru valent 500 g de riz cuit. Seuls les rendements écrits
--    là sont repris ; pois chiches, haricots, semoule, quinoa attendent le leur. L'appertisé égoutté, que CIQUAL dit
--    cru, n'y entre pas : à poids égal, une famille garde un seul état.
-- 2. `private.cuisiner_remplacants(...)` gagne `ratio` (poids du remplaçant sur celui de l'aliment) et deux règles :
--    un voisin d'un autre poids peut changer d'état, mais ne se propose que si chaque recette demande l'aliment en
--    grammes (une pièce ou un volume cuit ne se convertit pas) ; pour un foyer végétarien (0620), un voisin de chair
--    n'est ni proposé ni accepté. Plus protéiné n'est qu'une préférence : il ne refuse rien.
-- 3. `private.cuisiner_remplacement(foyer, aliment, sessions, remplaçant)` : les quantités du remplaçant, recette
--    par recette, au rapport de poids, au gramme près ; rien s'il n'est pas un remplaçant sûr.
-- 4. `public.cuisiner_pas_trouve`, `public.cuisiner_remplace` (0379) et `public.cuisiner_signale_un_manque`
--    (0407) proposent et notent ces quantités ; le reste de leur corps est celui d'avant.
--
-- DROITS : les trois fonctions privées, à personne (leurs appelants sont `security definer`) ; les trois
-- publiques, `authenticated` seul, redit ici.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures publiques, mêmes réponses ; une quantité proposée n'est plus
-- forcément celle de l'aliment, et un foyer végétarien se voit proposer moins de voisins.
-- RETOUR ARRIÈRE : `drop function private.cuisiner_remplacement(uuid, uuid, uuid[], uuid),
--   private.cuisiner_remplacants(uuid, uuid, uuid[]), private.cuisiner_voisins();` puis rejouer de 0379
--   `private.cuisiner_voisins()`, `private.cuisiner_remplacants(...)`, `public.cuisiner_pas_trouve(...)` et
--   `public.cuisiner_remplace(...)`, et de 0407 `public.cuisiner_signale_un_manque(...)` (`create or replace`,
--   avec leurs `revoke` et `grant`). Les remplacements déjà notés gardent leur quantité, juste pour l'aliment noté.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

drop function private.cuisiner_remplacants(uuid, uuid, uuid[]);
drop function private.cuisiner_voisins();

-- ── 1. La table ─────────────────────────────────────────────────────────────
create function private.cuisiner_voisins()
returns table (family text, source_code text, preference int, weight numeric)
language sql immutable set search_path = '' as $$
  -- Le même aliment sous une autre présentation (frais ou surgelé, nature ou fumé, bio) : même poids.
  select v.family, v.source_code, v.preference, 1::numeric
    from (values
      ('brocoli', '20057', 1), ('brocoli', '20204', 2),
      ('carotte', '20009', 1), ('carotte', '20208', 2),
      ('champignon de Paris', '20056', 1), ('champignon de Paris', '20228', 2),
      ('chou de Bruxelles', '20058', 1), ('chou de Bruxelles', '20206', 2),
      ('chou-fleur', '20016', 1), ('chou-fleur', '20082', 2),
      ('crevette', '10021', 1), ('crevette', '10038', 2),
      ('épinard', '20059', 1), ('épinard', '20083', 2),
      ('framboise', '13015', 1), ('framboise', '13136', 2),
      ('haricot beurre', '20195', 1), ('haricot beurre', '20203', 2),
      ('haricot vert', '20061', 1), ('haricot vert', '20070', 2),
      ('lardon', '28720', 1), ('lardon', '28501', 2),
      ('lieu noir', '26134', 1), ('lieu noir', '26047', 2),
      ('mûre', '13029', 1), ('mûre', '13150', 2),
      ('myrtille', '13028', 1), ('myrtille', '13132', 2),
      ('oignon', '20034', 1), ('oignon', '20235', 2),
      ('petits pois', '20072', 1), ('petits pois', '20084', 2),
      ('poireau', '20039', 1), ('poireau', '20236', 2),
      ('poulet, filet', '36017', 1), ('poulet, filet', '36039', 2), ('poulet, filet', '36040', 3)
    ) as v (family, source_code, preference)
  union all
  -- Sec ou cru, et cuit : le poids cuit pour un poids sec de 1. Le sec d'abord, qu'on trouve partout.
  select v.family, v.source_code, v.preference, v.weight
    from (values
      ('lentille', '20504', 1, 1), ('lentille', '20505', 2, 2.3),
      ('lentille verte', '20585', 1, 1), ('lentille verte', '20587', 2, 2.3),
      ('pâtes', '9810', 1, 1), ('pâtes', '9811', 2, 2.2),
      ('riz blanc', '9100', 1, 1), ('riz blanc', '9104', 2, 2.5),
      ('riz thaï ou basmati', '9119', 1, 1), ('riz thaï ou basmati', '9120', 2, 2.5)
    ) as v (family, source_code, preference, weight)
$$;

-- ── 2. Les remplaçants sûrs ─────────────────────────────────────────────────
-- Les voisins sûrs de l'aliment pour ces sessions ; aucun quand rien n'y est à remplacer, ou qu'une recette le
-- demande en deux unités (un remplacement n'en porte qu'une).
create function private.cuisiner_remplacants(p_household uuid, p_food uuid, p_sessions uuid[])
returns table (food_id uuid, name text, preference int, ratio numeric)
language sql stable set search_path = '' as $$
  with target as (
    select * from private.cuisiner_a_remplacer(p_household, p_food, p_sessions)
  )
  select candidate.id, candidate.name, other.preference, other.weight / own.weight
    from public.food origin
    join private.cuisiner_voisins() own on own.source_code = origin.source_code
    join private.cuisiner_voisins() other on other.family = own.family and other.source_code <> own.source_code
    join public.food candidate on candidate.source = 'ciqual' and candidate.source_code = other.source_code
   where origin.id = p_food and origin.source = 'ciqual'
     and candidate.ciqual_subgroup is not distinct from origin.ciqual_subgroup
     and case when other.weight = own.weight then candidate.state = origin.state
              else not exists (select 1 from target t where t.unit <> 'g') end
     and exists (select 1 from target)
     and not exists (select 1 from target t
                      group by t.session_id, t.recipe_id, t.from_food_id having count(*) > 1)
     and not exists (select 1 from public.cook_need_override o
                      where o.session_id = any(p_sessions) and o.food_id = candidate.id and o.mode = 'without')
     and not exists (select 1 from private.allergies_du_foyer(p_household) a
                      where not exists (select 1 from public.food_allergen fa
                                         where fa.food_id = candidate.id
                                           and not a.allergen = any(fa.contains || fa.unverifiable)))
     and not (private.aliment_avec_chair(candidate.name, candidate.ciqual_subgroup)
              and exists (select 1 from private.gouts_du_foyer(p_household) g where g.vegetarian))
$$;

-- ── 3. Ses quantités ────────────────────────────────────────────────────────
create function private.cuisiner_remplacement(p_household uuid, p_food uuid, p_sessions uuid[], p_replacement uuid)
returns table (session_id uuid, recipe_id uuid, from_food_id uuid, amount numeric, unit text)
language sql stable set search_path = '' as $$
  select t.session_id, t.recipe_id, t.from_food_id,
         case when r.ratio = 1 then t.amount else greatest(round(t.amount * r.ratio), 1) end, t.unit
    from private.cuisiner_remplacants(p_household, p_food, p_sessions) r
   cross join private.cuisiner_a_remplacer(p_household, p_food, p_sessions) t
   where r.food_id = p_replacement
$$;

-- ── 4. Les gestes : le corps de 0379 et 0407, les quantités du remplaçant ────
create or replace function public.cuisiner_pas_trouve(p_line text, p_choice text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_open uuid[];
  v_waiting uuid[];
  v_session uuid;
  v_version int;
  v_proposal jsonb;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_choice is null or p_choice not in ('replace', 'later', 'without') or p_version is null
     or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.cook_session s
   where s.household_id = v_household and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
   order by s.id
     for update;
  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;

  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', case when p_choice = 'without' then 'already_done' else 'ligne_changee' end);
  end if;
  if p_choice = 'later' and v_line.state in ('to_buy', 'to_resume', 'partly') then
    select l.version into v_version from public.shopping_line l
     where l.household_id = v_household and l.line_key = p_line and l.resume_later;
    if found then
      return jsonb_build_object('status', 'already_done', 'version', v_version);
    end if;
  end if;
  if v_line.state not in ('to_buy', 'to_resume', 'partly') or v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  v_open := array(select s from unnest(v_line.sessions) s except select c from unnest(v_line.covered) c);

  if p_choice = 'replace' then
    select jsonb_build_object(
             'food_id', r.food_id, 'name', r.name,
             'aisle', coalesce(saved.aisle, private.cuisiner_rayon(f.name, f.ciqual_group, f.ciqual_subgroup)),
             'quantities', (select jsonb_agg(jsonb_build_object('amount', q.amount, 'unit', q.unit)
                                             order by array_position(array['g', 'cl', 'piece'], q.unit))
                              from (select t.unit, sum(t.amount) as amount
                                      from private.cuisiner_remplacement(v_household, v_line.food_id, v_open,
                                                                         r.food_id) t
                                     group by t.unit) q))
      into v_proposal
      from private.cuisiner_remplacants(v_household, v_line.food_id, v_open) r
      join public.food f on f.id = r.food_id
      left join public.shopping_line saved on saved.household_id = v_household
                                          and saved.line_key = 'food:' || r.food_id
     order by r.preference
     limit 1;
    return jsonb_build_object('status', 'ok', 'proposal', v_proposal,
                              'allergies_known', private.allergies_connues(v_household));
  end if;

  if p_choice = 'later' then
    if v_line.version = 0 then
      insert into public.shopping_line (household_id, line_key, food_id, label, resume_later)
      values (v_household, p_line, v_line.food_id, left(v_line.label, 80), true)
      on conflict (household_id, line_key) do nothing
      returning version into v_version;
      if v_version is null then
        return jsonb_build_object('status', 'ligne_changee');
      end if;
    else
      update public.shopping_line l set resume_later = true
       where l.household_id = v_household and l.line_key = p_line
      returning l.version into v_version;
    end if;
    return jsonb_build_object('status', 'ok', 'version', v_version);
  end if;

  if cardinality(v_open) = 0 then
    return public.cuisiner_retire_une_ligne(p_line, p_version) || jsonb_build_object('ready', '[]'::jsonb);
  end if;
  if exists (
       select 1
         from (select distinct t.session_id, t.recipe_id, t.from_food_id
                 from private.cuisiner_a_remplacer(v_household, v_line.food_id, v_open) t) n
        where not private.cuisiner_ingredient_mineur(n.recipe_id, n.from_food_id)) then
    return jsonb_build_object('status', 'remove_recipe', 'recipes', (
      select coalesce(jsonb_agg(jsonb_build_object('session_id', n.session_id, 'recipe_id', n.recipe_id,
                                                   'title', m.title_copy)
                                order by s.created_at, s.id, m.position), '[]')
        from (select distinct t.session_id, t.recipe_id
                from private.cuisiner_a_remplacer(v_household, v_line.food_id, v_open) t
               where not private.cuisiner_ingredient_mineur(t.recipe_id, t.from_food_id)) n
        join public.cook_session s on s.id = n.session_id
        join public.cook_session_recipe m on m.session_id = n.session_id and m.recipe_id = n.recipe_id));
  end if;

  v_waiting := array(select s.id from public.cook_session s where s.id = any(v_open) and s.state <> 'ready');
  insert into public.cook_need_override (session_id, food_id, mode)
  select s, v_line.food_id, 'without' from unnest(v_open) s
  on conflict (session_id, food_id) do update set mode = 'without';
  foreach v_session in array v_open loop
    perform private.cuisiner_menu_change(v_session);
  end loop;
  return jsonb_build_object('status', 'ok',
    'ready', to_jsonb(array(select s.id from public.cook_session s
                             where s.id = any(v_waiting) and s.state = 'ready' order by s.id)));
end $$;

create or replace function public.cuisiner_remplace(p_line text, p_food uuid, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_open uuid[];
  v_waiting uuid[];
  v_session uuid;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_food is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.cook_session s
   where s.household_id = v_household and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
   order by s.id
     for update;
  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;

  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found or v_line.state not in ('to_buy', 'to_resume', 'partly') or v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  v_open := array(select s from unnest(v_line.sessions) s except select c from unnest(v_line.covered) c);
  if not exists (select 1 from private.cuisiner_remplacants(v_household, v_line.food_id, v_open) r
                  where r.food_id = p_food) then
    return jsonb_build_object('status', 'remplacant_refuse');
  end if;

  v_waiting := array(select s.id from public.cook_session s where s.id = any(v_open) and s.state <> 'ready');
  with target as (
    select * from private.cuisiner_remplacement(v_household, v_line.food_id, v_open, p_food)
  ),
  restored as (
    delete from public.cook_substitution c
     using target t
     where t.from_food_id = p_food
       and c.session_id = t.session_id and c.recipe_id = t.recipe_id and c.from_food_id = t.from_food_id
  )
  insert into public.cook_substitution (session_id, recipe_id, from_food_id, to_food_id, to_amount, to_unit)
  select t.session_id, t.recipe_id, t.from_food_id, p_food, t.amount, t.unit
    from target t
   where t.from_food_id <> p_food
  on conflict (session_id, recipe_id, from_food_id)
  do update set to_food_id = excluded.to_food_id, to_amount = excluded.to_amount, to_unit = excluded.to_unit;

  foreach v_session in array v_open loop
    perform private.cuisiner_menu_change(v_session);
  end loop;
  return jsonb_build_object('status', 'ok', 'line_key', 'food:' || p_food,
    'ready', to_jsonb(array(select s.id from public.cook_session s
                             where s.id = any(v_waiting) and s.state = 'ready' order by s.id)));
end $$;

create or replace function public.cuisiner_signale_un_manque(p_session uuid, p_key uuid, p_step text, p_food uuid,
                                                  p_choice text, p_replacement uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_kind constant text := coalesce(p_choice, 'missing');
  v_target constant text := concat_ws(' ', p_step, p_food, p_replacement);
  v_state text;
  v_step public.cook_step_state;
  v_recipes uuid[];
  v_replacement jsonb;
  v_can_continue_without boolean;
  v_can_drop_recipe boolean;
  v_outcome text;
  v_finished jsonb;
  v_result jsonb;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_key is null or p_step is null or p_food is null
     or p_choice not in ('replace', 'without', 'drop_recipe')
     or coalesce(p_choice = 'replace', false) <> (p_replacement is not null) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  v_result := private.cuisiner_geste_rejoue(p_session, p_key, v_person, v_kind, v_target);
  if v_result is not null then
    return v_result;
  end if;
  if v_state <> 'cooking' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  select * into v_step from public.cook_step_state st where st.session_id = p_session and st.step_id = p_step;
  if not found or v_step.state = 'dropped'
     or not exists (select 1 from public.cook_session_recipe r
                     where r.session_id = p_session and r.dropped_at is null
                       and r.recipe_id = any (v_step.recipe_ids)) then
    return jsonb_build_object('status', 'plan_perime');
  end if;

  -- Les recettes gardées qui demandent l'aliment : écrit dans la recette et pas remplacé, ou noté en remplaçant.
  select array_agg(r.recipe_id order by r.position) into v_recipes
    from public.cook_session_recipe r
   where r.session_id = p_session and r.dropped_at is null
     and (exists (select 1 from public.recipe_ingredient i
                   where i.recipe_id = r.recipe_id and i.food_id = p_food
                     and not exists (select 1 from public.cook_substitution c
                                      where c.session_id = p_session and c.recipe_id = r.recipe_id
                                        and c.from_food_id = p_food))
          or exists (select 1 from public.cook_substitution c
                      where c.session_id = p_session and c.recipe_id = r.recipe_id and c.to_food_id = p_food));
  if not coalesce(v_recipes && v_step.recipe_ids, false) then
    return jsonb_build_object('status', 'ingredient_hors_etape');
  end if;

  select jsonb_build_object(
           'food_id', candidate.food_id, 'name', candidate.name,
           'quantities', (select jsonb_agg(jsonb_build_object('amount', q.amount, 'unit', q.unit)
                                           order by array_position(array['g', 'cl', 'piece'], q.unit))
                            from (select t.unit, sum(t.amount) as amount
                                    from private.cuisiner_remplacement(v_household, p_food, array[p_session],
                                                                       candidate.food_id) t
                                   group by t.unit) q))
    into v_replacement
    from private.cuisiner_remplacants(v_household, p_food, array[p_session]) candidate
   order by candidate.preference, candidate.food_id
   limit 1;
  -- Un ingrédient sans quantité n'est pas un besoin : rien ne le compte.
  v_can_continue_without := not exists (
    select 1 from private.cuisiner_a_remplacer(v_household, p_food, array[p_session]) t
     where not private.cuisiner_ingredient_mineur(t.recipe_id, t.from_food_id));
  v_can_drop_recipe := not exists (
    select 1 from public.cook_step_state st
     where st.session_id = p_session and st.recipe_ids && v_recipes
       and (st.state = 'done'
            or (st.step_id <> p_step
                and st.step_id in (select c.step_id from private.cuisiner_cartes_en_cours(p_session, v_now) c))
            or exists (select 1 from public.cook_timer t
                        where t.session_id = p_session and t.step_id = st.step_id and t.state = 'running')));

  if p_choice is null then
    if v_replacement is not null or v_can_continue_without or v_can_drop_recipe then
      v_outcome := 'options';
    else
      v_outcome := 'noted';
    end if;
  elsif p_choice = 'replace' then
    if not exists (select 1 from private.cuisiner_remplacants(v_household, p_food, array[p_session]) candidate
                    where candidate.food_id = p_replacement) then
      return jsonb_build_object('status', 'remplacant_refuse');
    end if;
    with target as (
      select * from private.cuisiner_remplacement(v_household, p_food, array[p_session], p_replacement)
    ),
    restored as (
      delete from public.cook_substitution c
       using target t
       where t.from_food_id = p_replacement
         and c.session_id = t.session_id and c.recipe_id = t.recipe_id and c.from_food_id = t.from_food_id
    )
    insert into public.cook_substitution (session_id, recipe_id, from_food_id, to_food_id, to_amount, to_unit)
    select t.session_id, t.recipe_id, t.from_food_id, p_replacement, t.amount, t.unit
      from target t
     where t.from_food_id <> p_replacement
    on conflict (session_id, recipe_id, from_food_id)
    do update set to_food_id = excluded.to_food_id, to_amount = excluded.to_amount, to_unit = excluded.to_unit;
    v_outcome := 'replaced';
  elsif p_choice = 'without' then
    if not v_can_continue_without then
      return jsonb_build_object('status', 'ingredient_majeur');
    end if;
    insert into public.cook_need_override (session_id, food_id, mode)
    values (p_session, p_food, 'without')
    on conflict (session_id, food_id) do update set mode = 'without';
    v_outcome := 'without';
  else
    if not v_can_drop_recipe then
      return jsonb_build_object('status', 'recette_commencee');
    end if;
    perform private.cuisiner_laisse_tomber(p_session, v_recipes, v_now);
    perform private.cuisiner_demarre_les_minuteurs(p_session, v_now, v_person);
    update public.cook_session s set inputs_epoch = s.inputs_epoch + 1 where s.id = p_session;
    if exists (select 1 from public.cook_session_recipe r where r.session_id = p_session and r.dropped_at is null)
    then
      v_finished := private.cuisiner_finit_la_cuisson(p_session, v_now);
    else
      v_finished := private.cuisiner_clot_la_cuisine(p_session, v_now, v_now, '{}');
    end if;
    perform private.cuisiner_met_en_file_un_recalcul(p_session, 'retiree');
    v_outcome := 'recipe_dropped';
  end if;

  v_result := jsonb_build_object(
    'status', 'ok',
    'outcome', v_outcome,
    'step_id', p_step,
    'food_id', p_food,
    'replacement', v_replacement,
    'allergies_known', private.allergies_connues(v_household),
    'can_continue_without', v_can_continue_without,
    'can_drop_recipe', v_can_drop_recipe,
    'recipe_ids', to_jsonb(v_recipes),
    'state', (select s.state from public.cook_session s where s.id = p_session),
    'finished', v_finished);
  if v_outcome <> 'options' then
    update public.cook_session s
       set last_gesture_at = v_now,
           last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
     where s.id = p_session;
    insert into public.cook_gesture (session_id, key, person_id, kind, target_id, at, result)
    values (p_session, p_key, v_person, v_kind, v_target, v_now, v_result);
  end if;
  return v_result;
end $$;

revoke all on function private.cuisiner_voisins(), private.cuisiner_remplacants(uuid, uuid, uuid[]),
  private.cuisiner_remplacement(uuid, uuid, uuid[], uuid),
  public.cuisiner_pas_trouve(text, text, int), public.cuisiner_remplace(text, uuid, int),
  public.cuisiner_signale_un_manque(uuid, uuid, text, uuid, text, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_pas_trouve(text, text, int), public.cuisiner_remplace(text, uuid, int),
  public.cuisiner_signale_un_manque(uuid, uuid, text, uuid, text, uuid)
  to authenticated;
