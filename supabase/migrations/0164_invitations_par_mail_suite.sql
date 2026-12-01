-- ═══════════════════════════════════════════════════════════════════════════
-- 0164 · L'INVITATION PAR MAIL, CÔTÉ HÔTE : LA LISTE, LE RENVOI, LE LIEN DE SECOURS, LE RETRAIT (0.4bis S12b)
--
-- Suite de 0161. Contexte « personne » (`auth.uid()`), `authenticated` seul ; aucun paramètre ne désigne un foyer :
-- un lien d'un autre foyer est « inconnu », jamais révélé, jamais touché. Les écritures prennent le verrou
-- consultatif d'invitation du foyer (le même que la création), puis la ligne : foyer, invitation, personne, lignes.
--
--  - `liste_les_invitations` : les liens ni acceptés ni révoqués dont l'échéance date de moins de sept jours (la grâce),
--    plus les acceptés des 30 derniers jours. Statut calculé : `accepted`, `expired`, `opened`, `sent`. L'adresse n'est
--    rendue que pour un lien en attente. Un envoi `queued` depuis plus de cinq minutes se lit `failed` (le processus a
--    pu mourir avant `note_l_envoi`).
--  - `renvoie_une_invitation` : trois renvois au plus, dix minutes d'écart ; remplace le jeton (l'ancien lien répond
--    404), prolonge de sept jours (un lien échu en grâce ressuscite), remet l'ouverture et `delivered_by_host` à zéro.
--  - `donne_un_lien` : remplace le jeton, prolonge, pose `delivered_by_host` : l'invité devra taper un code. Ne compte
--    pas comme un renvoi et n'envoie rien.
--  - `retire_une_invitation` : révoque, efface l'adresse aussitôt, même un lien échu en grâce.
--  - `termine_invitation` (0144, même signature et mêmes droits) : efface l'adresse à l'acceptation.
--  - Un renvoi ou un lien de secours ne prolonge jamais au-delà de 56 jours de vie : 409 `invitation_terminee`.
--
-- COMPATIBLE avec l'API déjà déployée : fonctions de noms neufs ; `mes_invitations` et `revoque_invitation` restent
-- (retirées en S15).
--
-- Retour arrière :
--   termine_invitation : le corps de 0144 (sans `invited_email = null`).
--   drop function public.liste_les_invitations(integer, timestamptz, uuid),
--     public.renvoie_une_invitation(uuid, bytea), public.donne_un_lien(uuid, bytea), public.retire_une_invitation(uuid);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. La liste ─────────────────────────────────────────────────────────────
create or replace function public.liste_les_invitations(
  p_limit integer default 20, p_after_created timestamptz default null, p_after_id uuid default null
) returns table (
  id uuid, created_at timestamptz, expires_at timestamptz, first_name text, email text, status text,
  mail_state text, last_sent_at timestamptz, resend_count integer, renewal_requested_at timestamptz
)
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
  v_foyer uuid;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_limit is null or p_limit < 1 or p_limit > 101 then
    raise exception 'La taille de page doit valoir de 1 à 101.' using errcode = 'invalid_parameter_value';
  end if;
  select p.household_id into v_foyer from public.user_profile p where p.id = v_person;
  if v_foyer is null then
    return;
  end if;
  return query
  select l.id, l.created_at, l.expires_at, l.invited_first_name,
         case when l.accepted_at is null then l.invited_email end,
         case
           when l.accepted_at is not null then 'accepted'
           when l.expires_at <= pg_catalog.now() then 'expired'
           when l.opened_at is not null then 'opened'
           else 'sent'
         end,
         case
           when l.mail_state = 'queued' and l.last_sent_at < pg_catalog.now() - interval '5 minutes' then 'failed'
           else l.mail_state
         end,
         l.last_sent_at, l.resend_count::integer, l.renewal_requested_at
    from public.invite_link l
   where l.household_id = v_foyer
     and l.revoked_at is null
     and (l.accepted_at > pg_catalog.now() - interval '30 days'
          or (l.accepted_at is null and l.expires_at > pg_catalog.now() - interval '7 days'))
     and (p_after_created is null or (l.created_at, l.id) < (p_after_created, p_after_id))
   order by l.created_at desc, l.id desc
   limit p_limit;
end;
$$;
comment on function public.liste_les_invitations(integer, timestamptz, uuid) is
  'Les invitations du foyer de la personne du contexte : en attente ou échues depuis moins de sept jours, acceptées depuis 30 jours. Jamais le jeton ni l''empreinte. authenticated seul.';
revoke all on function public.liste_les_invitations(integer, timestamptz, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.liste_les_invitations(integer, timestamptz, uuid) to authenticated;

-- ── 2. Le renvoi et le lien de secours : la lecture sous verrou ─────────────
/* Le lien visé, sous le verrou d'invitation du foyer puis la ligne ; rien si le lien n'est pas du foyer de la personne.
   Un lien accepté, révoqué, échu depuis plus de sept jours, ou dont une prolongation de sept jours dépasserait les 56
   jours de vie maximale (le `CHECK` d'échéance), n'est plus renvoyable (`terminee`). */
create or replace function private.verrouille_une_invitation(p_person uuid, p_id uuid, p_now timestamptz)
returns table (etat text, foyer uuid)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_foyer uuid;
  v_ligne public.invite_link;
begin
  select p.household_id into v_foyer from public.user_profile p where p.id = p_person;
  if v_foyer is null then
    return query select 'inconnue'::text, null::uuid;
    return;
  end if;
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('invitation'), pg_catalog.hashtext(v_foyer::text));
  select l.* into v_ligne from public.invite_link l where l.id = p_id and l.household_id = v_foyer for update;
  if not found then
    return query select 'inconnue'::text, null::uuid;
  elsif v_ligne.accepted_at is not null or v_ligne.revoked_at is not null
     or v_ligne.expires_at + interval '7 days' <= p_now
     or p_now + interval '7 days' > v_ligne.created_at + interval '56 days' then
    return query select 'terminee'::text, v_foyer;
  else
    return query select 'ok'::text, v_foyer;
  end if;
end;
$$;
revoke all on function private.verrouille_une_invitation(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Renvoyer ─────────────────────────────────────────────────────────────
/* Rend `renvoyee` (avec l'adresse, les prénoms et l'échéance, de quoi écrire le mail), `inconnue`, `terminee`,
   `epuisee` (trois renvois faits) ou `trop_proche` (avec l'attente en secondes). */
create or replace function private.renvoie_une_invitation(
  p_person uuid, p_id uuid, p_new_hash bytea, p_now timestamptz
) returns table (
  etat text, attente integer, email text, invited_first_name text, host_first_name text, expires_at timestamptz
)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_etat text;
  v_ligne public.invite_link;
  v_hote text;
  v_prochain timestamptz;
begin
  if p_person is null or p_id is null or p_now is null or p_new_hash is null
     or pg_catalog.octet_length(p_new_hash) <> 32 then
    raise exception 'Personne, lien, empreinte de 32 octets et instant sont obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  select v.etat into v_etat from private.verrouille_une_invitation(p_person, p_id, p_now) v;
  if v_etat <> 'ok' then
    return query select v_etat, null::integer, null::text, null::text, null::text, null::timestamptz;
    return;
  end if;
  select l.* into v_ligne from public.invite_link l where l.id = p_id;
  if v_ligne.invited_email is null then
    return query select 'terminee'::text, null::integer, null::text, null::text, null::text, null::timestamptz;
    return;
  end if;
  if v_ligne.resend_count >= 3 then
    return query select 'epuisee'::text, null::integer, null::text, null::text, null::text, null::timestamptz;
    return;
  end if;
  v_prochain := v_ligne.last_sent_at + interval '10 minutes';
  if v_prochain > p_now then
    return query select 'trop_proche'::text, greatest(1, pg_catalog.ceil(extract(epoch from v_prochain - p_now))::integer),
      null::text, null::text, null::text, null::timestamptz;
    return;
  end if;
  update public.invite_link l
     set token_hash = p_new_hash, expires_at = p_now + interval '7 days', resend_count = l.resend_count + 1,
         last_sent_at = p_now, mail_state = 'queued', mail_sent_at = null, opened_at = null,
         delivered_by_host = false, renewal_requested_at = null
   where l.id = p_id;
  perform private.ecrit_evenement('invitation_renvoyee', p_person, null, p_id);
  select nullif(pg_catalog.btrim(p.display_name), '') into v_hote from public.user_profile p where p.id = p_person;
  return query select 'renvoyee'::text, null::integer, v_ligne.invited_email, v_ligne.invited_first_name, v_hote,
    p_now + interval '7 days';
end;
$$;
revoke all on function private.renvoie_une_invitation(uuid, uuid, bytea, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.renvoie_une_invitation(p_id uuid, p_new_hash bytea)
returns table (
  etat text, attente integer, email text, invited_first_name text, host_first_name text, expires_at timestamptz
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
  return query select * from private.renvoie_une_invitation(auth.uid(), p_id, p_new_hash, pg_catalog.now());
end;
$$;
comment on function public.renvoie_une_invitation(uuid, bytea) is
  'Renvoie une invitation du foyer de la personne du contexte : 3 renvois, 10 minutes d''écart, nouveau jeton, sept jours de plus. authenticated seul.';
revoke all on function public.renvoie_une_invitation(uuid, bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.renvoie_une_invitation(uuid, bytea) to authenticated;

-- ── 4. Le lien de secours ───────────────────────────────────────────────────
/* Rend `donne` (avec la nouvelle échéance), `inconnue` ou `terminee`. */
create or replace function private.donne_un_lien(p_person uuid, p_id uuid, p_new_hash bytea, p_now timestamptz)
returns table (etat text, expires_at timestamptz)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_etat text;
begin
  if p_person is null or p_id is null or p_now is null or p_new_hash is null
     or pg_catalog.octet_length(p_new_hash) <> 32 then
    raise exception 'Personne, lien, empreinte de 32 octets et instant sont obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  select v.etat into v_etat from private.verrouille_une_invitation(p_person, p_id, p_now) v;
  if v_etat <> 'ok' then
    return query select v_etat, null::timestamptz;
    return;
  end if;
  update public.invite_link l
     set token_hash = p_new_hash, expires_at = p_now + interval '7 days', opened_at = null,
         delivered_by_host = true, renewal_requested_at = null
   where l.id = p_id;
  return query select 'donne'::text, p_now + interval '7 days';
end;
$$;
revoke all on function private.donne_un_lien(uuid, uuid, bytea, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function public.donne_un_lien(p_id uuid, p_new_hash bytea)
returns table (etat text, expires_at timestamptz)
language plpgsql
volatile
security definer
set search_path = ''
as $$
begin
  if auth.uid() is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  return query select * from private.donne_un_lien(auth.uid(), p_id, p_new_hash, pg_catalog.now());
end;
$$;
comment on function public.donne_un_lien(uuid, bytea) is
  'Remplace le jeton d''une invitation du foyer pour que l''hôte le copie : l''invité devra taper un code. authenticated seul.';
revoke all on function public.donne_un_lien(uuid, bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.donne_un_lien(uuid, bytea) to authenticated;

-- ── 5. L'acceptation efface l'adresse ───────────────────────────────────────
/* Même signature et mêmes droits qu'en 0144 ; en plus, l'adresse de l'invité s'efface : le lien est terminé. Le plus tôt
   possible sans gêner `rend_invitation` (course d'adresse), qui ne rouvre qu'un lien non terminé. */
create or replace function public.termine_invitation(p_id uuid, p_person uuid) returns boolean
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_lignes integer;
begin
  update public.invite_link set accepted_by = p_person, invited_email = null
   where id = p_id and accepted_at is not null and accepted_by is null;
  get diagnostics v_lignes = row_count;
  return v_lignes = 1;
end;
$$;

-- ── 6. Le retrait ───────────────────────────────────────────────────────────
/* Rend `retiree` (événement `invitation_revoquee`, adresse effacée), `deja` (déjà révoquée), `utilisee` (déjà
   acceptée) ou `inconnue`. Un lien échu en grâce se retire aussi. */
create or replace function public.retire_une_invitation(p_id uuid)
returns text
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
  v_foyer uuid;
  v_ligne public.invite_link;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  select p.household_id into v_foyer from public.user_profile p where p.id = v_person;
  if v_foyer is null then
    return 'inconnue';
  end if;
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('invitation'), pg_catalog.hashtext(v_foyer::text));
  select l.* into v_ligne from public.invite_link l where l.id = p_id and l.household_id = v_foyer for update;
  if not found then
    return 'inconnue';
  elsif v_ligne.accepted_at is not null then
    return 'utilisee';
  elsif v_ligne.revoked_at is not null then
    return 'deja';
  end if;
  update public.invite_link l set revoked_at = pg_catalog.now(), invited_email = null where l.id = p_id;
  perform private.ecrit_evenement('invitation_revoquee', v_person, null, p_id);
  return 'retiree';
end;
$$;
comment on function public.retire_une_invitation(uuid) is
  'Révoque une invitation du foyer de la personne du contexte et efface l''adresse : retiree, deja, utilisee ou inconnue. authenticated seul.';
revoke all on function public.retire_une_invitation(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.retire_une_invitation(uuid) to authenticated;
