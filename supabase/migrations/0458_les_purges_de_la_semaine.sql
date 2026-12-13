-- ═══════════════════════════════════════════════════════════════════════════
-- 0458 — Ce que la semaine ne garde pas (plan Semaine et Frigo, « Données personnelles » : conservation ; issue #824).
--
-- Trois tables de 0271 grossissaient sans fin :
--   - `week_operation`, 30 jours : l'identifiant client ne sert qu'à reconnaître un envoi rejoué ;
--   - `day_not_noted`, 40 jours après le jour, au jour de Paris : le rattrapage ne remonte que 7 jours ;
--   - `portion_taken_notice`, 30 jours après sa lecture ; une notice pas encore lue reste.
-- `private.purge_de_la_semaine(p_now, p_lot)` efface au plus `p_lot` lignes par table et par passage, chaque heure
-- (`semaine-purge`) : un arriéré se vide en plusieurs passages, sans longue transaction ni long verrou. Elle rend le
-- nombre de lignes effacées, sans rien journaliser.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve que seul le job appelle, et deux index.
--
-- Retour arrière :
--   select cron.unschedule('semaine-purge');
--   drop function private.purge_de_la_semaine(timestamptz, integer);
--   drop index public.day_not_noted_purge, public.portion_taken_notice_purge;
--   les lignes déjà effacées ne reviennent pas.
-- ═══════════════════════════════════════════════════════════════════════════

create index day_not_noted_purge on public.day_not_noted (day);
create index portion_taken_notice_purge on public.portion_taken_notice (read_at) where read_at is not null;

create function private.purge_de_la_semaine(p_now timestamptz, p_lot integer) returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_jour_de_paris constant date := (p_now at time zone 'Europe/Paris')::date;
  v_operations integer;
  v_jours integer;
  v_notices integer;
begin
  if p_lot is null or p_lot < 1 then
    raise exception 'purge_de_la_semaine : le lot doit être positif' using errcode = '22023';
  end if;

  delete from public.week_operation o
  where o.id in (select x.id from public.week_operation x where x.created_at < p_now - interval '30 days' limit p_lot);
  get diagnostics v_operations = row_count;

  delete from public.day_not_noted d
  where (d.person_id, d.day) in (
    select x.person_id, x.day from public.day_not_noted x where x.day < v_jour_de_paris - 40 limit p_lot);
  get diagnostics v_jours = row_count;

  delete from public.portion_taken_notice n
  where n.id in (
    select x.id from public.portion_taken_notice x where x.read_at < p_now - interval '30 days' limit p_lot);
  get diagnostics v_notices = row_count;

  return v_operations + v_jours + v_notices;
end;
$$;

revoke all on function private.purge_de_la_semaine(timestamptz, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Planification gardée comme 0283 : sans `pg_cron`, la migration passe et un avertissement le dit.
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('semaine-purge', '47 * * * *',
        'select private.purge_de_la_semaine(now(), 10000)')$q$;
    exception when others then
      raise warning 'LA PURGE DE LA SEMAINE N''EST PAS PLANIFIÉE : % (job « semaine-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DE LA SEMAINE N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > Extensions), '
      'puis : select cron.schedule(''semaine-purge'', ''47 * * * *'', '
      '''select private.purge_de_la_semaine(now(), 10000)'').';
  end if;
end $$;
