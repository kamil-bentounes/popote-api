-- ═══════════════════════════════════════════════════════════════════════════
-- 0318 · L'EFFACEMENT ET LA PURGE DE L'ASSISTANT (plan socle 0.5 IA, I2b)
--
-- Les fils, leurs tours et leurs blocs suivent le profil en cascade (0317) ; leurs points de contrôle, eux, ne
-- sont reliés à rien (`thread_id` = `<fil>.<génération>`) et contiennent le texte de la personne.
--
-- 1. `private.efface_l_ia_de(personne)` : le répartiteur du plan, qui appelle l'effacement de chaque objet de
--    l'assistant (quota 0310, traces 0311, cache 0314, fils et points de contrôle ici). Une migration qui ajoute
--    une table de personne y ajoute sa ligne (`create or replace`). Un déclencheur `before delete` sur
--    `user_profile` l'appelle : quitter le foyer, en être retirée, supprimer son compte (tous par
--    `private.sort_du_foyer`) et la suppression directe du compte Auth (cascade) effacent la même chose, sans
--    recopier `sort_du_foyer`. Il passe après `user_profile_avant_suppression` (0182, ordre alphabétique), qui
--    prend le foyer puis la personne, et avant la cascade.
-- 2. `ia_effacement` : le journal des fils effacés, leur seul identifiant, 35 jours (la durée des sauvegardes
--    et un peu plus). Après une restauration, `private.ia_reefface()` les efface de nouveau, points de
--    contrôle compris. Aucun droit, RLS forcée.
-- 3. `private.ia_purge()`, chaque nuit à 03:41 UTC, 200 lignes au plus par objet et par passage, en sautant ce
--    qui est tenu : les fils échus et leurs points de contrôle ; les points de contrôle orphelins (fil effacé
--    pendant qu'un tour écrivait encore, ou `thread_id` qui n'est pas d'un fil) ; les blocs 7 jours après leur
--    échéance (le temps de rejouer une validation) ; le message d'un tour à 2 jours (la réponse reste avec le
--    fil) ; le journal à 35 jours. Une échéance n'est pas un effacement demandé : elle n'est pas journalisée.
--
-- Les points de contrôle d'un fil se trouvent par leurs `thread_id` exacts (`<fil>.0` à `<fil>.<génération>`),
-- par l'index de `thread_id` : un tour n'écrit jamais au-delà de la génération du fil.
--
-- Ordre des verrous : le foyer, la personne (pris avant), puis les fils et leurs lignes. Un tour ouvert par la
-- personne au même instant attend le départ, ou finit avant. La purge ne prend que ce qui est libre
-- (`skip locked`) et n'attend personne. Les orphelins se cherchent par un parcours des trois tables, une fois
-- par nuit.
--
-- COMPATIBLE avec l'appli en ligne : table, fonctions et déclencheur neufs ; le déclencheur n'efface que des
-- objets de l'assistant, que rien n'écrit encore.
--
-- Retour arrière :
--   select cron.unschedule('ia-purge');   -- si pg_cron est là
--   drop trigger user_profile_efface_l_ia on public.user_profile;
--   drop function private.efface_l_ia_du_profil(), private.efface_l_ia_de(uuid), private.ia_reefface(),
--     private.ia_purge(), private.ia_efface_les_fils(uuid[]);
--   drop table public.ia_effacement;
--   drop index public.ia_fil_echeance, public.ia_bloc_purge, public.ia_tour_texte;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create table public.ia_effacement (
  fil_id    uuid primary key,
  efface_le timestamptz not null
);
create index ia_effacement_date on public.ia_effacement (efface_le);
alter table public.ia_effacement enable row level security;
alter table public.ia_effacement force row level security;
revoke all on table public.ia_effacement
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create index ia_fil_echeance on public.ia_fil (expire_a);
create index ia_bloc_purge on public.ia_bloc (expire_a);
create index ia_tour_texte on public.ia_tour (cree_le) where texte is not null;

-- Efface ces fils, leurs tours et leurs blocs (cascade) et leurs points de contrôle de toutes les générations.
create function private.ia_efface_les_fils(p_fils uuid[])
returns void language plpgsql volatile security definer set search_path = '' as $$
declare
  v_threads text[];
begin
  select coalesce(pg_catalog.array_agg(f.id::text || '.' || g.n), '{}') into v_threads
    from public.ia_fil f cross join lateral pg_catalog.generate_series(0, f.generation) g (n)
   where f.id = any (p_fils);
  delete from public.checkpoint_writes where thread_id = any (v_threads);
  delete from public.checkpoint_blobs where thread_id = any (v_threads);
  delete from public.checkpoints where thread_id = any (v_threads);
  delete from public.ia_fil where id = any (p_fils);
end $$;

create function private.efface_l_ia_de(p_person uuid)
returns void language plpgsql volatile security definer set search_path = '' as $$
declare
  v_fils uuid[];
begin
  perform private.efface_ia_quota(p_person);
  perform private.efface_ia_appel(p_person);
  perform private.efface_ia_cache(p_person);

  select coalesce(pg_catalog.array_agg(f.id), '{}') into v_fils
    from (select id from public.ia_fil where person_id = p_person order by id for update) f;
  insert into public.ia_effacement (fil_id, efface_le)
  select fil, public.maintenant() from pg_catalog.unnest(v_fils) fil
  on conflict (fil_id) do update set efface_le = excluded.efface_le;
  perform private.ia_efface_les_fils(v_fils);
end $$;

create function private.efface_l_ia_du_profil()
returns trigger language plpgsql security definer set search_path = '' as $$
begin
  perform private.efface_l_ia_de(old.id);
  return old;
end $$;

create trigger user_profile_efface_l_ia before delete on public.user_profile
  for each row execute function private.efface_l_ia_du_profil();

-- Après une restauration : les fils du journal, revenus avec la sauvegarde, sont effacés de nouveau.
create function private.ia_reefface()
returns integer language plpgsql volatile security definer set search_path = '' as $$
declare
  v_fils uuid[];
begin
  select coalesce(pg_catalog.array_agg(f.id), '{}') into v_fils
    from (select f.id from public.ia_fil f join public.ia_effacement e on e.fil_id = f.id
           order by f.id for update of f) f;
  perform private.ia_efface_les_fils(v_fils);
  return pg_catalog.cardinality(v_fils);
end $$;

create function private.ia_purge()
returns void language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_fils uuid[];
  v_orphelins text[];
begin
  select coalesce(pg_catalog.array_agg(e.id), '{}') into v_fils
    from (select f.id from public.ia_fil f where f.expire_a <= v_maintenant
           order by f.expire_a limit 200 for update skip locked) e;
  perform private.ia_efface_les_fils(v_fils);

  -- Un `thread_id` qui n'a pas la forme `<uuid>.<n>` n'est d'aucun fil : le `case` évite de convertir.
  select coalesce(pg_catalog.array_agg(o.thread_id), '{}') into v_orphelins
    from (select t.thread_id
            from (select thread_id from public.checkpoints
                  union select thread_id from public.checkpoint_blobs
                  union select thread_id from public.checkpoint_writes) t
           where not exists (
             select from public.ia_fil f
              where f.id = case
                when t.thread_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.[0-9]+$'
                then pg_catalog.split_part(t.thread_id, '.', 1)::uuid end)
           limit 200) o;
  delete from public.checkpoint_writes where thread_id = any (v_orphelins);
  delete from public.checkpoint_blobs where thread_id = any (v_orphelins);
  delete from public.checkpoints where thread_id = any (v_orphelins);

  delete from public.ia_bloc
   where id in (select id from public.ia_bloc where expire_a <= v_maintenant - interval '7 days'
                 order by expire_a limit 200 for update skip locked);

  update public.ia_tour set texte = null
   where (fil_id, id) in (select fil_id, id from public.ia_tour
                           where texte is not null and cree_le <= v_maintenant - interval '2 days'
                           order by cree_le limit 200 for update skip locked);

  delete from public.ia_effacement where efface_le <= v_maintenant - interval '35 days';
end $$;

revoke all on function private.ia_efface_les_fils(uuid[]), private.efface_l_ia_de(uuid),
  private.efface_l_ia_du_profil(), private.ia_reefface(), private.ia_purge()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Planification gardée comme 0314 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('ia-purge', '41 3 * * *', 'select private.ia_purge()')$q$;
    exception when others then
      raise warning 'LA PURGE DE L''ASSISTANT N''EST PAS PLANIFIÉE : % (job « ia-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DE L''ASSISTANT N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le '
      '(Database > Extensions), puis : select cron.schedule(''ia-purge'', ''41 3 * * *'', '
      '''select private.ia_purge()'').';
  end if;
end $$;
