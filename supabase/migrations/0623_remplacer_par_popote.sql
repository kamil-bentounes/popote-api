-- ═══════════════════════════════════════════════════════════════════════════
-- 0623 · « REMPLACER » PAR POPOTE : UN ALIMENT HORS DE LA TABLE (spec Cuisiner § 4.7, § 9.4 ; plan IA, tâche
--         `remplacer` ; questions #1063, #1081)
--
-- La table des voisins (0379, 0622) décide seule des aliments qu'elle nomme, sans modèle. Pour un autre, le modèle
-- peut nommer des remplaçants ; le serveur revérifie chacun comme un voisin et garde le premier sûr une heure, le
-- temps de dire « D'accord ». Le modèle n'est jamais la seule barrière.
-- 1. `private.remplacant_propose` : ce que le serveur a retenu, par foyer et par aliment, au rapport de poids dit.
-- 2. `private.cuisiner_dans_la_table(aliment)`.
-- 3. `private.cuisiner_remplacants(...)` (0622) y joint les propositions de moins d'une heure d'un aliment hors de
--    la table, la plus récente d'abord, sous les règles d'un voisin : allergies, régime végétarien, une autre
--    quantité seulement en grammes, rien que la session fait sans. « Pas trouvé », « D'accord » et « Il me manque »
--    les lisent ainsi sans changer.
-- 4. `public.cuisiner_question_de_remplacement(ligne, version)` : ce que le modèle peut lire (l'aliment, s'il est
--    pesé, les titres des recettes, les goûts du foyer), jamais une allergie ni un prénom ; nulle pour un aliment
--    de la table ou quand rien n'est à remplacer.
-- 5. `public.cuisiner_retient_un_remplacant(ligne, version, aliments, rapports)` : garde le premier remplaçant sûr,
--    oublie ceux de plus d'une heure du foyer, et rend la réponse de `cuisiner_pas_trouve(ligne, 'replace', …)`.
--
-- DROITS : la table et les deux fonctions privées, à personne (leurs appelants sont `security definer`) ; les deux
-- publiques, `authenticated` seul.
-- COMPATIBLE avec l'appli en ligne : rien ne change tant qu'aucune proposition n'est gardée.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_retient_un_remplacant(text, int, uuid[], numeric[]),
--   public.cuisiner_question_de_remplacement(text, int);` rejouer de 0622 `private.cuisiner_remplacants(...)`
--   (`create or replace`, avec son `revoke`), puis `drop function private.cuisiner_dans_la_table(uuid);
--   drop table private.remplacant_propose;`. Les remplacements déjà notés restent.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Les propositions retenues ────────────────────────────────────────────
create table private.remplacant_propose (
  household_id   uuid not null references public.household (id) on delete cascade,
  food_id        uuid not null references public.food (id) on delete cascade,
  replacement_id uuid not null references public.food (id) on delete cascade,
  ratio          numeric(4, 2) not null check (ratio between 0.25 and 4),
  proposed_at    timestamptz not null,
  primary key (household_id, food_id, replacement_id),
  check (replacement_id <> food_id)
);
create index remplacant_propose_par_remplacant on private.remplacant_propose (replacement_id);
comment on table private.remplacant_propose is
  'Les remplaçants nommés par le modèle pour un aliment hors de la table des voisins, revérifiés par le serveur ;'
  ' valables une heure. `ratio` : le poids du remplaçant pour un poids de l''aliment. Interne.';
alter table private.remplacant_propose enable row level security;
alter table private.remplacant_propose force row level security;
revoke all on table private.remplacant_propose
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. La table décide-t-elle ? ─────────────────────────────────────────────
create function private.cuisiner_dans_la_table(p_food uuid) returns boolean
language sql stable set search_path = '' as $$
  select exists (select 1 from public.food f join private.cuisiner_voisins() v on v.source_code = f.source_code
                  where f.id = p_food and f.source = 'ciqual')
$$;

-- ── 3. Les remplaçants sûrs : les voisins de la table, ou ce que Popote a proposé ──
create or replace function private.cuisiner_remplacants(p_household uuid, p_food uuid, p_sessions uuid[])
returns table (food_id uuid, name text, preference int, ratio numeric)
language sql stable set search_path = '' as $$
  with target as (
    select * from private.cuisiner_a_remplacer(p_household, p_food, p_sessions)
  ),
  offered as (
    select candidate.id, other.preference, other.weight / own.weight as ratio
      from public.food origin
      join private.cuisiner_voisins() own on own.source_code = origin.source_code
      join private.cuisiner_voisins() other on other.family = own.family and other.source_code <> own.source_code
      join public.food candidate on candidate.source = 'ciqual' and candidate.source_code = other.source_code
     where origin.id = p_food and origin.source = 'ciqual'
       and candidate.ciqual_subgroup is not distinct from origin.ciqual_subgroup
       and (other.weight <> own.weight or candidate.state = origin.state)
    union all
    select o.replacement_id, (row_number() over (order by o.proposed_at desc, o.replacement_id))::int, o.ratio
      from private.remplacant_propose o
     where o.household_id = p_household and o.food_id = p_food
       and o.proposed_at > public.maintenant() - interval '1 hour'
       and not private.cuisiner_dans_la_table(p_food)
  )
  select candidate.id, candidate.name, n.preference, n.ratio
    from offered n
    join public.food candidate on candidate.id = n.id
   where (n.ratio = 1 or not exists (select 1 from target t where t.unit <> 'g'))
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

-- ── 4. Ce que le modèle peut lire ───────────────────────────────────────────
create function public.cuisiner_question_de_remplacement(p_line text, p_version int) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_open uuid[];
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found or v_line.state not in ('to_buy', 'to_resume', 'partly') or v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  v_open := array(select s from unnest(v_line.sessions) s except select c from unnest(v_line.covered) c);
  if private.cuisiner_dans_la_table(v_line.food_id) then
    return jsonb_build_object('status', 'ok', 'question', null);
  end if;

  return jsonb_build_object('status', 'ok', 'question', (
    with target as (
      select * from private.cuisiner_a_remplacer(v_household, v_line.food_id, v_open)
    )
    select jsonb_build_object(
             'food', (select f.name from public.food f where f.id = v_line.food_id),
             'weighed', not exists (select 1 from target t where t.unit <> 'g'),
             'recipes', (select coalesce(jsonb_agg(distinct m.title_copy) filter (where m.title_copy is not null),
                                         '[]')
                           from target t
                           join public.cook_session_recipe m
                             on m.session_id = t.session_id and m.recipe_id = t.recipe_id),
             'vegetarian', g.vegetarian, 'more_protein', g.more_protein)
      from private.gouts_du_foyer(v_household) g
     where exists (select 1 from target)
       and not exists (select 1 from target t
                        group by t.session_id, t.recipe_id, t.from_food_id having count(*) > 1)));
end $$;

-- ── 5. Ce que le serveur retient du modèle ──────────────────────────────────
create function public.cuisiner_retient_un_remplacant(p_line text, p_version int, p_foods uuid[], p_ratios numeric[])
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_line record;
  v_open uuid[];
  v_index int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_version is null or p_version < 0 or cardinality(p_foods) is distinct from
     cardinality(p_ratios) or coalesce(cardinality(p_foods), 0) not between 1 and 3
     or array_position(p_foods, null) is not null
     or exists (select 1 from unnest(p_ratios) r where r is null or r not between 0.25 and 4) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  -- Les verrous de `cuisiner_pas_trouve`, dans son ordre, qui les reprend.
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

  delete from private.remplacant_propose o
   where o.household_id = v_household and o.proposed_at <= v_now - interval '1 hour';
  if v_line.food_id is not null and not private.cuisiner_dans_la_table(v_line.food_id) then
    for v_index in 1 .. cardinality(p_foods) loop
      insert into private.remplacant_propose (household_id, food_id, replacement_id, ratio, proposed_at)
      select v_household, v_line.food_id, f.id, round(p_ratios[v_index], 2), v_now
        from public.food f
       where f.id = p_foods[v_index] and f.id <> v_line.food_id
      on conflict (household_id, food_id, replacement_id)
      do update set ratio = excluded.ratio, proposed_at = excluded.proposed_at;
      exit when exists (select 1 from private.cuisiner_remplacants(v_household, v_line.food_id, v_open) r
                         where r.food_id = p_foods[v_index]);
      delete from private.remplacant_propose o
       where o.household_id = v_household and o.food_id = v_line.food_id and o.replacement_id = p_foods[v_index];
    end loop;
  end if;
  return public.cuisiner_pas_trouve(p_line, 'replace', p_version);
end $$;

revoke all on function private.cuisiner_dans_la_table(uuid), private.cuisiner_remplacants(uuid, uuid, uuid[]),
  public.cuisiner_question_de_remplacement(text, int),
  public.cuisiner_retient_un_remplacant(text, int, uuid[], numeric[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_question_de_remplacement(text, int),
  public.cuisiner_retient_un_remplacant(text, int, uuid[], numeric[])
  to authenticated;
