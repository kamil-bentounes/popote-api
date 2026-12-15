-- ═══════════════════════════════════════════════════════════════════════════
-- 0791 · LE MOT TEL QU'IL EST ÉCRIT (Foyer et réglages § 7, « Ce que j'ai retenu »)
--
-- `household_term_food` ne gardait le mot d'une recette que sous sa forme comparable (0266) : « Ce que j'ai retenu »
-- montrait « creme » là où le foyer avait écrit « Crème ». La table garde aussi le mot tel qu'il a été dit, blancs
-- resserrés (`word`) ; la clé reste `term`, sous laquelle le foyer le retrouve. Redire un mot remplace son écriture par la
-- dernière. Un mot appris avant cette migration n'a pas d'écriture : il se lit sous sa forme comparable, rien ne permet
-- de rendre ses accents.
--
-- `public.cuisiner_choisit_un_aliment` écrit `word` ; `private.retenu_lit_ingredient_word` le rend ; l'annulation d'un
-- oubli (`private.retenu_restaure_ingredient_word`) le remet. L'export du foyer (0266, `to_jsonb`) le prend de lui-même.
--
-- COMPATIBLE avec l'appli en ligne : une colonne nulle de plus, les mêmes signatures ; l'élément lu gagne la clé `word`,
-- qu'un modèle de réponse plus ancien ignore.
-- RETOUR ARRIÈRE : remettre les trois fonctions dans leur définition d'avant (0266 et 0752), puis
-- `alter table public.household_term_food drop column word;` (les écritures dites depuis partent avec).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.household_term_food
  add column word text check (char_length(word) <= 80 and public.nom_comparable(word) = term);

/* Le mot est rendu sous la forme rangée : c'est sous elle que le foyer le retrouvera. */
create or replace function public.cuisiner_choisit_un_aliment(p_term text, p_food uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_term constant text := public.nom_comparable(p_term);
  v_word constant text := pg_catalog.btrim(pg_catalog.regexp_replace(
    pg_catalog.translate(p_term, pg_catalog.chr(160), ' '), '\s+', ' ', 'g'));
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform 1 from public.food f where f.id = p_food for key share;
  if not found then
    return jsonb_build_object('status', 'aliment_introuvable');
  end if;
  begin
    insert into public.household_term_food (household_id, term, word, food_id, updated_at)
    values (v_household, v_term, v_word, p_food, public.maintenant())
    on conflict (household_id, term) do update
      set word = excluded.word, food_id = excluded.food_id, updated_at = excluded.updated_at;
  exception when check_violation or not_null_violation then
    return jsonb_build_object('status', 'parametre_invalide');
  end;
  return jsonb_build_object('status', 'ok', 'term', v_term);
end $$;

revoke all on function public.cuisiner_choisit_un_aliment(text, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_choisit_un_aliment(text, uuid) to authenticated;

create or replace function private.retenu_lit_ingredient_word(p_person uuid, p_household uuid, p_after text,
                                                              p_limit integer)
returns table (id uuid, sort_key text, item jsonb)
language sql stable set search_path = '' as $$
  select l.id, l.sort_key, l.item
  from (
    select k.id, pg_catalog.left(t.term, 100) || '/' || k.id::text as sort_key,
           pg_catalog.jsonb_build_object('term', t.term, 'word', coalesce(t.word, t.term), 'food_id', t.food_id,
                                         'food_name', f.name) as item
    from public.household_term_food t
    join public.food f on f.id = t.food_id
    cross join lateral (
      select pg_catalog.md5('ingredient_word/' || t.household_id::text || '/' || t.term)::uuid as id) k
    where t.household_id = p_household
  ) l
  where p_after is null or l.sort_key > p_after
  order by l.sort_key
  limit p_limit
$$;

-- Comme un poids dit : l'aliment gardé jusqu'à la fin, un mot redit entre-temps l'emporte.
create or replace function private.retenu_restaure_ingredient_word(p_person uuid, p_household uuid, p_payload jsonb)
returns text
language plpgsql volatile set search_path = '' as $$
declare
  v_row jsonb;
begin
  for v_row in select e.value from pg_catalog.jsonb_array_elements(p_payload) e loop
    perform 1 from public.food f where f.id = (v_row ->> 'food_id')::uuid for key share;
    if not found then
      return 'source_disparue';
    end if;
    if exists (select 1 from public.household_term_food t
                where t.household_id = p_household and t.term = v_row ->> 'term') then
      return 'deja_reappris';
    end if;
  end loop;
  begin
    insert into public.household_term_food (household_id, term, word, food_id, updated_at)
    select p_household, t.term, t.word, t.food_id, t.updated_at
    from pg_catalog.jsonb_populate_recordset(null::public.household_term_food, p_payload) t;
  exception when unique_violation then
    return 'deja_reappris';
  end;
  return 'ok';
end $$;

revoke all on function private.retenu_lit_ingredient_word(uuid, uuid, text, integer),
  private.retenu_restaure_ingredient_word(uuid, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
