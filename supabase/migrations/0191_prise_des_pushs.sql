-- ═══════════════════════════════════════════════════════════════════════════
-- 0191 · LA PRISE, LE CLASSEMENT ET LA PURGE DE LA FILE D'ENVOI PUSH (plan des notifications push, N3b)
--
-- `popote_api` seul prend les lignes échues, dit comment l'envoi s'est passé (`classe_le_push`), rend ou diffère une ligne qu'il n'a pas
-- commencée, efface un abonnement que le service de push a refusé, et lit l'état de la file. `prend_les_pushs` est la SEULE fonction qui rend
-- une adresse. Rien ici n'écrit de contenu : le texte est rédigé par le code à l'envoi.
--
-- COMPATIBLE avec l'appli en ligne : une colonne nulle ajoutée (`ended_at`) et des fonctions neuves.
--
-- Retour arrière :
--   select cron.unschedule('push-outbox-purge');   -- si pg_cron est là
--   drop function public.prend_les_pushs(integer), public.classe_le_push(uuid, smallint, text, smallint, integer),
--     public.rend_le_push(uuid, smallint), public.differe_le_push(uuid, smallint, timestamptz),
--     public.efface_l_abonnement_push(uuid), public.push_en_retard(), private.purge_push_outbox();
--   alter table public.push_outbox drop column ended_at;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Le moment où une ligne est devenue terminale (`sent`, `abandoned`, `dropped`) : la purge et `push_en_retard` le lisent.
alter table public.push_outbox add column ended_at timestamptz;
update public.push_outbox set ended_at = coalesce(sent_at, now()) where state in ('sent', 'abandoned', 'dropped');
alter table public.push_outbox add check ((state in ('sent', 'abandoned', 'dropped')) = (ended_at is not null));

-- Prend jusqu'à `p_limite` lignes échues (jamais une ligne future), dans cet ordre, en QUATRE instructions séparées dans la même transaction :
-- jamais des CTE de modification qui visent les mêmes lignes (leur ordre est indéterminé).
--   « échue » : `queued` dont `next_attempt_at` est passé, ou `sending` dont la prise (`claimed_until`) est passée (processus tué).
create function public.prend_les_pushs(p_limite integer default 50)
returns table (id uuid, kind text, subscription_id uuid, person_id uuid, attempts smallint, endpoint text, p256dh text, auth text,
               reglages jsonb, ttl_restant_s integer)
language plpgsql volatile security definer set search_path = '' as $$
declare v_ids uuid[];
begin
  if p_limite is null or p_limite not between 1 and 500 then
    raise exception 'limite hors bornes' using errcode = 'invalid_parameter_value';
  end if;
  -- 1. Une ligne dont l'échéance est passée n'est jamais rendue : abandonnée. Une ligne prise douze fois ou plus l'est aussi : une qui fait
  --    tomber le travailleur à chaque prise ne se reprend pas toutes les deux minutes jusqu'à son échéance (les reprises légitimes, 60 à 7 200 s
  --    d'écart, n'atteignent pas douze essais avant une vingtaine d'heures).
  update public.push_outbox o set state = 'abandoned', claimed_until = null, ended_at = pg_catalog.now()
   where ((o.state = 'queued' and o.next_attempt_at <= pg_catalog.now()) or (o.state = 'sending' and o.claimed_until <= pg_catalog.now()))
     and (o.deadline_at <= pg_catalog.now() or o.attempts >= 12);
  -- 2. Une ligne dont la session de l'abonné n'est plus active : écartée.
  update public.push_outbox o set state = 'dropped', claimed_until = null, ended_at = pg_catalog.now()
   where ((o.state = 'queued' and o.next_attempt_at <= pg_catalog.now()) or (o.state = 'sending' and o.claimed_until <= pg_catalog.now()))
     and not exists (select 1 from public.push_subscription ps join public.login_session s on s.id = ps.session_id
                      where ps.id = o.subscription_id and s.revoked_at is null
                        and s.expires_at > pg_catalog.now() and s.absolute_expires_at > pg_catalog.now());
  -- 3. Les lignes à prendre, verrouillées sans attendre celles qu'un autre travailleur tient. Les prédicats sont écrits en toutes lettres.
  select pg_catalog.array_agg(t.id) into v_ids from (
    select o.id from public.push_outbox o
     where ((o.state = 'queued' and o.next_attempt_at <= pg_catalog.now()) or (o.state = 'sending' and o.claimed_until <= pg_catalog.now()))
       and o.deadline_at > pg_catalog.now() and o.attempts < 12
       and exists (select 1 from public.push_subscription ps join public.login_session s on s.id = ps.session_id
                    where ps.id = o.subscription_id and s.revoked_at is null
                      and s.expires_at > pg_catalog.now() and s.absolute_expires_at > pg_catalog.now())
     order by o.next_attempt_at, o.id
     limit p_limite
       for update of o skip locked) t;
  -- 4. Leur prise : un essai de plus, deux minutes pour répondre.
  return query
  update public.push_outbox o set state = 'sending', attempts = o.attempts + 1,
         claimed_until = pg_catalog.now() + interval '2 minutes'
    from public.push_subscription ps
   where o.id = any (coalesce(v_ids, '{}')) and ps.id = o.subscription_id
  returning o.id, o.kind, o.subscription_id, o.person_id, o.attempts, ps.endpoint, ps.p256dh, ps.auth,
    coalesce((select pg_catalog.jsonb_object_agg(st.world, st.enabled) from public.push_setting st where st.person_id = o.person_id),
             '{}'::jsonb),
    greatest(1, pg_catalog.ceil(extract(epoch from (o.deadline_at - pg_catalog.now())))::integer);
end $$;

-- Dit ce que l'envoi a donné : `sent`, `retry` (le service a répondu qu'il faut réessayer), `abandoned` ou `dropped` (terminaux).
-- Le délai d'une reprise est (60, 300, 1800, 7200 s) selon l'essai, au moins ce que le service demande (86 400 s au plus) ; si l'échéance ne le
-- permet plus, la ligne est abandonnée. `p_essai` est le numéro d'essai que `prend_les_pushs` a rendu : le classement d'une prise qu'une autre
-- a reprise depuis (deux minutes passées) est `perimee` et ne touche rien. Rend l'état de la ligne, `inconnue` si elle n'existe plus
-- (abonnement effacé entre-temps), et ne touche pas une ligne qui n'est plus `sending` (déjà classée).
create function public.classe_le_push(p_id uuid, p_essai smallint, p_etat text, p_status smallint default null, p_retry_after_s integer default null)
returns text language plpgsql volatile security definer set search_path = '' as $$
declare v_ligne public.push_outbox%rowtype; v_delai integer; v_nouveau text;
begin
  if p_etat is null or p_etat not in ('sent', 'retry', 'abandoned', 'dropped') then
    raise exception 'état inconnu' using errcode = 'invalid_parameter_value';
  end if;
  select * into v_ligne from public.push_outbox where id = p_id for update;
  if not found then return 'inconnue'; end if;
  if v_ligne.state <> 'sending' then return v_ligne.state; end if;
  if v_ligne.attempts <> p_essai then return 'perimee'; end if;
  if p_etat = 'sent' then
    update public.push_outbox set state = 'sent', sent_at = pg_catalog.now(), ended_at = pg_catalog.now(), claimed_until = null,
           provider_status = p_status where id = p_id;
    return 'sent';
  elsif p_etat = 'retry' then
    v_delai := greatest((array[60, 300, 1800, 7200])[least(greatest(v_ligne.attempts, 1), 4)],
                        least(greatest(coalesce(p_retry_after_s, 0), 0), 86400));
    if pg_catalog.now() + pg_catalog.make_interval(secs => v_delai) > v_ligne.deadline_at then
      v_nouveau := 'abandoned';
      update public.push_outbox set state = 'abandoned', ended_at = pg_catalog.now(), claimed_until = null, provider_status = p_status
       where id = p_id;
    else
      v_nouveau := 'queued';
      update public.push_outbox set state = 'queued', claimed_until = null, provider_status = p_status,
             next_attempt_at = pg_catalog.now() + pg_catalog.make_interval(secs => v_delai)
       where id = p_id;
    end if;
    return v_nouveau;
  end if;
  update public.push_outbox set state = p_etat, ended_at = pg_catalog.now(), claimed_until = null, provider_status = p_status where id = p_id;
  return p_etat;
end $$;

-- Remet une ligne prise mais NON commencée (le budget de la passe est dépassé) : l'essai qu'elle avait consommé est rendu.
create function public.rend_le_push(p_id uuid, p_essai smallint) returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare v_n integer;
begin
  update public.push_outbox set state = 'queued', attempts = greatest(attempts - 1, 0), next_attempt_at = pg_catalog.now(), claimed_until = null
   where id = p_id and state = 'sending' and attempts = p_essai;
  get diagnostics v_n = row_count;
  return v_n = 1;
end $$;

-- Heures calmes : remet la ligne prise en file, rend l'essai, et la repousse à `p_jusqua` en gardant sa durée de vie utile
-- (l'échéance suit le même décalage). Un instant passé ou à plus de sept jours d'ici est refusé ; une ligne déjà échue ou qu'un report mènerait
-- à plus de sept jours après sa création n'est pas reportée (rend faux) : des reports répétés ne gardent pas une ligne en vie sans fin.
create function public.differe_le_push(p_id uuid, p_essai smallint, p_jusqua timestamptz) returns boolean
language plpgsql volatile security definer set search_path = '' as $$
declare v_n integer;
begin
  if p_jusqua is null or p_jusqua <= pg_catalog.now() or p_jusqua > pg_catalog.now() + interval '7 days' then
    raise exception 'instant de report invalide' using errcode = 'invalid_parameter_value';
  end if;
  update public.push_outbox set state = 'queued', attempts = greatest(attempts - 1, 0), claimed_until = null,
         deadline_at = p_jusqua + (deadline_at - send_at), send_at = p_jusqua, next_attempt_at = p_jusqua
   where id = p_id and state = 'sending' and attempts = p_essai
     and deadline_at > pg_catalog.now() and p_jusqua <= created_at + interval '7 days';
  get diagnostics v_n = row_count;
  return v_n = 1;
end $$;

-- Le service de push a refusé l'abonnement (adresse disparue) : il part avec toutes ses lignes (cascade).
create function public.efface_l_abonnement_push(p_id uuid) returns boolean
language plpgsql volatile security definer set search_path = '' as $$
declare v_n integer;
begin
  delete from public.push_subscription where id = p_id;
  get diagnostics v_n = row_count;
  return v_n = 1;
end $$;

-- Ce qu'une alerte lit : les lignes échues pas prises (`due`), celles qui attendent depuis plus de 5 minutes (`overdue`), et les terminées de mauvaise
-- façon depuis 24 h. Aucun identifiant ni contenu.
create function public.push_en_retard()
returns table (due bigint, overdue bigint, abandoned_24h bigint, dropped_24h bigint)
language sql stable security definer set search_path = '' as $$
  select
    pg_catalog.count(*) filter (where o.state in ('queued', 'sending') and
      (case o.state when 'queued' then o.next_attempt_at else o.claimed_until end) <= pg_catalog.now()),
    pg_catalog.count(*) filter (where o.state in ('queued', 'sending') and
      (case o.state when 'queued' then o.next_attempt_at else o.claimed_until end) <= pg_catalog.now() - interval '5 minutes'),
    pg_catalog.count(*) filter (where o.state = 'abandoned' and o.ended_at > pg_catalog.now() - interval '24 hours'),
    pg_catalog.count(*) filter (where o.state = 'dropped' and o.ended_at > pg_catalog.now() - interval '24 hours')
  from public.push_outbox o;
$$;

-- La conservation annoncée : `sent` 3 jours, `abandoned` et `dropped` 30 jours, les essais 1 jour, et les abonnements dont la session est échue
-- (sans attendre la purge des sessions, qui garde 30 jours de plus ; les lignes d'un abonnement effacé partent avec lui, quel que soit leur
-- état). Rend le nombre de lignes de la file effacées par la rétention, celles qui partent avec un abonnement non comprises.
create function private.purge_push_outbox() returns integer language plpgsql volatile security definer set search_path = '' as $$
declare v_n integer;
begin
  delete from public.push_outbox where (state = 'sent' and ended_at < pg_catalog.now() - interval '3 days')
     or (state in ('abandoned', 'dropped') and ended_at < pg_catalog.now() - interval '30 days');
  get diagnostics v_n = row_count;
  delete from public.push_essai where essaye_le < pg_catalog.now() - interval '1 day';
  delete from public.push_subscription ps using public.login_session s
   where s.id = ps.session_id and (s.expires_at <= pg_catalog.now() or s.absolute_expires_at <= pg_catalog.now());
  return v_n;
end $$;

revoke all on function public.prend_les_pushs(integer), public.classe_le_push(uuid, smallint, text, smallint, integer),
  public.rend_le_push(uuid, smallint), public.differe_le_push(uuid, smallint, timestamptz), public.efface_l_abonnement_push(uuid),
  public.push_en_retard(), private.purge_push_outbox()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.prend_les_pushs(integer), public.classe_le_push(uuid, smallint, text, smallint, integer),
  public.rend_le_push(uuid, smallint), public.differe_le_push(uuid, smallint, timestamptz), public.efface_l_abonnement_push(uuid),
  public.push_en_retard() to popote_api;

/* Planification gardée comme 0153 : sans `pg_cron`, la migration passe et un avertissement le dit. 03 h 41 UTC. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('push-outbox-purge', '41 3 * * *', 'select private.purge_push_outbox()')$q$;
    exception when others then
      raise warning 'LA PURGE DE LA FILE PUSH N''EST PAS PLANIFIÉE : % (job « push-outbox-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DE LA FILE PUSH N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > Extensions), puis : '
      'select cron.schedule(''push-outbox-purge'', ''41 3 * * *'', ''select private.purge_push_outbox()'').';
  end if;
end $$;
