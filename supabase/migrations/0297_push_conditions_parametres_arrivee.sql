-- ═══════════════════════════════════════════════════════════════════════════
-- 0297 · LES NOTIFICATIONS DE TOUS LES MONDES : CONDITION À L'ENVOI, PARAMÈTRES DU TEXTE, ARRIVÉE DANS LE FOYER (Foyer et réglages G12)
--
-- Un type de notification peut déclarer une condition, revérifiée juste avant l'envoi (« il reste un jour vide »), et des paramètres de texte
-- (prénom, plat, nombre de jours). Les deux sont des fonctions SQL de `private`, inscrites par NOM dans `private.push_registre_sql` : la passe
-- ne passe qu'un identifiant de ligne, jamais un nom ; le nom inscrit est validé et rendu canonique à l'inscription. `push_outbox` ne gagne
-- aucune colonne : les paramètres sont calculés à l'envoi, filtrés à trois clés et bornés, jamais stockés.
-- L'arrivée d'une personne dans un foyer met en file `household_member_joined` pour les autres membres.
--
-- COMPATIBLE avec l'appli en ligne : objets neufs ; `prend_les_pushs` n'est pas touchée. Tant que le code ne connaît pas
-- `household_member_joined`, la passe classe ses lignes `abandoned` sans rien envoyer.
--
-- Retour arrière (sans perte à garder : le registre est rempli par les migrations) :
--   drop trigger user_profile_arrivee on public.user_profile;
--   drop function private.tg_arrivee_dans_le_foyer(), public.push_parametres(uuid), private.borne_les_parametres_push(jsonb),
--     public.push_condition_vraie(uuid);
--   drop table private.push_registre_sql;
--   drop function private.tg_push_registre_valide(), private.fonction_de_push_inscrite(text, regtype);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le registre des fonctions d'un type ──────────────────────────────────
create table private.push_registre_sql (
  kind text primary key check (kind ~ '^[a-z][a-z0-9_]{2,40}$'),
  condition_fn text,
  parametres_fn text
);
alter table private.push_registre_sql enable row level security;
alter table private.push_registre_sql force row level security;
revoke all on table private.push_registre_sql from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Un nom n'est accepté que s'il désigne, qualifié, une fonction de `private` de signature (uuid, text) qui rend le type attendu ; il est rangé
   sous sa forme canonique (celle de `regproc`, citée comme il faut). Le chemin de recherche vide : un nom sans schéma n'est jamais résolu. */
create function private.fonction_de_push_inscrite(p_nom text, p_rend regtype) returns text
language plpgsql stable set search_path = '' as $$
declare
  v_fn regprocedure;
begin
  begin
    v_fn := pg_catalog.to_regprocedure(p_nom || '(uuid,text)');
  exception when syntax_error or invalid_name then  -- un nom mal formé lève au lieu de rendre `null`
    v_fn := null;
  end;
  if v_fn is null or not exists (select 1 from pg_catalog.pg_proc p
                                  where p.oid = v_fn and p.pronamespace = 'private'::regnamespace and p.prorettype = p_rend) then
    raise exception 'fonction de push refusée : il faut une fonction de private, (uuid, text), qui rend %', p_rend
      using errcode = 'invalid_parameter_value';
  end if;
  return v_fn::regproc::text;
end $$;
revoke all on function private.fonction_de_push_inscrite(text, regtype)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create function private.tg_push_registre_valide() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.condition_fn is not null then
    new.condition_fn := private.fonction_de_push_inscrite(new.condition_fn, 'boolean');
  end if;
  if new.parametres_fn is not null then
    new.parametres_fn := private.fonction_de_push_inscrite(new.parametres_fn, 'jsonb');
  end if;
  return new;
end $$;
revoke all on function private.tg_push_registre_valide() from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger push_registre_valide before insert or update on private.push_registre_sql
  for each row execute function private.tg_push_registre_valide();

-- ── 2. La condition, revérifiée à l'envoi ───────────────────────────────────
-- Une ligne disparue : faux (rien à envoyer). Un type sans condition, inscrit ou non : vrai.
create function public.push_condition_vraie(p_id uuid) returns boolean
language plpgsql volatile security definer set search_path = '' as $$
declare
  v record;
  v_ok boolean;
begin
  select o.person_id, o.dedupe_key, r.condition_fn into v
    from public.push_outbox o left join private.push_registre_sql r on r.kind = o.kind
   where o.id = p_id;
  if not found then
    return false;
  end if;
  if v.condition_fn is null then
    return true;
  end if;
  execute pg_catalog.format('select %s($1, $2)', v.condition_fn) into v_ok using v.person_id, v.dedupe_key;
  return coalesce(v_ok, false);
end $$;
revoke all on function public.push_condition_vraie(uuid) from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.push_condition_vraie(uuid) to popote_api;

-- ── 3. Les paramètres du texte, calculés à l'envoi ──────────────────────────
/* Seules trois clés passent, chacune bornée ; une valeur vide ou d'un autre type est retirée. Les contrôles et les caractères invisibles
   (largeur nulle, sens de lecture) sont retirés : un nom de plat ne peut pas retourner ni cacher le texte d'une notification. Le prénom suit
   la règle de tous les rappels (`public.rappel_prenom` de 0126 : premier mot, 40 signes). */
create function private.borne_les_parametres_push(p_brut jsonb) returns jsonb
language sql immutable set search_path = '' as $$
  with invisibles (motif) as (
    values ('[\u0001-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]')
  ), nettoye as (
    select case when pg_catalog.jsonb_typeof(p_brut -> 'prenom') = 'string'
                then pg_catalog.regexp_replace(p_brut ->> 'prenom', i.motif, '', 'g') end as prenom,
           case when pg_catalog.jsonb_typeof(p_brut -> 'plat') = 'string'
                then pg_catalog.regexp_replace(p_brut ->> 'plat', i.motif, '', 'g') end as plat,
           case when pg_catalog.jsonb_typeof(p_brut -> 'jours') = 'number' then (p_brut -> 'jours')::numeric end as jours
      from invisibles i
  )
  select pg_catalog.jsonb_strip_nulls(pg_catalog.jsonb_build_object(
           'prenom', public.rappel_prenom(n.prenom, null),
           'plat', nullif(pg_catalog.left(pg_catalog.btrim(n.plat), 80), ''),
           'jours', case when n.jours between 1 and 7 and n.jours = pg_catalog.trunc(n.jours) then n.jours::integer end))
    from nettoye n;
$$;
revoke all on function private.borne_les_parametres_push(jsonb) from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Une ligne disparue : `null`. Un type sans fonction de paramètres : `{}`.
create function public.push_parametres(p_id uuid) returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v record;
  v_brut jsonb;
begin
  select o.person_id, o.dedupe_key, r.parametres_fn into v
    from public.push_outbox o left join private.push_registre_sql r on r.kind = o.kind
   where o.id = p_id;
  if not found then
    return null;
  end if;
  if v.parametres_fn is null then
    return '{}'::jsonb;
  end if;
  execute pg_catalog.format('select %s($1, $2)', v.parametres_fn) into v_brut using v.person_id, v.dedupe_key;
  return private.borne_les_parametres_push(v_brut);
end $$;
revoke all on function public.push_parametres(uuid) from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.push_parametres(uuid) to popote_api;

-- ── 4. L'arrivée dans le foyer ──────────────────────────────────────────────
/* AFTER INSERT : couvre `accepte_invitation` comme l'insertion directe de l'ancienne Edge Function. Le verrou du foyer est déjà tenu
   (`user_profile_avant_insertion`, 0182) : de deux arrivées simultanées, la seconde attend la première et la notifie. La clé est la personne arrivée :
   un profil supprimé puis réinséré ne notifie pas deux fois. Une mise en file qui échoue ne doit jamais empêcher l'entrée dans le foyer ;
   l'avertissement ne porte que le code d'erreur, jamais une valeur. */
create function private.tg_arrivee_dans_le_foyer() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
  v_autre uuid;
begin
  for v_autre in
    select p.id from public.user_profile p where p.household_id = new.household_id and p.id <> new.id order by p.id
  loop
    perform private.met_en_file_push('household_member_joined', v_autre, 'arrivee:' || new.id::text, pg_catalog.now(), 86400);
  end loop;
  return null;
exception when others then
  raise warning 'arrivee dans le foyer : mise en file impossible (sqlstate %)', sqlstate;
  return null;
end $$;
revoke all on function private.tg_arrivee_dans_le_foyer() from public, anon, authenticated, service_role, popote_api, popote_internal;
create trigger user_profile_arrivee after insert on public.user_profile
  for each row execute function private.tg_arrivee_dans_le_foyer();
