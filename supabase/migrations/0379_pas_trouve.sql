-- ═══════════════════════════════════════════════════════════════════════════
-- 0379 · « PAS TROUVÉ » (plan Cuisiner, voie courses, C4b ; spec § 9.4 ; K8 ; critère 10 ; D7)
--
-- `public.cuisiner_pas_trouve(ligne, choix, version)` : « Pas trouvé » sur une ligne à acheter (`to_buy`,
-- `to_resume`, `partly`), pour les sessions que la ligne ne couvre pas encore.
--  - `replace` n'écrit rien : il propose le premier voisin sûr de l'aliment, avec ce que ces sessions en demandent,
--    ou aucun (« Je n'ai pas de remplaçant sûr »), et dit si les allergies du foyer sont connues.
--  - `later` (« Je repasserai ») marque la ligne « à reprendre » ; la session ne devient pas prête. Redit :
--    `already_done`, quelle que soit la version.
--  - `without` (« On fait sans ») : un ingrédient qui compte dans une recette (poids inconnu, ou au moins 5 % du poids
--    écrit du plat, au poids de l'ingrédient d'origine s'il a été remplacé) rend `remove_recipe` et ces recettes, sans
--    rien écrire ; sinon un `cook_need_override 'without'` par session : la recette le note, la ligne s'en va, et une
--    session dont tout est là devient prête. Un article ajouté à la main se retire comme par « Retirer » (0377) ;
--    une ligne qui n'est plus sur la liste : `already_done`.
-- `public.cuisiner_remplace(ligne, aliment, version)` : « D'accord ». L'aliment doit être un voisin sûr, revérifié
-- sous verrou (`remplacant_refuse` sinon). Chaque recette de ces sessions note le remplacement (`cook_substitution`,
-- 1 pour 1) ; remplacer un remplaçant garde l'aliment d'origine, revenir à lui efface le remplacement. Le plan de ces
-- sessions est à refaire (`cuisiner_menu_change`).
-- Une ligne absente de la liste, qui n'est plus à acheter, ou de version périmée : `ligne_changee`.
--
-- `private.cuisiner_voisins()` : la table des remplacements, écrite à la main, par code CIQUAL : un même aliment sous
-- une autre présentation (frais ou surgelé, nature ou fumé, bio), de même état et de même sous-groupe, 1 pour 1. Un
-- voisin n'est sûr que s'il partage encore l'état et le sous-groupe de l'aliment, qu'aucune session ne le fait sans,
-- et que, si le foyer a dit des allergies, il n'en contient aucune ni ne laisse un doute (un aliment que les règles
-- n'ont pas lu ne se vérifie pas, 0265).
-- `private.cuisiner_besoins_par_recette(foyer, hypothèse)` : les besoins de 0371 avant leur somme, par recette et
-- ingrédient d'origine ; `private.cuisiner_besoins` en devient la somme, même signature, mêmes lignes.
-- Une ligne cochée n'est plus « à reprendre » (`private.cuisiner_prise_n_est_plus_a_reprendre`).
--
-- Écarts au plan (issue #746) : la table des voisins et le choix du remplaçant sont en SQL, pas en
-- `domain/substitution.py` lisant un YAML : la proposition se revérifie sous le verrou des sessions au « D'accord »,
-- comme le rayon deviné en 0376 ; sans rapport de quantité ni passage du cru au cuit, que rien ne fonde encore.
-- Le 5 % se juge au poids écrit des ingrédients (`grams_reference`), seule mesure commune d'une recette.
--
-- VERROUS (A4) : les sessions actives du foyer par identifiant, puis la ligne ; les `cook_substitution` et
-- `cook_need_override` ne s'écrivent que sous le verrou de leur session. « Retirer » (0377) prend la ligne seule.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves ; `cuisiner_besoins` rend les mêmes lignes ; le déclencheur
-- n'écrit que `resume_later`, que seules les fonctions de la liste lisent.
-- RETOUR ARRIÈRE : `drop trigger shopping_line_prise on public.shopping_line; drop function
--   public.cuisiner_pas_trouve(text, text, int), public.cuisiner_remplace(text, uuid, int),
--   private.cuisiner_remplacants(uuid, uuid, uuid[]), private.cuisiner_a_remplacer(uuid, uuid, uuid[]),
--   private.cuisiner_ingredient_mineur(uuid, uuid), private.cuisiner_voisins(),
--   private.cuisiner_prise_n_est_plus_a_reprendre();` puis remettre le corps de
--   `private.cuisiner_besoins` de 0371 et `drop function private.cuisiner_besoins_par_recette(uuid, jsonb);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_voisins() returns table (family text, source_code text, preference int)
language sql immutable set search_path = '' as $$
  select v.family, v.source_code, v.preference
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
$$;

create function private.cuisiner_besoins_par_recette(p_household uuid, p_hypothese jsonb default null)
returns table (session_id uuid, rank int, recipe_id uuid, ingredient_food_id uuid, food_id uuid, amount numeric,
               unit text)
language sql stable set search_path = '' as $$
  with active as (
    select s.id, s.state in ('cooking', 'paused', 'to_store') as in_kitchen, s.created_at
      from public.cook_session s
     where s.household_id = p_household
       and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
  ),
  ranked as (
    select a.id,
           case when a.in_kitchen then 0
                else row_number() over (partition by a.in_kitchen order by a.created_at, a.id) end::int as rank
      from active a
  ),
  hypothesis as (
    select r.id as session_id
      from ranked r
     where r.id = (p_hypothese ->> 'session_id')::uuid
  ),
  menu as (
    select m.session_id, m.recipe_id, m.servings
      from public.cook_session_recipe m
      join ranked r on r.id = m.session_id
     where m.dropped_at is null
       and not exists (select 1 from hypothesis h where h.session_id = m.session_id)
    union all
    select h.session_id, (proposed ->> 'recipe_id')::uuid, (proposed ->> 'servings')::int
      from hypothesis h
     cross join jsonb_array_elements(p_hypothese -> 'recipes') proposed
     where (proposed ->> 'servings')::int between 1 and 20
  ),
  ingredient_needs as (
    select m.session_id, m.recipe_id, i.food_id, quantity.amount, quantity.unit
      from menu m
      join public.recipe r on r.id = m.recipe_id
                          and (r.owner_household_id is null or r.owner_household_id = p_household)
      join public.recipe_ingredient i on i.recipe_id = r.id
      join public.food f on f.id = i.food_id
      left join lateral private.cuisiner_en_unite_de_liste(i.qty, i.unit) measure on true
     cross join lateral (
       -- La première lecture qui donne une quantité : la mesure ou la pièce, les grammes de référence, le compte.
       select candidate.amount * m.servings / coalesce(r.yield_servings, m.servings) as amount, candidate.unit
         from (values (1, measure.amount, measure.unit),
                      (2, i.grams_reference, 'g'),
                      (3, i.qty, 'piece')) as candidate (priority, amount, unit)
        where candidate.amount > 0
        order by candidate.priority
        limit 1
     ) quantity
     where case when i.state is not null then i.state not in ('seasoning', 'no_quantity', 'not_recognized')
                else i.unit is distinct from 'pincée'
                     and (i.grams_reference is not null
                          or coalesce(f.ciqual_subgroup, '') not in ('sels', 'épices', 'herbes')) end
  ),
  substitutions as (
    select c.session_id, c.recipe_id, c.from_food_id, c.to_food_id, c.to_amount, c.to_unit
      from public.cook_substitution c
      join public.food f on f.id = c.to_food_id
     where exists (select 1 from ingredient_needs n
                    where n.session_id = c.session_id and n.recipe_id = c.recipe_id and n.food_id = c.from_food_id)
  ),
  needs as (
    select n.session_id, n.recipe_id, n.food_id as ingredient_food_id, n.food_id, n.amount, n.unit
      from ingredient_needs n
     where not exists (select 1 from substitutions c
                        where c.session_id = n.session_id and c.recipe_id = n.recipe_id
                          and c.from_food_id = n.food_id)
    union all
    select c.session_id, c.recipe_id, c.from_food_id, c.to_food_id, c.to_amount, c.to_unit
      from substitutions c
  )
  select n.session_id, r.rank, n.recipe_id, n.ingredient_food_id, n.food_id, n.amount, n.unit
    from needs n
    join ranked r on r.id = n.session_id
   where not exists (select 1 from public.cook_need_override o
                      where o.session_id = n.session_id and o.food_id = n.food_id and o.mode = 'without')
$$;

create or replace function private.cuisiner_besoins(p_household uuid, p_hypothese jsonb default null)
returns table (session_id uuid, rank int, food_id uuid, amount numeric, unit text, recipe_ids uuid[])
language sql stable set search_path = '' as $$
  select n.session_id, n.rank, n.food_id, sum(n.amount), n.unit, array_agg(distinct n.recipe_id order by n.recipe_id)
    from private.cuisiner_besoins_par_recette(p_household, p_hypothese) n
   group by n.session_id, n.rank, n.food_id, n.unit
$$;

-- Ce que remplacer l'aliment change dans ces sessions : par recette et ingrédient d'origine, la quantité demandée.
create function private.cuisiner_a_remplacer(p_household uuid, p_food uuid, p_sessions uuid[])
returns table (session_id uuid, recipe_id uuid, from_food_id uuid, amount numeric, unit text)
language sql stable set search_path = '' as $$
  select n.session_id, n.recipe_id, n.ingredient_food_id, sum(n.amount), n.unit
    from private.cuisiner_besoins_par_recette(p_household) n
   where n.food_id = p_food and n.session_id = any(p_sessions)
   group by n.session_id, n.recipe_id, n.ingredient_food_id, n.unit
$$;

-- Les voisins sûrs de l'aliment pour ces sessions ; aucun quand rien n'y est à remplacer, ou qu'une recette le
-- demande en deux unités (un remplacement n'en porte qu'une).
create function private.cuisiner_remplacants(p_household uuid, p_food uuid, p_sessions uuid[])
returns table (food_id uuid, name text, preference int)
language sql stable set search_path = '' as $$
  with target as (
    select * from private.cuisiner_a_remplacer(p_household, p_food, p_sessions)
  )
  select candidate.id, candidate.name, other.preference
    from public.food origin
    join private.cuisiner_voisins() own on own.source_code = origin.source_code
    join private.cuisiner_voisins() other on other.family = own.family and other.source_code <> own.source_code
    join public.food candidate on candidate.source = 'ciqual' and candidate.source_code = other.source_code
   where origin.id = p_food and origin.source = 'ciqual'
     and candidate.state = origin.state
     and candidate.ciqual_subgroup is not distinct from origin.ciqual_subgroup
     and exists (select 1 from target)
     and not exists (select 1 from target t
                      group by t.session_id, t.recipe_id, t.from_food_id having count(*) > 1)
     and not exists (select 1 from public.cook_need_override o
                      where o.session_id = any(p_sessions) and o.food_id = candidate.id and o.mode = 'without')
     and not exists (select 1 from private.allergies_du_foyer(p_household) a
                      where not exists (select 1 from public.food_allergen fa
                                         where fa.food_id = candidate.id
                                           and not a.allergen = any(fa.contains || fa.unverifiable)))
$$;

-- Un ingrédient mineur pèse moins de 5 % du poids écrit de sa recette ; un poids inconnu le fait compter.
create function private.cuisiner_ingredient_mineur(p_recipe uuid, p_food uuid) returns boolean
language sql stable set search_path = '' as $$
  select coalesce(bool_and(i.grams_reference is not null) filter (where i.food_id = p_food), false)
         and sum(i.grams_reference) filter (where i.food_id = p_food) * 20 < sum(i.grams_reference)
    from public.recipe_ingredient i
   where i.recipe_id = p_recipe
$$;

create function public.cuisiner_pas_trouve(p_line text, p_choice text, p_version int) returns jsonb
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
                                      from private.cuisiner_a_remplacer(v_household, v_line.food_id, v_open) t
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
comment on function public.cuisiner_pas_trouve(text, text, int) is
  '« Pas trouvé » : proposer un voisin sûr, marquer la ligne « à reprendre », ou faire sans un ingrédient mineur.';

create function public.cuisiner_remplace(p_line text, p_food uuid, p_version int) returns jsonb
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
    select * from private.cuisiner_a_remplacer(v_household, v_line.food_id, v_open)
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
comment on function public.cuisiner_remplace(text, uuid, int) is
  '« D''accord » : la recette de chaque session que la ligne ne couvre pas note le remplaçant proposé.';

-- Une ligne prise n'est plus « à reprendre » : décochée, elle redevient à acheter.
create function private.cuisiner_prise_n_est_plus_a_reprendre() returns trigger
language plpgsql set search_path = '' as $$
begin
  new.resume_later := false;
  return new;
end $$;
create trigger shopping_line_prise before update of checked_at on public.shopping_line
  for each row when (new.checked_at is not null and new.checked_at is distinct from old.checked_at)
  execute function private.cuisiner_prise_n_est_plus_a_reprendre();

revoke all on function private.cuisiner_voisins(), private.cuisiner_besoins_par_recette(uuid, jsonb),
  private.cuisiner_a_remplacer(uuid, uuid, uuid[]), private.cuisiner_remplacants(uuid, uuid, uuid[]),
  private.cuisiner_ingredient_mineur(uuid, uuid), private.cuisiner_prise_n_est_plus_a_reprendre(),
  public.cuisiner_pas_trouve(text, text, int), public.cuisiner_remplace(text, uuid, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_pas_trouve(text, text, int), public.cuisiner_remplace(text, uuid, int)
  to authenticated;
