-- ═══════════════════════════════════════════════════════════════════════════
-- 0751 · LA LISTE DE COURSES DIT DES NOMS LISIBLES, LE RAYON D'UN COCHAGE ET CE QUI RESTE À REPRENDRE
--        (spec Cuisiner § 9.2, § 9.3 ; défauts ES-28, ES-29, ES-31, ES-35 et deux du banc cuisson)
--
-- 1. Les noms (`private.cuisiner_liste`) :
--    - une ligne d'aliment se lit sous son nom courant, `private.cuisiner_nom_d_un_aliment` : le nom du référentiel
--      jusqu'à sa première virgule (« Courgette, pulpe et peau, crue » → « Courgette »). Deux aliments du même nom
--      courant sur la liste gardent leur nom entier. Cochée, la ligne entre au placard sous ce nom (0381) ;
--    - une ligne à confirmer (0700) se lit sous le nom que sa recette écrit, `private.cuisiner_nom_d_une_ligne` :
--      sans la quantité, l'unité, le « de » qui les suit, les parenthèses ni l'apprêt après une virgule
--      (« 400  g colin » → « Colin »), comme la lecture d'une ligne (`domain/recipes/ingredient_line.py`) ;
--    - `manual` dit un article ajouté à la main : une clé `label:` qui n'est pas celle d'une ligne à confirmer.
--      Une ligne qu'un menu a demandée et que « Je repasserai » a gardée (ES-35) n'a été ajoutée par personne ; elle
--      reste détachée, sur la liste après sa session (§ 9.5, critère 46).
-- 2. « Ajouter un article » (`public.cuisiner_ajoute_un_article`, corps de 0382) : un article dont le nom est celui
--    d'une ligne que le menu demande encore (« courgettes » quand la liste dit « Courgette ») rend cette ligne,
--    `already_done`, sans en écrire une seconde. Une ligne déjà prise ne retient pas l'article : il s'ajoute.
-- 3. Le rayon d'un cochage (ES-29) : `shopping_line.checked_aisle` garde le rayon où la ligne était quand elle a
--    été cochée, écrit par le déclencheur `shopping_line_rayon_du_cochage` ; `last_aisle_of_other` le rend, et
--    le rayon actuel pour une coche d'avant cette migration. Ranger la ligne ailleurs ensuite ne change plus où
--    l'autre était. Le rayon de l'autre n'est rendu que si sa coche a moins d'un quart d'heure à l'heure de la
--    base (ES-28) : l'écran n'a plus d'heure à comparer.
-- 4. L'eau du robinet (CIQUAL 18066) n'est jamais un besoin : elle ne s'achète pas (ES-31).
--
-- NUMÉRO : tranche 0750-0759 ; après 0700 (les corps repris de `cuisiner_besoins_par_recette` et de
-- `cuisiner_liste`).
-- DROITS : les fonctions privées et le déclencheur, à personne (leurs appelants sont `security definer`) ; les
-- publiques, `authenticated` seul, redit ici. La colonne neuve suit les droits de la table.
-- VERROUS : aucun nouveau. Le déclencheur joue sous le verrou de la ligne qu'il écrit. L'ajout lit la liste sans
-- verrou : une ligne cochée au même instant le retient encore, et la personne voit la ligne qu'il lui rend.
-- COMPATIBLE avec l'appli en ligne : une colonne nulle qu'elle n'écrit pas (le déclencheur la remplit), mêmes
-- signatures, mêmes clés ; des noms plus courts, `manual` faux pour une ligne gardée, une ligne de moins (l'eau),
-- `last_aisle_of_other` nul plus souvent.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_besoins_par_recette` et `private.cuisiner_liste` de 0700,
--   `public.cuisiner_ajoute_un_article` de 0382 et `public.cuisiner_lit_la_liste` de 0383 (`create or replace`,
--   avec leurs `revoke` et `grant`) ; puis `drop trigger shopping_line_rayon_du_cochage on public.shopping_line;
--   drop function private.cuisiner_garde_le_rayon_du_cochage(), private.cuisiner_nom_d_un_aliment(text),
--   private.cuisiner_nom_d_une_ligne(text), private.cuisiner_forme_d_un_nom(text);
--   alter table public.shopping_line drop column checked_aisle;`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Les noms ──────────────────────────────────────────────────────────────
create function private.cuisiner_nom_d_un_aliment(p_name text) returns text
language sql immutable parallel safe set search_path = '' as $$
  select coalesce(nullif(btrim(split_part(p_name, ',', 1)), ''), p_name)
$$;

-- La quantité en tête (« 1 1/2 », « ½ », « 60 à 70 », « 2,5 »), puis l'unité qui la suit, comme
-- `_LEADING_AMOUNT` et `_leading_unit` de `domain/recipes/ingredient_line.py`. Les parenthèses s'ôtent sur deux
-- niveaux ; celles qui restent seules aussi. Ce qui suit une virgule dit comment l'apprêter (« ail, haché ») : la
-- ligne s'arrête avant, plutôt que de recopier ici la liste des apprêts de Python. Sans rien d'autre que la
-- quantité, le texte reste tel quel.
create function private.cuisiner_nom_d_une_ligne(p_raw text) returns text
language sql immutable parallel safe set search_path = '' as $$
  with written as (
    select btrim(regexp_replace(p_raw, '\s+', ' ', 'g')) as text
  ),
  named as (
    select w.text,
           btrim(regexp_replace(regexp_replace(regexp_replace(regexp_replace(regexp_replace(regexp_replace(
             w.text,
             '^([0-9]+ [0-9]+/[0-9]+|[0-9]+ ?[½⅓⅔¼¾⅛]|[0-9]+/[0-9]+|[½⅓⅔¼¾⅛]'
             '|[0-9]+([.,][0-9]+)? ?(à|-) ?[0-9]+([.,][0-9]+)?|[0-9]+([.,][0-9]+)?) ?'
             '((g|gr|gramm?es?|kg|kilos?|kilogramm?es?|mg|ml|cl|dl|l|litres?|centilitres?|millilitres?'
             '|c\.? ?[àa]\.? ?(s|c|soupe|caf[ée])\.?|cuill?[eè]?re?s?( [àa] (soupe|caf[ée]))?|c[àa][sc]'
             '|pinc[ée]es?|poign[ée]es?|verres?|bols?|tasses?|sachets?|gousses?|brins?|bouquets?|feuilles?'
             '|filets?|traits?|noix|noisettes?|tranches?|rondelles?|louches?|pots?|bo[îi]tes?|conserves?'
             '|paquets?|bouteilles?|bocal|bocaux)(?=[ ,;]|$)[,;]?)? *', '', 'i'),
             '^(de |du |des |d[''’] ?)', '', 'i'),
             '\([^()]*\)', '', 'g'),
             '\([^()]*\)', '', 'g'),
             '[()]', '', 'g'),
             ' *[,;].*$', '')) as name
      from written w
  ),
  spaced as (
    select n.text, btrim(regexp_replace(n.name, ' {2,}', ' ', 'g')) as name from named n
  )
  select left(coalesce(nullif(upper(left(s.name, 1)) || substr(s.name, 2), ''), nullif(s.text, ''),
                       'Ingrédient à confirmer'), 80)
    from spaced s
$$;

-- Ce qui départage deux noms d'un même article : sans accent ni casse, au singulier (« Courgettes »).
create function private.cuisiner_forme_d_un_nom(p_name text) returns text
language sql immutable parallel safe set search_path = '' as $$
  select case when char_length(c.said) > 3 then regexp_replace(c.said, '[sx]$', '') else c.said end
    from (select public.nom_comparable(btrim(p_name)) as said) c
$$;

-- ── 4. L'eau du robinet ; 1. la liste ────────────────────────────────────────
create or replace function private.cuisiner_besoins_par_recette(p_household uuid, p_hypothese jsonb default null)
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
    select m.session_id, m.recipe_id,
           case when private.aliment_sur(i.state, i.confidence) then i.food_id else i.id end as food_id,
           quantity.amount, quantity.unit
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
       and (f.source, f.source_code) <> ('ciqual', '18066')  -- l'eau du robinet ne s'achète pas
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

create or replace function private.cuisiner_liste(p_household uuid)
returns table (line_key text, food_id uuid, label text, aisle text, state text, to_buy jsonb, at_home jsonb,
               at_home_unknown boolean, piece_grams numeric, taken jsonb, checked_by uuid, checked_at timestamptz, needs jsonb,
               recipe_ids uuid[], manual boolean, recurring boolean, version int, sessions uuid[], covered uuid[],
               need_id uuid)
language sql stable set search_path = '' as $$
  with clock as materialized (
    select public.maintenant() - interval '24 hours' as day_ago
  ),
  need as materialized (
    select b.session_id, b.rank, b.food_id as need_id,
           coalesce(private.cuisiner_cle_a_confirmer(doubtful.id), 'food:' || b.food_id) as line_key,
           case when doubtful.id is null then b.food_id end as food_id,
           case when doubtful.id is not null then private.cuisiner_nom_d_une_ligne(doubtful.raw_text) end as label,
           b.amount, b.unit, b.recipe_ids
      from private.cuisiner_besoins(p_household) b
      left join public.recipe_ingredient doubtful on doubtful.id = b.food_id
  ),
  saved as (
    select l.*,
           l.checked_at is not null and (
             l.checked_at > c.day_ago
             or (not l.detached and exists (
               select 1 from public.cook_session s
                where s.household_id = p_household and s.created_at <= l.checked_at
                  and (exists (select 1 from need n where n.session_id = s.id and n.line_key = l.line_key)
                       or (s.state in ('stored', 'stopped', 'cancelled') and s.ended_at > c.day_ago
                           and (exists (select 1 from public.cook_session_recipe r
                                          join public.recipe_ingredient i on i.recipe_id = r.recipe_id
                                         where r.session_id = s.id and r.dropped_at is null
                                           and l.line_key = case when private.aliment_sur(i.state, i.confidence)
                                                                 then 'food:' || i.food_id
                                                                 else private.cuisiner_cle_a_confirmer(i.id) end)
                                or exists (select 1 from public.cook_substitution x
                                            where x.session_id = s.id and x.to_food_id = l.food_id))))))
           ) as alive
      from public.shopping_line l
     cross join clock c
     where l.household_id = p_household and l.removed_at is null
  ),
  food as (
    select n.food_id from need n where n.food_id is not null
    union
    select l.food_id from saved l where l.food_id is not null
  ),
  weight as (
    select f.food_id,
           coalesce((select h.grams from public.household_unit_weight h
                      where h.household_id = p_household and h.food_id = f.food_id and h.actif
                      order by h.observations desc, h.unit_label limit 1),
                    (select w.grams from public.unit_weight w
                      where w.food_id = f.food_id order by w.confidence desc, w.label limit 1)) as grams
      from food f
  ),
  computed as (
    select r.*
      from private.cuisiner_repartit(
             (select coalesce(jsonb_agg(jsonb_build_object('session', n.session_id, 'rank', n.rank, 'key', n.line_key,
                                                           'amount', n.amount, 'unit', n.unit)), '[]')
                from need n),
             -- Sans aliment, seul ce qu'une ligne à confirmer a fait entrer au placard la couvre.
             (select coalesce(jsonb_agg(jsonb_build_object('key', coalesce('food:' || i.food_id, i.shopping_line_id),
                                                           'amount', m.amount, 'unit', m.unit)), '[]')
                from public.stock_item i
                left join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m on true
               where i.household_id = p_household
                 and (i.food_id in (select f.food_id from food f)
                      or (i.food_id is null
                          and i.shopping_line_id in (select n.line_key from need n where n.food_id is null)))),
             (select coalesce(jsonb_object_agg('food:' || w.food_id, w.grams), '{}')
                from weight w where w.grams is not null),
             (select coalesce(jsonb_agg(jsonb_build_object(
                                'session', o.session_id,
                                'key', coalesce(private.cuisiner_cle_a_confirmer(doubtful.id), 'food:' || o.food_id),
                                'mode', o.mode)), '[]')
                from public.cook_need_override o
                left join public.recipe_ingredient doubtful on doubtful.id = o.food_id
               where o.session_id in (select n.session_id from need n)),
             (select coalesce(jsonb_agg(jsonb_build_object('key', l.line_key, 'amount', l.detached_amount,
                                                           'unit', l.detached_unit)), '[]')
                from saved l where l.detached and l.checked_at is null),
             (select coalesce(jsonb_agg(l.line_key), '[]') from saved l where l.alive)) r
  ),
  line_need as (
    select n.line_key, n.food_id, n.need_id, n.label,
           jsonb_agg(jsonb_build_object('session_id', n.session_id, 'amount', n.amount, 'unit', n.unit)
                     order by n.rank, n.unit) as needs,
           array(select distinct recipe from need m cross join unnest(m.recipe_ids) recipe
                  where m.line_key = n.line_key order by recipe) as recipe_ids
      from need n
     group by n.line_key, n.food_id, n.need_id, n.label
  )
  select c.line_key,
         coalesce(l.food_id, n.food_id),
         -- Deux aliments du même nom courant sur la liste (« Lait demi-écrémé, UHT » et « …, pasteurisé ») gardent
         -- leur nom entier, qui les distingue.
         case when f.id is null then coalesce(n.label, l.label)
              when count(f.id) over (partition by public.nom_comparable(private.cuisiner_nom_d_un_aliment(f.name))) > 1
                then f.name
              else private.cuisiner_nom_d_un_aliment(f.name) end,
         coalesce(l.aisle, private.cuisiner_rayon(f.name, f.ciqual_group, f.ciqual_subgroup)),
         case when c.state = 'to_buy' and l.resume_later then 'to_resume' else c.state end,
         c.to_buy,
         c.at_home,
         c.at_home_unknown,
         w.grams,
         case when l.alive then l.taken end,
         case when l.alive then l.checked_by end,
         case when l.alive then l.checked_at end,
         coalesce(n.needs, '[]'),
         coalesce(n.recipe_ids, '{}'),
         c.line_key like 'label:%' and c.line_key not like 'label:a-confirmer--%',
         coalesce(l.recurring, false),
         coalesce(l.version, 0),
         c.sessions::uuid[],
         c.covered::uuid[],
         n.need_id
    from computed c
    left join saved l on l.line_key = c.line_key
    left join line_need n on n.line_key = c.line_key
    left join public.food f on f.id = coalesce(l.food_id, n.food_id)
    left join weight w on w.food_id = f.id
$$;

-- ── 2. Ajouter un article ───────────────────────────────────────────────────
create or replace function public.cuisiner_ajoute_un_article(p_op uuid, p_label text, p_quantity jsonb) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_name constant text := btrim(regexp_replace(p_label, '\s+', ' ', 'g'));
  v_quantity jsonb := nullif(p_quantity, 'null');
  v_article record;
  v_listed record;
  v_key text;
  v_line public.shopping_line;
  v_version int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if v_quantity is not null then
    v_quantity := private.cuisiner_quantite_prise(jsonb_build_array(v_quantity)) -> 0;
  end if;
  if p_op is null or coalesce(v_name, '') = '' or char_length(v_name) > 80
     or (v_quantity is null and nullif(p_quantity, 'null') is not null) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  select * into v_line from public.shopping_line l where l.household_id = v_household and l.operation_id = p_op;
  if found then
    return jsonb_build_object('status', 'replay', 'line_key', v_line.line_key, 'version', v_line.version);
  end if;

  -- Ce que le menu demande déjà (« courgettes », quand la liste dit « Courgette ») est sa ligne, pas une de plus.
  select l.line_key, l.version into v_listed
    from private.cuisiner_liste(v_household) l
    left join public.food f on f.id = l.food_id
   where not l.manual and l.state in ('to_buy', 'to_resume', 'partly')
     and private.cuisiner_forme_d_un_nom(v_name)
         in (private.cuisiner_forme_d_un_nom(l.label),
             private.cuisiner_forme_d_un_nom(private.cuisiner_nom_d_un_aliment(f.name)))
   order by l.line_key
   limit 1;
  if found then
    return jsonb_build_object('status', 'already_done', 'line_key', v_listed.line_key, 'version', v_listed.version);
  end if;

  select * into v_article from private.cuisiner_devine_l_article(v_name);
  v_key := private.cuisiner_cle_d_un_libelle(v_article.label);
  -- Une création concurrente de la même ligne : l'insertion attend la sienne, puis la ligne se relit verrouillée.
  loop
    insert into public.shopping_line (household_id, line_key, label, aisle, detached, detached_amount, detached_unit,
                                      operation_id, added_by)
    values (v_household, v_key, v_article.label, v_article.aisle, true, (v_quantity ->> 'amount')::numeric,
            v_quantity ->> 'unit', p_op, auth.uid())
    on conflict (household_id, line_key) do nothing
    returning version into v_version;
    if v_version is not null then
      return jsonb_build_object('status', 'ok', 'line_key', v_key, 'version', v_version);
    end if;
    select * into v_line from public.shopping_line l
     where l.household_id = v_household and l.line_key = v_key
       for update;
    exit when found;
  end loop;

  if v_line.operation_id = p_op then
    return jsonb_build_object('status', 'replay', 'line_key', v_key, 'version', v_line.version);
  end if;
  if v_line.removed_at is null and v_line.checked_at is null then
    return jsonb_build_object('status', 'already_done', 'line_key', v_key, 'version', v_line.version);
  end if;

  perform 1 from public.stock_item i
   where i.household_id = v_household and i.shopping_line_id = v_key
   order by i.id
     for update;
  update public.stock_item i set shopping_line_id = null
   where i.household_id = v_household and i.shopping_line_id = v_key;
  update public.shopping_line l
     set detached_amount = (v_quantity ->> 'amount')::numeric, detached_unit = v_quantity ->> 'unit', taken = null,
         checked_by = null, checked_at = null, resume_later = false, removed_at = null, operation_id = p_op,
         added_by = auth.uid()
   where l.household_id = v_household and l.line_key = v_key
  returning l.version into v_version;
  return jsonb_build_object('status', 'ok', 'line_key', v_key, 'version', v_version);
end $$;

-- ── 3. Le rayon d'un cochage ─────────────────────────────────────────────────
alter table public.shopping_line add column checked_aisle text check (checked_aisle in (
  'produce', 'butcher_fish', 'chilled', 'frozen', 'dry_savory', 'dry_sweet', 'drinks', 'cleaning', 'hygiene', 'other'));
comment on column public.shopping_line.checked_aisle is
  'Le rayon de la ligne quand elle a été cochée (0751) ; nul sans coche, ou pour une coche d''avant 0751.';

-- Le rayon que la liste donne à la ligne au moment de la coche : le sien, sinon celui de son aliment (comme
-- `private.cuisiner_apprend_l_ordre_des_rayons`, 0383).
create function private.cuisiner_garde_le_rayon_du_cochage() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.checked_at is null then
    new.checked_aisle := null;
  elsif tg_op = 'INSERT' or new.checked_at is distinct from old.checked_at then
    new.checked_aisle := coalesce(new.aisle, (
      select private.cuisiner_rayon(f.name, f.ciqual_group, f.ciqual_subgroup)
        from public.food f
       where f.id = new.food_id));
  end if;
  return new;
end $$;
create trigger shopping_line_rayon_du_cochage before insert or update of checked_at on public.shopping_line
  for each row execute function private.cuisiner_garde_le_rayon_du_cochage();

create or replace function public.cuisiner_lit_la_liste() returns jsonb
language sql stable security definer set search_path = '' as $$
  with household as materialized (
    select public.current_household() as id
  ),
  line as materialized (
    select l.*, s.added_by, s.checked_aisle
      from household h
     cross join lateral private.cuisiner_liste(h.id) l
      left join public.shopping_line s on s.household_id = h.id and s.line_key = l.line_key
  ),
  shown as (
    select l.state, l.aisle, l.label, l.line_key,
           jsonb_build_object(
             'line_key', l.line_key, 'name', l.label, 'state', l.state, 'to_buy', to_buy.quantities,
             'at_home', at_home.quantities, 'at_home_unknown', l.at_home_unknown, 'taken', l.taken,
             'checked_by', l.checked_by, 'added_by', l.added_by, 'needs', l.needs,
             'for', jsonb_build_object('recipes', recipes.list, 'manual', l.manual),
             'recurring', l.recurring, 'last_price_age_days', price.age_days, 'version', l.version) as body
      from line l
     cross join household h
     cross join lateral (
       select coalesce(jsonb_agg(jsonb_build_object('amount', q.value, 'unit', q.key)
                                 order by array_position(array['g', 'cl', 'piece'], q.key)), '[]') as quantities
         from jsonb_each(l.to_buy) q) to_buy
     cross join lateral (
       select coalesce(jsonb_agg(jsonb_build_object('amount', q.value, 'unit', q.key)
                                 order by array_position(array['g', 'cl', 'piece'], q.key)), '[]') as quantities
         from jsonb_each(l.at_home) q) at_home
     cross join lateral (
       select coalesce(jsonb_agg(jsonb_build_object('recipe_id', r.recipe_id, 'title', r.title)
                                 order by r.title, r.recipe_id), '[]') as list
         from unnest(l.recipe_ids) as x (recipe_id)
        cross join lateral (
          select x.recipe_id,
                 (select c.title_copy
                    from public.cook_session_recipe c
                    join public.cook_session s on s.id = c.session_id
                   where s.household_id = h.id and c.recipe_id = x.recipe_id
                   order by s.created_at desc, s.id
                   limit 1) as title) r) recipes
     cross join lateral (
       select private.jour_de_paris(public.maintenant()) - private.jour_de_paris(max(p.last_seen_at)) as age_days
         from public.household_price p
        where p.household_id = h.id and p.food_id = l.food_id
          and p.last_seen_at > public.maintenant() - interval '12 months') price
  ),
  aisle as (
    select s.aisle,
           jsonb_agg(s.body order by s.state = 'checked', lower(s.label), s.line_key) as lines,
           array_position(array['produce', 'butcher_fish', 'chilled', 'frozen', 'dry_savory', 'dry_sweet', 'drinks',
                                'cleaning', 'hygiene', 'other'], s.aisle) as spec_rank
      from shown s
     where s.state <> 'at_home'
     group by s.aisle
  )
  select jsonb_build_object(
           'aisles', (select coalesce(jsonb_agg(jsonb_build_object('aisle', a.aisle, 'lines', a.lines)
                                                order by coalesce(o.position, a.spec_rank), a.spec_rank), '[]')
                        from aisle a
                        left join public.store st on st.household_id = h.id and st.is_default
                        left join public.aisle_order o on o.store_id = st.id and o.aisle = a.aisle),
           'at_home', (select coalesce(jsonb_agg(s.body order by lower(s.label), s.line_key), '[]')
                         from shown s where s.state = 'at_home'),
           'counts', (select jsonb_build_object('done', count(*) filter (where l.state = 'checked'),
                                                'total', count(*) filter (where l.state <> 'at_home'))
                        from line l),
           'estimate_cents', private.cuisiner_estimation(h.id,
             (select coalesce(jsonb_agg(jsonb_build_object('food_id', l.food_id, 'to_buy', l.to_buy,
                                                           'piece_grams', l.piece_grams)), '[]')
                from line l
               where l.food_id is not null and l.state in ('to_buy', 'to_resume', 'partly'))),
           'checked_by', (select coalesce(jsonb_object_agg(p.id, jsonb_build_object('name', p.display_name)), '{}')
                            from public.user_profile p
                           where p.id in (select l.checked_by from line l)),
           'added_by', (select coalesce(jsonb_object_agg(p.id, jsonb_build_object('name', p.display_name)), '{}')
                          from public.user_profile p
                         where p.id in (select l.added_by from line l)),
           'last_aisle_of_other', (select jsonb_build_object('person_id', l.checked_by,
                                                             'aisle', coalesce(l.checked_aisle, l.aisle),
                                                             'checked_at', l.checked_at)
                                     from line l
                                    where l.checked_by <> auth.uid()
                                      and l.checked_at > public.maintenant() - interval '15 minutes'
                                    order by l.checked_at desc, l.line_key
                                    limit 1))
    from household h
   where h.id is not null
$$;

revoke all on function private.cuisiner_nom_d_un_aliment(text), private.cuisiner_nom_d_une_ligne(text),
  private.cuisiner_forme_d_un_nom(text), private.cuisiner_garde_le_rayon_du_cochage(),
  private.cuisiner_besoins_par_recette(uuid, jsonb), private.cuisiner_liste(uuid),
  public.cuisiner_ajoute_un_article(uuid, text, jsonb), public.cuisiner_lit_la_liste()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_ajoute_un_article(uuid, text, jsonb), public.cuisiner_lit_la_liste()
  to authenticated;
