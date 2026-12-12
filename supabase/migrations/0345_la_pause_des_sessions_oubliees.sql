-- ═══════════════════════════════════════════════════════════════════════════
-- 0345 · LA PAUSE DES SESSIONS OUBLIÉES (plan Cuisiner, voie session, S5b)
--
-- `private.cuisiner_pause_les_oubliees(heure)` met en pause chaque session en cuisine sans activité ni geste depuis
-- 12 heures et sans minuteur qui tourne : une étape « sans toi » de plusieurs heures n'est pas un oubli, et un
-- minuteur qui sonne non plus. La pause s'ouvre à l'heure donnée ; `last_activity_at` ne bouge pas, ce n'est pas
-- un geste. SQL seul, `pg_cron` la lance toutes les 10 minutes à l'heure de la base, sans réveiller le conteneur.
-- Idempotente : une session en pause n'est plus en cuisine.
--
-- VERROUS : la ligne de chaque session, `order by id for update skip locked` ; une session prise par un geste est
-- reprise à la passe suivante.
-- COMPATIBLE avec l'appli en ligne : une fonction neuve et une tâche planifiée.
-- RETOUR ARRIÈRE : `select cron.unschedule('cuisiner-pause-des-oubliees');
-- drop function private.cuisiner_pause_les_oubliees(timestamptz);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_pause_les_oubliees(p_now timestamptz)
returns integer
language plpgsql
set search_path = ''
as $$
declare
  v_session uuid;
  v_paused integer := 0;
begin
  for v_session in
    select s.id
      from public.cook_session s
     where s.state = 'cooking'
       and greatest(s.last_activity_at, s.last_gesture_at) <= p_now - interval '12 hours'
     order by s.id
       for update skip locked
  loop
    -- Relu après le verrou : un minuteur posé par le geste qui tenait la session échappe à l'instantané du parcours.
    continue when exists (
      select 1 from public.cook_timer t where t.session_id = v_session and t.state = 'running'
    );
    update public.cook_session set state = 'paused' where id = v_session;
    insert into public.cook_pause (session_id, from_at) values (v_session, p_now);
    v_paused := v_paused + 1;
  end loop;
  return v_paused;
end
$$;

revoke all on function private.cuisiner_pause_les_oubliees(timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Planification gardée comme 0191 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('cuisiner-pause-des-oubliees', '*/10 * * * *',
        'select private.cuisiner_pause_les_oubliees(public.maintenant())')$q$;
    exception when others then
      raise warning 'LA PAUSE DES SESSIONS OUBLIÉES N''EST PAS PLANIFIÉE : % (job « cuisiner-pause-des-oubliees »).',
        sqlerrm;
    end;
  else
    raise warning 'LA PAUSE DES SESSIONS OUBLIÉES N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > '
      'Extensions), puis : select cron.schedule(''cuisiner-pause-des-oubliees'', ''*/10 * * * *'', '
      '''select private.cuisiner_pause_les_oubliees(public.maintenant())'').';
  end if;
end $$;
