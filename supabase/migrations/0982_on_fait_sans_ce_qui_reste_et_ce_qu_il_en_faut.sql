-- ═══════════════════════════════════════════════════════════════════════════
-- 0982 · « NON, JE LE FAIS SANS », CE QUI RESTE VRAIMENT AU PLACARD, ET CE QU'IL EN FAUT DE CE QU'ON A DÉJÀ
--        (vérification finale, verif-monde-cuisine : spec Cuisiner § 6.2, § 9.1, § 9.4)
--
-- 1. `public.cuisiner_pas_trouve` (corps de 0884) : « Pas trouvé » › « On fait sans » sur un ingrédient qui compte
--    demande s'il faut enlever la recette du menu. Le seul « non » était « Non, j'en ai », qui rangeait l'article
--    dans « Déjà chez toi » alors qu'on venait de dire ne pas l'avoir trouvé. Le choix `without_anyway`
--    (« Non, je le fais sans ») fait sans, quel que soit le poids de l'ingrédient : la ligne quitte la liste et
--    chaque recette le note, comme pour un ingrédient mineur. Il vaut aussi pour les sessions qui ont gardé la ligne
--    pour plus tard (« Je repasserai », `kept`), dont le reste gardé quitte la liste, comme dans « Non, j'en ai »
--    (`cuisiner_en_ai`, 0780) ; une ligne habituelle garde son reste.
-- 2. `public.cuisiner_entrees_du_menu` (0723, 0894) : « Avec ce qui reste » lisait tout le placard du foyer. Un aliment
--    que les sessions servies avant celle-ci prennent en entier (en cuisine, puis les plus anciennes : l'ordre de la
--    liste, 0751) n'est plus un reste : le menu proposé le promettait sans achat, et la liste le faisait acheter.
--    `private.cuisiner_reste_au_placard` dit ce qui reste ; un article sans quantité comparable reste un reste.
-- 3. `public.cuisiner_lit_la_liste` (0921) : chaque ligne dit `needed`, ce qu'en demandent les menus, sessions qui
--    font sans exceptées, arrondi au-dessus. « Déjà chez toi » peut dire « il t'en faut 60 g, tu en as 125 g » :
--    `needs` n'y nomme plus aucune session, couverte par le placard (0781).
--
-- NUMÉRO : tranche 0980-0989.
-- DROITS : inchangés pour les trois fonctions redites (`create or replace` les garde) ; la fonction neuve à personne.
-- VERROUS : inchangés.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; un choix de plus, une clé de plus sur chaque ligne de la
--   liste, que l'écran d'avant ignore ; moins de « Avec ce qui reste ».
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_pas_trouve` de 0884, `public.cuisiner_entrees_du_menu` de 0723 suivi du
--   bloc de 0894, `public.cuisiner_lit_la_liste` de 0921 (avec leurs `revoke` et `grant`), puis
--   `drop function private.cuisiner_reste_au_placard(uuid, uuid)`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois.
create function pg_temp.reecrit(p_function regprocedure, p_replacements text[][]) returns void
language plpgsql as $$
declare
  v_body text := pg_get_functiondef(p_function);
  v_pair text[];
begin
  foreach v_pair slice 1 in array p_replacements loop
    if (length(v_body) - length(replace(v_body, v_pair[1], ''))) / length(v_pair[1]) <> 1 then
      raise exception '% : le passage « % » n''a pas été reconnu', p_function, v_pair[1];
    end if;
    v_body := replace(v_body, v_pair[1], v_pair[2]);
  end loop;
  execute v_body;
end $$;

-- ── 1. « Non, je le fais sans » ─────────────────────────────────────────────
select pg_temp.reecrit('public.cuisiner_pas_trouve(text, text, int)', array[
  [$p$p_choice not in ('replace', 'later', 'without')$p$,
   $p$p_choice not in ('replace', 'later', 'without', 'without_anyway')$p$],
  [$p$case when p_choice = 'without' then 'already_done'$p$,
   $p$case when p_choice in ('without', 'without_anyway') then 'already_done'$p$],
  [$p$  if cardinality(v_open) = 0 then
    return public.cuisiner_retire_une_ligne$p$,
   $p$  if p_choice = 'without_anyway' then
    v_open := array(select s from unnest(v_open) s
                    union
                    select o.session_id from public.cook_need_override o
                     where o.session_id = any(v_line.sessions) and o.food_id = v_line.need_id and o.mode = 'kept');
    if cardinality(v_open) = 0 then
      return jsonb_build_object('status', 'pas_une_recette');
    end if;
    update public.shopping_line l
       set resume_later = false, detached = l.recurring,
           detached_amount = case when l.recurring then l.detached_amount end,
           detached_unit = case when l.recurring then l.detached_unit end
     where l.household_id = v_household and l.line_key = p_line and l.resume_later;
  end if;
  if cardinality(v_open) = 0 then
    return public.cuisiner_retire_une_ligne$p$],
  [$p$  if exists (
       select 1
         from (select distinct t.session_id, t.recipe_id, t.from_food_id$p$,
   $p$  if p_choice = 'without' and exists (
       select 1
         from (select distinct t.session_id, t.recipe_id, t.from_food_id$p$]]);

-- ── 2. Ce qui reste au placard ──────────────────────────────────────────────
-- Les aliments du placard dont il reste quelque chose pour cette session (au menu, en courses ou prête), une fois
-- servies les sessions que la liste sert avant elle, dans les dimensions et au poids d'une pièce de la liste
-- (`private.cuisiner_liste`, 0751). Une session qui fait sans, ou dit l'avoir déjà, ne prend rien au placard.
create function private.cuisiner_reste_au_placard(p_household uuid, p_session uuid)
returns table (food_id uuid)
language sql stable set search_path = '' as $$
  with own as (
    select s.id, s.created_at from public.cook_session s where s.id = p_session and s.household_id = p_household
  ),
  ahead as (
    select s.id
      from public.cook_session s
     cross join own
     where s.household_id = p_household and s.id <> own.id
       and (s.state in ('cooking', 'paused', 'to_store')
            or (s.state in ('menu', 'shopping', 'ready') and (s.created_at, s.id) < (own.created_at, own.id)))
  ),
  stored as (
    select i.food_id, m.amount, m.unit
      from public.stock_item i
      left join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m on true
     where i.household_id = p_household and i.food_id is not null
  ),
  taken as (
    select b.food_id, b.amount, b.unit
      from private.cuisiner_besoins(p_household) b
     where b.session_id in (select a.id from ahead a)
       and b.food_id in (select s.food_id from stored s)
       and not exists (select 1 from public.cook_need_override o
                        where o.session_id = b.session_id and o.food_id = b.food_id
                          and o.mode in ('without', 'have', 'kept'))
  ),
  weight as (
    select f.food_id,
           coalesce((select h.grams from public.household_unit_weight h
                      where h.household_id = p_household and h.food_id = f.food_id and h.actif
                      order by h.observations desc, h.unit_label limit 1),
                    (select w.grams from public.unit_weight w
                      where w.food_id = f.food_id order by w.confidence desc, w.label limit 1)) as grams
      from (select distinct s.food_id from stored s) f
  ),
  -- Chaque quantité ramenée à la base de sa dimension : une pièce de poids connu pèse ses grammes.
  scaled as (
    select q.side, q.food_id,
           case when q.unit = 'cl' then 'volume' when q.unit = 'piece' and w.grams is null then 'piece'
                else 'mass' end as dimension,
           q.amount * case when q.unit = 'piece' then coalesce(w.grams, 1) else 1 end as base
      from (select 'stored' as side, s.food_id, s.amount, s.unit from stored s
            union all
            select 'taken', t.food_id, t.amount, t.unit from taken t) q
      join weight w on w.food_id = q.food_id
  )
  select distinct s.food_id
    from scaled s
   where s.side = 'stored'
   group by s.food_id, s.dimension
  having bool_or(s.base is null)
      or sum(s.base) > coalesce((select sum(t.base) from scaled t
                                  where t.side = 'taken' and t.food_id = s.food_id and t.dimension = s.dimension), 0)
$$;
revoke all on function private.cuisiner_reste_au_placard(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

select pg_temp.reecrit('public.cuisiner_entrees_du_menu(uuid)', array[
  [$p$     where s.household_id = v_household and s.food_id is not null
$p$,
   $p$     where s.household_id = v_household
       and s.food_id in (select r.food_id from private.cuisiner_reste_au_placard(v_household, p_session) r)
$p$]]);

-- ── 3. Ce qu'il en faut ─────────────────────────────────────────────────────
select pg_temp.reecrit('public.cuisiner_lit_la_liste()', array[
  [$p$'needs', needs.list,$p$, $p$'needs', needs.list, 'needed', needed.list,$p$],
  [$p$        where (n.need ->> 'session_id')::uuid <> all(l.covered)) needs
$p$,
   $p$        where (n.need ->> 'session_id')::uuid <> all(l.covered)) needs
     cross join lateral (
       select coalesce(jsonb_agg(jsonb_build_object('amount', ceil(q.amount), 'unit', q.unit)
                                 order by array_position(array['g', 'cl', 'piece'], q.unit)), '[]') as list
         from (select n.need ->> 'unit' as unit, sum((n.need ->> 'amount')::numeric) as amount
                 from jsonb_array_elements(l.needs) n (need)
                where not exists (select 1 from public.cook_need_override o
                                   where o.session_id = (n.need ->> 'session_id')::uuid and o.food_id = l.need_id
                                     and o.mode = 'without')
                group by n.need ->> 'unit') q) needed
$p$]]);
