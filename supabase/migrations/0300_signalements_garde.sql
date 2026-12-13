-- ═══════════════════════════════════════════════════════════════════════════
-- 0300 · LES SIGNALEMENTS : LA GARDE DES PASSAGES, LES MOTS, LE POINT VERT, LA PURGE (plan Foyer et réglages,
-- G14b, migration GM6d ; R9, spec § 10.2)
--
--  - `private.tg_signalement_garde` (avant mise à jour de `bug_report`) : la RLS ne compare pas l'avant et l'après,
--    le déclencheur si. Ce qui a été envoyé est gelé (identifiant, personne, écran, version, références, appareil,
--    date) ; le texte ne peut que s'effacer ; l'état suit Reçu, puis Vu, puis Réparé ou Fermé, ces deux-là
--    définitifs (`check_violation`), et chaque passage compte une version et date l'état (horloge de Popote) : ni
--    `version` ni `state_at` ne bougent seuls ; `fixed_seen_at` se pose une fois, sur un signalement réparé.
--    Un refus de gel lève `insufficient_privilege` : c'est un défaut du code appelant, pas une donnée.
--  - `private.tg_mot_garde` (avant mise à jour de `bug_report_message`) : un mot ne change pas, sauf son corps qui
--    s'efface (la purge). `body` devient nullable pour elle.
--  - `public.ajoute_un_mot(p_report_id, p_id, p_body)` : sous la ligne du signalement `for no key update` (deux mots
--    ne passent pas le vingtième ensemble ; le passage du propriétaire qui clôt attend, ou fait attendre : un mot
--    n'arrive jamais après « Fermé ») ; le rejeu d'abord (même identifiant, même signalement, même corps nettoyé : `already_done`,
--    même après la clôture), puis `signalement_clos`, puis vingt mots de la personne au plus (`trop_de_mots` ; ceux
--    du propriétaire ne comptent pas). Un signalement inconnu ou d'un autre : `signalement_introuvable`, le même.
--  - `public.marque_les_signalements_vus()` : éteint le point vert des signalements réparés de la personne ; rend
--    le nombre éteint (0 au second appel).
--  - `private.purge_signalements()` : 90 jours après Réparé ou Fermé, le texte et les mots passent à `null` ; l'état
--    et les dates restent. Planifiée par `pg_cron` (job `signalements-purge`, 03 h 23 UTC), tolérante : sans
--    l'extension, la migration passe et un avertissement le dit.
--
-- DROITS : `ajoute_un_mot` et `marque_les_signalements_vus`, `authenticated` seul ; les déclencheurs et la purge, à
-- personne (`pg_cron` l'exécute en propriétaire).
-- COMPATIBLE avec l'appli en ligne : aucune route n'écrit encore ces tables ; `body` nullable n'enlève rien.
-- RETOUR ARRIÈRE :
--   select cron.unschedule('signalements-purge');
--   drop trigger bug_report_garde on public.bug_report;
--   drop trigger bug_report_message_garde on public.bug_report_message;
--   drop function private.purge_signalements(), public.marque_les_signalements_vus(),
--     public.ajoute_un_mot(uuid, uuid, text), private.tg_mot_garde(), private.tg_signalement_garde();
--   update public.bug_report_message set body = '(effacé)' where body is null;
--   alter table public.bug_report_message alter column body set not null;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. La garde des passages ────────────────────────────────────────────────
create function private.tg_signalement_garde()
returns trigger
language plpgsql
security invoker
set search_path = ''
as $$
begin
  if new.id is distinct from old.id or new.person_id is distinct from old.person_id
     or new.screen is distinct from old.screen or new.app_version is distinct from old.app_version
     or new.error_refs is distinct from old.error_refs or new.device_os is distinct from old.device_os
     or new.device_browser is distinct from old.device_browser or new.created_at is distinct from old.created_at then
    raise exception 'Un signalement envoyé ne change pas.' using errcode = 'insufficient_privilege';
  end if;
  if new.text is distinct from old.text and new.text is not null then
    raise exception 'Le texte d''un signalement ne peut que s''effacer.' using errcode = 'insufficient_privilege';
  end if;
  if new.fixed_seen_at is distinct from old.fixed_seen_at
     and (old.fixed_seen_at is not null or new.fixed_seen_at is null or new.state <> 'fixed') then
    raise exception 'Un signalement réparé est vu une fois.' using errcode = 'insufficient_privilege';
  end if;
  if new.state is not distinct from old.state then
    if new.version is distinct from old.version or new.state_at is distinct from old.state_at then
      raise exception 'La version et la date de l''état ne bougent qu''avec l''état.' using errcode = 'insufficient_privilege';
    end if;
    return new;
  end if;
  if not ((old.state = 'received' and new.state in ('seen', 'fixed', 'closed'))
          or (old.state = 'seen' and new.state in ('fixed', 'closed'))) then
    raise exception 'Passage refusé : % vers %.', old.state, new.state using errcode = 'check_violation';
  end if;
  new.version := old.version + 1;
  new.state_at := public.maintenant();
  return new;
end $$;
comment on function private.tg_signalement_garde() is
  'Garde un signalement : l''envoi gelé, le texte qui ne peut que s''effacer, les passages d''état permis. Déclencheur.';
create trigger bug_report_garde before update on public.bug_report
  for each row execute function private.tg_signalement_garde();

alter table public.bug_report_message alter column body drop not null;

create function private.tg_mot_garde()
returns trigger
language plpgsql
security invoker
set search_path = ''
as $$
begin
  if new.id is distinct from old.id or new.report_id is distinct from old.report_id
     or new.person_id is distinct from old.person_id or new.author is distinct from old.author
     or new.created_at is distinct from old.created_at
     or (new.body is distinct from old.body and new.body is not null) then
    raise exception 'Un mot ne change pas, il ne peut que s''effacer.' using errcode = 'insufficient_privilege';
  end if;
  return new;
end $$;
comment on function private.tg_mot_garde() is 'Garde un mot : rien ne change, sauf le corps qui s''efface. Déclencheur.';
create trigger bug_report_message_garde before update on public.bug_report_message
  for each row execute function private.tg_mot_garde();

revoke all on function private.tg_signalement_garde(), private.tg_mot_garde()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. Ajouter un mot ───────────────────────────────────────────────────────
-- Rend `o_status` : `done`, `already_done`, `identifiant_deja_utilise`, `signalement_introuvable`,
-- `signalement_clos` ou `trop_de_mots`. Un corps vide ou trop long après nettoyage lève `check_violation`.
create function public.ajoute_un_mot(p_report_id uuid, p_id uuid, p_body text)
returns table (o_status text)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
  v_body text := private.nettoie_le_texte(p_body);
  v_report public.bug_report%rowtype;
  v_existing public.bug_report_message%rowtype;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_report_id is null or p_id is null or p_body is null then
    raise exception 'Le signalement, l''identifiant et le corps sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  select * into v_report from public.bug_report r
   where r.id = p_report_id and r.person_id = v_person
   for no key update;
  if not found then
    return query select 'signalement_introuvable'::text;
    return;
  end if;

  select * into v_existing from public.bug_report_message m where m.id = p_id;
  if found then
    if v_existing.report_id = p_report_id and v_existing.author = 'person'
       and v_existing.body is not distinct from v_body then
      return query select 'already_done'::text;
    else
      return query select 'identifiant_deja_utilise'::text;
    end if;
    return;
  end if;

  if v_report.state in ('fixed', 'closed') then
    return query select 'signalement_clos'::text;
    return;
  end if;
  if (select pg_catalog.count(*) from public.bug_report_message m
       where m.report_id = p_report_id and m.author = 'person') >= 20 then
    return query select 'trop_de_mots'::text;
    return;
  end if;

  -- Le même identifiant, pris au même instant par une autre personne (qui ne prend pas ces verrous) : refusé pareil.
  insert into public.bug_report_message (id, report_id, person_id, author, body, created_at)
  values (p_id, p_report_id, v_person, 'person', v_body, public.maintenant())
  on conflict (id) do nothing;
  if not found then
    return query select 'identifiant_deja_utilise'::text;
    return;
  end if;
  return query select 'done'::text;
end $$;
comment on function public.ajoute_un_mot(uuid, uuid, text) is
  'Ajoute un mot de la personne à son signalement ouvert (20 au plus), nettoyé. authenticated seul.';

-- ── 3. Le point vert ────────────────────────────────────────────────────────
create function public.marque_les_signalements_vus()
returns integer
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
  v_count integer;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  update public.bug_report r set fixed_seen_at = public.maintenant()
   where r.person_id = v_person and r.state = 'fixed' and r.fixed_seen_at is null;
  get diagnostics v_count = row_count;
  return v_count;
end $$;
comment on function public.marque_les_signalements_vus() is
  'Éteint le point vert des signalements réparés de la personne ; rend le nombre éteint. authenticated seul.';

revoke all on function public.ajoute_un_mot(uuid, uuid, text), public.marque_les_signalements_vus()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ajoute_un_mot(uuid, uuid, text), public.marque_les_signalements_vus()
  to authenticated;

-- ── 4. La purge à 90 jours ──────────────────────────────────────────────────
-- Rend le nombre de signalements dont le texte ou un mot vient d'être effacé.
create function private.purge_signalements()
returns integer
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  v_limit timestamptz := public.maintenant() - interval '90 days';
  v_count integer;
begin
  with anciens as (
    select r.id from public.bug_report r
     where r.state in ('fixed', 'closed') and r.state_at < v_limit
  ),
  mots as (
    update public.bug_report_message m set body = null
      from anciens a
     where m.report_id = a.id and m.body is not null
    returning m.report_id
  ),
  textes as (
    update public.bug_report r set text = null
      from anciens a
     where r.id = a.id and r.text is not null
    returning r.id
  )
  select pg_catalog.count(*) into v_count
    from (select report_id from mots union select id from textes) effaces;
  return v_count;
end $$;
comment on function private.purge_signalements() is
  'Efface le texte et les mots des signalements réparés ou fermés depuis plus de 90 jours. Pour pg_cron ; à personne d''autre.';
revoke all on function private.purge_signalements()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Planification gardée comme 0191 : sans `pg_cron`, la migration passe et un avertissement le dit. 03 h 23 UTC. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('signalements-purge', '23 3 * * *', 'select private.purge_signalements()')$q$;
    exception when others then
      raise warning 'LA PURGE DES SIGNALEMENTS N''EST PAS PLANIFIÉE : % (job « signalements-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DES SIGNALEMENTS N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > Extensions), '
      'puis : select cron.schedule(''signalements-purge'', ''23 3 * * *'', ''select private.purge_signalements()'').';
  end if;
end $$;
