-- ═══════════════════════════════════════════════════════════════════════════
-- 0376 · AJOUTER UN ARTICLE, CHANGER SON RAYON (plan Cuisiner, voie courses, C4a ; spec § 9.3 ; K17 § 9)
--
-- `public.cuisiner_ajoute_un_article(geste, nom, quantité)` : « Ajouter un article », et la fonction du bloc `item`
-- de Popote (« Ajoute du sopalin »).
--  - L'article devient une ligne détachée `label:<clé>`, dans son rayon deviné : un nom courant (« sopalin ») prend
--    son nom de liste (« Essuie-tout ») ; un article du catalogue des suggestions (`suggested_item`) prend son nom
--    et son rayon ; sinon, un aliment du même nom donne le sien ; sinon « Autre ». La clé est le nom de liste, sans
--    accent ni ponctuation : « Essuie tout », « essuie-tout » et « sopalin » font une seule ligne.
--  - Le nom est gardé tel qu'il est dit, espaces resserrés : un nom n'est jamais lu comme une consigne.
--  - Sans quantité dite, la ligne n'en porte pas ; une quantité dite est bornée comme une quantité prise (0374).
--  - `p_op` est l'identifiant du geste, rangé sur la ligne (comme en 0335) : rejoué, il rend `replay` sans rien
--    écrire. Un article déjà à acheter rend `already_done` ; un article pris ou retiré revient à acheter, avec la
--    quantité de cette demande, et ce qu'il avait mis au placard y reste, délié de la ligne.
-- `public.cuisiner_change_le_rayon(ligne, rayon, version)` : le rayon deviné se change en touchant la ligne ; une
--   ligne d'une recette jamais écrite naît pour garder son rayon. Le même rayon rend `already_done`.
--
-- Écarts au plan (issue #593) : le rayon se devine en base, pas dans `domain/rayons.py` : le bloc de Popote appelle
-- la fonction sans passer par l'API ; « ajouté par Léa » n'est pas gardé (la lecture du plan ne le rend pas) ; le
-- rayon se change par `PUT …/aisle` (un état, comme cocher), pas par `PATCH`.
--
-- VERROUS (A4) : la ligne, puis ses `stock_item` par identifiant. Aucune session : ni l'ajout ni le rayon ne
-- changent ce qu'une session demande. Pas de verrou du foyer : la clé primaire départage deux créations, la
-- seconde attend la première et la relit.
-- L'index de `food` se construit sous un verrou qui suspend un instant les écritures du référentiel (3 600 lignes).
-- COMPATIBLE avec l'appli en ligne : une colonne nulle que l'ancienne appli ne lit pas, un index, des fonctions
-- neuves.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_ajoute_un_article(uuid, text, jsonb),
--   public.cuisiner_change_le_rayon(text, text, int), private.cuisiner_devine_l_article(text),
--   private.cuisiner_cle_d_un_libelle(text); drop index public.food_par_nom_comparable;
--   alter table public.shopping_line drop column operation_id;`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.shopping_line add column operation_id uuid;
create index food_par_nom_comparable on public.food (public.nom_comparable(name) text_pattern_ops);

-- `label:` et le nom sans accent, chaque suite d'autres signes devenue un tiret ; un nom sans lettre ni chiffre
-- (« 🧻 ») prend une empreinte.
create function private.cuisiner_cle_d_un_libelle(p_label text) returns text
language sql immutable set search_path = '' as $$
  select 'label:' || coalesce(
    nullif(btrim(left(btrim(regexp_replace(translate(replace(replace(public.nom_comparable(p_label), 'œ', 'oe'),
                                                                 'æ', 'ae'), 'ß', 's'),
                                           '[^a-z0-9]+', '-', 'g'), '-'), 80), '-'), ''),
    'x-' || left(md5(public.nom_comparable(p_label)), 16))
$$;

-- Le nom de liste et le rayon d'un article dit. Le pluriel se cherche aussi au singulier (« Zorbaflettes »).
create function private.cuisiner_devine_l_article(p_name text, out label text, out aisle text)
language sql stable set search_path = '' as $$
  with asked as (
    select coalesce(alias.label, p_name) as name
      from (select public.nom_comparable(p_name) as said) s
      left join (values ('sopalin', 'Essuie-tout'), ('kleenex', 'Mouchoirs'), ('pq', 'Papier toilette'),
                        ('papier wc', 'Papier toilette')) as alias (said, label) on alias.said = s.said
  ),
  form as (
    select f.form
      from asked a
     cross join lateral (select public.nom_comparable(a.name) as said) s
     cross join lateral (values (s.said),
                                (case when char_length(s.said) > 3 then regexp_replace(s.said, '[sx]$', '') end))
                        as f (form)
     where f.form is not null
  ),
  suggested as (
    select s.label, s.category
      from public.suggested_item s
     where public.nom_comparable(s.label) in (select f.form from form f)
     order by s.position, s.category
     limit 1
  ),
  -- Les aliments du même nom, ou qu'il commence (« Riz blanc, cru »). L'intervalle [forme, forme-) se lit dans
  -- l'index : il tient la forme seule ou suivie d'une espace, d'une virgule ou d'une parenthèse, pas d'une lettre
  -- (« Rizotto ») ni d'un trait d'union.
  food as (
    select private.cuisiner_rayon(f.name, f.ciqual_group, f.ciqual_subgroup) as aisle,
           public.nom_comparable(f.name) = x.form as exact
      from form x
      join public.food f on public.nom_comparable(f.name) ~>=~ x.form
                        and public.nom_comparable(f.name) ~<~ (x.form || '-')
  ),
  -- Un aliment du nom exact l'emporte ; sinon le rayon du plus grand nombre (« Riz cantonais » ne fait pas le riz).
  food_aisle as (
    select f.aisle from food f group by f.aisle order by bool_or(f.exact) desc, count(*) desc, f.aisle limit 1
  )
  select coalesce(s.label, a.name),
         case when s.category in ('Entretien', 'Maison') then 'cleaning'
              when s.category = 'Hygiène' then 'hygiene'
              else coalesce(f.aisle, case s.category when 'Boissons' then 'drinks'
                                                     when 'Frais du quotidien' then 'chilled'
                                                     when 'Épicerie' then 'dry_savory' end, 'other')
         end
    from asked a
    left join suggested s on true
    left join food_aisle f on true
$$;

create function public.cuisiner_ajoute_un_article(p_op uuid, p_label text, p_quantity jsonb) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_name constant text := btrim(regexp_replace(p_label, '\s+', ' ', 'g'));
  v_quantity jsonb := nullif(p_quantity, 'null');
  v_article record;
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

  select * into v_article from private.cuisiner_devine_l_article(v_name);
  v_key := private.cuisiner_cle_d_un_libelle(v_article.label);
  -- Une création concurrente de la même ligne : l'insertion attend la sienne, puis la ligne se relit verrouillée.
  loop
    insert into public.shopping_line (household_id, line_key, label, aisle, detached, detached_amount, detached_unit,
                                      operation_id)
    values (v_household, v_key, v_article.label, v_article.aisle, true, (v_quantity ->> 'amount')::numeric,
            v_quantity ->> 'unit', p_op)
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
         checked_by = null, checked_at = null, resume_later = false, removed_at = null, operation_id = p_op
   where l.household_id = v_household and l.line_key = v_key
  returning l.version into v_version;
  return jsonb_build_object('status', 'ok', 'line_key', v_key, 'version', v_version);
end $$;

create function public.cuisiner_change_le_rayon(p_line text, p_aisle text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_version int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_version is null or p_version < 0
     or coalesce(p_aisle, '') not in ('produce', 'butcher_fish', 'chilled', 'frozen', 'dry_savory', 'dry_sweet',
                                      'drinks', 'cleaning', 'hygiene', 'other') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;
  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  if v_line.aisle = p_aisle then
    return jsonb_build_object('status', 'already_done', 'version', v_line.version);
  end if;
  if v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;

  if v_line.version = 0 then
    insert into public.shopping_line (household_id, line_key, food_id, label, aisle)
    values (v_household, p_line, v_line.food_id, left(v_line.label, 80), p_aisle)
    on conflict (household_id, line_key) do nothing
    returning version into v_version;
    if v_version is null then
      return jsonb_build_object('status', 'ligne_changee');
    end if;
  else
    update public.shopping_line l set aisle = p_aisle
     where l.household_id = v_household and l.line_key = p_line
    returning l.version into v_version;
  end if;
  return jsonb_build_object('status', 'ok', 'version', v_version);
end $$;

revoke all on function private.cuisiner_cle_d_un_libelle(text), private.cuisiner_devine_l_article(text),
  public.cuisiner_ajoute_un_article(uuid, text, jsonb), public.cuisiner_change_le_rayon(text, text, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_ajoute_un_article(uuid, text, jsonb),
  public.cuisiner_change_le_rayon(text, text, int) to authenticated;
