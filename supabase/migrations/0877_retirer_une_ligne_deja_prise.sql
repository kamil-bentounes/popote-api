-- ═══════════════════════════════════════════════════════════════════════════
-- 0877 · RETIRER UNE LIGNE DÉJÀ PRISE NE DEMANDE PAS D'ENLEVER LA RECETTE
--        (spec Cuisiner § 9.3 ; vu à la vérification finale, verif-banc)
--
-- Sam a pris les oignons (« 2 pris ») puis retire la ligne : `public.cuisiner_retire_une_ligne` (0700) rendait
-- `remove_recipe` dès qu'une recette demandait l'aliment, et l'écran posait « Sans oignons, pas de soupe. Je les
-- enlève du menu ? ». « Non, j'en ai » était ensuite refusé (`ligne_changee`, `public.cuisiner_en_ai` de 0780 ne
-- prend qu'une ligne à acheter), à chaque essai. Or une ligne prise en entier (`checked`) ne manque à aucune
-- recette : ce qu'elle a fait entrer au placard la couvre. Elle se retire donc comme un article ajouté à la main,
-- sans question : sa coche part, l'article reste au placard, délié de la ligne, et la liste le montre dans « Déjà
-- chez toi ». Une ligne prise en partie (`partly`) manque encore : la question reste.
--
-- NUMÉRO : tranche 0870-0879 ; après 0700 (le corps repris, une condition en plus).
-- DROITS : `authenticated` seul, redit ici.
-- VERROUS : inchangés (0377) : la ligne du foyer, puis le placard qu'elle a rempli.
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes statuts ; l'écran rend déjà la liste d'un retrait `ok`.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_retire_une_ligne` de 0700 (`create or replace`, avec son `revoke` et
--   son `grant`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.cuisiner_retire_une_ligne(p_line text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;
  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', 'already_done');
  end if;
  if v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;

  -- Prise en entier, la ligne ne manque plus à aucune recette : ce qu'elle a fait entrer au placard la couvre.
  if jsonb_array_length(v_line.needs) > 0 and v_line.state <> 'checked' then
    return jsonb_build_object('status', 'remove_recipe', 'recipes', (
      select coalesce(jsonb_agg(jsonb_build_object('session_id', n.session_id, 'recipe_id', n.recipe_id,
                                                   'title', r.title_copy)
                                order by n.rank, r.position), '[]')
        from (select distinct b.session_id, b.rank, x.recipe_id
                from private.cuisiner_besoins(v_household) b
               cross join unnest(b.recipe_ids) x (recipe_id)
               where b.food_id = v_line.need_id) n
        join public.cook_session_recipe r on r.session_id = n.session_id and r.recipe_id = n.recipe_id));
  end if;

  -- Une ligne à confirmer se supprime comme celle d'un aliment : marquée retirée, elle ne pourrait plus se cocher.
  if p_line like 'label:%' and p_line not like 'label:a-confirmer--%' then
    update public.shopping_line l set removed_at = public.maintenant(), recurring = false, recurring_since = null
     where l.household_id = v_household and l.line_key = p_line;
  else
    perform 1 from public.stock_item i
     where i.household_id = v_household and i.shopping_line_id = p_line
     order by i.id
       for update;
    update public.stock_item i set shopping_line_id = null
     where i.household_id = v_household and i.shopping_line_id = p_line;
    delete from public.shopping_line l where l.household_id = v_household and l.line_key = p_line;
  end if;
  return jsonb_build_object('status', 'ok');
end $$;

revoke all on function public.cuisiner_retire_une_ligne(text, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_retire_une_ligne(text, int) to authenticated;
