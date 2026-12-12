-- ═══════════════════════════════════════════════════════════════════════════
-- 0204 · LA BANQUE : LES LECTURES PLANIFIÉES ET LA FILE DE FERMETURE (voie Banque K6a, migration K-M3 ; spec Budget § 11.3, § 11.4 ;
--        décisions D6, D7 ; même motif que le réveil push, 0192)
--
-- Deux créneaux par jour, à l'heure de Paris : le matin de 7 h à 12 h, le soir de 21 h à 3 h. Dans un créneau, un consentement `connected` ou
-- `unreachable`, joint ou perso, est lu une fois (`morning` ou `evening`) ; si cette tentative échoue, une seule reprise (`retry`) part 60 minutes
-- après, si le plafond de D7 a encore la place. Une lecture en cours, une banque qui a limité le débit, un consentement arrêté : rien.
-- Chaque consentement se juge sur ses propres lectures : un perso manqué ne retarde jamais le joint, ni l'inverse.
--
--   `public.budget_lectures_du_jour(p_now, p_limite)` (service_role)  les `(connection_id, kind)` dus, le joint d'abord ;
--   `public.budget_prend_les_fermetures(p_now, p_limite)` (service_role)  les sessions à fermer chez la banque, prises pour 2 minutes ;
--   `public.budget_note_la_fermeture(p_closure, p_ok, p_now)` (service_role)  succès : `done_at` ; échec : reprise à 1 h, 6 h, 24 h, puis plus rien ;
--   `public.budget_etat_du_reveil(p_now)` (service_role)  l'état du réveil, que la route rend (`cron_alive`) ;
--   `public.budget_bilan_des_lectures(p_now)` (service_role)  le travail encore dû et les consentements sans lecture réussie depuis 48 h ;
--   `private.budget_reveille_la_lecture()`  `pg_cron`, à la minute 5 de chaque heure : appelle `POST /internal/budget/readings` par `pg_net`,
--                                           seulement s'il y a une lecture due ou une fermeture échue ;
--   `private.budget_purge_la_banque()`  `pg_cron`, chaque heure : à `purge_at`, la session s'efface, fermée ou non (le consentement expire seul).
--
-- La réservation (`private.budget_cree_la_lecture`, 0177) reste seule juge : cette liste n'en est que le tri préalable, et un refus de la
-- réservation ne lit rien. Le réveil se sert des deux secrets du coffre du réveil push (`popote_internal_base_url`, `popote_internal_secret`).
--
-- DROITS : une ligne par fonction, ci-dessous ; `private.*` et la table des passes : à personne.
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves. La route que le réveil appelle arrive avec K6b : d'ici là, l'appel
-- rend `404`, n'a aucun effet, et `budget_etat_du_reveil` le dit (`appel_echoue`).
--
-- RETOUR ARRIÈRE :
--   select cron.unschedule('budget-lecture'); select cron.unschedule('budget-banque-purge');   -- si pg_cron est là
--   drop function public.budget_etat_du_reveil(timestamptz), private.budget_reveille_la_lecture(), private.budget_purge_la_banque(),
--     public.budget_bilan_des_lectures(timestamptz),
--     public.budget_note_la_fermeture(uuid, boolean, timestamptz), public.budget_prend_les_fermetures(timestamptz, int),
--     public.budget_lectures_du_jour(timestamptz, int), private.budget_travail_du_depuis(timestamptz),
--     private.budget_lectures_dues(timestamptz), private.budget_creneau(timestamptz);
--   drop table private.budget_reveil_passe;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Une ligne par passe du réveil qui avait du travail, sans identifiant de connexion. `requete_id` : sa réponse est dans `net._http_response`.
create table private.budget_reveil_passe (
  id bigint generated always as identity primary key,
  appelee_le timestamptz not null,
  statut text not null check (statut in ('appelee', 'sans_secret', 'sans_extension', 'erreur')),
  requete_id bigint,
  check ((statut = 'appelee') = (requete_id is not null))
);
alter table private.budget_reveil_passe enable row level security;
alter table private.budget_reveil_passe force row level security;
revoke all on table private.budget_reveil_passe from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on sequence private.budget_reveil_passe_id_seq from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Le créneau qui contient `p_now` et son début : aucune ligne hors créneau. À l'heure de Paris, donc juste aux changements d'heure.
create function private.budget_creneau(p_now timestamptz) returns table (kind text, debut timestamptz)
language sql stable set search_path = '' as $$
  select c.kind, (c.jour + c.heure) at time zone 'Europe/Paris'
    from (select p_now at time zone 'Europe/Paris' as locale) l
    cross join lateral (
      select 'morning'::text, l.locale::date, interval '7 hours'
       where l.locale::time >= time '07:00' and l.locale::time < time '12:00'
      union all
      select 'evening', l.locale::date, interval '21 hours' where l.locale::time >= time '21:00'
      union all
      select 'evening', l.locale::date - 1, interval '21 hours' where l.locale::time < time '03:00'
    ) as c (kind, jour, heure) $$;

-- Les lectures dues à `p_now`, chacune avec l'instant depuis lequel elle l'est (le début du créneau, ou l'échec plus 60 minutes).
-- Une tentative oubliée en cours (plus de 120 secondes, le bail de la réservation) compte comme un échec.
create function private.budget_lectures_dues(p_now timestamptz)
returns table (connection_id uuid, kind text, due_depuis timestamptz, joint boolean, derniere_reussie timestamptz)
language sql stable set search_path = '' as $$
  select c.id, d.kind, d.depuis, c.account_use = 'joint', c.last_ok_read_at
    from private.budget_creneau(p_now) cr
    join public.budget_bank_connection c on c.state in ('connected', 'unreachable')
    cross join lateral (
      select count(*) as tentatives,
             count(*) filter (where r.outcome in ('ok', 'partial')) as reussies,
             count(*) filter (where r.kind = 'retry') as reprises,
             max(coalesce(r.finished_at, r.started_at)) as derniere
        from public.budget_bank_read r
       where r.connection_id = c.id and r.kind in (cr.kind, 'retry') and r.started_at >= cr.debut and r.started_at <= p_now
    ) t
    cross join lateral (
      select case when t.tentatives = 0 then cr.kind when t.reussies = 0 and t.reprises = 0 then 'retry' end as kind,
             case when t.tentatives = 0 then cr.debut else t.derniere + interval '60 minutes' end as depuis
    ) d
   where d.kind is not null and d.depuis <= p_now
     and not exists (select 1 from public.budget_bank_read r
                      where r.connection_id = c.id and r.outcome = 'running' and r.started_at > p_now - interval '120 seconds')
     -- Le blocage et le plafond suivent la personne et la banque, comme à la réservation.
     and not exists (select 1 from public.budget_bank_connection o
                      where o.household_id = c.household_id and o.aspsp_name = c.aspsp_name and o.aspsp_country = c.aspsp_country
                        and o.granted_by is not distinct from c.granted_by and o.background_blocked_until > p_now)
     -- Une reprise devient inutile si une lecture a réussi depuis l'échec (« Actualiser ») ; elle tient dans les 4 requêtes de D7.
     and (d.kind <> 'retry' or (
           not exists (select 1 from public.budget_bank_read r
                        where r.connection_id = c.id and r.outcome in ('ok', 'partial') and r.finished_at > t.derniere)
           and (select coalesce(sum(r.request_count), 0)
                  from public.budget_bank_read r join public.budget_bank_connection o on o.id = r.connection_id
                 where o.household_id = c.household_id and o.aspsp_name = c.aspsp_name and o.aspsp_country = c.aspsp_country
                   and o.granted_by is not distinct from c.granted_by and not r.with_psu and r.started_at > p_now - interval '24 hours')
               + (select count(*) from public.budget_bank_account a where a.connection_id = c.id and a.chosen)
               + case when c.account_use = 'joint' then 1 else 0 end <= 4)) $$;

-- Le travail du réveil : le joint d'abord, puis les perso ; dans chaque groupe, la plus anciennement lue d'abord.
create function public.budget_lectures_du_jour(p_now timestamptz, p_limite int) returns table (connection_id uuid, kind text)
language sql stable security definer set search_path = '' as $$
  select d.connection_id, d.kind
    from private.budget_lectures_dues(p_now) d
   order by d.joint desc, d.derniere_reussie nulls first, d.connection_id
   limit greatest(coalesce(p_limite, 0), 0) $$;

-- Les fermetures échues, prises pour 2 minutes : deux passes simultanées ne ferment pas la même session. Une passe coupée la rend à la suivante.
create function public.budget_prend_les_fermetures(p_now timestamptz, p_limite int) returns setof uuid
language sql volatile security definer set search_path = '' as $$
  update public.budget_bank_closure f
     set next_attempt_at = p_now + interval '2 minutes'
   where f.id in (select g.id from public.budget_bank_closure g
                   where g.done_at is null and g.next_attempt_at <= p_now and g.purge_at > p_now
                   order by g.next_attempt_at, g.id
                   limit greatest(coalesce(p_limite, 0), 0)
                     for update skip locked)
  returning f.id $$;

-- Un échec, trois reprises (1 h, 6 h, 24 h), puis plus rien : la ligne attend `purge_at`.
create function public.budget_note_la_fermeture(p_closure uuid, p_ok boolean, p_now timestamptz) returns void
language sql volatile security definer set search_path = '' as $$
  update public.budget_bank_closure
     set attempts = attempts + 1,
         done_at = case when p_ok then p_now end,
         next_attempt_at = case
           when p_ok then next_attempt_at
           when attempts = 0 then p_now + interval '1 hour'
           when attempts = 1 then p_now + interval '6 hours'
           when attempts = 2 then p_now + interval '24 hours'
           else purge_at
         end
   where id = p_closure and done_at is null and p_ok is not null and p_now is not null $$;

-- Le bilan rendu après une passe : le travail encore dû (une fermeture prise ne l'est plus), et les consentements lisibles sans lecture
-- réussie depuis 48 heures, ou depuis leur branchement s'ils n'en ont jamais eu (le workflow de veille échoue sur l'un comme sur l'autre).
create function public.budget_bilan_des_lectures(p_now timestamptz) returns table (remaining integer, stale integer)
language sql stable security definer set search_path = '' as $$
  select ((select count(*) from private.budget_lectures_dues(p_now))
          + (select count(*) from public.budget_bank_closure f
              where f.done_at is null and f.next_attempt_at <= p_now and f.purge_at > p_now))::integer,
         (select count(*) from public.budget_bank_connection c
           where c.state in ('connected', 'unreachable')
             and coalesce(c.last_ok_read_at, c.created_at) <= p_now - interval '48 hours')::integer $$;

-- L'instant depuis lequel du travail attend le réveil, `null` s'il n'y en a pas.
create function private.budget_travail_du_depuis(p_now timestamptz) returns timestamptz
language sql stable set search_path = '' as $$
  select least(
    (select min(d.due_depuis) from private.budget_lectures_dues(p_now) d),
    (select min(f.next_attempt_at) from public.budget_bank_closure f
      where f.done_at is null and f.next_attempt_at <= p_now and f.purge_at > p_now)) $$;

-- Appelée par `pg_cron` à la minute 5 de chaque heure. N'appelle que s'il y a du travail, jamais deux fois en 55 s, et pas avant 5 minutes
-- après un appel refusé ou encore sans réponse (le délai de `pg_net` est de 60 s). Hors créneau, aucune lecture n'est due : seule une
-- fermeture échue la fait partir. Les objets de `pg_net` et du coffre sont nommés dynamiquement, comme dans 0192.
create function private.budget_reveille_la_lecture() returns void
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_now constant timestamptz := public.maintenant();
  v_dernier record;
  v_statut integer;
  v_url text;
  v_signature text;
  v_requete bigint;
begin
  if private.budget_travail_du_depuis(v_now) is null then
    return;
  end if;
  select p.appelee_le, p.requete_id into v_dernier from private.budget_reveil_passe p order by p.id desc limit 1;
  if found and v_dernier.appelee_le > v_now - interval '55 seconds' then
    return;
  end if;
  if found and v_dernier.requete_id is not null and v_dernier.appelee_le > v_now - interval '5 minutes'
     and pg_catalog.to_regclass('net._http_response') is not null then
    execute 'select r.status_code from net._http_response r where r.id = $1' into v_statut using v_dernier.requete_id;
    if v_statut is distinct from 200 then
      return;
    end if;
  end if;
  if pg_catalog.to_regclass('vault.decrypted_secrets') is null or pg_catalog.to_regnamespace('net') is null then
    insert into private.budget_reveil_passe (appelee_le, statut) values (v_now, 'sans_extension');
    return;
  end if;
  execute $q$select s.decrypted_secret from vault.decrypted_secrets s where s.name = 'popote_internal_base_url' limit 1$q$ into v_url;
  v_signature := private.signe_un_appel_interne('/internal/budget/readings', '{}');
  if coalesce(pg_catalog.btrim(v_url), '') = '' or v_signature is null then
    insert into private.budget_reveil_passe (appelee_le, statut) values (v_now, 'sans_secret');
    return;
  end if;
  begin
    -- Le corps envoyé est le texte de `'{}'::jsonb`, soit exactement les deux octets signés.
    execute $q$select net.http_post(url := $1, body := '{}'::jsonb, timeout_milliseconds := 60000,
                 headers := pg_catalog.jsonb_build_object('Content-Type', 'application/json', 'X-Popote-Signature', $2))$q$
      into v_requete
      using pg_catalog.rtrim(pg_catalog.btrim(v_url), '/') || '/internal/budget/readings', v_signature;
    insert into private.budget_reveil_passe (appelee_le, statut, requete_id) values (v_now, 'appelee', v_requete);
  exception when others then
    insert into private.budget_reveil_passe (appelee_le, statut) values (v_now, 'erreur');
  end;
end $$;

-- L'état du réveil, lu par la route avant sa passe :
--   `inactif_sans_travail` aucune lecture due, aucune fermeture échue ;
--   `jamais_appele`        du travail attend depuis plus de 65 minutes et aucune passe depuis 65 minutes (le job tourne chaque heure) ;
--   `secret_absent`        la dernière passe, après l'arrivée du travail, n'a trouvé ni l'adresse, ni le secret, ni les extensions ;
--   `appel_echoue`         cette passe a échoué, son appel a été refusé, ou il est resté sans réponse plus de 2 minutes ;
--   `ok`                   son appel a reçu 200 ou est en cours, ou le travail est trop neuf pour que le job soit déjà passé.
-- Une passe postérieure à `p_now` n'existe pas encore pour lui : l'horloge de l'appelant fait foi, comme pour le travail dû.
create function public.budget_etat_du_reveil(p_now timestamptz) returns text
language plpgsql stable security definer set search_path = '' as $$
declare
  v_now constant timestamptz := p_now;
  v_depuis constant timestamptz := private.budget_travail_du_depuis(v_now);
  v_dernier record;
  v_statut integer;
  v_repondu boolean := false;
begin
  if v_depuis is null then
    return 'inactif_sans_travail';
  end if;
  select p.appelee_le, p.statut, p.requete_id into v_dernier from private.budget_reveil_passe p
   where p.appelee_le <= v_now order by p.id desc limit 1;
  if v_depuis <= v_now - interval '65 minutes' and (not found or v_dernier.appelee_le <= v_now - interval '65 minutes') then
    return 'jamais_appele';
  end if;
  if not found or v_dernier.appelee_le < v_depuis then
    return 'ok';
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
  if coalesce(v_repondu, false) or v_dernier.appelee_le > v_now - interval '2 minutes' then
    return 'ok';
  end if;
  return 'appel_echoue';
end $$;

-- Chaque heure : les sessions dont `purge_at` est passé s'effacent, fermées ou non ; les passes du réveil de plus de 30 jours aussi.
create function private.budget_purge_la_banque() returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_now constant timestamptz := public.maintenant();
  v_n integer;
begin
  delete from public.budget_bank_closure where purge_at <= v_now;
  get diagnostics v_n = row_count;
  delete from private.budget_reveil_passe where appelee_le < v_now - interval '30 days';
  return v_n;
end $$;

revoke all on function
  private.budget_creneau(timestamptz),
  private.budget_lectures_dues(timestamptz),
  public.budget_lectures_du_jour(timestamptz, int),
  public.budget_prend_les_fermetures(timestamptz, int),
  public.budget_note_la_fermeture(uuid, boolean, timestamptz),
  public.budget_bilan_des_lectures(timestamptz),
  private.budget_travail_du_depuis(timestamptz),
  private.budget_reveille_la_lecture(),
  public.budget_etat_du_reveil(timestamptz),
  private.budget_purge_la_banque()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function
  public.budget_lectures_du_jour(timestamptz, int),
  public.budget_prend_les_fermetures(timestamptz, int),
  public.budget_note_la_fermeture(uuid, boolean, timestamptz),
  public.budget_bilan_des_lectures(timestamptz),
  public.budget_etat_du_reveil(timestamptz)
  to service_role;

/* Planification gardée comme 0192 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('budget-lecture', '5 * * * *', 'select private.budget_reveille_la_lecture()')$q$;
      execute $q$select cron.schedule('budget-banque-purge', '35 * * * *', 'select private.budget_purge_la_banque()')$q$;
    exception when others then
      raise warning 'LES LECTURES PLANIFIÉES NE SONT PAS PLANIFIÉES : % (jobs « budget-lecture » et « budget-banque-purge »).', sqlerrm;
    end;
  else
    raise warning 'LES LECTURES PLANIFIÉES NE SONT PAS PLANIFIÉES : pg_cron est absent. Active-le (Database > Extensions), puis : '
      'select cron.schedule(''budget-lecture'', ''5 * * * *'', ''select private.budget_reveille_la_lecture()''); '
      'select cron.schedule(''budget-banque-purge'', ''35 * * * *'', ''select private.budget_purge_la_banque()''). '
      'Sans eux, la banque n''est lue que par le workflow budget-lectures et les sessions arrêtées ne sont jamais effacées.';
  end if;
end $$;
