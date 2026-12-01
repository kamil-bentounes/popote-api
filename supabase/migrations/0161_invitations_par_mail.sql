-- ═══════════════════════════════════════════════════════════════════════════
-- 0161 · L'INVITATION PAR MAIL, CÔTÉ HÔTE : LA CRÉATION, L'ENVOI ET L'OUVERTURE (0.4bis S12a ; spec § 4, § 3.6)
--
-- L'hôte saisit un prénom et une adresse ; le lien part par mail APRÈS la réponse. Cette migration pose les
-- colonnes de `invite_link`, la création (`cree_invitation_par_mail`), le compte rendu de l'envoi (`note_l_envoi`)
-- et la lecture du lien par l'invité (`ouvre_une_invitation`). La liste, le renvoi, le lien de secours et le retrait
-- viennent en 0162.
--
--  1. UN LIEN EN ATTENTE PAR (FOYER, ADRESSE). Index unique partiel ; un lien échu pour la même adresse se révoque,
--     sous le verrou du foyer, avant l'insertion. Un lien échu depuis moins de sept jours (grâce) compte comme en
--     attente tant qu'il n'est pas remplacé : il reste renvoyable.
--  2. DIX PAR 24 H GLISSANTES, RÉVOQUÉS COMPRIS, comme 0142, sous le même verrou consultatif du foyer ; foyer complet
--     refusé (`private.places_du_foyer`, la seule source du chiffre deux).
--  3. L'ADRESSE DE L'INVITÉ EST UNE DONNÉE PERSONNELLE : écrite ici seulement, jamais dans un journal ni dans la
--     table d'idempotence ; effacée par la purge nocturne quand le lien est accepté, révoqué ou échu depuis sept jours
--     (le retrait et l'acceptation l'effacent aussitôt). Le prénom reste jusqu'à la purge du lien.
--  4. « ACCEPTÉ PAR SCALEWAY » N'EST PAS « REMIS » : `mail_state` vaut `queued`, `accepted_by_provider` ou `failed`.
--  5. LE CHECK D'ÉCHÉANCE S'ÉLARGIT (sept jours de vie, trois renvois, la grâce, de la marge : 56 jours).
--
-- DROITS : `authenticated` seul pour la création et le compte rendu (contexte « personne », `auth.uid()`) ;
-- `popote_api` et `service_role` pour l'ouverture (route publique). Pas d'horloge pour une personne (B19) : la
-- variante à `p_now` est dans `private`, fermée à tous.
--
-- COMPATIBLE avec l'appli en ligne et l'API déjà déployée : des colonnes sans obligation, un CHECK relâché, des
-- fonctions de noms neufs ; `cree_invitation`, `mes_invitations`, `revoque_invitation`, `etat_invitation` (0142 à
-- 0144) sont intactes. `purge_invite_link` garde sa signature.
--
-- Retour arrière (sans perte pour l'appli) :
--   drop function public.ouvre_une_invitation(bytea), public.note_l_envoi(uuid, text),
--     public.cree_invitation_par_mail(bytea, text, text),
--     private.cree_invitation_par_mail(uuid, bytea, text, text, timestamptz), private.places_du_foyer();
--   drop index public.invite_link_une_attente_par_adresse_idx;
--   alter table public.invite_link drop constraint invite_link_check;
--   alter table public.invite_link add constraint invite_link_check
--     check (expires_at > created_at and expires_at <= created_at + interval '7 days') not valid;
--   alter table public.invite_link drop column invited_first_name, drop column invited_email,
--     drop column mail_state, drop column mail_sent_at, drop column last_sent_at, drop column resend_count,
--     drop column opened_at, drop column delivered_by_host, drop column renewal_requested_at,
--     drop column renewal_mail_queued_at;
--   security_event_kind_check : la liste de 0155 ; purge_invite_link : le corps de 0142.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le journal : `invitation_envoyee`, `invitation_renvoyee` ─────────────
alter table public.security_event
  drop constraint security_event_kind_check,
  add constraint security_event_kind_check check (kind in (
    'connexion_reussie', 'connexion_ratee', 'connexion_bloquee', 'deconnexion',
    'reauthentification_reussie', 'reauthentification_ratee', 'session_fermee',
    'mot_de_passe_change', 'reinitialisation_demandee', 'reinitialisation_utilisee',
    'invitation_creee', 'invitation_acceptee', 'invitation_revoquee',
    'compte_supprime', 'compte_repris', 'verification_fuites_indisponible',
    'code_demande', 'connexion_par_code', 'cle_ajoutee', 'connexion_par_cle', 'cle_suspecte',
    'cle_supprimee', 'invitation_envoyee', 'invitation_renvoyee')) not valid;
alter table public.security_event validate constraint security_event_kind_check;

-- ── 2. Les colonnes de l'invitation par mail ────────────────────────────────
alter table public.invite_link
  add column invited_first_name text,
  add column invited_email text,
  add column mail_state text,
  add column mail_sent_at timestamptz,
  add column last_sent_at timestamptz,
  add column resend_count smallint not null default 0,
  add column opened_at timestamptz,
  add column delivered_by_host boolean not null default false,
  add column renewal_requested_at timestamptz,
  add column renewal_mail_queued_at timestamptz;

alter table public.invite_link
  add constraint invite_link_prenom_check check (invited_first_name is null or (
    char_length(invited_first_name) between 1 and 30
    and invited_first_name = normalize(invited_first_name, NFC)
    and invited_first_name ~ '\S'
    and invited_first_name !~ '[0-9<>@/:()\\[:cntrl:]\u00a0\u00ad\u115f\u1160\u200b-\u200f\u2028-\u202e\u2060-\u2064\u2800\u3164\ufeff\uffa0]')),
  add constraint invite_link_adresse_check check (invited_email is null or (
    char_length(invited_email) between 3 and 254
    and invited_email = lower(btrim(invited_email))
    and invited_email ~ '^[a-z0-9!#$%&''*+/=?^_`{|}~-]+(\.[a-z0-9!#$%&''*+/=?^_`{|}~-]+)*@[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$')),
  add constraint invite_link_mail_state_check
    check (mail_state is null or mail_state in ('queued', 'accepted_by_provider', 'failed')),
  add constraint invite_link_resend_count_check check (resend_count between 0 and 3);

alter table public.invite_link
  drop constraint invite_link_check,
  add constraint invite_link_check
    check (expires_at > created_at and expires_at <= created_at + interval '56 days') not valid;
alter table public.invite_link validate constraint invite_link_check;

create unique index invite_link_une_attente_par_adresse_idx
  on public.invite_link (household_id, invited_email)
  where revoked_at is null and accepted_at is null and invited_email is not null;

-- ── 3. La seule source du nombre de places d'un foyer ───────────────────────
create or replace function private.places_du_foyer()
returns integer
language sql
immutable
set search_path = ''
as $$ select 2 $$;
comment on function private.places_du_foyer() is 'Le nombre de membres d''un foyer : deux.';
revoke all on function private.places_du_foyer()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 4. La création, variante à horloge (B19) ────────────────────────────────
/* Rend `creee` (avec la ligne et le prénom de l'hôte), `aucun_foyer`, `foyer_complet`, `quota` (avec l'attente en
   secondes) ou `deja_en_attente`. Le prénom arrive filtré par l'API ; la base le revérifie (CHECK). L'adresse est celle
   que l'API a normalisée. Les liens échus pour la même adresse sont révoqués avant l'insertion. */
create or replace function private.cree_invitation_par_mail(
  p_person uuid, p_hash bytea, p_first_name text, p_email text, p_now timestamptz
) returns table (
  etat text, id uuid, created_at timestamptz, expires_at timestamptz, attente integer, host_first_name text
)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  c_quota constant integer := 10;
  v_foyer uuid;
  v_nombre integer;
  v_libere timestamptz;
  v_id uuid;
  v_hote text;
  v_echu uuid;
begin
  if p_person is null or p_now is null or p_hash is null or pg_catalog.octet_length(p_hash) <> 32
     or p_first_name is null or p_email is null then
    raise exception 'Personne, empreinte de 32 octets, prénom, adresse et instant sont obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  select p.household_id, nullif(pg_catalog.btrim(p.display_name), '') into v_foyer, v_hote
    from public.user_profile p where p.id = p_person;
  if v_foyer is null then
    return query select 'aucun_foyer'::text, null::uuid, null::timestamptz, null::timestamptz, null::integer,
      null::text;
    return;
  end if;

  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('invitation'), pg_catalog.hashtext(v_foyer::text));

  if (select pg_catalog.count(*) from public.user_profile p where p.household_id = v_foyer)
     >= private.places_du_foyer() then
    return query select 'foyer_complet'::text, null::uuid, null::timestamptz, null::timestamptz, null::integer,
      null::text;
    return;
  end if;

  select pg_catalog.count(*) into v_nombre
    from public.invite_link l
   where l.household_id = v_foyer and l.created_at > p_now - interval '24 hours';
  if v_nombre >= c_quota then
    select l.created_at + interval '24 hours' into v_libere
      from public.invite_link l
     where l.household_id = v_foyer and l.created_at > p_now - interval '24 hours'
     order by l.created_at desc
    offset c_quota - 1 limit 1;
    return query select 'quota'::text, null::uuid, null::timestamptz, null::timestamptz,
      greatest(1, pg_catalog.ceil(extract(epoch from v_libere - p_now))::integer), null::text;
    return;
  end if;

  -- Un lien échu pour la même adresse cède la place ; un lien encore valide la garde.
  for v_echu in
    with echus as (
      update public.invite_link l
         set revoked_at = p_now, invited_email = null
       where l.household_id = v_foyer and l.invited_email = p_email
         and l.revoked_at is null and l.accepted_at is null and l.expires_at <= p_now
      returning l.id)
    select e.id from echus e
  loop
    perform private.ecrit_evenement('invitation_revoquee', p_person, null, v_echu);
  end loop;
  if exists (
    select 1 from public.invite_link l
     where l.household_id = v_foyer and l.invited_email = p_email
       and l.revoked_at is null and l.accepted_at is null
  ) then
    return query select 'deja_en_attente'::text, null::uuid, null::timestamptz, null::timestamptz, null::integer,
      null::text;
    return;
  end if;

  insert into public.invite_link as l (
    household_id, created_by, token_hash, created_at, expires_at,
    invited_first_name, invited_email, mail_state, last_sent_at
  ) values (
    v_foyer, p_person, p_hash, p_now, p_now + interval '7 days', p_first_name, p_email, 'queued', p_now
  ) returning l.id into v_id;
  perform private.ecrit_evenement('invitation_creee', p_person, null, v_id);
  return query select 'creee'::text, v_id, p_now, p_now + interval '7 days', null::integer, v_hote;
end;
$$;
comment on function private.cree_invitation_par_mail(uuid, bytea, text, text, timestamptz) is
  'Variante à horloge de public.cree_invitation_par_mail, pour les tests et l''administrateur : aucun rôle applicatif ne l''exécute.';
revoke all on function private.cree_invitation_par_mail(uuid, bytea, text, text, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 5. La création, version de la personne ──────────────────────────────────
create or replace function public.cree_invitation_par_mail(p_hash bytea, p_first_name text, p_email text)
returns table (
  etat text, id uuid, created_at timestamptz, expires_at timestamptz, attente integer, host_first_name text
)
language plpgsql
volatile
security definer
set search_path = ''
as $$
begin
  if auth.uid() is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  return query select * from private.cree_invitation_par_mail(
    auth.uid(), p_hash, p_first_name, p_email, pg_catalog.now());
end;
$$;
comment on function public.cree_invitation_par_mail(bytea, text, text) is
  'Crée une invitation par mail pour le foyer de la personne du contexte (10 par 24 h glissantes, révoquées comprises, un lien en attente par adresse). Exécutable par authenticated seul.';
revoke all on function public.cree_invitation_par_mail(bytea, text, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cree_invitation_par_mail(bytea, text, text) to authenticated;

-- ── 6. Le compte rendu de l'envoi ───────────────────────────────────────────
/* Une transaction courte, après l'envoi : `accepted_by_provider` ou `failed`, seulement depuis `queued`, pour un lien
   encore en attente du foyer de la personne. Rend vrai si la ligne a bougé. */
create or replace function public.note_l_envoi(p_id uuid, p_state text)
returns boolean
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
  v_id uuid;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_id is null or p_state is null or p_state not in ('accepted_by_provider', 'failed') then
    raise exception 'Identifiant et état (accepted_by_provider ou failed) obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  update public.invite_link l
     set mail_state = p_state,
         mail_sent_at = case when p_state = 'accepted_by_provider' then pg_catalog.now() else l.mail_sent_at end
   where l.id = p_id
     and l.household_id = (select p.household_id from public.user_profile p where p.id = v_person)
     and l.mail_state = 'queued'
     and l.revoked_at is null
     and l.accepted_at is null
  returning l.id into v_id;
  if v_id is null then
    return false;
  end if;
  if p_state = 'accepted_by_provider' then
    perform private.ecrit_evenement('invitation_envoyee', v_person, null, v_id);
  end if;
  return true;
end;
$$;
comment on function public.note_l_envoi(uuid, text) is
  'Note le sort d''un envoi (accepted_by_provider ou failed) sur un lien en attente du foyer de la personne ; vrai si noté. authenticated seul.';
revoke all on function public.note_l_envoi(uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.note_l_envoi(uuid, text) to authenticated;

-- ── 7. L'ouverture du lien par l'invité ─────────────────────────────────────
/* Dit l'état du lien et pose `opened_at` au premier passage valide (jamais pour un lien échu, utilisé ou révoqué).
   Le prénom de l'hôte n'est rendu que pour un lien valide ou échu depuis moins de sept jours (« {Hôte} reçoit ta
   demande ») ; jamais l'adresse. Un jeton inconnu rend `inconnue` et rien d'autre. */
create or replace function public.ouvre_une_invitation(p_hash bytea)
returns table (
  etat text, host_first_name text, invited_first_name text, expires_at timestamptz, delivered_by_host boolean
)
language plpgsql
volatile
security definer
set search_path = ''
as $$
begin
  update public.invite_link l
     set opened_at = pg_catalog.now()
   where l.token_hash = p_hash and l.opened_at is null
     and l.accepted_at is null and l.revoked_at is null and l.expires_at > pg_catalog.now();
  return query
  select e.etat, case when e.montre_l_hote then nullif(pg_catalog.btrim(p.display_name), '') end,
         e.invited_first_name, e.expires_at, e.delivered_by_host
    from (
      select case
               when l.accepted_at is not null then 'utilisee'
               when l.revoked_at is not null then 'revoquee'
               when l.expires_at <= pg_catalog.now() then 'expiree'
               else 'valide'
             end as etat,
             (l.accepted_at is null and l.revoked_at is null
              and l.expires_at + interval '7 days' > pg_catalog.now()) as montre_l_hote,
             l.created_by, l.invited_first_name, l.expires_at, l.delivered_by_host
        from public.invite_link l
       where l.token_hash = p_hash
    ) e
    left join public.user_profile p on p.id = e.created_by
  union all
  select 'inconnue', null, null, null::timestamptz, false
   where not exists (select 1 from public.invite_link l2 where l2.token_hash = p_hash);
end;
$$;
comment on function public.ouvre_une_invitation(bytea) is
  'État d''un lien par l''empreinte de son jeton, les prénoms et delivered_by_host ; pose opened_at au premier passage valide. popote_api et service_role.';
revoke all on function public.ouvre_une_invitation(bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ouvre_une_invitation(bytea) to popote_api, service_role;

-- ── 8. La purge : l'adresse part avant le lien ──────────────────────────────
/* Même signature qu'en 0142. En plus : efface l'adresse d'un lien accepté, révoqué ou échu depuis sept jours. */
create or replace function private.purge_invite_link(p_now timestamptz default now(), p_lot integer default 5000)
returns integer
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_total integer := 0;
  v_lot integer;
  v_adresses integer := 0;
begin
  if p_lot is null or p_lot < 1 then
    raise exception 'La taille du lot doit être positive.' using errcode = 'invalid_parameter_value';
  end if;
  loop
    update public.invite_link
       set invited_email = null
     where invite_link.id in (
       select l.id from public.invite_link l
        where l.invited_email is not null
          and (l.accepted_at is not null or l.revoked_at is not null or l.expires_at < p_now - interval '7 days')
        order by l.id
        limit p_lot
          for update skip locked);
    get diagnostics v_lot = row_count;
    v_adresses := v_adresses + v_lot;
    exit when v_lot < p_lot;
  end loop;
  loop
    delete from public.invite_link
     where invite_link.id in (
       select l.id from public.invite_link l
        where least(l.expires_at, coalesce(l.revoked_at, 'infinity'), coalesce(l.accepted_at, 'infinity'))
              < p_now - interval '30 days'
        order by l.id
        limit p_lot
          for update skip locked);
    get diagnostics v_lot = row_count;
    v_total := v_total + v_lot;
    exit when v_lot < p_lot;
  end loop;
  raise notice 'purge des liens d''invitation : % adresse(s) effacee(s), % ligne(s) effacee(s)', v_adresses, v_total;
  return v_total;
end;
$$;
comment on function private.purge_invite_link(timestamptz, integer) is
  'Efface l''adresse des liens finis (acceptés, révoqués, échus depuis sept jours), puis les liens dont la fin de vie date de plus de 30 jours, par lots ; rend le nombre de liens effacés. Lancée chaque nuit par pg_cron.';
revoke all on function private.purge_invite_link(timestamptz, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
