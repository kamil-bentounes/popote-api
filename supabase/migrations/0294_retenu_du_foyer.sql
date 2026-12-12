-- ════════════════════════════════════════════════════════════════════════════════════════════════════════════
-- 0294 · CE QUE POPOTE A RETENU DU FOYER : LA LISTE, L'OUBLI ET SON ANNULATION (plan Foyer et réglages, G9a,
--        migration GM5 ; R5, B5, I-A6, K4)
--
-- Popote n'a aucune mémoire cachée : chaque chose apprise du foyer se lit, et une croix l'oublie. Un genre est une
-- ligne de `private.retenu_genre` et trois fonctions de `private` :
--   - `retenu_lit_<genre>(p_person, p_household, p_after, p_limit)` rend `(id, sort_key, item)`, triées par `sort_key`
--     (unique, 200 caractères au plus : le curseur de l'API la porte), après `p_after`, au plus `p_limit` (null :
--     toutes) ;
--   - `retenu_oublie_<genre>(p_person, p_household, p_item)` supprime la chose `p_item` (null : toutes) et rend le
--     tableau de ses instantanés, un élément par chose ; null quand il n'y avait rien ;
--   - `retenu_restaure_<genre>(p_person, p_household, p_payload)` remet ce tableau, tout ou rien, et rend `ok`,
--     `deja_reappris` (Popote a réappris entre-temps : on n'écrase pas) ou `source_disparue`.
-- `private.declare_un_genre_retenu` refuse un genre sans ses trois fonctions : les plans voisins (`ingredient_word`,
-- `container_weight`, `bank_label`) et G9b (`fact`, `habit`) déclarent les leurs, au rang que la page leur donne.
--
-- Les genres du foyer, posés ici :
--   - `unit_weight` : `household_unit_weight`, une chose par (aliment, unité), `piece` ou `container` d'après
--     `private.contenants()`. Le poids se déduit des pesées (`tg_pesee_apprend`, 0025) : l'oublier sans elles le ferait
--     revenir à la pesée suivante. L'oubli emporte donc les pesées de la clé, puis la ligne (que l'ancienne appli
--     écrit aussi en direct, sans pesée). Pas de « tout oublier ».
--   - `step_duration` : `duration_observation`, une seule chose, « Vos durées en cuisine ».
--   - `aisle_order` : une chose par magasin ; sans ligne, le magasin reprend l'ordre de départ.
-- L'identifiant d'une chose sans clé simple est un UUID déterministe (`md5(...)::uuid`), qui porte le foyer.
--
-- L'oubli : l'identifiant est choisi par le client (rejeu : même réponse ; pris par un autre oubli :
-- `identifiant_pris`). L'instantané vit 15 s dans `private.retenu_oubli` ; l'annulation est ouverte 10 s, à l'horloge de
-- la base (`public.maintenant()`). Chaque appel de la personne efface ses instantanés de plus de 15 s, et
-- `private.purge_retenu_oubli()` ceux de tous, chaque nuit (pg_cron, planification tolérante comme 0186). Oublier ne
-- touche que les tables du genre : une recette lue, un repas noté, une barquette dosée ne bougent pas.
--
-- Les verrous : le foyer (`private.verrouille_mon_foyer`, 0293), puis la personne (`private.verrouille_la_personne`,
-- 0148), puis les lignes (triées pour `aisle_order`, la seule table que l'ancienne appli met à jour en place).
--
-- DROITS : `retenu_oubli` et `retenu_genre`, RLS forcée, aucun droit ; les quatre fonctions publiques, `security
-- definer`, `authenticated` seul ; les fonctions de `private`, à personne.
-- COMPATIBLE avec l'appli en ligne : tables et fonctions neuves ; les tables des genres ne changent pas de forme.
-- RETOUR ARRIÈRE (les instantanés en cours partent avec ; rien d'autre n'est perdu) :
--   select cron.unschedule('retenu-purge');
--   drop function public.retenu_resume(), public.retenu_page(text, text, integer),
--     public.retenu_oublie(uuid, text, uuid, boolean), public.retenu_annule_l_oubli(uuid),
--     private.purge_retenu_oubli(), private.purge_les_oublis_de(uuid), private.declare_un_genre_retenu(text, boolean, integer),
--     private.contenants(), private.unite_est_un_contenant(text),
--     private.retenu_lit_unit_weight(uuid, uuid, text, integer), private.retenu_oublie_unit_weight(uuid, uuid, uuid),
--     private.retenu_restaure_unit_weight(uuid, uuid, jsonb),
--     private.retenu_lit_step_duration(uuid, uuid, text, integer), private.retenu_oublie_step_duration(uuid, uuid, uuid),
--     private.retenu_restaure_step_duration(uuid, uuid, jsonb),
--     private.retenu_lit_aisle_order(uuid, uuid, text, integer), private.retenu_oublie_aisle_order(uuid, uuid, uuid),
--     private.retenu_restaure_aisle_order(uuid, uuid, jsonb);
--   delete from private.efface_registre where tab = 'private.retenu_oubli'::regclass;
--   drop table private.retenu_oubli, private.retenu_genre;
-- ════════════════════════════════════════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les tables ───────────────────────────────────────────────────────────────────────────────────────────
create table private.retenu_genre (
  genre          text primary key check (genre ~ '^[a-z][a-z_]{0,39}$'),
  can_forget_all boolean not null,
  -- L'ordre des genres sur la page.
  rang           integer not null unique
);
comment on table private.retenu_genre is
  'Les genres de « Ce que j''ai retenu » ; chacun a ses trois fonctions private.retenu_*_<genre>. Interne.';

create table private.retenu_oubli (
  id           uuid primary key,
  person_id    uuid not null references auth.users (id) on delete cascade,
  household_id uuid not null references public.household (id) on delete cascade,
  genre        text not null references private.retenu_genre (genre),
  -- Null : « Tout oublier ».
  item_id      uuid,
  payload      jsonb not null check (pg_catalog.jsonb_typeof(payload) = 'array'),
  created_at   timestamptz not null default public.maintenant(),
  undone_at    timestamptz
);
create index retenu_oubli_par_personne on private.retenu_oubli (person_id, created_at);
create index retenu_oubli_par_date on private.retenu_oubli (created_at);
comment on table private.retenu_oubli is
  'Les instantanés de ce qu''une personne vient d''oublier : 10 s pour annuler, effacés après 15 s. Interne.';

alter table private.retenu_genre enable row level security;
alter table private.retenu_genre force row level security;
alter table private.retenu_oubli enable row level security;
alter table private.retenu_oubli force row level security;
revoke all on table private.retenu_genre, private.retenu_oubli
  from public, anon, authenticated, service_role, popote_api, popote_internal;

select private.inscrit_a_efface('private.retenu_oubli', 'person_id');

-- ── 2. Le registre ──────────────────────────────────────────────────────────────────────────────────────────
create function private.declare_un_genre_retenu(p_genre text, p_can_forget_all boolean, p_rang integer)
returns void
language plpgsql volatile set search_path = '' as $$
declare
  v_signature text;
begin
  if p_genre is null or p_genre !~ '^[a-z][a-z_]{0,39}$' or p_can_forget_all is null or p_rang is null then
    raise exception 'Un genre en minuscules, son « tout oublier » et son rang sont obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  foreach v_signature in array array[
    pg_catalog.format('private.retenu_lit_%s(uuid, uuid, text, integer)', p_genre),
    pg_catalog.format('private.retenu_oublie_%s(uuid, uuid, uuid)', p_genre),
    pg_catalog.format('private.retenu_restaure_%s(uuid, uuid, jsonb)', p_genre)
  ] loop
    if pg_catalog.to_regprocedure(v_signature) is null then
      raise exception 'Le genre % n''a pas sa fonction %.', p_genre, v_signature using errcode = 'undefined_function';
    end if;
  end loop;
  insert into private.retenu_genre (genre, can_forget_all, rang) values (p_genre, p_can_forget_all, p_rang)
  on conflict (genre) do update set can_forget_all = excluded.can_forget_all, rang = excluded.rang;
end $$;

-- ── 3. Le poids d'une pièce (`unit_weight`) ─────────────────────────────────────────────────────────────────
-- Les mots qui font d'une unité un contenant (« pot de yaourt », « boîte ») : la seule liste, à compléter ici.
create function private.contenants()
returns text[]
language sql immutable set search_path = '' as $$
  select array['barquette', 'bocal', 'boite', 'bouteille', 'brique', 'canette', 'conserve', 'flacon', 'pack',
               'paquet', 'pot', 'sachet', 'tube']::text[]
$$;

-- Le premier mot, sans accent et au singulier : « Pots de crème », « bocaux », « boites » sont des contenants.
create function private.unite_est_un_contenant(p_unit text)
returns boolean
language sql immutable set search_path = '' as $$
  select pg_catalog.regexp_replace(
           pg_catalog.regexp_replace(
             pg_catalog.translate(pg_catalog.lower(pg_catalog.split_part(pg_catalog.btrim(p_unit), ' ', 1)),
                                  'àâäçéèêëîïôöùûü', 'aaaceeeeiioouuu'),
             'aux$', 'al'),
           's$', '')
    = any (private.contenants())
$$;

create function private.retenu_lit_unit_weight(p_person uuid, p_household uuid, p_after text, p_limit integer)
returns table (id uuid, sort_key text, item jsonb)
language sql stable set search_path = '' as $$
  select l.id, l.sort_key, l.item
  from (
    select k.id,
           pg_catalog.left(pg_catalog.lower(f.name), 100) || '/' || pg_catalog.left(u.unit_label, 40) || '/' || k.id::text
             as sort_key,
           pg_catalog.jsonb_build_object(
             'food_id', u.food_id, 'food_name', f.name, 'unit', u.unit_label, 'grams', u.grams,
             'kind', case when private.unite_est_un_contenant(u.unit_label) then 'container' else 'piece' end,
             'in_use', u.actif) as item
    from public.household_unit_weight u
    join public.food f on f.id = u.food_id
    cross join lateral (
      select pg_catalog.md5(u.household_id::text || '/' || u.food_id::text || '/' || u.unit_label)::uuid as id) k
    where u.household_id = p_household
  ) l
  where p_after is null or l.sort_key > p_after
  order by l.sort_key
  limit p_limit
$$;

-- La ligne d'abord (son instantané), puis les pesées de la clé en une instruction : le déclencheur de 0025 ne voit
-- alors plus aucune pesée et ne recrée pas la ligne.
create function private.retenu_oublie_unit_weight(p_person uuid, p_household uuid, p_item uuid)
returns jsonb
language plpgsql volatile set search_path = '' as $$
declare
  v_food uuid;
  v_unit text;
  v_weight jsonb;
  v_weighings jsonb;
begin
  select (l.item ->> 'food_id')::uuid, l.item ->> 'unit' into v_food, v_unit
  from private.retenu_lit_unit_weight(p_person, p_household, null, null) l
  where l.id = p_item;
  if v_food is null then
    return null;
  end if;
  delete from public.household_unit_weight u
  where u.household_id = p_household and u.food_id = v_food and u.unit_label = v_unit
  returning pg_catalog.to_jsonb(u) into v_weight;
  with oubliees as (
    delete from public.weighing w
    where w.household_id = p_household and w.food_id = v_food and w.unit_observed = v_unit
    returning w.*
  )
  select pg_catalog.jsonb_agg(pg_catalog.to_jsonb(o) order by o.id) into v_weighings from oubliees o;
  return pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object(
    'food_id', v_food, 'unit', v_unit, 'weight', v_weight,
    'weighings', coalesce(v_weighings, '[]'::jsonb)));
end $$;

-- Les pesées reviennent (le déclencheur recalcule la ligne), puis la ligne telle qu'elle était : celle que l'ancienne
-- appli a écrite sans pesée revient aussi. Une recette ou un cycle disparus depuis ne retiennent pas la pesée.
create function private.retenu_restaure_unit_weight(p_person uuid, p_household uuid, p_payload jsonb)
returns text
language plpgsql volatile set search_path = '' as $$
declare
  v_element jsonb;
begin
  for v_element in select e.value from pg_catalog.jsonb_array_elements(p_payload) e loop
    if not exists (select 1 from public.food f where f.id = (v_element ->> 'food_id')::uuid) then
      return 'source_disparue';
    end if;
    if exists (select 1 from public.household_unit_weight u
                where u.household_id = p_household and u.food_id = (v_element ->> 'food_id')::uuid
                  and u.unit_label = v_element ->> 'unit')
       or exists (select 1 from public.weighing w
                   where w.household_id = p_household and w.food_id = (v_element ->> 'food_id')::uuid
                     and w.unit_observed = v_element ->> 'unit') then
      return 'deja_reappris';
    end if;
  end loop;
  for v_element in select e.value from pg_catalog.jsonb_array_elements(p_payload) e loop
    insert into public.weighing
      (id, household_id, food_id, recipe_ingredient_id, cycle_id, qty_observed, unit_observed, grams, at)
    select w.id, p_household, w.food_id,
           (select ri.id from public.recipe_ingredient ri where ri.id = w.recipe_ingredient_id),
           (select c.id from public.cycle c where c.id = w.cycle_id and c.household_id = p_household),
           w.qty_observed, w.unit_observed, w.grams, w.at
    from pg_catalog.jsonb_populate_recordset(null::public.weighing, v_element -> 'weighings') w;
    -- Sans ligne : l'ancienne appli l'a supprimée pendant l'oubli ; les pesées suffisent.
    if pg_catalog.jsonb_typeof(v_element -> 'weight') = 'object' then
      insert into public.household_unit_weight
        (household_id, food_id, unit_label, grams, observations, seuil, actif, updated_at)
      select p_household, u.food_id, u.unit_label, u.grams, u.observations, u.seuil, u.actif, u.updated_at
      from pg_catalog.jsonb_populate_record(null::public.household_unit_weight, v_element -> 'weight') u
      on conflict (household_id, food_id, unit_label) do update set
        grams = excluded.grams, observations = excluded.observations, seuil = excluded.seuil, actif = excluded.actif;
    end if;
  end loop;
  return 'ok';
end $$;

-- ── 4. Les durées en cuisine (`step_duration`) : une seule chose ────────────────────────────────────────────
create function private.retenu_lit_step_duration(p_person uuid, p_household uuid, p_after text, p_limit integer)
returns table (id uuid, sort_key text, item jsonb)
language sql stable set search_path = '' as $$
  select l.id, l.id::text, pg_catalog.jsonb_build_object('observations', l.observations)
  from (
    select pg_catalog.md5('step_duration/' || p_household::text)::uuid as id, pg_catalog.count(*) as observations
    from public.duration_observation d
    where d.household_id = p_household
    having pg_catalog.count(*) > 0
  ) l
  where p_after is null or l.id::text > p_after
  limit p_limit
$$;

create function private.retenu_oublie_step_duration(p_person uuid, p_household uuid, p_item uuid)
returns jsonb
language plpgsql volatile set search_path = '' as $$
declare
  v_observations jsonb;
begin
  if p_item is not null and p_item <> pg_catalog.md5('step_duration/' || p_household::text)::uuid then
    return null;
  end if;
  with oubliees as (
    delete from public.duration_observation d where d.household_id = p_household returning d.*
  )
  select pg_catalog.jsonb_agg(pg_catalog.to_jsonb(o) order by o.id) into v_observations from oubliees o;
  if v_observations is null then
    return null;
  end if;
  return pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object('observations', v_observations));
end $$;

-- Un appareil retiré du catalogue depuis laisse l'observation sans appareil, comme sa clé étrangère.
create function private.retenu_restaure_step_duration(p_person uuid, p_household uuid, p_payload jsonb)
returns text
language plpgsql volatile set search_path = '' as $$
begin
  if exists (select 1 from public.duration_observation d where d.household_id = p_household) then
    return 'deja_reappris';
  end if;
  insert into public.duration_observation
    (id, household_id, verb, appliance_code, quantity_g, planned_min, actual_min, observed_at)
  select d.id, p_household, d.verb,
         (select c.code from public.appliance_catalog c where c.code = d.appliance_code),
         d.quantity_g, d.planned_min, d.actual_min, d.observed_at
  from pg_catalog.jsonb_array_elements(p_payload) e,
       pg_catalog.jsonb_populate_recordset(null::public.duration_observation, e.value -> 'observations') d;
  return 'ok';
end $$;

-- ── 5. L'ordre des rayons (`aisle_order`) : une chose par magasin ───────────────────────────────────────────
create function private.retenu_lit_aisle_order(p_person uuid, p_household uuid, p_after text, p_limit integer)
returns table (id uuid, sort_key text, item jsonb)
language sql stable set search_path = '' as $$
  select l.id, l.sort_key, l.item
  from (
    select s.id,
           pg_catalog.left(pg_catalog.lower(s.name), 120) || '/' || s.id::text as sort_key,
           pg_catalog.jsonb_build_object(
             'store_name', s.name,
             'aisles', pg_catalog.jsonb_agg(a.aisle order by a.position, a.aisle)) as item
    from public.store s
    join public.aisle_order a on a.store_id = s.id
    where s.household_id = p_household
    group by s.id, s.name
  ) l
  where p_after is null or l.sort_key > p_after
  order by l.sort_key
  limit p_limit
$$;

create function private.retenu_oublie_aisle_order(p_person uuid, p_household uuid, p_item uuid)
returns jsonb
language plpgsql volatile set search_path = '' as $$
declare
  v_payload jsonb;
begin
  with cibles as (
    select a.id from public.aisle_order a
    where a.household_id = p_household and (p_item is null or a.store_id = p_item)
    order by a.id
    for update
  ), oubliees as (
    delete from public.aisle_order a using cibles c where a.id = c.id returning a.*
  ), par_magasin as (
    select o.store_id, pg_catalog.jsonb_agg(pg_catalog.to_jsonb(o) order by o.id) as aisles
    from oubliees o
    group by o.store_id
  )
  select pg_catalog.jsonb_agg(
           pg_catalog.jsonb_build_object('store_id', m.store_id, 'aisles', m.aisles) order by m.store_id)
  into v_payload
  from par_magasin m;
  return v_payload;
end $$;

create function private.retenu_restaure_aisle_order(p_person uuid, p_household uuid, p_payload jsonb)
returns text
language plpgsql volatile set search_path = '' as $$
declare
  v_element jsonb;
begin
  for v_element in select e.value from pg_catalog.jsonb_array_elements(p_payload) e loop
    if not exists (select 1 from public.store s
                    where s.id = (v_element ->> 'store_id')::uuid and s.household_id = p_household) then
      return 'source_disparue';
    end if;
    if exists (select 1 from public.aisle_order a where a.store_id = (v_element ->> 'store_id')::uuid) then
      return 'deja_reappris';
    end if;
  end loop;
  -- L'ancienne appli apprend un rayon en cochant, sans le verrou du foyer : sa ligne peut naître après le test
  -- ci-dessus. Le sous-bloc défait alors toute la restauration.
  begin
    insert into public.aisle_order (id, household_id, store_id, aisle, position, updated_at)
    select a.id, p_household, a.store_id, a.aisle, a.position, a.updated_at
    from pg_catalog.jsonb_array_elements(p_payload) e,
         pg_catalog.jsonb_populate_recordset(null::public.aisle_order, e.value -> 'aisles') a;
  exception when unique_violation then
    return 'deja_reappris';
  end;
  return 'ok';
end $$;

-- ── 6. Les genres déclarés ──────────────────────────────────────────────────────────────────────────────────
-- Les rangs suivent le tableau de la spec (§ 7) ; 20, 30 et 50 attendent `ingredient_word`, `container_weight` et
-- `bank_label`.
select private.declare_un_genre_retenu('unit_weight', false, 10);
select private.declare_un_genre_retenu('step_duration', true, 40);
select private.declare_un_genre_retenu('aisle_order', true, 60);

-- ── 7. La purge ─────────────────────────────────────────────────────────────────────────────────────────────
-- Un instantané garde ce que le foyer a oublié : il ne vit que 15 s, la fenêtre d'annulation (10 s) et la marge d'un
-- appel lent.
create function private.purge_les_oublis_de(p_person uuid)
returns void
language sql volatile set search_path = '' as $$
  delete from private.retenu_oubli o
  where o.person_id = p_person and o.created_at < public.maintenant() - interval '15 seconds'
$$;

create function private.purge_retenu_oubli()
returns void
language sql volatile set search_path = '' as $$
  delete from private.retenu_oubli o where o.created_at < public.maintenant() - interval '15 seconds'
$$;

-- ── 8. Les fonctions publiques ──────────────────────────────────────────────────────────────────────────────
-- `{total, genres: [{genre, count, can_forget_all}]}`, les genres non vides dans l'ordre de la page ; null sans foyer.
create function public.retenu_resume()
returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
  v_household uuid;
  v_genre record;
  v_count bigint;
  v_total bigint := 0;
  v_genres jsonb := '[]'::jsonb;
begin
  perform private.purge_les_oublis_de(v_person);
  v_household := public.current_household();
  if v_household is null then
    return null;
  end if;
  for v_genre in select g.genre, g.can_forget_all from private.retenu_genre g order by g.rang loop
    execute pg_catalog.format('select pg_catalog.count(*) from private.%I($1, $2, null, null)',
                              'retenu_lit_' || v_genre.genre)
      into v_count using v_person, v_household;
    if v_count > 0 then
      v_genres := v_genres || pg_catalog.jsonb_build_object(
        'genre', v_genre.genre, 'count', v_count, 'can_forget_all', v_genre.can_forget_all);
      v_total := v_total + v_count;
    end if;
  end loop;
  return pg_catalog.jsonb_build_object('total', v_total, 'genres', v_genres);
end $$;

-- `etat` : `ok`, `aucun_foyer` ou `genre_inconnu` ; `suivant` : le curseur de la page d'après, null à la dernière.
create function public.retenu_page(p_genre text, p_after text, p_limit integer)
returns table (etat text, items jsonb, suivant text)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
  v_household uuid;
  v_items jsonb;
  v_suivant text;
begin
  if p_genre is null or p_limit is null or p_limit not between 1 and 100 then
    raise exception 'Un genre et une limite entre 1 et 100 sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  perform private.purge_les_oublis_de(v_person);
  v_household := public.current_household();
  if v_household is null then
    return query select 'aucun_foyer'::text, null::jsonb, null::text;
    return;
  end if;
  if not exists (select 1 from private.retenu_genre g where g.genre = p_genre) then
    return query select 'genre_inconnu'::text, null::jsonb, null::text;
    return;
  end if;
  -- Une ligne de plus que la page : elle dit s'il y a une suite.
  execute pg_catalog.format($q$
    with l as (
      select l.id, l.sort_key, l.item, pg_catalog.row_number() over (order by l.sort_key) as n
      from private.%I($1, $2, $3, $4 + 1) l
    )
    select coalesce(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('id', l.id) || l.item order by l.sort_key)
                      filter (where l.n <= $4), '[]'::jsonb),
           case when pg_catalog.count(*) > $4 then pg_catalog.max(l.sort_key) filter (where l.n <= $4) end
    from l
  $q$, 'retenu_lit_' || p_genre)
    into v_items, v_suivant using v_person, v_household, p_after, p_limit;
  return query select 'ok'::text, v_items, v_suivant;
end $$;

-- `etat` : `ok` (avec le nombre de choses oubliées et la fin de la fenêtre d'annulation), `aucun_foyer`,
-- `identifiant_pris`, `genre_inconnu`, `oubli_total_impossible` ou `element_introuvable` (absente, ou d'un autre foyer).
create function public.retenu_oublie(p_id uuid, p_genre text, p_item uuid, p_all boolean)
returns table (etat text, count integer, undo_until timestamptz)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
  v_household uuid;
  v_prior private.retenu_oubli;
  v_can_forget_all boolean;
  v_payload jsonb;
  v_created timestamptz;
begin
  if p_id is null or p_genre is null or p_all is null or (p_item is null) <> p_all then
    raise exception 'Un identifiant, un genre, et une chose ou « tout » sont obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  v_household := private.verrouille_mon_foyer();
  if v_household is null then
    return query select 'aucun_foyer'::text, null::integer, null::timestamptz;
    return;
  end if;
  perform private.verrouille_la_personne(v_person);
  perform private.purge_les_oublis_de(v_person);

  select * into v_prior from private.retenu_oubli o where o.id = p_id;
  if v_prior.id is not null then
    if v_prior.person_id = v_person and v_prior.household_id = v_household and v_prior.genre = p_genre
       and v_prior.item_id is not distinct from p_item then
      return query select 'ok'::text, pg_catalog.jsonb_array_length(v_prior.payload),
                          v_prior.created_at + interval '10 seconds';
    else
      return query select 'identifiant_pris'::text, null::integer, null::timestamptz;
    end if;
    return;
  end if;

  select g.can_forget_all into v_can_forget_all from private.retenu_genre g where g.genre = p_genre;
  if v_can_forget_all is null then
    return query select 'genre_inconnu'::text, null::integer, null::timestamptz;
    return;
  end if;
  if p_all and not v_can_forget_all then
    return query select 'oubli_total_impossible'::text, null::integer, null::timestamptz;
    return;
  end if;

  execute pg_catalog.format('select private.%I($1, $2, $3)', 'retenu_oublie_' || p_genre)
    into v_payload using v_person, v_household, p_item;
  if v_payload is null then
    if not p_all then
      return query select 'element_introuvable'::text, null::integer, null::timestamptz;
      return;
    end if;
    v_payload := '[]'::jsonb;
  end if;
  insert into private.retenu_oubli (id, person_id, household_id, genre, item_id, payload, created_at)
  values (p_id, v_person, v_household, p_genre, p_item, v_payload, public.maintenant())
  returning created_at into v_created;
  return query select 'ok'::text, pg_catalog.jsonb_array_length(v_payload), v_created + interval '10 seconds';
end $$;

-- `ok` (rejouée : `ok` encore), `aucun_foyer`, `oubli_introuvable` (absent, d'une autre personne ou d'un autre
-- foyer), `annulation_expiree`, `deja_reappris` ou `source_disparue`. L'oubli est lu avant la purge : à 11 s, il dit
-- `annulation_expiree`, pas `oubli_introuvable`.
create function public.retenu_annule_l_oubli(p_id uuid)
returns text
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
  v_household uuid;
  v_oubli private.retenu_oubli;
  v_etat text;
begin
  if p_id is null then
    raise exception 'L''identifiant de l''oubli est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  v_household := private.verrouille_mon_foyer();
  if v_household is null then
    return 'aucun_foyer';
  end if;
  perform private.verrouille_la_personne(v_person);

  select * into v_oubli from private.retenu_oubli o
  where o.id = p_id and o.person_id = v_person and o.household_id = v_household
  for update;
  v_etat := case
    when v_oubli.id is null then 'oubli_introuvable'
    when v_oubli.undone_at is not null then 'ok'
    when public.maintenant() > v_oubli.created_at + interval '10 seconds' then 'annulation_expiree'
  end;
  if v_etat is null then
    execute pg_catalog.format('select private.%I($1, $2, $3)', 'retenu_restaure_' || v_oubli.genre)
      into v_etat using v_person, v_household, v_oubli.payload;
    if v_etat = 'ok' then
      update private.retenu_oubli o set undone_at = public.maintenant() where o.id = p_id;
    end if;
  end if;
  perform private.purge_les_oublis_de(v_person);
  return v_etat;
end $$;

revoke all on function private.declare_un_genre_retenu(text, boolean, integer), private.contenants(),
  private.unite_est_un_contenant(text),
  private.retenu_lit_unit_weight(uuid, uuid, text, integer), private.retenu_oublie_unit_weight(uuid, uuid, uuid),
  private.retenu_restaure_unit_weight(uuid, uuid, jsonb),
  private.retenu_lit_step_duration(uuid, uuid, text, integer), private.retenu_oublie_step_duration(uuid, uuid, uuid),
  private.retenu_restaure_step_duration(uuid, uuid, jsonb),
  private.retenu_lit_aisle_order(uuid, uuid, text, integer), private.retenu_oublie_aisle_order(uuid, uuid, uuid),
  private.retenu_restaure_aisle_order(uuid, uuid, jsonb),
  private.purge_les_oublis_de(uuid), private.purge_retenu_oubli(),
  public.retenu_resume(), public.retenu_page(text, text, integer), public.retenu_oublie(uuid, text, uuid, boolean),
  public.retenu_annule_l_oubli(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.retenu_resume(), public.retenu_page(text, text, integer),
  public.retenu_oublie(uuid, text, uuid, boolean), public.retenu_annule_l_oubli(uuid) to authenticated;

-- ── 9. La purge quotidienne ─────────────────────────────────────────────────────────────────────────────────
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('retenu-purge', '17 3 * * *', 'select private.purge_retenu_oubli()')$q$;
    exception when others then
      raise warning 'LA PURGE DES OUBLIS N''EST PAS PLANIFIÉE : % (job « retenu-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DES OUBLIS N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > Extensions), '
      'puis : select cron.schedule(''retenu-purge'', ''17 3 * * *'', ''select private.purge_retenu_oubli()''). '
      'Chaque appel de la personne efface déjà ses propres instantanés.';
  end if;
end $$;
