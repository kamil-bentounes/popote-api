-- ═══════════════════════════════════════════════════════════════════════════
-- 0350 · CE QUE JE MANGE : LES GOÛTS ET LES ALLERGIES DE CHACUN (plan IA, amendement n° 14 ; demande du front)
--
-- Chaque personne dit, dans les réglages, si elle mange végétarien, si elle veut plus de protéines, et ses allergies
-- parmi les quatorze allergènes du règlement UE 1169/2011 (annexe II). Chacun voit ce que l'autre a dit (arbitrage
-- Foyer) ; chacun n'écrit que le sien.
--
-- Les allergies sont une donnée concernant la santé (art. 9 du RGPD) : la base légale est l'accord explicite de la
-- personne (art. 9(2)(a)). Une ligne de `person_allergy` n'existe qu'avec cet accord, horodaté à chaque
-- enregistrement (`consented_at`) ; le retrait de l'accord supprime la ligne. « Aucune allergie » est une réponse
-- (une ligne à la liste vide), distincte de « rien dit » (pas de ligne).
--
-- Le filtre des recettes lit `private.allergies_du_foyer` et `private.allergies_connues`, l'interface posée par 0265,
-- dont seul le corps change ici. « Connues » est vrai quand chaque membre a répondu, OU dès qu'un allergène est dit :
-- un appelant qui ne filtre que si elles sont connues ne laisse ainsi jamais passer une allergie enregistrée parce que
-- l'autre membre n'a pas encore répondu.
--
-- Les écritures prennent le verrou de la personne puis sa session vivante `for no key update`, comme 0292 :
-- `efface_le_compte` prend le même verrou et supprime les sessions avant d'effacer, donc une écriture qui arrive
-- pendant un effacement trouve la session partie et ne recrée rien.
--
-- DROITS : les deux tables, à personne (RLS forcée, sans politique) ; les cinq fonctions publiques, `authenticated`
-- seul ; les fonctions privées, à personne (les appelants `security definer` les exécutent en propriétaire).
-- COMPATIBLE avec l'appli en ligne : tables et fonctions neuves ; les deux fonctions de 0265 gardent leur signature et
-- n'ont aucun appelant sur main ; `mon_export_reglages` garde sa forme et ajoute deux tables à sa section.
-- RETOUR ARRIÈRE :
--   drop function public.ce_que_mange_le_foyer(), public.ce_que_je_mange(),
--     public.regle_mon_gout(uuid, text, boolean), public.enregistre_mes_allergies(uuid, text[], boolean),
--     public.retire_mes_allergies(uuid), private.ce_que_mange(uuid), private.verrouille_ma_session(uuid, uuid);
--   remettre les corps de 0265 (`select null::text where false` et `select false`) et `mon_export_reglages` de 0295 ;
--   delete from private.efface_registre
--    where tab in ('public.person_food_preference'::regclass, 'public.person_allergy'::regclass);
--   drop table public.person_food_preference, public.person_allergy;
--   drop function private.allergenes();
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les données ──────────────────────────────────────────────────────────
-- L'ordre du règlement, celui où l'API les rend.
create function private.allergenes() returns text[]
language sql immutable parallel safe set search_path = '' as $$
  select array['peanut', 'tree_nut', 'milk', 'egg', 'gluten', 'fish', 'shellfish', 'soy', 'sesame', 'mustard',
               'celery', 'lupin', 'mollusc', 'sulphite']::text[]
$$;

create table public.person_food_preference (
  person_id uuid primary key references auth.users (id) on delete cascade,
  vegetarian boolean not null default false,
  more_protein boolean not null default false,
  updated_at timestamptz not null default now()
);

create table public.person_allergy (
  person_id uuid primary key references auth.users (id) on delete cascade,
  -- `<@` refuse aussi un élément nul.
  allergens text[] not null check (allergens <@ private.allergenes()),
  consented_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table public.person_food_preference enable row level security;
alter table public.person_food_preference force row level security;
alter table public.person_allergy enable row level security;
alter table public.person_allergy force row level security;
revoke all on public.person_food_preference, public.person_allergy
  from public, anon, authenticated, service_role, popote_api, popote_internal;
-- Auth en panne, `auth.users` reste : l'effacement du compte passe par le registre (E-A6).
select private.inscrit_a_efface('public.person_food_preference', 'person_id');
select private.inscrit_a_efface('public.person_allergy', 'person_id');

-- ── 2. La lecture ───────────────────────────────────────────────────────────
create function private.ce_que_mange(p_person uuid)
returns table (vegetarian boolean, more_protein boolean, consented boolean, allergens text[])
language sql stable set search_path = '' as $$
  select coalesce(f.vegetarian, false), coalesce(f.more_protein, false), a.person_id is not null,
         coalesce(a.allergens, '{}'::text[])
    from (select p_person as person_id) as la_personne
    left join public.person_food_preference f on f.person_id = la_personne.person_id
    left join public.person_allergy a on a.person_id = la_personne.person_id
$$;

-- Les membres du foyer de la personne, le responsable d'abord puis l'ancienneté ; rien sans foyer.
create function public.ce_que_mange_le_foyer()
returns table (member_id uuid, first_name text, is_me boolean, vegetarian boolean, more_protein boolean,
               consented boolean, allergens text[])
language plpgsql stable security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  return query
    select p.id, nullif(pg_catalog.btrim(p.display_name), ''), p.id = v_person,
           m.vegetarian, m.more_protein, m.consented, m.allergens
      from public.user_profile p
      cross join lateral private.ce_que_mange(p.id) m
     where p.household_id = (select moi.household_id from public.user_profile moi where moi.id = v_person)
     order by (p.role = 'owner') desc, p.created_at, p.id;
end $$;

-- La ligne de la personne, avec ou sans foyer (une personne partie retire encore son accord).
create function public.ce_que_je_mange()
returns table (member_id uuid, first_name text, is_me boolean, vegetarian boolean, more_protein boolean,
               consented boolean, allergens text[])
language plpgsql stable security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  return query
    select v_person,
           (select nullif(pg_catalog.btrim(p.display_name), '') from public.user_profile p where p.id = v_person),
           true, m.vegetarian, m.more_protein, m.consented, m.allergens
      from private.ce_que_mange(v_person) m;
end $$;

-- ── 3. Les écritures ────────────────────────────────────────────────────────
-- Le verrou de la personne, puis sa session si elle est vivante : faux si elle ne l'est plus.
create function private.verrouille_ma_session(p_person uuid, p_session uuid) returns boolean
language plpgsql volatile set search_path = '' as $$
begin
  perform private.verrouille_la_personne(p_person);
  perform 1 from public.login_session s where s.id = p_session and s.person_id = p_person
     and s.revoked_at is null and s.expires_at > pg_catalog.now() and s.absolute_expires_at > pg_catalog.now()
   for no key update;
  return found;
end $$;

-- Rendent `ok` ou `session_inconnue` ; un appel malformé lève `invalid_parameter_value` sans rien écrire.
create function public.regle_mon_gout(p_session uuid, p_key text, p_enabled boolean) returns text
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
  if p_key is null or p_key not in ('vegetarian', 'more_protein') then
    raise exception 'Ce goût n''existe pas.' using errcode = 'invalid_parameter_value';
  end if;
  if not private.verrouille_ma_session(v_person, p_session) then
    return 'session_inconnue';
  end if;
  insert into public.person_food_preference as f (person_id, vegetarian, more_protein)
  values (v_person, p_key = 'vegetarian' and p_enabled, p_key = 'more_protein' and p_enabled)
  on conflict (person_id) do update set
    vegetarian = case when p_key = 'vegetarian' then p_enabled else f.vegetarian end,
    more_protein = case when p_key = 'more_protein' then p_enabled else f.more_protein end,
    updated_at = pg_catalog.now();
  return 'ok';
end $$;

-- Remplace la liste et horodate l'accord, redonné à chaque enregistrement ; sans doublon, dans l'ordre du règlement.
create function public.enregistre_mes_allergies(p_session uuid, p_allergens text[], p_consent boolean) returns text
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_session is null or p_allergens is null then
    raise exception 'La session et la liste sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  if p_consent is not true then
    raise exception 'Sans accord explicite, aucune allergie ne s''enregistre.' using errcode = 'invalid_parameter_value';
  end if;
  if not p_allergens <@ private.allergenes() then
    raise exception 'Un allergène n''est pas dans la liste du règlement.' using errcode = 'invalid_parameter_value';
  end if;
  if not private.verrouille_ma_session(v_person, p_session) then
    return 'session_inconnue';
  end if;
  insert into public.person_allergy as a (person_id, allergens, consented_at)
  values (v_person,
          array(select l.allergen from unnest(private.allergenes()) with ordinality as l (allergen, rang)
                 where l.allergen = any(p_allergens) order by l.rang),
          pg_catalog.now())
  on conflict (person_id) do update set
    allergens = excluded.allergens, consented_at = excluded.consented_at, updated_at = pg_catalog.now();
  return 'ok';
end $$;

-- Retire l'accord : les allergies sont effacées. Sans ligne, ne fait rien et rend `ok`.
create function public.retire_mes_allergies(p_session uuid) returns text
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_session is null then
    raise exception 'La session est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  if not private.verrouille_ma_session(v_person, p_session) then
    return 'session_inconnue';
  end if;
  delete from public.person_allergy a where a.person_id = v_person;
  return 'ok';
end $$;

revoke all on function private.allergenes(), private.ce_que_mange(uuid), private.verrouille_ma_session(uuid, uuid),
  public.ce_que_mange_le_foyer(), public.ce_que_je_mange(), public.regle_mon_gout(uuid, text, boolean),
  public.enregistre_mes_allergies(uuid, text[], boolean), public.retire_mes_allergies(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ce_que_mange_le_foyer(), public.ce_que_je_mange(),
  public.regle_mon_gout(uuid, text, boolean), public.enregistre_mes_allergies(uuid, text[], boolean),
  public.retire_mes_allergies(uuid) to authenticated;

-- ── 4. Le filtre des recettes (interface de 0265) ───────────────────────────
-- Seuls les membres présents comptent : une personne partie emporte ses allergies hors de son ancien foyer.
create or replace function private.allergies_du_foyer(p_household uuid) returns table (allergen text)
language sql stable set search_path = '' as $$
  select distinct dite.allergen
    from public.user_profile p
    join public.person_allergy a on a.person_id = p.id
    cross join lateral unnest(a.allergens) as dite (allergen)
   where p.household_id = p_household
$$;

create or replace function private.allergies_connues(p_household uuid) returns boolean
language sql stable set search_path = '' as $$
  select exists (select 1 from private.allergies_du_foyer(p_household))
      or (exists (select 1 from public.user_profile p where p.household_id = p_household)
          and not exists (select 1 from public.user_profile p
                           where p.household_id = p_household
                             and not exists (select 1 from public.person_allergy a where a.person_id = p.id)))
$$;

-- `create or replace` garde les droits de 0265 ; les redire tient l'état sans dépendre de l'histoire.
revoke all on function private.allergies_du_foyer(uuid), private.allergies_connues(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 5. Le téléchargement de ses données ─────────────────────────────────────
-- La section `reglages` de 0295, plus les goûts et les allergies de la personne : jamais ceux de l'autre.
create or replace function public.mon_export_reglages()
returns table (item jsonb)
language sql
stable
security definer
set search_path = ''
as $$
  select pg_catalog.jsonb_build_object(
           'table', 'person_setting',
           'data', pg_catalog.jsonb_build_object('speak_replies', s.speak_replies, 'updated_at', s.updated_at)
         )
    from public.person_setting s
   where s.person_id = private.qui_exporte()
  union all
  select pg_catalog.jsonb_build_object(
           'table', 'push_setting',
           'data', pg_catalog.jsonb_build_object('world', p.world, 'enabled', p.enabled, 'updated_at', p.updated_at)
         )
    from (select * from public.push_setting p where p.person_id = private.qui_exporte() order by p.world) p
  union all
  select pg_catalog.jsonb_build_object(
           'table', 'person_food_preference',
           'data', pg_catalog.jsonb_build_object('vegetarian', f.vegetarian, 'more_protein', f.more_protein,
                                                 'updated_at', f.updated_at)
         )
    from public.person_food_preference f
   where f.person_id = private.qui_exporte()
  union all
  select pg_catalog.jsonb_build_object(
           'table', 'person_allergy',
           'data', pg_catalog.jsonb_build_object('allergens', a.allergens, 'consented_at', a.consented_at,
                                                 'updated_at', a.updated_at)
         )
    from public.person_allergy a
   where a.person_id = private.qui_exporte()
$$;
comment on function public.mon_export_reglages() is
  'Les réglages de la personne (parole, notifications par monde, goûts, allergies). Par l''API seule.';
revoke all on function public.mon_export_reglages()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.mon_export_reglages() to authenticated;
