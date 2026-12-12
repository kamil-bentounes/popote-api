-- ═══════════════════════════════════════════════════════════════════════════
-- 0333 · SUPPRIMER UNE RECETTE DU FOYER (voie R, R4 ; spec Cuisiner § 7.2, K4)
--
-- `public.cuisiner_supprime_une_recette(p_recipe, p_version)` ne supprime qu'une recette DU FOYER que rien n'a
-- cuisinée : aucune session de cuisine (`cook_session_recipe`, sans clé étrangère, A3), aucune portion, aucun cycle
-- de l'ancienne appli (`cycle_recipe`, dont la clé `restrict` ferait sinon échouer la suppression) ne la nomme, quel
-- qu'en soit le foyer ou l'état. Sinon `deja_cuisinee` : « Plus jamais » la retire de la liste sans effacer ce qu'on
-- en a fait. Une recette du catalogue : `recette_du_catalogue` ; d'un autre foyer, même publique, ou inconnue :
-- `recette_introuvable`, le même statut (aucun oracle). Les ingrédients, les étapes, les préférences et le
-- remplacement d'une recette du catalogue partent avec elle (clés `on delete cascade`) : la recette du catalogue
-- remplacée revient dans la liste. Comme toute écriture d'une recette du foyer, elle porte la version lue
-- (`recipe.version`, l'`If-Match` de la fiche) : `version_perimee` et la version courante si la recette a changé
-- depuis, rien n'est supprimé.
--
-- Verrous : le foyer (comme `cuisiner_prefere_une_recette`), puis la ligne de la recette ; une portion ou un cycle
-- écrit en même temps attend la fin de la transaction, puis bute sur sa clé étrangère.
-- `cook_session_recipe` gagne un index par recette (table neuve, vide en ligne) ; `portion` et `cycle_recipe` n'en ont
-- pas, et leurs clés étrangères les parcourent déjà à chaque suppression d'une recette.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve que rien n'appelle encore, un index.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_supprime_une_recette(uuid, integer);`
-- `drop index public.cook_session_recipe_par_recette;`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create index cook_session_recipe_par_recette on public.cook_session_recipe (recipe_id);

create function public.cuisiner_supprime_une_recette(p_recipe uuid, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_owner uuid;
  v_version int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_recipe is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_household);
  select r.owner_household_id, r.version into v_owner, v_version
    from public.recipe r
   where r.id = p_recipe and (r.owner_household_id is null or r.owner_household_id = v_household)
     for update;
  if not found then
    return jsonb_build_object('status', 'recette_introuvable');
  end if;
  if v_owner is null then
    return jsonb_build_object('status', 'recette_du_catalogue');
  end if;
  if v_version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_version);
  end if;
  if exists (select 1 from public.cook_session_recipe s where s.recipe_id = p_recipe)
     or exists (select 1 from public.portion p where p.recipe_id = p_recipe)
     or exists (select 1 from public.cycle_recipe c where c.recipe_id = p_recipe) then
    return jsonb_build_object('status', 'deja_cuisinee');
  end if;
  delete from public.recipe r where r.id = p_recipe;
  return jsonb_build_object('status', 'ok');
end $$;
revoke all on function public.cuisiner_supprime_une_recette(uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_supprime_une_recette(uuid, integer) to authenticated;
