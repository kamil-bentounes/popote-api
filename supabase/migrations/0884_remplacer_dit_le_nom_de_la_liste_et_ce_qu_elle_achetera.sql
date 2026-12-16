-- ═══════════════════════════════════════════════════════════════════════════
-- 0884 · « REMPLACER » DIT LE REMPLAÇANT SOUS SON NOM DE LISTE, ET CE QUE LA LISTE EN ACHÈTERA
--        (défaut de la passe 3, verif-monde-cuisine, « Courses › Pas trouvé › Remplacer » ; spec Cuisiner § 9.4)
--
-- « Pas d'oignons ? » › « Remplacer » proposait « Oignon, surgelé, cru, 2,25 » alors que la ligne en achetait 3, et
-- après « D'accord » la ligne s'appelait encore « Oignon » : rien ne disait plus qu'il s'agissait d'oignons surgelés.
-- 1. Le nom courant d'un aliment (`private.cuisiner_nom_d_un_aliment`, 0751 : le nom du référentiel jusqu'à sa
--    première virgule) garde aussi ce qui se dit en l'achetant et que la table des voisins échange à poids égal :
--    « surgelé » (et ses accords), « bio », « label rouge » (« Oignon, surgelé, cru » → « Oignon surgelé » ; « Poulet,
--    filet, sans peau, cru, bio » → « Poulet bio »). La ligne remplacée change donc de nom, comme le veut la spec. Le
--    frais et le surgelé d'un même aliment, sur la liste ensemble, s'y distinguent sans leur nom entier.
-- 2. `public.cuisiner_pas_trouve` (corps de 0700) nomme le remplaçant par ce nom courant, et dit sa quantité comme la
--    liste l'achètera : au-dessus, par 50 g, 10 cl ou une pièce (`private.cuisiner_liste`, 0372). La recette note
--    toujours le remplacement au gramme (`private.cuisiner_remplacement`, 0622, inchangé). « Popote propose »
--    (`cuisiner_retient_un_remplacant`, 0623) rend la réponse de cette fonction : il suit.
--
-- NUMÉRO : tranche 0880-0889.
-- DROITS : inchangés (`create or replace` garde ceux de 0751 et de 0700 : le nom à personne, le geste à
--   `authenticated`).
-- VERROUS : inchangés (ceux de 0700).
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes clés de ligne ; un nom de liste plus long pour un aliment
--   surgelé, bio ou label rouge, et une quantité proposée arrondie au-dessus.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_nom_d_un_aliment` de 0751 et `public.cuisiner_pas_trouve` de 0700
--   (`create or replace`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_nom_d_un_aliment(p_name text) returns text
language sql immutable parallel safe set search_path = '' as $$
  select coalesce(nullif(btrim(split_part(p_name, ',', 1)), ''), p_name)
         || coalesce((select string_agg(' ' || btrim(part.said), '' order by part.rank)
                        from unnest(string_to_array(p_name, ',')) with ordinality as part (said, rank)
                       where part.rank > 1 and btrim(part.said) ~* '^(surgel[ée]e?s?|bio|label rouge)$'), '')
$$;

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
             'food_id', r.food_id, 'name', private.cuisiner_nom_d_un_aliment(f.name),
             'aisle', coalesce(saved.aisle, private.cuisiner_rayon(f.name, f.ciqual_group, f.ciqual_subgroup)),
             'quantities', (select jsonb_agg(jsonb_build_object('amount', ceil(q.amount / step.size) * step.size,
                                                                'unit', q.unit)
                                             order by array_position(array['g', 'cl', 'piece'], q.unit))
                              from (select t.unit, sum(t.amount) as amount
                                      from private.cuisiner_remplacement(v_household, v_line.need_id, v_open,
                                                                         r.food_id) t
                                     group by t.unit) q
                              join (values ('g', 50), ('cl', 10), ('piece', 1)) as step (unit, size)
                                on step.unit = q.unit))
      into v_proposal
      from private.cuisiner_remplacants(v_household, v_line.need_id, v_open) r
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
                 from private.cuisiner_a_remplacer(v_household, v_line.need_id, v_open) t) n
        where not private.cuisiner_ingredient_mineur(n.recipe_id, n.from_food_id)) then
    return jsonb_build_object('status', 'remove_recipe', 'recipes', (
      select coalesce(jsonb_agg(jsonb_build_object('session_id', n.session_id, 'recipe_id', n.recipe_id,
                                                   'title', m.title_copy)
                                order by s.created_at, s.id, m.position), '[]')
        from (select distinct t.session_id, t.recipe_id
                from private.cuisiner_a_remplacer(v_household, v_line.need_id, v_open) t
               where not private.cuisiner_ingredient_mineur(t.recipe_id, t.from_food_id)) n
        join public.cook_session s on s.id = n.session_id
        join public.cook_session_recipe m on m.session_id = n.session_id and m.recipe_id = n.recipe_id));
  end if;

  v_waiting := array(select s.id from public.cook_session s where s.id = any(v_open) and s.state <> 'ready');
  insert into public.cook_need_override (session_id, food_id, mode)
  select s, v_line.need_id, 'without' from unnest(v_open) s
  on conflict (session_id, food_id) do update set mode = 'without';
  foreach v_session in array v_open loop
    perform private.cuisiner_menu_change(v_session);
  end loop;
  return jsonb_build_object('status', 'ok',
    'ready', to_jsonb(array(select s.id from public.cook_session s
                             where s.id = any(v_waiting) and s.state = 'ready' order by s.id)));
end $$;

