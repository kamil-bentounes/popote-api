-- ═══════════════════════════════════════════════════════════════════════════
-- 0339 · LA REPRISE DES TRAVAUX DU PLAN PAR PG_CRON (plan Cuisiner, voie session, S7b ; spec § 10 ; amendement T6)
--
-- Un travail du plan se calcule dans le conteneur de l'API, qui dort quand personne ne s'en sert. La lecture qui suit le
-- travail le reprend ; sans elle, `pg_cron` regarde chaque minute s'il existe un travail dû, c'est-à-dire un travail que
-- `cuisiner_prend_un_travail` (0337) prendrait : en attente sans travail en cours dans son foyer, ou en cours au bail
-- échu. Seulement alors, il appelle `POST /internal/cooking/jobs/resume` par `pg_net`, signé avec le secret interne du
-- coffre (`popote_api_url` et `popote_internal_secret`, ceux des départs de 0186). Jamais deux appels en 55 s, et
-- 5 minutes d'attente après un appel refusé ou resté sans réponse (le délai de `pg_net` est de 60 s). Chaque passe qui
-- avait du travail laisse une ligne dans `private.cook_job_wakeup`, sans adresse ni contenu : un secret absent ou un
-- appel refusé se voit. Une purge de nuit retire les travaux finis depuis 7 jours et les passes de plus de 30 jours.
--
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves. Avant le code de la route, un appel rend 404,
-- ce qui espace seulement les réveils de 5 minutes.
--
-- Retour arrière :
--   select cron.unschedule('cuisiner-travaux-reveil'); select cron.unschedule('cuisiner-travaux-purge');
--   drop function private.cuisiner_reveille_les_travaux(), private.cuisiner_purge_les_travaux();
--   drop table private.cook_job_wakeup;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table private.cook_job_wakeup (
  id          bigint generated always as identity primary key,
  called_at   timestamptz not null default now(),
  outcome     text not null check (outcome in ('appelee', 'sans_secret', 'sans_extension', 'erreur')),
  request_id  bigint,
  error_code  text check (error_code ~ '^[0-9A-Z]{5}$'),
  check ((outcome = 'appelee') = (request_id is not null)),
  check ((outcome = 'erreur') = (error_code is not null))
);
comment on table private.cook_job_wakeup is
  'Les réveils de l''API par pg_cron pour un travail du plan dû. request_id : la requête de pg_net, dont la réponse est dans net._http_response. Une erreur garde son SQLSTATE, jamais son message. 30 jours. Aucun droit.';
alter table private.cook_job_wakeup enable row level security;
alter table private.cook_job_wakeup force row level security;
revoke all on table private.cook_job_wakeup from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on sequence private.cook_job_wakeup_id_seq
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Les noms de `pg_net` et du coffre sont dynamiques : sans les extensions, la fonction se crée quand même et le dit.
   Le corps signé est le texte exact que `pg_net` envoie pour `v_body` ; l'instant, l'horloge réelle. */
create function private.cuisiner_reveille_les_travaux() returns void
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_path constant text := '/internal/cooking/jobs/resume';
  v_body constant jsonb := '{}';
  v_last record;
  v_status integer;
  v_url text;
  v_secret text;
  v_request bigint;
begin
  if not exists (
    select 1 from public.cook_job j
     where (j.state = 'queued'
            and not exists (select 1 from public.cook_job r where r.household_id = j.household_id and r.state = 'running'))
        or (j.state = 'running' and j.locked_until <= pg_catalog.now())
  ) then
    return;
  end if;
  select w.called_at, w.request_id into v_last from private.cook_job_wakeup w order by w.id desc limit 1;
  if found and v_last.called_at > pg_catalog.now() - interval '55 seconds' then
    return;
  end if;
  if found and v_last.request_id is not null and v_last.called_at > pg_catalog.now() - interval '5 minutes'
     and pg_catalog.to_regclass('net._http_response') is not null then
    execute 'select r.status_code from net._http_response r where r.id = $1' into v_status using v_last.request_id;
    if v_status is distinct from 200 then
      return;
    end if;
  end if;
  if pg_catalog.to_regclass('vault.decrypted_secrets') is null or pg_catalog.to_regnamespace('net') is null then
    insert into private.cook_job_wakeup (outcome) values ('sans_extension');
    return;
  end if;
  execute $q$select decrypted_secret from vault.decrypted_secrets where name = 'popote_api_url' limit 1$q$ into v_url;
  execute $q$select decrypted_secret from vault.decrypted_secrets where name = 'popote_internal_secret' limit 1$q$
    into v_secret;
  if coalesce(pg_catalog.btrim(v_url), '') = '' or coalesce(v_secret, '') = '' then
    insert into private.cook_job_wakeup (outcome) values ('sans_secret');
    return;
  end if;
  begin
    execute $q$select net.http_post(url := $1, body := $2, headers := $3, timeout_milliseconds := 60000)$q$
      into v_request
      using pg_catalog.rtrim(pg_catalog.btrim(v_url), '/') || v_path,
            v_body,
            pg_catalog.jsonb_build_object(
              'Content-Type', 'application/json',
              'X-Popote-Signature', private.signe_interne(
                'POST', v_path, pg_catalog.convert_to(v_body::text, 'UTF8'), v_secret,
                pg_catalog.floor(extract(epoch from pg_catalog.clock_timestamp()))::bigint));
    insert into private.cook_job_wakeup (outcome, request_id) values ('appelee', v_request);
  exception when others then
    insert into private.cook_job_wakeup (outcome, error_code) values ('erreur', sqlstate);
  end;
end $$;
comment on function private.cuisiner_reveille_les_travaux() is
  'Appelle la route interne de la reprise des travaux du plan quand un travail est dû, au plus une fois par minute, 5 minutes après un appel refusé ou sans réponse. Pour pg_cron ; exécutable par personne d''autre.';

/* Un travail fini l'est pour de bon (`finished_at` n'est posé qu'à `done`, `failed` ou `superseded`) ; son plan reste.
   Une ligne qu'un autre tient est laissée à la nuit suivante, jamais attendue (T6). */
create function private.cuisiner_purge_les_travaux() returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_deleted integer;
begin
  delete from public.cook_job j
   where j.id in (select f.id from public.cook_job f
                   where f.finished_at < pg_catalog.now() - interval '7 days'
                   order by f.id
                     for update skip locked);
  get diagnostics v_deleted = row_count;
  delete from private.cook_job_wakeup where called_at < pg_catalog.now() - interval '30 days';
  return v_deleted;
end $$;
comment on function private.cuisiner_purge_les_travaux() is
  'Retire les travaux du plan finis depuis 7 jours et les réveils de plus de 30 jours ; rend le nombre de travaux retirés. Pour pg_cron ; exécutable par personne d''autre.';

revoke all on function private.cuisiner_reveille_les_travaux(), private.cuisiner_purge_les_travaux()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Planification gardée comme 0186 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('cuisiner-travaux-reveil', '* * * * *', 'select private.cuisiner_reveille_les_travaux()')$q$;
      execute $q$select cron.schedule('cuisiner-travaux-purge', '31 3 * * *', 'select private.cuisiner_purge_les_travaux()')$q$;
    exception when others then
      raise warning 'LA REPRISE DES TRAVAUX DU PLAN N''EST PAS PLANIFIÉE : % (jobs « cuisiner-travaux-reveil », « cuisiner-travaux-purge »).',
        sqlerrm;
    end;
  else
    raise warning 'LA REPRISE DES TRAVAUX DU PLAN N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > Extensions), '
      'puis : select cron.schedule(''cuisiner-travaux-reveil'', ''* * * * *'', ''select private.cuisiner_reveille_les_travaux()''); '
      'select cron.schedule(''cuisiner-travaux-purge'', ''31 3 * * *'', ''select private.cuisiner_purge_les_travaux()''). '
      'Sans lui, un travail n''est repris que par la lecture qui le suit.';
  end if;
end $$;
