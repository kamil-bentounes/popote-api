-- ═══════════════════════════════════════════════════════════════════════════
-- 1320 · LE PLACARD SANS ALIMENT COUVRE LA LIGNE À CONFIRMER DU MÊME NOM (vérification du monde Cuisiner, tour 7 :
--        spec Cuisiner § 9.2, ce que le frigo couvre n'est pas à acheter)
--
-- « 300 g de riz arborio », que la reconnaissance ne sait pas nommer, s'achète sous sa ligne de recette (0700). Seul
-- ce que cette ligne avait fait entrer au placard la couvrait (1200) : 500 g de « Riz arborio » rangés au frigo à la
-- main, sans aliment, restaient invisibles, et la liste faisait racheter du riz. Désormais, un article sans aliment
-- dont le nom comparable est celui de la ligne (`private.cuisiner_nom_a_confirmer`) la couvre aussi :
-- 1. la liste le compte dans « Déjà chez toi », une seule fois : pour la ligne qui l'a fait entrer, sinon pour la
--    première ligne de ce nom (session la plus avancée, puis clé) ;
-- 2. « Je n'en ai plus » le sort du placard, comme l'article d'un aliment ;
-- 3. le rangement et l'arrêt le débitent (la carte du placard, côté API, le compte aussi).
-- Un article rangé sous un aliment ne couvre jamais une ligne à confirmer, même du même nom (0700).
--
-- NUMÉRO : tranche 1320-1329 (règle du superviseur du 18/12 : au-dessus de la plus haute sur main et dans les PR
--   ouvertes). `private.cuisiner_liste` a été retouchée en dernier par 1251, `cuisiner_sort_du_placard` par 1251,
--   `private.cuisiner_debite_le_placard` par 1200.
-- DROITS : `private.cuisiner_nom_a_confirmer` est exécutable par `authenticated` seul (la carte du placard la lit sous
--   la personne, et sous sa RLS : elle ne nomme qu'une ligne d'une recette que la personne voit) ;
--   `private.cuisiner_nom_d_une_ligne`, qu'elle appelle, l'est donc aussi (immuable, elle ne lit aucune table). Le
--   reste est inchangé (`create or replace` et la réécriture les gardent).
-- VERROUS : aucun sur les tables ; « Je n'en ai plus » et le débit verrouillent aussi les articles du même nom
--   qu'ils retirent, comme les autres.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures et même forme de réponse ; l'API d'avant ne montre pas sur la
--   carte du placard l'article du même nom, que le débit retire alors au rangement sans qu'elle l'ait demandé.
-- RETOUR ARRIÈRE : rejouer chaque `pg_temp.reecrit` en échangeant ses deux passages, puis
--   `revoke execute on function private.cuisiner_nom_d_une_ligne(text, boolean) from authenticated` et
--   `drop function private.cuisiner_nom_a_confirmer(uuid)`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1272).
create or replace function pg_temp.reecrit(p_function regprocedure, p_replacements text[][]) returns void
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

-- ── 1. Le nom sous lequel le placard tient une ligne à confirmer ────────────
create function private.cuisiner_nom_a_confirmer(p_ingredient uuid) returns text
language sql stable set search_path = '' as $$
  select public.nom_comparable(private.cuisiner_nom_d_une_ligne(i.raw_text, false))
    from public.recipe_ingredient i
   where i.id = p_ingredient
$$;
comment on function private.cuisiner_nom_a_confirmer(uuid) is
  'Le nom comparable de la ligne de recette p_ingredient, sans sa mesure : un article du placard sans aliment qui le porte tient cette ligne à confirmer. Nul sans telle ligne. Interne.';
revoke all on function private.cuisiner_nom_a_confirmer(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.cuisiner_nom_a_confirmer(uuid) to authenticated;
grant execute on function private.cuisiner_nom_d_une_ligne(text, boolean) to authenticated;

-- ── 2. La liste ─────────────────────────────────────────────────────────────
select pg_temp.reecrit('private.cuisiner_liste(uuid)', array[
  [$p$           end as label,
           b.amount, b.unit, b.recipe_ids$p$,
   $p$           end as label,
           private.cuisiner_nom_a_confirmer(doubtful.id) as doubtful_name,
           b.amount, b.unit, b.recipe_ids$p$],
  [$p$             -- Sans aliment, seul ce qu'une ligne à confirmer a fait entrer au placard la couvre.
             (select coalesce(jsonb_agg(jsonb_build_object('key', coalesce('food:' || private.cuisiner_aliment_tenu(
                                                                    i.food_id, array(select f.food_id from food f)),
                                                                  i.shopping_line_id),$p$,
   $p$             -- Sans aliment, un article couvre la ligne à confirmer qui l'a fait entrer, sinon la première de
             -- son nom : une seule, pour qu'il ne compte pas deux fois.
             (select coalesce(jsonb_agg(jsonb_build_object('key', coalesce('food:' || private.cuisiner_aliment_tenu(
                                                                    i.food_id, array(select f.food_id from food f)),
                                                                  doubtful.line_key),$p$],
  [$p$                left join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m on true
                left join weight w on w.food_id = i.food_id
               where i.household_id = p_household
                 and (private.cuisiner_aliment_tenu(i.food_id, array(select f.food_id from food f)) is not null
                      or (i.food_id is null
                          and i.shopping_line_id in (select n.line_key from need n where n.food_id is null)))),$p$,
   $p$                left join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m on true
                left join weight w on w.food_id = i.food_id
                left join lateral (
                  select n.line_key
                    from need n
                   where i.food_id is null and n.food_id is null
                     and (n.line_key = i.shopping_line_id or n.doubtful_name = public.nom_comparable(i.label))
                   order by n.line_key = i.shopping_line_id desc, n.rank, n.line_key
                   limit 1) doubtful on true
               where i.household_id = p_household
                 and (private.cuisiner_aliment_tenu(i.food_id, array(select f.food_id from food f)) is not null
                      or doubtful.line_key is not null)),$p$]]);

-- ── 3. « Je n'en ai plus » ──────────────────────────────────────────────────
select pg_temp.reecrit('public.cuisiner_sort_du_placard(text, integer)', array[
  [$p$                     and private.cuisiner_aliment_tenu(i.food_id, v_listed) = v_line.food_id$p$,
   $p$                     and (private.cuisiner_aliment_tenu(i.food_id, v_listed) = v_line.food_id
                          or i.food_id is null
                             and p_line = private.cuisiner_cle_a_confirmer(v_line.need_id)
                             and (i.shopping_line_id = p_line
                                  or public.nom_comparable(i.label)
                                     = private.cuisiner_nom_a_confirmer(v_line.need_id)))$p$]]);

-- ── 4. Le débit du rangement et de l'arrêt ──────────────────────────────────
select pg_temp.reecrit('private.cuisiner_debite_le_placard(uuid, uuid, jsonb)', array[
  [$p$    -- Une ligne à confirmer n'a pas d'aliment : le placard n'en tient que ce que sa ligne de la liste a fait entrer.$p$,
   $p$    -- Une ligne à confirmer n'a pas d'aliment : le placard en tient ce que sa ligne de la liste a fait entrer, et
    -- les articles sans aliment de son nom.$p$],
  [$p$                                and s.shopping_line_id = private.cuisiner_cle_a_confirmer(v_debit.ingredient_id))$p$,
   $p$                                and (s.shopping_line_id = private.cuisiner_cle_a_confirmer(v_debit.ingredient_id)
                                     or public.nom_comparable(s.label)
                                        = private.cuisiner_nom_a_confirmer(v_debit.ingredient_id)))$p$]]);
