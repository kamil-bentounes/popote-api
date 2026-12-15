-- ═══════════════════════════════════════════════════════════════════════════
-- 0832 · SUPPRIMER UNE RECETTE QU'UNE SESSION NOMMAIT SANS L'AVOIR CUISINÉE (spec Cuisiner § 7.2, K4)
--
-- 0333 gardait toute recette qu'une ligne de `cook_session_recipe` nommait, quel qu'en soit l'état : une session
-- annulée, ou un menu dont la recette avait été retirée avant de cuisiner, rendait `deja_cuisinee` et « Supprimer »
-- échouait sur une recette jamais cuisinée. `public.cuisiner_supprime_une_recette` distingue désormais :
--  - cuisinée (`deja_cuisinee`, inchangé) : une portion, un cycle de l'ancienne appli, ou une session lancée
--    (`started_at`) qui l'avait encore au menu au départ (`dropped_at` vide ou postérieur au départ : retirée en
--    cours de cuisine, par « Raté » par exemple) ;
--  - au menu (`au_menu`, neuf) : une session qui n'a pas commencé (`menu`, `shopping`, `ready`) l'a encore au menu.
--    Elle est gardée : la retirer du menu d'abord, et le refus le dit au lieu d'un faux « déjà cuisinée » ;
--  - sinon elle part. La ligne d'une session annulée, ou retirée avant le départ, reste : `cook_session_recipe` n'a
--    pas de clé étrangère et garde le titre (`title_copy`, A3). La remettre au menu relit la recette en
--    `for key share` (0335, 0401, 0720) : une recette supprimée y est introuvable ou rend le menu périmé.
-- L'ordre des refus et les verrous (le foyer, puis la ligne de la recette) sont ceux de 0333 ; une session qui la
-- retient en même temps attend la fin de la transaction (`for key share`), puis la trouve supprimée.
--
-- COMPATIBLE avec l'appli en ligne : même signature ; un statut de plus, que l'API en ligne rend en 500 jusqu'à la
-- version qui le traduit en 409 `recette_au_menu` (avant, ce cas rendait 409 `recette_deja_cuisinee`).
-- RETOUR ARRIÈRE : réappliquer le `create or replace` de 0333 (la fonction telle qu'elle y est écrite) ; les recettes
-- supprimées entre-temps ne reviennent pas, aucune session ne les cuisinait.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.cuisiner_supprime_une_recette(p_recipe uuid, p_version int) returns jsonb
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
  if exists (select 1
               from public.cook_session_recipe sr
               join public.cook_session s on s.id = sr.session_id
              where sr.recipe_id = p_recipe and s.started_at is not null
                and (sr.dropped_at is null or sr.dropped_at >= s.started_at))
     or exists (select 1 from public.portion p where p.recipe_id = p_recipe)
     or exists (select 1 from public.cycle_recipe c where c.recipe_id = p_recipe) then
    return jsonb_build_object('status', 'deja_cuisinee');
  end if;
  if exists (select 1
               from public.cook_session_recipe sr
               join public.cook_session s on s.id = sr.session_id
              where sr.recipe_id = p_recipe and sr.dropped_at is null
                and s.state in ('menu', 'shopping', 'ready')) then
    return jsonb_build_object('status', 'au_menu');
  end if;
  delete from public.recipe r where r.id = p_recipe;
  return jsonb_build_object('status', 'ok');
end $$;
revoke all on function public.cuisiner_supprime_une_recette(uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_supprime_une_recette(uuid, integer) to authenticated;
