-- ═══════════════════════════════════════════════════════════════════════════
-- 0260 · LES RECETTES DU MONDE CUISINER : COLONNES ET VERSION DE LA FICHE (voie R, R2a ; spec Cuisiner § 4.4, § 4.5, § 7.2)
--
-- Colonnes neuves, toutes nulles ou à défaut : l'appli en ligne continue d'écrire sans les connaître. Sur les recettes déjà là,
-- elles restent nulles et le code les dérive à la lecture (`domain/recipes`) : `tg_class_b_guard` refuserait un rattrapage des
-- lignes sûres.
--   recipe_ingredient  `state` (l'état de la ligne), `container_g` (le poids d'un contenant écrit par la recette)
--   recipe_step        `scale_rule`, `chained`, `needs_check`, `time_origin` ; `food_id` et `cut` : ce que l'étape découpe,
--                      pour fusionner les mêmes gestes de deux recettes (nuls : pas de fusion)
--   recipe             `servings_origin` (parts écrites ou supposées), `version`
--
-- `recipe.version` sert l'`ETag` de la fiche et l'`If-Match` qui la corrige. Seuls les déclencheurs l'écrivent : 1 à la
-- création, un de plus à chaque modification de la recette, de ses lignes ou de l'ordre de ses étapes, quoi que le client
-- envoie. Une étape qui change la fait déjà avancer : `tg_recipe_agrege` (0023) met la recette à jour. Les déclencheurs des
-- lignes et des arcs sont `security definer`, comme `tg_recipe_agrege` : la version suit toute écriture que la RLS a laissée
-- passer sur une ligne, sans dépendre des politiques de `recipe`. Comme lui, ils verrouillent la recette APRÈS la ligne : deux
-- écritures concurrentes de la même recette, dont l'une touche plusieurs lignes en plusieurs instructions, peuvent
-- s'interbloquer (Postgres en annule une, 40P01). Une fonction qui écrit une recette et ses lignes verrouille donc la recette
-- d'abord : elle s'ordonne ainsi avec les autres fonctions.
--
-- RETOUR ARRIÈRE :
--   drop trigger recipe_step_dependency_version on public.recipe_step_dependency;
--   drop trigger recipe_ingredient_version on public.recipe_ingredient;
--   drop trigger recipe_version on public.recipe;
--   drop function private.tg_recette_version_par_ses_arcs(), private.tg_recette_version_par_ses_lignes(),
--     private.tg_recette_nouvelle_version();
--   alter table public.recipe drop column version, drop column servings_origin;
--   alter table public.recipe_step drop column cut, drop column food_id, drop column time_origin, drop column needs_check,
--     drop column chained, drop column scale_rule;
--   alter table public.recipe_ingredient drop column container_g, drop column state;
-- ═══════════════════════════════════════════════════════════════════════════

set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.recipe_ingredient
  add column state text
    check (state in ('recognized', 'to_confirm', 'how_much', 'seasoning', 'no_quantity', 'not_recognized')),
  add column container_g numeric check (container_g > 0);

alter table public.recipe_step
  add column scale_rule text check (scale_rule in ('linear', 'sqrt', 'fixed')),
  add column chained boolean not null default false,
  add column needs_check boolean not null default false,
  add column time_origin text check (time_origin in ('written', 'estimated', 'said', 'learned')),
  add column food_id uuid references public.food(id),
  add column cut text;

alter table public.recipe
  add column servings_origin text check (servings_origin in ('written', 'assumed')),
  add column version int not null default 1;

-- ── La version de la fiche ──────────────────────────────────────────────────
create function private.tg_recette_nouvelle_version()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.version := case tg_op when 'INSERT' then 1 else old.version + 1 end;
  return new;
end;
$$;
revoke all on function private.tg_recette_nouvelle_version()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger recipe_version before insert or update on public.recipe
  for each row execute function private.tg_recette_nouvelle_version();

create function private.tg_recette_version_par_ses_lignes()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  update public.recipe set version = version + 1 where id in (old.recipe_id, new.recipe_id);
  return null;
end;
$$;
revoke all on function private.tg_recette_version_par_ses_lignes()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger recipe_ingredient_version after insert or update or delete on public.recipe_ingredient
  for each row execute function private.tg_recette_version_par_ses_lignes();

-- Les deux étapes d'un arc sont de la même recette (`arc_meme_recette`, 0042) : l'étape d'arrivée la désigne.
create function private.tg_recette_version_par_ses_arcs()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  update public.recipe set version = version + 1
  where id in (select s.recipe_id from public.recipe_step s where s.id in (old.after_id, new.after_id));
  return null;
end;
$$;
revoke all on function private.tg_recette_version_par_ses_arcs()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger recipe_step_dependency_version after insert or update or delete on public.recipe_step_dependency
  for each row execute function private.tg_recette_version_par_ses_arcs();
