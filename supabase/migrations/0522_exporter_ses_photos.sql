-- ═══════════════════════════════════════════════════════════════════════════
-- 0522 · TÉLÉCHARGER SES DONNÉES : SES PHOTOS (0.4ter F10b)
--
-- Les objets du stockage dont la personne est l'autrice entrent dans son export. Le stockage note l'autrice de
-- chaque objet dans `storage.objects.owner_id` (le `sub` du jeton qui l'a envoyé, l'identifiant de la personne) :
-- c'est la seule colonne qui la désigne, tous seaux confondus (un seul seau aujourd'hui, `photos-des-plats`, 0121).
--  - `mon_export_photos` : la section `photos`, clé `(created_at, id)` comme les sessions : seau, nom, taille et
--    type déclaré, jamais le fichier (il se lit à part, un par un).
--  - `mon_export_photos_index` : leur nombre, pour l'index.
--  - `mon_export_photo` : où lire UNE photo, si elle est à la personne. Seau, nom et autrice sont lus ensemble par
--    l'identifiant de l'objet : la photo d'une autre personne n'a pas de ligne, et l'API rend `404` sans rien demander
--    au stockage. L'API lit ensuite l'objet avec la clé secrète (`infra/stockage.py`), qui ouvre tous les seaux : ce
--    contrôle en base est le seul.
-- Mêmes gardes que 0253 : la personne du contexte, sous la connexion de l'API seule (`private.qui_exporte`).
--
-- DROITS : `authenticated` seul exécute ces fonctions, et seulement sous la connexion de l'API. Propriétaire
-- `postgres`, qui lit `storage.objects` en passant ses policies (elles ne regardent que le foyer du chemin).
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves, rien d'autre.
--
-- RETOUR ARRIÈRE : retirer d'abord la section `photos` et la route `GET /api/v1/me/export/photos/{id}`, puis :
--   drop function public.mon_export_photo(uuid);
--   drop function public.mon_export_photos_index();
--   drop function public.mon_export_photos(timestamptz, uuid, integer);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create function public.mon_export_photos(p_apres_cree timestamptz, p_apres_id uuid, p_limite integer)
returns table (created_at timestamptz, id uuid, item jsonb)
language sql
stable
security definer
set search_path = ''
as $$
  select o.created_at, o.id,
         pg_catalog.jsonb_build_object('id', o.id, 'bucket', o.bucket_id, 'name', o.name,
                                       'size', o.metadata -> 'size', 'content_type', o.metadata -> 'mimetype',
                                       'created_at', o.created_at)
    from storage.objects o
   where o.owner_id = private.qui_exporte()::text
     and (p_apres_cree is null or (o.created_at, o.id) > (p_apres_cree, p_apres_id))
   order by o.created_at, o.id
   limit private.limite_d_export(p_limite)
$$;

create function public.mon_export_photos_index()
returns table (photos bigint)
language sql
stable
security definer
set search_path = ''
as $$
  select pg_catalog.count(*) from storage.objects o where o.owner_id = private.qui_exporte()::text
$$;

create function public.mon_export_photo(p_id uuid)
returns table (bucket text, name text, content_type text)
language sql
stable
security definer
set search_path = ''
as $$
  select o.bucket_id, o.name, o.metadata ->> 'mimetype'
    from storage.objects o
   where o.id = p_id
     and o.owner_id = private.qui_exporte()::text
$$;

comment on function public.mon_export_photos(timestamptz, uuid, integer) is
  'Une page de ses photos (objets du stockage dont elle est l''autrice), après (created_at, id), sans le fichier. authenticated seul.';
comment on function public.mon_export_photos_index() is
  'Le nombre de ses photos, pour l''index de son export. authenticated seul.';
comment on function public.mon_export_photo(uuid) is
  'Le seau, le nom et le type déclaré d''une de ses photos ; aucune ligne pour celle d''une autre personne. authenticated seul.';

revoke all on function public.mon_export_photos(timestamptz, uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_photos_index()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_photo(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

grant execute on function public.mon_export_photos(timestamptz, uuid, integer) to authenticated;
grant execute on function public.mon_export_photos_index() to authenticated;
grant execute on function public.mon_export_photo(uuid) to authenticated;
