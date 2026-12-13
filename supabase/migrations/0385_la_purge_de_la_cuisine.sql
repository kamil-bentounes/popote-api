-- ═══════════════════════════════════════════════════════════════════════════
-- 0385 · LA PURGE DE LA CUISINE (plan Cuisiner, voie courses, C10 ; plan principal, « Données personnelles »)
--
-- Chaque nuit, `pg_cron` retire ce que le monde Cuisiner n'a plus à garder : les gestes et les minuteurs de plus de
-- 90 jours, et les sessions rangées, arrêtées ou annulées depuis plus de 2 ans, avec ce qui les suit par cascade
-- (menu, cuisiniers, plan, étapes, dressage, coût). Une barquette survit à sa session (`portion.cook_session_id` passe
-- à nul) et une recette n'y est pas liée : la purge n'efface jamais ni l'une ni l'autre. Les brouillons (0262) et les
-- travaux du plan (0339) ont déjà la leur.
--
-- Le départ d'une personne n'a rien à ajouter ici : `quitte_le_foyer` (0185) supprime son profil, ses brouillons
-- partent par cascade, et chaque trace qu'elle a laissée dans le foyer (session, cuisinier, geste, ligne cochée ou
-- ajoutée, opération rattachée) passe à nul par sa clé étrangère.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, que seul `pg_cron` appelle.
--
-- Retour arrière :
--   select cron.unschedule('cuisiner-purge');
--   drop function private.cuisiner_purge_la_cuisine();
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

/* Par lots, dans l'ordre de la clé, en laissant à la nuit suivante une ligne qu'un autre tient (T6). Une session part
   avec toutes ses lignes filles : ses lots sont plus petits. Son âge est celui de son dernier signe de vie, la fin
   comprise (`ended_at` n'est posé qu'à l'annulation) ; une session qui n'est pas finie n'est jamais retirée. Rend les
   nombres de lignes retirées, et les écrit au journal, jamais leur contenu. */
create function private.cuisiner_purge_la_cuisine() returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_batch_size constant integer := 1000;
  v_session_batch_size constant integer := 100;
  v_batch integer;
  v_gestures integer := 0;
  v_timers integer := 0;
  v_sessions integer := 0;
begin
  loop
    delete from public.cook_gesture g
     where (g.session_id, g.key) in (
       select o.session_id, o.key from public.cook_gesture o
        where o.created_at < pg_catalog.now() - interval '90 days'
        order by o.session_id, o.key
        limit v_batch_size
          for update skip locked);
    get diagnostics v_batch = row_count;
    v_gestures := v_gestures + v_batch;
    exit when v_batch < v_batch_size;
  end loop;

  loop
    delete from public.cook_timer t
     where t.id in (
       select o.id from public.cook_timer o
        where o.ends_at < pg_catalog.now() - interval '90 days'
        order by o.id
        limit v_batch_size
          for update skip locked);
    get diagnostics v_batch = row_count;
    v_timers := v_timers + v_batch;
    exit when v_batch < v_batch_size;
  end loop;

  loop
    delete from public.cook_session s
     where s.id in (
       select o.id from public.cook_session o
        where o.state in ('stored', 'stopped', 'cancelled')
          and greatest(o.last_activity_at, o.ended_at) < pg_catalog.now() - interval '2 years'
        order by o.id
        limit v_session_batch_size
          for update skip locked);
    get diagnostics v_batch = row_count;
    v_sessions := v_sessions + v_batch;
    exit when v_batch < v_session_batch_size;
  end loop;

  raise notice 'purge de la cuisine : % geste(s), % minuteur(s), % session(s) effacé(s)',
    v_gestures, v_timers, v_sessions;
  return jsonb_build_object('gestures', v_gestures, 'timers', v_timers, 'sessions', v_sessions);
end $$;
comment on function private.cuisiner_purge_la_cuisine() is
  'Retire les gestes et les minuteurs de plus de 90 jours, et les sessions finies depuis plus de 2 ans avec leur suite, jamais une barquette ni une recette ; rend les nombres retirés. Pour pg_cron ; exécutable par personne d''autre.';

revoke all on function private.cuisiner_purge_la_cuisine()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Planification gardée comme 0339 : sans `pg_cron`, la migration passe et un avertissement le dit. 04 h 23 UTC. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('cuisiner-purge', '23 4 * * *', 'select private.cuisiner_purge_la_cuisine()')$q$;
    exception when others then
      raise warning 'LA PURGE DE LA CUISINE N''EST PAS PLANIFIÉE : % (job « cuisiner-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DE LA CUISINE N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > '
      'Extensions), puis : select cron.schedule(''cuisiner-purge'', ''23 4 * * *'', '
      '''select private.cuisiner_purge_la_cuisine()'').';
  end if;
end $$;
