-- ═══════════════════════════════════════════════════════════════════════════
-- 0292 · LES PRÉFÉRENCES DE LA PERSONNE ET DE L'APPAREIL (plan Foyer et réglages, G4, migration GM2 ; amendement E-A5)
--
-- « Popote parle » suit la personne sur tous ses appareils : une ligne de `public.person_setting`. « Mains libres » est
-- un choix de l'appareil : une colonne de la session (`login_session.hands_free`), qui part avec elle à la déconnexion.
-- Les clés sont une liste fermée écrite dans chaque fonction (un `case`) : une clé inconnue rend `preference_inconnue`
-- et n'écrit rien.
--
-- Les deux écritures prennent le verrou de la personne (`private.verrouille_la_personne`) puis la session vivante
-- `for no key update` : `efface_le_compte` prend le même verrou et supprime les sessions avant d'effacer les réglages,
-- donc une écriture qui arrive pendant un effacement trouve la session partie et ne recrée pas de ligne. C'est pourquoi
-- `regle_ma_preference` reçoit la session alors qu'elle n'écrit que la ligne de la personne.
--
-- DROITS : la table et la colonne, à personne (RLS forcée) ; les trois fonctions, `authenticated` seul.
-- COMPATIBLE avec l'appli en ligne : table et fonctions neuves ; la colonne a une valeur par défaut constante (pas de
-- réécriture de `login_session`) ; les `returning * into` vers un `login_session%rowtype` (0148, 0149) la suivent.
-- RETOUR ARRIÈRE :
--   drop function public.mes_preferences(uuid), public.regle_ma_preference(uuid, text, boolean),
--     public.regle_la_preference_de_l_appareil(uuid, text, boolean);
--   delete from private.efface_registre where tab = 'public.person_setting'::regclass;
--   drop table public.person_setting;
--   alter table public.login_session drop column hands_free;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les données ──────────────────────────────────────────────────────────
create table public.person_setting (
  person_id uuid primary key references auth.users (id) on delete cascade,
  speak_replies boolean not null default false,
  updated_at timestamptz not null default now()
);
alter table public.person_setting enable row level security;
alter table public.person_setting force row level security;
revoke all on public.person_setting from public, anon, authenticated, service_role, popote_api, popote_internal;
-- Auth en panne, `auth.users` reste : l'effacement du compte passe par le registre (E-A6).
select private.inscrit_a_efface('public.person_setting', 'person_id');

alter table public.login_session add column hands_free boolean not null default false;

-- ── 2. La lecture ───────────────────────────────────────────────────────────
-- `hands_free` est celui de la session donnée, si elle est vivante et à la personne ; faux sinon.
create function public.mes_preferences(p_session uuid)
returns table (speak_replies boolean, hands_free boolean)
language plpgsql stable security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_session is null then
    raise exception 'La session est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  return query select
    coalesce((select ps.speak_replies from public.person_setting ps where ps.person_id = v_person), false),
    coalesce((select s.hands_free from public.login_session s
               where s.id = p_session and s.person_id = v_person and s.revoked_at is null
                 and s.expires_at > pg_catalog.now() and s.absolute_expires_at > pg_catalog.now()), false);
end $$;

-- ── 3. Les écritures ────────────────────────────────────────────────────────
-- Rendent `etat` (`ok`, `session_inconnue`, `preference_inconnue`) et, sur `ok`, la valeur écrite.
create function public.regle_ma_preference(p_session uuid, p_key text, p_enabled boolean)
returns table (etat text, enabled boolean)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_session is null or p_enabled is null then
    raise exception 'La session et la valeur sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  perform private.verrouille_la_personne(v_person);
  perform 1 from public.login_session s where s.id = p_session and s.person_id = v_person
     and s.revoked_at is null and s.expires_at > pg_catalog.now() and s.absolute_expires_at > pg_catalog.now()
   for no key update;
  if not found then
    return query select 'session_inconnue'::text, null::boolean;
    return;
  end if;
  case p_key
    when 'speak_replies' then
      insert into public.person_setting as ps (person_id, speak_replies) values (v_person, p_enabled)
      on conflict (person_id) do update set speak_replies = excluded.speak_replies, updated_at = pg_catalog.now();
    else
      return query select 'preference_inconnue'::text, null::boolean;
      return;
  end case;
  return query select 'ok'::text, p_enabled;
end $$;

create function public.regle_la_preference_de_l_appareil(p_session uuid, p_key text, p_enabled boolean)
returns table (etat text, enabled boolean)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_session is null or p_enabled is null then
    raise exception 'La session et la valeur sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  perform private.verrouille_la_personne(v_person);
  perform 1 from public.login_session s where s.id = p_session and s.person_id = v_person
     and s.revoked_at is null and s.expires_at > pg_catalog.now() and s.absolute_expires_at > pg_catalog.now()
   for no key update;
  if not found then
    return query select 'session_inconnue'::text, null::boolean;
    return;
  end if;
  case p_key
    when 'hands_free' then
      update public.login_session s set hands_free = p_enabled where s.id = p_session;
    else
      return query select 'preference_inconnue'::text, null::boolean;
      return;
  end case;
  return query select 'ok'::text, p_enabled;
end $$;

revoke all on function public.mes_preferences(uuid), public.regle_ma_preference(uuid, text, boolean),
  public.regle_la_preference_de_l_appareil(uuid, text, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.mes_preferences(uuid), public.regle_ma_preference(uuid, text, boolean),
  public.regle_la_preference_de_l_appareil(uuid, text, boolean) to authenticated;
