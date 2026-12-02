-- ═══════════════════════════════════════════════════════════════════════════
-- 0177 (0.4ter F1b) : la file d'envoi persistante des mails qui comptent.
--
-- Quatre mails seulement passent par elle (demande de nouveau lien, retrait du foyer, départ de l'autre,
-- rappel avant effacement) : la fonction d'effet écrit la ligne DANS SA TRANSACTION (`private.met_en_file`), une
-- tâche l'envoie ensuite, la reprend jusqu'à son échéance utile, puis l'abandonne de façon visible (événement
-- `mail_abandonne`). Sémantique « au moins une fois » : un doublon reste possible si le processus meurt entre
-- l'acceptation par le fournisseur et `confirme_l_envoi`. AUCUNE adresse n'est stockée : `prend_les_mails` la
-- lit chez Auth, et c'est la seule fonction qui la rend.
--
-- COMPATIBLE avec l'appli en ligne : une table neuve, des fonctions neuves, un CHECK élargi.
--
-- RETOUR ARRIÈRE (vider la file d'abord : les mails en attente sont perdus) :
--   select cron.unschedule('mail-outbox-purge');   -- si pg_cron est là
--   drop function public.remet_en_file_les_abandonnes(timestamptz), public.remet_en_file(uuid),
--     public.echec_d_envoi(uuid, uuid), public.confirme_l_envoi(uuid, uuid, text), public.prend_les_mails(integer, uuid[]);
--   drop function private.remet_en_file_les_abandonnes(timestamptz, timestamptz, integer),
--     private.remet_en_file(uuid, timestamptz), private.echec_d_envoi(uuid, uuid, timestamptz),
--     private.prend_les_mails(integer, uuid[], timestamptz), private.purge_mail_outbox(timestamptz, integer),
--     private.efface_les_mails_de(uuid), private.tg_efface_les_mails(), private.met_en_file(text, uuid, uuid[], jsonb, text, timestamptz);
--   drop trigger mail_outbox_efface_les_mails on auth.users; drop table public.mail_outbox;
--   security_event_kind_check : la liste de 0161.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le journal : `mail_abandonne` ────────────────────────────────────────
alter table public.security_event
  drop constraint security_event_kind_check,
  add constraint security_event_kind_check check (kind in (
    'connexion_reussie', 'connexion_ratee', 'connexion_bloquee', 'deconnexion',
    'reauthentification_reussie', 'reauthentification_ratee', 'session_fermee',
    'mot_de_passe_change', 'reinitialisation_demandee', 'reinitialisation_utilisee',
    'invitation_creee', 'invitation_acceptee', 'invitation_revoquee',
    'compte_supprime', 'compte_repris', 'verification_fuites_indisponible',
    'code_demande', 'connexion_par_code', 'cle_ajoutee', 'connexion_par_cle', 'cle_suspecte',
    'cle_supprimee', 'invitation_envoyee', 'invitation_renvoyee', 'mail_abandonne')) not valid;
alter table public.security_event validate constraint security_event_kind_check;

-- ── 2. La table ─────────────────────────────────────────────────────────────
/* `kind` énumère `TypeDeMail` (un test de dérive compare les deux listes). `person_id` : le destinataire (son adresse
   se lit chez Auth à l'envoi). `concerned_persons` : les AUTRES comptes dont le prénom figure dans `params` ;
   `efface_les_mails_de` supprime les lignes où un compte est destinataire OU cité (déclencheur sur `auth.users`, tous
   les chemins d'effacement). `claim` : le jeton de la prise en cours, que `confirme_l_envoi` et `echec_d_envoi`
   exigent (un travailleur dont la réservation a expiré ne peut ni confirmer ni remettre en file la ligne qu'un autre a
   reprise). La clé de dédoublonnage porte la personne destinataire : deux personnes n'ont jamais la même. `params` ne porte que les clés
   de son genre (prénoms et date que le texte exige), 2 Kio au plus, et revient à `{}` dès la remise.
   `deadline_at` : l'échéance utile ; passée, la ligne est abandonnée sans jamais être envoyée. `dropped` : l'avis
   de départ d'une suppression de compte (aucune personne citée), dont les paramètres sont effacés à l'échéance. */
create table public.mail_outbox (
  id                uuid primary key default gen_random_uuid(),
  kind              text not null check (kind in ('demande_de_lien', 'retrait', 'depart_de_l_autre', 'rappel_d_effacement')),
  person_id         uuid not null references auth.users (id) on delete cascade,
  concerned_persons uuid[] not null default '{}' check (cardinality(concerned_persons) <= 5),
  params            jsonb not null default '{}'
    check (jsonb_typeof(params) = 'object' and octet_length(params::text) <= 2048),
  dedupe_key        text not null check (length(dedupe_key) between 1 and 200),
  deadline_at       timestamptz not null,
  state             text not null default 'queued' check (state in ('queued', 'sending', 'sent', 'abandoned', 'dropped')),
  attempts          smallint not null default 0 check (attempts >= 0),
  next_attempt_at   timestamptz not null default now(),
  claimed_until     timestamptz,
  claim             uuid,
  provider_id       text check (length(provider_id) <= 64),
  created_at        timestamptz not null default now(),
  requeued_at       timestamptz,
  abandoned_at      timestamptz,
  sent_at           timestamptz,
  constraint mail_outbox_params_du_genre check (
    case kind
      when 'demande_de_lien' then (params - array['prenom_demandeur']) = '{}'
      when 'retrait' then (params - array['prenom_reste']) = '{}'
      when 'depart_de_l_autre' then (params - array['prenom_parti']) = '{}'
      else (params - array['efface_le']) = '{}'
    end),
  constraint mail_outbox_cles_du_genre check (
    state in ('sent', 'dropped') or case kind
      when 'demande_de_lien' then params ? 'prenom_demandeur'
      when 'retrait' then params ? 'prenom_reste'
      when 'depart_de_l_autre' then params ? 'prenom_parti'
      else params ? 'efface_le'
    end)
);
comment on table public.mail_outbox is
  'File d''envoi des mails qui comptent. Aucune adresse : lue chez Auth à l''envoi. RLS forcée, aucun droit : on n''y accède que par des fonctions.';
create unique index mail_outbox_dedupe_idx on public.mail_outbox (kind, dedupe_key);
create index mail_outbox_person_id_idx on public.mail_outbox (person_id);
create index mail_outbox_concerned_idx on public.mail_outbox using gin (concerned_persons);
create index mail_outbox_dus_idx on public.mail_outbox (next_attempt_at) where state in ('queued', 'sending');

alter table public.mail_outbox enable row level security;
alter table public.mail_outbox force row level security;
revoke all on table public.mail_outbox from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Mettre en file, dans la transaction de l'effet ───────────────────────
create or replace function private.met_en_file(
  p_kind text, p_person uuid, p_concerned uuid[], p_params jsonb, p_dedupe_key text, p_deadline timestamptz
) returns uuid
language sql
volatile
security invoker
set search_path = ''
as $$
  insert into public.mail_outbox (kind, person_id, concerned_persons, params, dedupe_key, deadline_at)
  values (p_kind, p_person, coalesce(p_concerned, '{}'), p_params, p_dedupe_key, p_deadline)
  on conflict (kind, dedupe_key) do nothing
  returning id;
$$;
comment on function private.met_en_file(text, uuid, uuid[], jsonb, text, timestamptz) is
  'Met un mail en file, dans la transaction de l''effet : annulé avec lui. Un second événement de même clé ne met rien en file (rend null).';
revoke all on function private.met_en_file(text, uuid, uuid[], jsonb, text, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 4. Prendre les mails dus ────────────────────────────────────────────────
/* D'abord l'abandon : toute ligne due dont l'échéance est passée n'est JAMAIS envoyée (événement `mail_abandonne` ;
   l'avis de départ d'une suppression de compte, sans personne citée, passe à `dropped`, paramètres effacés, sans
   événement). Puis la prise : GLOBALE et bornée, jamais d'une ligne échue, `for update skip locked` (deux travailleurs ne prennent jamais la
   même ligne) ; `p_indice` (les lignes qu'une route vient d'écrire) ne fait que passer en tête. */
create or replace function private.prend_les_mails(p_limite integer, p_indice uuid[], p_now timestamptz)
returns table (id uuid, kind text, adresse text, params jsonb, claim uuid)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_ligne public.mail_outbox%rowtype;
begin
  if p_limite is null or p_limite < 1 or p_limite > 100 then
    raise exception 'prend_les_mails : la limite est entre 1 et 100' using errcode = '22023';
  end if;
  for v_ligne in
    select m.* from public.mail_outbox m
     where m.state in ('queued', 'sending') and m.deadline_at <= p_now
       and (m.state = 'queued' or m.claimed_until < p_now)
     order by m.deadline_at
     limit 100
       for update skip locked
  loop
    if v_ligne.kind = 'depart_de_l_autre' and cardinality(v_ligne.concerned_persons) = 0 then
      update public.mail_outbox m set state = 'dropped', params = '{}', claimed_until = null, claim = null where m.id = v_ligne.id;
    else
      update public.mail_outbox m
         set state = 'abandoned', abandoned_at = p_now, claimed_until = null, claim = null where m.id = v_ligne.id;
      perform private.ecrit_evenement('mail_abandonne', v_ligne.person_id, null, null, null, null, null);
    end if;
  end loop;
  return query
  with dus as (
    select m.id as ligne
      from public.mail_outbox m
     where m.deadline_at > p_now
       and ((m.state = 'queued' and m.next_attempt_at <= p_now)
            or (m.state = 'sending' and m.claimed_until < p_now))
     order by (m.id = any (coalesce(p_indice, '{}'))) desc, m.next_attempt_at
     limit p_limite
       for update skip locked
  ), pris as (
    update public.mail_outbox m
       set state = 'sending', attempts = m.attempts + 1, claim = pg_catalog.gen_random_uuid(),
           claimed_until = p_now + interval '1 minute' + p_limite * interval '25 seconds'
      from dus
     where m.id = dus.ligne
    returning m.id, m.kind, m.person_id, m.params, m.next_attempt_at, m.claim
  )
  select p.id, p.kind, u.email::text, p.params, p.claim
    from pris p
    join auth.users u on u.id = p.person_id
   order by (p.id = any (coalesce(p_indice, '{}'))) desc, p.next_attempt_at;
end;
$$;
revoke all on function private.prend_les_mails(integer, uuid[], timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.prend_les_mails(p_limite integer, p_indice uuid[] default null)
returns table (id uuid, kind text, adresse text, params jsonb, claim uuid)
language sql
volatile
security definer
set search_path = ''
as $$
  select * from private.prend_les_mails(p_limite, p_indice, pg_catalog.now());
$$;
comment on function public.prend_les_mails(integer, uuid[]) is
  'Prend les mails dus (abandonne d''abord ceux dont l''échéance est passée) : id, genre, adresse, paramètres. La SEULE fonction qui rend une adresse. popote_api seul.';
revoke all on function public.prend_les_mails(integer, uuid[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.prend_les_mails(integer, uuid[]) to popote_api;

-- ── 5. Confirmer, échouer, remettre en file ─────────────────────────────────
create or replace function public.confirme_l_envoi(p_id uuid, p_claim uuid, p_provider_id text)
returns boolean
language sql
volatile
security definer
set search_path = ''
as $$
  with fait as (
    update public.mail_outbox m
       set state = 'sent', sent_at = pg_catalog.now(), provider_id = p_provider_id, params = '{}', claimed_until = null,
           claim = null
     where m.id = p_id and m.state = 'sending' and m.claim = p_claim
    returning 1
  )
  select exists (select 1 from fait);
$$;
comment on function public.confirme_l_envoi(uuid, uuid, text) is
  'Marque un mail pris comme envoyé : garde l''identifiant du fournisseur et efface les paramètres. popote_api seul.';
revoke all on function public.confirme_l_envoi(uuid, uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.confirme_l_envoi(uuid, uuid, text) to popote_api;

/* Reprise à 1, 5, 30 minutes, puis toutes les 6 heures, jusqu'à l'échéance (le prochain `prend_les_mails` abandonne). */
create or replace function private.echec_d_envoi(p_id uuid, p_claim uuid, p_now timestamptz)
returns boolean
language sql
volatile
security definer
set search_path = ''
as $$
  with fait as (
    update public.mail_outbox m
       set state = 'queued', claimed_until = null, claim = null,
           next_attempt_at = p_now + case m.attempts when 1 then interval '1 minute'
                                                     when 2 then interval '5 minutes'
                                                     when 3 then interval '30 minutes'
                                                     else interval '6 hours' end
     where m.id = p_id and m.state = 'sending' and m.claim = p_claim
    returning 1
  )
  select exists (select 1 from fait);
$$;
revoke all on function private.echec_d_envoi(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.echec_d_envoi(p_id uuid, p_claim uuid)
returns boolean
language sql
volatile
security definer
set search_path = ''
as $$
  select private.echec_d_envoi(p_id, p_claim, pg_catalog.now());
$$;
comment on function public.echec_d_envoi(uuid, uuid) is
  'Un envoi a échoué : la ligne repart en file (1, 5, 30 minutes, puis 6 heures). popote_api seul.';
revoke all on function public.echec_d_envoi(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.echec_d_envoi(uuid, uuid) to popote_api;

/* Seule une ligne `abandoned` repasse en file, avec une échéance de la même durée ; jamais une ligne `dropped`
   (elle n'a plus de paramètres). */
create or replace function private.remet_en_file(p_id uuid, p_now timestamptz)
returns boolean
language sql
volatile
security definer
set search_path = ''
as $$
  with fait as (
    update public.mail_outbox m
       set state = 'queued', attempts = 0, requeued_at = p_now, next_attempt_at = p_now, abandoned_at = null,
           deadline_at = p_now + greatest(m.deadline_at - coalesce(m.requeued_at, m.created_at), interval '1 hour')
     where m.id = p_id and m.state = 'abandoned'
    returning 1
  )
  select exists (select 1 from fait);
$$;
revoke all on function private.remet_en_file(uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.remet_en_file(p_id uuid)
returns boolean
language sql
volatile
security definer
set search_path = ''
as $$
  select private.remet_en_file(p_id, pg_catalog.now());
$$;
comment on function public.remet_en_file(uuid) is
  'Remet en file une ligne abandonnée (jamais une ligne dropped). popote_api seul.';
revoke all on function public.remet_en_file(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.remet_en_file(uuid) to popote_api;

create or replace function private.remet_en_file_les_abandonnes(p_depuis timestamptz, p_now timestamptz, p_lot integer)
returns integer
language sql
volatile
security definer
set search_path = ''
as $$
  with lot as (
    select m.id from public.mail_outbox m
     where m.state = 'abandoned' and m.abandoned_at >= p_depuis
     order by m.abandoned_at
     limit least(greatest(p_lot, 1), 500)
       for update skip locked
  ), fait as (
    select private.remet_en_file(lot.id, p_now) as ok from lot
  )
  select count(*)::integer from fait where ok;
$$;
revoke all on function private.remet_en_file_les_abandonnes(timestamptz, timestamptz, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.remet_en_file_les_abandonnes(p_depuis timestamptz)
returns integer
language sql
volatile
security definer
set search_path = ''
as $$
  select private.remet_en_file_les_abandonnes(p_depuis, pg_catalog.now(), 200);
$$;
comment on function public.remet_en_file_les_abandonnes(timestamptz) is
  'Remet en file, par lot de 200 au plus, les lignes abandonnées depuis la date ; rend leur nombre. popote_api seul.';
revoke all on function public.remet_en_file_les_abandonnes(timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.remet_en_file_les_abandonnes(timestamptz) to popote_api;

-- ── 6. Effacer avec un compte, purger ───────────────────────────────────────
/* Les lignes dont le compte est destinataire OU cité disparaissent avec lui. */
create or replace function private.efface_les_mails_de(p_person uuid)
returns integer
language sql
volatile
security definer
set search_path = ''
as $$
  with parties as (
    delete from public.mail_outbox m
     where m.person_id = p_person or m.concerned_persons @> array[p_person]
    returning 1
  )
  select count(*)::integer from parties;
$$;
revoke all on function private.efface_les_mails_de(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Tous les chemins d'effacement d'un compte (`delete_my_account`, la suppression dans Auth, F3) passent par `auth.users` :
   les lignes qui citent le compte partent avec lui, pas seulement celles qui lui sont adressées (cascade). */
create or replace function private.tg_efface_les_mails()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  perform private.efface_les_mails_de(old.id);
  return old;
end;
$$;
revoke all on function private.tg_efface_les_mails()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger mail_outbox_efface_les_mails after delete on auth.users
  for each row execute function private.tg_efface_les_mails();

/* Sept jours après l'envoi ; les abandonnées et les `dropped` 30 jours après la création ou la dernière
   remise en file : une ligne remise en file le jour 29 n'est pas purgée le jour 30. */
create or replace function private.purge_mail_outbox(p_now timestamptz, p_lot integer)
returns integer
language sql
volatile
security definer
set search_path = ''
as $$
  with parties as (
    delete from public.mail_outbox m
     where m.id in (
       select o.id from public.mail_outbox o
        where (o.state = 'sent' and o.sent_at < p_now - interval '7 days')
           or (o.state in ('abandoned', 'dropped')
               and greatest(o.created_at, coalesce(o.requeued_at, o.created_at)) < p_now - interval '30 days')
        limit p_lot)
    returning 1
  )
  select count(*)::integer from parties;
$$;
revoke all on function private.purge_mail_outbox(timestamptz, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function private.purge_mail_outbox()
returns integer
language sql
volatile
security definer
set search_path = ''
as $$
  select private.purge_mail_outbox(pg_catalog.now(), 1000);
$$;
revoke all on function private.purge_mail_outbox()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Planification gardée comme 0142 : sans `pg_cron`, la migration passe et un avertissement le dit. 03 h 41 UTC. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('mail-outbox-purge', '41 3 * * *', 'select private.purge_mail_outbox()')$q$;
    exception when others then
      raise warning 'LA PURGE DE LA FILE D''ENVOI N''EST PAS PLANIFIÉE : % (job « mail-outbox-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DE LA FILE D''ENVOI N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > '
      'Extensions), puis : select cron.schedule(''mail-outbox-purge'', ''41 3 * * *'', ''select private.purge_mail_outbox()'').';
  end if;
end $$;
