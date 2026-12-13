-- ═══════════════════════════════════════════════════════════════════════════
-- L'IMAGE D'UNE RECETTE (voie Recettes R13a ; securite.md § 6.2)
--
-- `recipe.image_path` : le nom de l'objet de la photo. La nouvelle appli ne lit que lui, par le relais de
-- l'API (`GET /api/v1/images/{id}`) ; `image_url` reste l'adresse que l'ancienne appli charge, et toute
-- photo neuve remplit les deux jusqu'à la fermeture (§ 11). Deux formes :
--  · `<foyer>/<fichier>`, dans le seau public `photos-des-plats` (0121) : la photo du plat qu'un foyer a
--    prise, sur une recette à lui ;
--  · `catalogue/<fichier>`, dans le seau PRIVÉ `images-des-sites` : l'image d'un site, copiée une fois par
--    le relais et écrite par le rôle de service seul. Privé : elle n'est pas à nous, on ne la republie pas ;
--    aucune policy, seul le rôle de service (le relais) y lit et écrit.
--
-- Une valeur posée par un compte ferait servir à tous ceux qui voient la recette l'objet de son choix :
-- la garde ne laisse un foyer écrire que sous son dossier, sur une recette à lui, comme `tg_recipe_photo`
-- (0121) pour `image_url`. `is_service_role()` et pas `current_user` (0092).
--
-- Retour arrière :
--   delete from storage.buckets where id = 'images-des-sites';  (après avoir vidé le seau)
--   drop trigger recipe_image_path on public.recipe;
--   drop function public.tg_recipe_image_path();
--   alter table public.recipe drop column image_path;
-- ═══════════════════════════════════════════════════════════════════════════

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('images-des-sites', 'images-des-sites', false, 2097152, array['image/jpeg', 'image/png', 'image/webp'])
on conflict (id) do nothing;

alter table public.recipe
  add column image_path text
    constraint recipe_image_path_check
    check (image_path is null
           or (length(image_path) <= 200
               and image_path ~ '^(catalogue|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/[A-Za-z0-9_-][A-Za-z0-9._-]*$'
               and image_path not like '%..%'));

comment on column public.recipe.image_path is
  'La photo : <foyer>/<fichier> dans photos-des-plats (la photo du plat), ou catalogue/<fichier> dans '
  'images-des-sites (copiée d''un site par le relais). Lue par GET /api/v1/images/{id} ; gardée par '
  'tg_recipe_image_path.';

create function public.tg_recipe_image_path()
returns trigger language plpgsql set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
begin
  if public.is_service_role() then
    return new;
  end if;
  if (tg_op = 'INSERT' and new.image_path is null)
     or (tg_op = 'UPDATE' and new.image_path is not distinct from old.image_path) then
    return new;
  end if;
  -- Un foyer pose ou retire la photo d'une recette à lui, et seulement sous son dossier.
  if v_household is not null and new.owner_household_id is not distinct from v_household
     and (tg_op = 'INSERT' or old.owner_household_id is not distinct from v_household)
     and (new.image_path is null or starts_with(new.image_path, v_household::text || '/')) then
    return new;
  end if;
  raise exception 'la photo d''une recette est celle de son foyer'
    using errcode = 'check_violation';
end $$;

revoke all on function public.tg_recipe_image_path()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create trigger recipe_image_path before insert or update of image_path on public.recipe
  for each row execute function public.tg_recipe_image_path();
