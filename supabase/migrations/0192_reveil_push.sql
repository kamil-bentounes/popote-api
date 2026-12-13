-- ═══════════════════════════════════════════════════════════════════════════
-- 0192 · LE RÉVEIL DE LA FILE PUSH PAR PG_CRON (plan des notifications push, N6a)
--
-- Le conteneur de l'API dort quand personne ne s'en sert ; une notification doit pourtant partir à son heure. Chaque minute, `pg_cron` regarde
-- s'il y a une ligne échue dans `push_outbox` et, seulement alors, appelle `POST /internal/push/dispatch` par `pg_net`, signé avec le secret
-- interne du coffre. Chaque passe qui a du travail laisse une ligne dans `private.push_passe` (sans adresse ni contenu) : un secret absent ou un
-- appel refusé se voit, et `public.etat_du_reveil_push()` en tire l'état que la route rend (`cron_alive`).
--
-- Le coffre (Supabase Vault) porte deux secrets, posés à la main (rien de secret n'est écrit ici) :
--   select vault.create_secret('https://<adresse du conteneur>', 'popote_internal_base_url');
--   select vault.create_secret('<la valeur de POPOTE_INTERNAL_SECRET du conteneur>', 'popote_internal_secret');
--
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves ; la purge garde son contrat et efface en plus les passes de 30 jours.
--
-- Retour arrière :
--   select cron.unschedule('push-reveil');   -- si pg_cron est là
--   drop function public.etat_du_reveil_push(), private.reveille_le_push(), private.signe_un_appel_interne(text, text), private.push_echue_depuis();
--   la purge de 0191 recopiée telle quelle (`create or replace function private.purge_push_outbox()`, sans la ligne de `push_passe`) ;
--   drop table private.push_passe;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Une ligne par passe du réveil qui avait du travail. `requete_id` est l'identifiant de `pg_net` : sa réponse est dans `net._http_response`.
create table private.push_passe (
  id bigint generated always as identity primary key,
  appelee_le timestamptz not null default now(),
  statut text not null check (statut in ('appelee', 'sans_secret', 'sans_extension', 'erreur')),
  requete_id bigint,
  check ((statut = 'appelee') = (requete_id is not null))
);
alter table private.push_passe enable row level security;
alter table private.push_passe force row level security;
revoke all on table private.push_passe from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on sequence private.push_passe_id_seq from public, anon, authenticated, service_role, popote_api, popote_internal;

-- L'instant depuis lequel la plus ancienne ligne attend, `null` si rien n'est échu. « Échue » comme dans `push_en_retard` (0191).
create function private.push_echue_depuis() returns timestamptz language sql stable security definer set search_path = '' as $$
  select pg_catalog.min(case o.state when 'queued' then o.next_attempt_at else o.claimed_until end)
    from public.push_outbox o
   where o.state in ('queued', 'sending')
     and (case o.state when 'queued' then o.next_attempt_at else o.claimed_until end) <= pg_catalog.now();
$$;

-- L'en-tête `X-Popote-Signature` d'un `POST` interne, signé maintenant : « t=<secondes>,v1=<hex> », HMAC-SHA256 de « t.POST.chemin.sha256(corps) »
-- (`docs/exploitation.md`, la même formule que `ops/signe_interne.py`). `null` sans secret. Aucun oracle : fermée à tous les rôles.
create function private.signe_un_appel_interne(p_chemin text, p_corps text) returns text
language sql stable security definer set search_path = '' as $$
  select 't=' || x.t || ',v1=' || pg_catalog.encode(extensions.hmac(
           pg_catalog.convert_to(x.t || '.POST.' || p_chemin || '.', 'utf8')
             || pg_catalog.convert_to(pg_catalog.encode(extensions.digest(pg_catalog.convert_to(p_corps, 'utf8'), 'sha256'), 'hex'), 'utf8'),
           pg_catalog.convert_to((select s.decrypted_secret from vault.decrypted_secrets s where s.name = 'popote_internal_secret' limit 1), 'utf8'),
           'sha256'), 'hex')
    from (select extract(epoch from pg_catalog.now())::bigint as t) x;
$$;

-- Appelée chaque minute par `pg_cron`. N'appelle que s'il y a du travail échu, jamais deux fois en 55 s, et pas avant 5 minutes après un appel
-- refusé ou sans réponse encore (le délai de `pg_net` est de 60 s : une réponse arrive avant). Les noms d'objets de `pg_net` et du coffre sont
-- dynamiques : sans l'extension, la fonction se crée quand même et le dit.
create function private.reveille_le_push() returns void
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_dernier record;
  v_statut integer;
  v_url text;
  v_signature text;
  v_requete bigint;
begin
  if private.push_echue_depuis() is null then
    return;
  end if;
  select p.appelee_le, p.requete_id into v_dernier from private.push_passe p order by p.id desc limit 1;
  if found and v_dernier.appelee_le > pg_catalog.now() - interval '55 seconds' then
    return;
  end if;
  if found and v_dernier.requete_id is not null and v_dernier.appelee_le > pg_catalog.now() - interval '5 minutes'
     and pg_catalog.to_regclass('net._http_response') is not null then
    execute 'select r.status_code from net._http_response r where r.id = $1' into v_statut using v_dernier.requete_id;
    if v_statut is distinct from 200 then
      return;
    end if;
  end if;
  if pg_catalog.to_regclass('vault.decrypted_secrets') is null or pg_catalog.to_regnamespace('net') is null then
    insert into private.push_passe (statut) values ('sans_extension');
    return;
  end if;
  execute $q$select s.decrypted_secret from vault.decrypted_secrets s where s.name = 'popote_internal_base_url' limit 1$q$ into v_url;
  v_signature := private.signe_un_appel_interne('/internal/push/dispatch', '{}');
  if coalesce(pg_catalog.btrim(v_url), '') = '' or v_signature is null then
    insert into private.push_passe (statut) values ('sans_secret');
    return;
  end if;
  begin
    -- Le corps envoyé est le texte de `'{}'::jsonb`, soit exactement les deux octets signés.
    execute $q$select net.http_post(url := $1, body := '{}'::jsonb, timeout_milliseconds := 60000,
                 headers := pg_catalog.jsonb_build_object('Content-Type', 'application/json', 'X-Popote-Signature', $2))$q$
      into v_requete
      using pg_catalog.rtrim(pg_catalog.btrim(v_url), '/') || '/internal/push/dispatch', v_signature;
    insert into private.push_passe (statut, requete_id) values ('appelee', v_requete);
  exception when others then
    insert into private.push_passe (statut) values ('erreur');
  end;
end $$;

-- L'état du réveil, lu par l'API avant sa passe (une passe qui vide la file ne peut pas le rendre sain) :
--   `inactif_sans_travail` rien d'échu ;
--   `secret_absent`        du travail échu, et la dernière passe n'a pas trouvé l'adresse, le secret ou les extensions ;
--   `appel_echoue`         la dernière passe a échoué, ou son appel a été refusé, ou il est resté sans réponse plus de 2 minutes ;
--   `jamais_appele`        du travail échu depuis plus de 2 minutes et aucun appel depuis (aucune passe, ou le job s'est arrêté) ;
--   `ok`                   le dernier appel a reçu 200, ou il est en cours.
-- Deux minutes : le job tourne chaque minute et n'appelle pas deux fois en 55 s ; une ligne échue a son appel en moins de deux.
create function public.etat_du_reveil_push() returns text
language plpgsql stable security definer set search_path = '' as $$
declare
  v_echue_depuis timestamptz := private.push_echue_depuis();
  v_dernier record;
  v_statut integer;
  v_repondu boolean := false;
begin
  if v_echue_depuis is null then
    return 'inactif_sans_travail';
  end if;
  select p.appelee_le, p.statut, p.requete_id into v_dernier from private.push_passe p order by p.id desc limit 1;
  if not found then
    return 'jamais_appele';
  end if;
  if v_dernier.statut in ('sans_secret', 'sans_extension') then
    return 'secret_absent';
  end if;
  if v_dernier.statut = 'erreur' then
    return 'appel_echoue';
  end if;
  if pg_catalog.to_regclass('net._http_response') is not null then
    execute 'select r.status_code, true from net._http_response r where r.id = $1' into v_statut, v_repondu using v_dernier.requete_id;
  end if;
  if coalesce(v_repondu, false) and v_statut is distinct from 200 then
    return 'appel_echoue';
  end if;
  if v_dernier.appelee_le < v_echue_depuis and v_echue_depuis <= pg_catalog.now() - interval '2 minutes' then
    return 'jamais_appele';
  end if;
  if coalesce(v_repondu, false) or v_dernier.appelee_le > pg_catalog.now() - interval '2 minutes' then
    return 'ok';
  end if;
  return 'appel_echoue';
end $$;

-- La purge de 0191, recopiée, plus les passes du réveil de plus de 30 jours.
create or replace function private.purge_push_outbox() returns integer language plpgsql volatile security definer set search_path = '' as $$
declare v_n integer;
begin
  delete from public.push_outbox where (state = 'sent' and ended_at < pg_catalog.now() - interval '3 days')
     or (state in ('abandoned', 'dropped') and ended_at < pg_catalog.now() - interval '30 days');
  get diagnostics v_n = row_count;
  delete from public.push_essai where essaye_le < pg_catalog.now() - interval '1 day';
  delete from public.push_subscription ps using public.login_session s
   where s.id = ps.session_id and (s.expires_at <= pg_catalog.now() or s.absolute_expires_at <= pg_catalog.now());
  delete from private.push_passe where appelee_le < pg_catalog.now() - interval '30 days';
  return v_n;
end $$;

revoke all on function private.push_echue_depuis(), private.signe_un_appel_interne(text, text), private.reveille_le_push(),
  public.etat_du_reveil_push(), private.purge_push_outbox()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.etat_du_reveil_push() to popote_api;

/* Planification gardée comme 0191 : sans `pg_cron`, la migration passe et un avertissement le dit. Chaque minute. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('push-reveil', '* * * * *', 'select private.reveille_le_push()')$q$;
    exception when others then
      raise warning 'LE RÉVEIL DE LA FILE PUSH N''EST PAS PLANIFIÉ : % (job « push-reveil »).', sqlerrm;
    end;
  else
    raise warning 'LE RÉVEIL DE LA FILE PUSH N''EST PAS PLANIFIÉ : pg_cron est absent. Active-le (Database > Extensions), puis : '
      'select cron.schedule(''push-reveil'', ''* * * * *'', ''select private.reveille_le_push()''). Sans lui, une notification '
      'ne part que quand le conteneur est déjà réveillé.';
  end if;
end $$;
