-- ═══════════════════════════════════════════════════════════════════════════
-- 0299 · LES SIGNALEMENTS DE BUG, PRIVÉS À LA PERSONNE (plan Foyer et réglages, G14a, migration GM6a ; R9, K10, I-A8)
--
-- Un signalement est à son auteur seul : la RLS est celle de la personne (`person_id = auth.uid()`), pas celle du
-- foyer, et l'autre membre n'en lit rien. Ce n'est pas `aide_signalement` (0118), lisible par le foyer et sans état.
-- Le propriétaire de l'appli les lira par un script local (G17), jamais par une route ; aucune fonction `ia_*` ne cite
-- ces tables (I-A8, `tests/integration/test_signalements.py`).
--
--  - `private.nettoie_le_texte(text)` : le texte d'un tiers est une donnée, rangée telle quelle, sauf ce qui trompe un
--    terminal ou un lecteur (séquences ANSI, caractères de contrôle autres que la fin de ligne, C1, marques de sens
--    d'écriture, espaces de largeur nulle), puis en NFC. Le HTML et les phrases d'injection restent : le rendu est
--    du texte, jamais interprété.
--  - `public.cree_un_signalement(...)` : sous le verrou de la personne (deux appareils ne passent pas le dixième
--    ensemble), puis la session vivante `for no key update` (une création pendant l'effacement du compte trouve la
--    session partie) ; le rejeu d'abord (même identifiant, même contenu nettoyé : `already_done`), puis dix par jour
--    de Paris (`quota_signalements`, avec minuit de Paris pour `Retry-After`), puis cinq ouverts
--    (`trop_de_signalements_ouverts`). L'appareil est copié de la session : le corps ne le fixe pas. Un format hors
--    bornes lève `check_violation` (422 à la frontière).
--  - `public.mes_signalements(...)` : la liste par pages, le début du texte (80 caractères), l'état et le point vert
--    (`fixed` pas encore vu) ; `public.un_signalement(id)` : l'envoi et ses mots. Inconnu ou d'un autre : rien.
-- L'horloge est celle de Popote (`public.maintenant()`, réglée par les tests) : le jour de Paris s'y lit, changement
-- d'heure compris ; la validité d'une session reste à l'heure du serveur.
-- L'état ne change que par les fonctions du propriétaire ; le déclencheur qui garde ses passages vient avec G14b.
--
-- DROITS : les deux tables en lecture à `authenticated` sous RLS de la personne, en écriture à personne ; les trois
-- fonctions publiques, `authenticated` seul ; `private.nettoie_le_texte`, à personne.
-- COMPATIBLE avec l'appli en ligne : tables et fonctions neuves, rien d'existant ne change.
-- RETOUR ARRIÈRE :
--   drop function public.un_signalement(uuid), public.mes_signalements(integer, timestamptz, uuid),
--     public.cree_un_signalement(uuid, text, text, text, text[], uuid), private.nettoie_le_texte(text);
--   retirer les clés 'bug_reports' et 'bug_report_messages' de `export_my_data`, les sections 'bug_report' et
--     'bug_report_message' de `private.export_de_la_personne` et leurs cas de `private.cle_d_export` (redéfinir
--     les trois sans) ;
--   delete from private.efface_registre
--     where tab in ('public.bug_report'::regclass, 'public.bug_report_message'::regclass);
--   drop table public.bug_report_message, public.bug_report;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les données ──────────────────────────────────────────────────────────
create table public.bug_report (
  id uuid primary key,
  person_id uuid not null references auth.users (id) on delete cascade,
  -- Nul une fois effacé (90 jours après « Réparé » ou « Fermé », G14b) : l'état et les dates restent.
  text text check (char_length(text) between 5 and 1000),
  screen text not null check (screen ~ '^[a-z0-9_/-]{1,60}$'),
  app_version text not null check (app_version ~ '^[0-9A-Za-z._+-]{1,30}$'),
  -- Trois numéros d'erreur au plus, chacun de 32 caractères hexadécimaux en minuscules (`errors.py`).
  error_refs text[] not null default '{}' check (
    array_position(error_refs, null) is null
    and coalesce(array_ndims(error_refs), 1) = 1
    and array_to_string(error_refs, ',') ~ '^([0-9a-f]{32}(,[0-9a-f]{32}){0,2})?$'
  ),
  device_os text not null,
  device_browser text not null,
  state text not null default 'received' check (state in ('received', 'seen', 'fixed', 'closed')),
  version integer not null default 1,
  state_at timestamptz not null,
  fixed_seen_at timestamptz,
  created_at timestamptz not null,
  -- La cible de la clé composée des mots : un mot porte la personne de son signalement, et nulle autre.
  unique (id, person_id)
);
comment on table public.bug_report is
  'Les signalements de bug, lisibles par leur seul auteur (R9). Écrits par cree_un_signalement ; texte nettoyé à l''entrée.';
create index bug_report_person_created_idx on public.bug_report (person_id, created_at desc, id desc);
create index bug_report_person_open_idx on public.bug_report (person_id) where state in ('received', 'seen');

-- Les mots de la personne (G14b) et les réponses du propriétaire (G17). `person_id` répète celui du signalement
-- pour la RLS et l'effacement : la clé composée l'y oblige.
create table public.bug_report_message (
  id uuid primary key,
  report_id uuid not null,
  person_id uuid not null,
  author text not null check (author in ('person', 'owner')),
  body text not null check (char_length(body) between 1 and 1000),
  created_at timestamptz not null default now(),
  foreign key (report_id, person_id) references public.bug_report (id, person_id) on delete cascade
);
comment on table public.bug_report_message is
  'Les mots d''un signalement : ceux de son auteur et les réponses du propriétaire. Lisibles par l''auteur seul.';
create index bug_report_message_report_idx on public.bug_report_message (report_id, created_at, id);
create index bug_report_message_person_idx on public.bug_report_message (person_id);

alter table public.bug_report enable row level security;
alter table public.bug_report force row level security;
alter table public.bug_report_message enable row level security;
alter table public.bug_report_message force row level security;
revoke all on public.bug_report, public.bug_report_message
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on public.bug_report, public.bug_report_message to authenticated;
create policy bug_report_de_la_personne on public.bug_report
  for select to authenticated using (person_id = (select auth.uid()));
create policy bug_report_message_de_la_personne on public.bug_report_message
  for select to authenticated using (person_id = (select auth.uid()));

-- Auth en panne, `auth.users` reste : l'effacement du compte passe par le registre (E-A6).
select private.inscrit_a_efface('public.bug_report', 'person_id');
select private.inscrit_a_efface('public.bug_report_message', 'person_id');

-- Ses signalements et leurs mots, réponses du propriétaire comprises, sont dans ses deux exports (`export_my_data`,
-- `security definer`, et la copie du départ) : ce qu'elle a écrit et ce qu'on lui a répondu relève de son droit
-- d'accès. Le compteur `version` n'apprend rien : il n'y est pas.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text := $ajout$    ,
    'bug_reports', (select coalesce(jsonb_agg(jsonb_build_object('id', r.id, 'text', r.text, 'screen', r.screen,
                              'app_version', r.app_version, 'error_refs', r.error_refs, 'device_os', r.device_os,
                              'device_browser', r.device_browser, 'state', r.state, 'state_at', r.state_at,
                              'fixed_seen_at', r.fixed_seen_at, 'created_at', r.created_at)
                              order by r.created_at, r.id), '[]'::jsonb)
                            from public.bug_report r where r.person_id = auth.uid()),
    'bug_report_messages', (select coalesce(jsonb_agg(jsonb_build_object('id', m.id, 'report_id', m.report_id,
                              'author', m.author, 'body', m.body, 'created_at', m.created_at)
                              order by m.created_at, m.id), '[]'::jsonb)
                            from public.bug_report_message m where m.person_id = auth.uid())
$ajout$;
begin
  if v_corps not like '%bug_reports%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%bug_reports%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

do $migration$
declare
  v_corps text := pg_get_functiondef('private.export_de_la_personne(uuid)'::regprocedure);
  v_fin constant text := E'\n  )\n  select l.section, l.seq, l.payload from lignes l order by l.section, l.seq;';
  v_ajout constant text := $ajout$
    union all
    select 'bug_report', row_number() over (order by r.created_at, r.id),
           jsonb_build_object('id', r.id, 'text', r.text, 'screen', r.screen, 'app_version', r.app_version,
                              'error_refs', r.error_refs, 'device_os', r.device_os, 'device_browser', r.device_browser,
                              'state', r.state, 'state_at', r.state_at, 'fixed_seen_at', r.fixed_seen_at,
                              'created_at', r.created_at)
      from public.bug_report r where r.person_id = p_person
    union all
    select 'bug_report_message', row_number() over (order by m.created_at, m.id),
           jsonb_build_object('id', m.id, 'report_id', m.report_id, 'author', m.author, 'body', m.body,
                              'created_at', m.created_at)
      from public.bug_report_message m where m.person_id = p_person$ajout$;
begin
  if v_corps not like '%''bug_report''%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%''bug_report''%' then
      raise exception 'export_de_la_personne : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

do $migration$
declare
  v_corps text := pg_get_functiondef('private.cle_d_export(text, jsonb)'::regprocedure);
  v_avant constant text := E'    when ''rappel_reglage'' then';
  v_ajout constant text :=
    E'    when ''bug_report'' then p_payload ->> ''id''\n    when ''bug_report_message'' then p_payload ->> ''id''\n';
begin
  if v_corps not like '%''bug_report''%' then
    v_corps := replace(v_corps, v_avant, v_ajout || v_avant);
    if v_corps not like '%''bug_report''%' then
      raise exception 'cle_d_export : le cas des rappels n''a pas été reconnu';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── 2. Le nettoyage à l'entrée ──────────────────────────────────────────────
-- Dans l'ordre : les séquences ANSI entières (CSI, puis OSC terminée par BEL ou ST, puis les autres échappements
-- et leurs octets intermédiaires), sinon leurs restes imprimables passeraient ; les fins de ligne en `\n` ; les caractères de contrôle
-- C0 (hors `\n`), DEL et C1 ; les marques de sens d'écriture (U+202A à U+202E, U+2066 à U+2069, LRM, RLM, ALM) et
-- les espaces de largeur nulle (U+200B, U+2060, U+FEFF). Les liants U+200C et U+200D restent : ils composent des
-- emojis et des écritures. Puis NFC, et les blancs des bords.
create function private.nettoie_le_texte(p_text text)
returns text
language sql
immutable
strict
parallel safe
set search_path = pg_catalog
as $$
  select btrim(normalize(
    regexp_replace(
      regexp_replace(
        regexp_replace(
          regexp_replace(
            regexp_replace(
              regexp_replace(p_text, '\u001b\[[\u0030-\u003f]*[\u0020-\u002f]*[\u0040-\u007e]', '', 'g'),
              '\u001b\][^\u0007\u001b]*(\u0007|\u001b\\)', '', 'g'),
            '\u001b[\u0020-\u002f]*[\u0030-\u007e]', '', 'g'),
          '\r\n?', E'\n', 'g'),
        '[\u0001-\u0009\u000b-\u001f\u007f-\u009f]', '', 'g'),
      '[\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c\u200b\u2060\ufeff]', '', 'g'),
    nfc), E' \n');
$$;
comment on function private.nettoie_le_texte(text) is
  'Retire d''un texte de tiers ce qui trompe un terminal ou un lecteur (ANSI, contrôles, C1, bidi, largeur nulle), puis NFC. Interne.';
revoke all on function private.nettoie_le_texte(text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. La création ──────────────────────────────────────────────────────────
-- Rend `o_status` : `done`, `already_done`, `identifiant_deja_utilise`, `quota_signalements` (avec `o_retry_at`, le
-- prochain minuit de Paris), `trop_de_signalements_ouverts` ou `session_inconnue`.
create function public.cree_un_signalement(
  p_id uuid, p_text text, p_screen text, p_app_version text, p_error_refs text[], p_session uuid
)
returns table (o_status text, o_retry_at timestamptz)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
  v_now timestamptz := public.maintenant();
  v_today date := (v_now at time zone 'Europe/Paris')::date;
  v_text text := private.nettoie_le_texte(p_text);
  v_refs text[] := coalesce(p_error_refs, '{}');
  v_session public.login_session%rowtype;
  v_existing public.bug_report%rowtype;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_id is null or p_session is null or p_text is null or p_screen is null or p_app_version is null then
    raise exception 'L''identifiant, la session, le texte, l''écran et la version sont obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  perform private.verrouille_la_personne(v_person);
  select * into v_session from public.login_session s
   where s.id = p_session and s.person_id = v_person and s.revoked_at is null
     and s.expires_at > pg_catalog.now() and s.absolute_expires_at > pg_catalog.now()
   for no key update;
  if not found then
    return query select 'session_inconnue'::text, null::timestamptz;
    return;
  end if;

  select * into v_existing from public.bug_report r where r.id = p_id;
  if found then
    if v_existing.person_id = v_person and v_existing.text is not distinct from v_text
       and v_existing.screen = p_screen and v_existing.app_version = p_app_version
       and v_existing.error_refs = v_refs then
      return query select 'already_done'::text, null::timestamptz;
    else
      return query select 'identifiant_deja_utilise'::text, null::timestamptz;
    end if;
    return;
  end if;

  if (select pg_catalog.count(*) from public.bug_report r
       where r.person_id = v_person and (r.created_at at time zone 'Europe/Paris')::date = v_today) >= 10 then
    return query select 'quota_signalements'::text, ((v_today + 1)::timestamp at time zone 'Europe/Paris');
    return;
  end if;
  if (select pg_catalog.count(*) from public.bug_report r
       where r.person_id = v_person and r.state in ('received', 'seen')) >= 5 then
    return query select 'trop_de_signalements_ouverts'::text, null::timestamptz;
    return;
  end if;

  -- Le même identifiant, créé au même instant par une autre personne (qui ne prend pas ce verrou) : refusé pareil.
  insert into public.bug_report
    (id, person_id, text, screen, app_version, error_refs, device_os, device_browser, state_at, created_at)
  values (p_id, v_person, v_text, p_screen, p_app_version, v_refs, v_session.os, v_session.browser, v_now, v_now)
  on conflict (id) do nothing;
  if not found then
    return query select 'identifiant_deja_utilise'::text, null::timestamptz;
    return;
  end if;
  return query select 'done'::text, null::timestamptz;
end $$;
comment on function public.cree_un_signalement(uuid, text, text, text, text[], uuid) is
  'Crée un signalement de la personne (dix par jour de Paris, cinq ouverts), l''appareil copié de la session. authenticated seul.';

-- ── 4. Les lectures ─────────────────────────────────────────────────────────
-- La page reprend strictement après le couple (p_after_created, p_after_id) ; `p_limit` va jusqu'à 101 pour que
-- l'appelant sache s'il reste une page.
create function public.mes_signalements(
  p_limit integer default 20, p_after_created timestamptz default null, p_after_id uuid default null
)
returns table (
  o_id uuid, o_text_start text, o_state text, o_created_at timestamptz, o_state_at timestamptz,
  o_fixed_unseen boolean
)
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_limit is null or p_limit < 1 or p_limit > 101 then
    raise exception 'La taille de page doit valoir de 1 à 101.' using errcode = 'invalid_parameter_value';
  end if;
  if (p_after_created is null) <> (p_after_id is null) then
    raise exception 'Le curseur porte l''instant et l''identifiant, ou rien.' using errcode = 'invalid_parameter_value';
  end if;
  return query
  select r.id, pg_catalog.left(r.text, 80), r.state, r.created_at, r.state_at,
         r.state = 'fixed' and r.fixed_seen_at is null
    from public.bug_report r
   where r.person_id = v_person
     and (p_after_created is null or (r.created_at, r.id) < (p_after_created, p_after_id))
   order by r.created_at desc, r.id desc
   limit p_limit;
end $$;
comment on function public.mes_signalements(integer, timestamptz, uuid) is
  'Les signalements de la personne, du plus récent au plus ancien, par pages. authenticated seul.';

-- `o_messages` : les mots dans l'ordre, `[{id, author, body, created_at}]`, `[]` sans mot.
create function public.un_signalement(p_id uuid)
returns table (
  o_id uuid, o_text text, o_screen text, o_app_version text, o_error_refs text[], o_device_os text,
  o_device_browser text, o_state text, o_created_at timestamptz, o_state_at timestamptz, o_messages jsonb
)
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  return query
  select r.id, r.text, r.screen, r.app_version, r.error_refs, r.device_os, r.device_browser, r.state,
         r.created_at, r.state_at,
         coalesce((select pg_catalog.jsonb_agg(
                     pg_catalog.jsonb_build_object('id', m.id, 'author', m.author, 'body', m.body,
                                                   'created_at', m.created_at)
                     order by m.created_at, m.id)
                     from public.bug_report_message m where m.report_id = r.id), '[]'::jsonb)
    from public.bug_report r
   where r.id = p_id and r.person_id = v_person;
end $$;
comment on function public.un_signalement(uuid) is
  'Un signalement de la personne et ses mots ; rien s''il est inconnu ou à un autre. authenticated seul.';

revoke all on function public.cree_un_signalement(uuid, text, text, text, text[], uuid),
  public.mes_signalements(integer, timestamptz, uuid), public.un_signalement(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cree_un_signalement(uuid, text, text, text, text[], uuid),
  public.mes_signalements(integer, timestamptz, uuid), public.un_signalement(uuid) to authenticated;
