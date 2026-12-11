-- ═══════════════════════════════════════════════════════════════════════════
-- 0183 · `authenticated` ET `anon` N'ONT PLUS `trigger`, `truncate` NI `references` SUR AUCUNE TABLE DE `public`
--
-- Pourquoi : Supabase accorde par défaut `arwdDxtm` aux rôles de l'API sur toute table de `public`. Le droit `trigger`
-- laisse un membre connecté créer un déclencheur sur une table qu'il peut modifier : le code du déclencheur s'exécute avec
-- les droits de celui qui écrit, et, quand l'écriture passe par une fonction `security definer`, avec ceux du propriétaire.
-- Trouvé en revue de 0.4ter F2 sur `user_profile` : un membre aurait contourné la garde du rôle du foyer. `truncate` vide
-- une table sans passer par la RLS ; `references` crée des clés étrangères qui bloquent la suppression d'une ligne.
-- Aucune route ni aucune fonction de l'appli n'en a besoin (l'appli en ligne non plus : `select`, `insert`, `update`,
-- `delete` seulement).
--
-- Les privilèges par défaut du propriétaire des migrations (`postgres`) sont retirés aussi : une table créée plus tard naît
-- sans ces trois droits. Les objets de `public` qui n'appartiennent pas à `postgres` (créés par `supabase_admin`, par
-- exemple depuis le tableau de bord) ne peuvent pas être corrigés d'ici : la migration échoue si l'un d'eux porte encore un
-- de ces droits, plutôt que de passer en silence.
--
-- Hors périmètre, dits ici : les schémas gérés par Supabase (`storage`, `supabase_functions`), dont les propriétaires ne sont
-- pas `postgres` ; `service_role` (rôle serveur, volontairement complet) ; `maintain` (PostgreSQL 17 : `vacuum`, `analyze`,
-- `lock table`), que ces rôles ont déjà par `update` pour le dernier et dont l'appli ne se sert pas.
--
-- COMPATIBLE avec l'appli en ligne : aucun droit utile retiré. RETOUR ARRIÈRE :
--   grant trigger, truncate, references on all tables in schema public to anon, authenticated;
--   alter default privileges for role postgres in schema public grant trigger, truncate, references on tables
--     to anon, authenticated;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

revoke trigger, truncate, references on all tables in schema public from anon, authenticated;

alter default privileges for role postgres in schema public
  revoke trigger, truncate, references on tables from anon, authenticated;

do $$
declare
  fautive text;
begin
  select string_agg(c.oid::regclass::text || ' (' || r.rolname || ')', ', ' order by c.relname, r.rolname)
    into fautive
    from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    cross join (values ('anon'), ('authenticated')) as r (rolname)
   where n.nspname = 'public' and c.relkind in ('r', 'p', 'v', 'm', 'f')
     and (has_table_privilege(r.rolname, c.oid, 'trigger')
          or has_table_privilege(r.rolname, c.oid, 'truncate')
          or has_table_privilege(r.rolname, c.oid, 'references'));
  if fautive is not null then
    raise exception 'trigger, truncate ou references encore accordé sur : %', fautive using errcode = '42501';
  end if;
end
$$;
