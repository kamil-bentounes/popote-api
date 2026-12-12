-- ═══════════════════════════════════════════════════════════════════════════
-- 0317 · L'ÉTAT DE L'ASSISTANT EN BASE (plan socle 0.5 IA, I2a)
--
-- Deux parties.
--
-- 1. Les quatre tables du checkpointer de LangGraph (`AsyncPostgresSaver`, `langgraph-checkpoint-postgres` 3.2.0),
--    copiées de `AsyncPostgresSaver.MIGRATIONS` 0 à 9 sans `CONCURRENTLY` (une migration est une transaction) ;
--    `checkpoint_migrations` porte ces versions, et le saver n'appelle jamais `setup()`. Elles n'ont pas de colonne
--    de personne ni de foyer : seul `popote_api` les lit et les écrit (droits et politique), sans identité, par un
--    `thread_id` que le serveur construit après avoir lu `ia_fil` sous la RLS de la personne. `checkpoint_migrations`
--    n'est qu'en lecture : rien ne la réécrit hors d'une migration. `tests/integration/ia/test_ddl_checkpointer.py`
--    compare ces tables à celles que le saver créerait.
--
-- 2. Le fil (`ia_fil`), ses tours (`ia_tour`, l'idempotence par `turn_id`) et ses blocs (`ia_bloc`, ce que la
--    personne valide). La personne lit les siens (`select` seul, sans le jeton ni le bail) ; toute écriture passe
--    par les fonctions de `private`, `security definer`, exécutables par `popote_api` seul, avec la personne et le
--    foyer de la session. Aucune ne passe un bloc à `valide` : c'est `public.ia_valide_le_bloc` (I13b), qui
--    encapsule l'écriture du repas.
--
--    Le fil se prend par un bail : un tour (ou la conclusion d'une validation) le passe à `en_cours` avec un jeton
--    neuf et 90 secondes, que l'API renouvelle ; chaque écriture du tour présente ce jeton. Un bail expiré se
--    reprend : le tour coupé devient `interrompu`, et le fil passe à la génération suivante (`thread_id` =
--    `<fil>.<génération>`), repartie du dernier point de contrôle complet (`dernier_point_complet`, et la
--    génération où il vit) ; le message coupé, gardé dans `ia_tour.texte`, est rendu une seule fois au tour suivant
--    d'un autre `turn_id` (`repris`), jamais au rejeu du même. En fin de tour, le fil attend une validation s'il a
--    un bloc en attente, et il est libre sinon : la vérité est dans `ia_bloc`.
--
-- Ordre des verrous, partout : le foyer puis la personne (`for key share`), puis le fil (`for update`), puis le
-- bloc. L'expiration des blocs saute les fils tenus (`skip locked`).
--
-- Le temps est celui de `public.maintenant()`. Un fil vit 30 jours après sa dernière activité ; échu, il n'est plus
-- à personne (la purge et l'effacement des points de contrôle viennent en 0318, I2b).
--
-- COMPATIBLE avec l'appli en ligne : tables et fonctions neuves, que rien n'appelle encore.
--
-- Retour arrière (les fils et leurs points de contrôle contiennent du texte de personne : ils sont effacés avec
-- les tables, pas laissés) :
--   drop function private.ia_cree_le_fil(uuid, uuid),
--     private.ia_ouvre_tour(uuid, uuid, uuid, uuid, text, text),
--     private.ia_renouvelle_le_bail(uuid, uuid, uuid, uuid),
--     private.ia_cree_le_bloc(uuid, uuid, uuid, uuid, text, jsonb, boolean),
--     private.ia_modifie_le_bloc(uuid, uuid, uuid, uuid, integer, jsonb, boolean, text),
--     private.ia_prend_la_conclusion(uuid, uuid, uuid),
--     private.ia_ferme_le_tour(uuid, uuid, uuid, uuid, uuid, text, text, jsonb, uuid),
--     private.ia_expire_les_blocs(), private.ia_fil_du_membre(uuid, uuid, uuid);
--   drop table public.ia_bloc, public.ia_tour, public.ia_fil;
--   drop table public.checkpoint_writes, public.checkpoint_blobs, public.checkpoints, public.checkpoint_migrations;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ─── 1. Le checkpointer ─────────────────────────────────────────────────────

create table public.checkpoint_migrations (
  v integer primary key
);
create table public.checkpoints (
  thread_id text not null,
  checkpoint_ns text not null default '',
  checkpoint_id text not null,
  parent_checkpoint_id text,
  type text,
  checkpoint jsonb not null,
  metadata jsonb not null default '{}',
  primary key (thread_id, checkpoint_ns, checkpoint_id)
);
create table public.checkpoint_blobs (
  thread_id text not null,
  checkpoint_ns text not null default '',
  channel text not null,
  version text not null,
  type text not null,
  blob bytea,
  primary key (thread_id, checkpoint_ns, channel, version)
);
create table public.checkpoint_writes (
  thread_id text not null,
  checkpoint_ns text not null default '',
  checkpoint_id text not null,
  task_id text not null,
  idx integer not null,
  channel text not null,
  type text,
  blob bytea not null,
  task_path text not null default '',
  primary key (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);
create index checkpoints_thread_id_idx on public.checkpoints (thread_id);
create index checkpoint_blobs_thread_id_idx on public.checkpoint_blobs (thread_id);
create index checkpoint_writes_thread_id_idx on public.checkpoint_writes (thread_id);
insert into public.checkpoint_migrations (v) select generate_series(0, 9);

alter table public.checkpoint_migrations enable row level security;
alter table public.checkpoint_migrations force row level security;
alter table public.checkpoints enable row level security;
alter table public.checkpoints force row level security;
alter table public.checkpoint_blobs enable row level security;
alter table public.checkpoint_blobs force row level security;
alter table public.checkpoint_writes enable row level security;
alter table public.checkpoint_writes force row level security;
revoke all on table public.checkpoint_migrations, public.checkpoints, public.checkpoint_blobs,
  public.checkpoint_writes from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.checkpoint_migrations to popote_api;
grant select, insert, update, delete on table public.checkpoints, public.checkpoint_blobs, public.checkpoint_writes
  to popote_api;
create policy checkpoint_migrations_de_l_api on public.checkpoint_migrations for all to popote_api
  using (true) with check (true);
create policy checkpoints_de_l_api on public.checkpoints for all to popote_api using (true) with check (true);
create policy checkpoint_blobs_de_l_api on public.checkpoint_blobs for all to popote_api using (true) with check (true);
create policy checkpoint_writes_de_l_api on public.checkpoint_writes for all to popote_api
  using (true) with check (true);

-- ─── 2. Le fil, ses tours, ses blocs ────────────────────────────────────────

create table public.ia_fil (
  id                       uuid primary key default gen_random_uuid(),
  person_id                uuid not null references public.user_profile (id) on delete cascade,
  household_id             uuid not null references public.household (id) on delete cascade,
  etat                     text not null default 'libre'
                           check (etat in ('libre', 'en_cours', 'attente_validation', 'conclusion_due')),
  jeton                    uuid,
  bail_jusqu_a             timestamptz,
  generation               integer not null default 0 check (generation >= 0),
  -- Le point de contrôle de la fin du dernier tour complet, et la génération où il vit : la génération suivante
  -- en repart.
  dernier_point_complet    uuid,
  dernier_point_generation integer check (dernier_point_generation between 0 and generation),
  cree_le                  timestamptz not null,
  derniere_activite        timestamptz not null,
  expire_a                 timestamptz not null,
  unique (id, person_id),
  -- Un tour ou une conclusion tient le fil avec un jeton ; une conclusion due n'a qu'un bail (aucun jeton ne sort
  -- de la validation) ; un fil libre ou en attente de validation n'a ni l'un ni l'autre.
  constraint ia_fil_bail check (case etat
    when 'en_cours' then jeton is not null and bail_jusqu_a is not null
    when 'conclusion_due' then jeton is null and bail_jusqu_a is not null
    else jeton is null and bail_jusqu_a is null end),
  constraint ia_fil_point check ((dernier_point_complet is null) = (dernier_point_generation is null))
);
create index ia_fil_personne on public.ia_fil (person_id);
create index ia_fil_foyer on public.ia_fil (household_id);

create table public.ia_tour (
  fil_id    uuid not null,
  -- Le `turn_id` que l'écran a créé : la clé d'idempotence du tour.
  id        uuid not null,
  person_id uuid not null,
  -- L'empreinte SHA-256 du contenu du tour, calculée par l'API : le même `turn_id` avec un autre contenu est refusé.
  empreinte text not null check (empreinte ~ '^[0-9a-f]{64}$'),
  etat      text not null default 'en_cours' check (etat in ('en_cours', 'fini', 'interrompu')),
  issue     text check (issue ~ '^[a-z][a-z_]{0,62}$'),
  -- La réponse finale, rendue telle quelle au rejeu ; la même borne que `RouteIdempotente`.
  reponse   jsonb check (pg_catalog.octet_length(reponse::text) <= 65536),
  -- Le message de la personne : relu après une mort en plein tour, mis à null à 2 jours (0318).
  texte     text check (pg_catalog.char_length(texte) <= 2000),
  repris    boolean not null default false,
  cree_le   timestamptz not null,
  fini_le   timestamptz,
  primary key (fil_id, id),
  foreign key (fil_id, person_id) references public.ia_fil (id, person_id) on delete cascade,
  constraint ia_tour_fin check ((etat = 'en_cours') = (fini_le is null) and (etat = 'en_cours') = (issue is null)),
  constraint ia_tour_reponse check ((etat = 'fini') = (reponse is not null))
);
-- Un seul tour en cours par fil : celui que tient le jeton.
create unique index ia_tour_en_cours on public.ia_tour (fil_id) where etat = 'en_cours';

create table public.ia_bloc (
  id              uuid primary key default gen_random_uuid(),
  fil_id          uuid not null,
  person_id       uuid not null,
  version         integer not null default 1 check (version >= 1),
  genre           text not null check (genre in ('recapitulatif', 'navigation', 'fait', 'dosage')),
  etat            text not null default 'attente' check (etat in ('attente', 'valide', 'abandonne', 'expire')),
  -- Ce que le serveur a composé et que la personne voit ; jamais écrit par le client.
  charge          jsonb not null check (pg_catalog.jsonb_typeof(charge) = 'object'
                                        and pg_catalog.octet_length(charge::text) <= 32768),
  valide_possible boolean not null,
  -- Le motif d'une recomposition attendue (`repas_change`, …) : un bloc à recomposer ne se valide pas.
  a_recomposer    text check (a_recomposer ~ '^[a-z][a-z_]{0,62}$'),
  -- La réponse de la validation, rejouée telle quelle (I13b).
  resultat        jsonb check (pg_catalog.octet_length(resultat::text) <= 65536),
  -- Le jour de création à Paris ; le bloc expire à minuit de ce jour (`expire_a`).
  jour_bloc       date not null,
  expire_a        timestamptz not null,
  cree_le         timestamptz not null,
  modifie_le      timestamptz not null,
  foreign key (fil_id, person_id) references public.ia_fil (id, person_id) on delete cascade,
  constraint ia_bloc_resultat check (etat <> 'valide' or resultat is not null),
  constraint ia_bloc_recomposer check (a_recomposer is null or not valide_possible)
);
create index ia_bloc_fil on public.ia_bloc (fil_id);
-- Au plus un bloc en attente par fil : le suivant remplace le précédent.
create unique index ia_bloc_en_attente on public.ia_bloc (fil_id) where etat = 'attente';
create index ia_bloc_echeance on public.ia_bloc (expire_a) where etat = 'attente';

alter table public.ia_fil enable row level security;
alter table public.ia_fil force row level security;
alter table public.ia_tour enable row level security;
alter table public.ia_tour force row level security;
alter table public.ia_bloc enable row level security;
alter table public.ia_bloc force row level security;
revoke all on table public.ia_fil, public.ia_tour, public.ia_bloc
  from public, anon, authenticated, service_role, popote_api, popote_internal;
-- `GET /threads` lit sous la personne ; le jeton et le bail ne sortent pas de la base.
grant select (id, person_id, household_id, etat, generation, dernier_point_complet, dernier_point_generation,
  cree_le, derniere_activite, expire_a) on table public.ia_fil to authenticated;
grant select (fil_id, id, person_id, empreinte, etat, issue, reponse, texte, repris, cree_le, fini_le)
  on table public.ia_tour to authenticated;
grant select (id, fil_id, person_id, version, genre, etat, charge, valide_possible, a_recomposer, resultat,
  jour_bloc, expire_a, cree_le, modifie_le) on table public.ia_bloc to authenticated;
create policy ia_fil_de_la_personne on public.ia_fil for select to authenticated
  using (person_id = (select auth.uid()));
create policy ia_tour_de_la_personne on public.ia_tour for select to authenticated
  using (person_id = (select auth.uid()));
create policy ia_bloc_de_la_personne on public.ia_bloc for select to authenticated
  using (person_id = (select auth.uid()));

-- ─── Les fonctions d'état ───────────────────────────────────────────────────

-- Le fil de la personne, tenu (`for update`) après le foyer et la personne (`for key share`) ; une ligne vide si le
-- fil n'est pas le sien, n'est plus de son foyer ou est échu.
create function private.ia_fil_du_membre(p_foyer uuid, p_personne uuid, p_fil uuid)
returns public.ia_fil language plpgsql volatile security definer set search_path = '' as $$
declare
  fil public.ia_fil;
begin
  perform from public.household where id = p_foyer for key share;
  perform from public.user_profile where id = p_personne and household_id = p_foyer for key share;
  if not found then
    raise exception 'la personne n''est pas du foyer' using errcode = 'invalid_parameter_value';
  end if;
  select * into fil from public.ia_fil
   where id = p_fil and person_id = p_personne and household_id = p_foyer and expire_a > public.maintenant()
     for update;
  return fil;
end $$;

create function private.ia_cree_le_fil(p_foyer uuid, p_personne uuid)
returns uuid language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_id uuid;
begin
  perform from public.household where id = p_foyer for key share;
  perform from public.user_profile where id = p_personne and household_id = p_foyer for key share;
  if not found then
    raise exception 'la personne n''est pas du foyer' using errcode = 'invalid_parameter_value';
  end if;
  insert into public.ia_fil (person_id, household_id, cree_le, derniere_activite, expire_a)
  values (p_personne, p_foyer, v_maintenant, v_maintenant, v_maintenant + interval '30 days')
  returning id into v_id;
  return v_id;
end $$;

-- Ouvre le tour `p_tour` par compare-and-swap. Issues : `ouvert` (avec le jeton), `rejeu` (la réponse gardée),
-- `fil_occupe`, `fil_introuvable`, `cle_idempotence_reutilisee`.
create function private.ia_ouvre_tour(
  p_foyer uuid, p_personne uuid, p_fil uuid, p_tour uuid, p_empreinte text, p_texte text
)
returns table (issue text, jeton uuid, generation integer, dernier_point_complet uuid,
               dernier_point_generation integer, texte_repris text, reponse jsonb)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  fil public.ia_fil;
  tour public.ia_tour;
  v_coupe boolean;
  v_texte_repris text;
begin
  fil := private.ia_fil_du_membre(p_foyer, p_personne, p_fil);
  if fil.id is null then
    return query select 'fil_introuvable', null::uuid, null::integer, null::uuid, null::integer, null::text,
      null::jsonb;
    return;
  end if;

  select * into tour from public.ia_tour t where t.fil_id = p_fil and t.id = p_tour;
  if found and tour.empreinte <> p_empreinte then
    return query select 'cle_idempotence_reutilisee', null::uuid, null::integer, null::uuid, null::integer,
      null::text, null::jsonb;
    return;
  end if;
  if found and tour.etat = 'fini' then
    return query select 'rejeu', null::uuid, null::integer, null::uuid, null::integer, null::text, tour.reponse;
    return;
  end if;
  if fil.etat not in ('libre', 'attente_validation') and fil.bail_jusqu_a > v_maintenant then
    return query select 'fil_occupe', null::uuid, null::integer, null::uuid, null::integer, null::text,
      null::jsonb;
    return;
  end if;

  -- Un bail expiré en plein tour : son état est coupé, la génération suivante repart du dernier point complet.
  v_coupe := fil.etat = 'en_cours';
  if v_coupe then
    update public.ia_tour t set etat = 'interrompu', issue = 'bail_expire', fini_le = v_maintenant
     where t.fil_id = p_fil and t.etat = 'en_cours' and t.id <> p_tour;
  end if;

  select t.texte into v_texte_repris from public.ia_tour t
   where t.fil_id = p_fil and t.etat = 'interrompu' and not t.repris and t.id <> p_tour
   order by t.cree_le desc limit 1;
  update public.ia_tour t set repris = true
   where t.fil_id = p_fil and t.etat = 'interrompu' and not t.repris and t.id <> p_tour;

  if tour.id is null then
    insert into public.ia_tour (fil_id, id, person_id, empreinte, texte, cree_le)
    values (p_fil, p_tour, p_personne, p_empreinte, p_texte, v_maintenant);
  else
    -- « Réessayer » : le même tour reprend, son message est celui du tour, jamais rendu une seconde fois.
    update public.ia_tour t set etat = 'en_cours', issue = null, fini_le = null, repris = true
     where t.fil_id = p_fil and t.id = p_tour;
  end if;

  update public.ia_fil f
     set etat = 'en_cours', jeton = gen_random_uuid(), bail_jusqu_a = v_maintenant + interval '90 seconds',
         generation = f.generation + v_coupe::integer, derniere_activite = v_maintenant,
         expire_a = v_maintenant + interval '30 days'
   where f.id = p_fil
  returning * into fil;
  return query select 'ouvert', fil.jeton, fil.generation, fil.dernier_point_complet, fil.dernier_point_generation,
    v_texte_repris, null::jsonb;
end $$;

-- Le tour vivant prolonge son bail ; faux si le jeton n'est plus celui du fil.
create function private.ia_renouvelle_le_bail(p_foyer uuid, p_personne uuid, p_fil uuid, p_jeton uuid)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare
  fil public.ia_fil := private.ia_fil_du_membre(p_foyer, p_personne, p_fil);
begin
  if fil.id is null or fil.etat <> 'en_cours' or fil.jeton is distinct from p_jeton then
    return false;
  end if;
  update public.ia_fil set bail_jusqu_a = public.maintenant() + interval '90 seconds' where id = p_fil;
  return true;
end $$;

-- Un bloc neuf, en attente, qui remplace celui qui attendait ; null si le jeton n'est plus celui du fil.
create function private.ia_cree_le_bloc(
  p_foyer uuid, p_personne uuid, p_fil uuid, p_jeton uuid, p_genre text, p_charge jsonb, p_valide_possible boolean
)
returns jsonb language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_jour date := (v_maintenant at time zone 'Europe/Paris')::date;
  fil public.ia_fil := private.ia_fil_du_membre(p_foyer, p_personne, p_fil);
  bloc public.ia_bloc;
begin
  if fil.id is null or fil.etat <> 'en_cours' or fil.jeton is distinct from p_jeton then
    return null;
  end if;
  update public.ia_bloc set etat = 'abandonne', modifie_le = v_maintenant
   where fil_id = p_fil and etat = 'attente';
  insert into public.ia_bloc (fil_id, person_id, genre, charge, valide_possible, jour_bloc, expire_a, cree_le,
                              modifie_le)
  values (p_fil, p_personne, p_genre, p_charge, p_valide_possible, v_jour,
          (v_jour + 1)::timestamp at time zone 'Europe/Paris', v_maintenant, v_maintenant)
  returning * into bloc;
  return pg_catalog.to_jsonb(bloc);
end $$;

-- La version suivante d'un bloc en attente (une correction, ou la recomposition `a_recomposer`). Issues :
-- `modifie`, `bloc_introuvable`, `bloc_version_perimee` (avec le bloc courant), `bloc_expire`, `bloc_deja_traite`.
create function private.ia_modifie_le_bloc(
  p_foyer uuid, p_personne uuid, p_fil uuid, p_bloc uuid, p_version integer, p_charge jsonb,
  p_valide_possible boolean, p_a_recomposer text
)
returns table (issue text, bloc jsonb) language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  fil public.ia_fil := private.ia_fil_du_membre(p_foyer, p_personne, p_fil);
  courant public.ia_bloc;
begin
  if fil.id is not null then
    select * into courant from public.ia_bloc b
     where b.id = p_bloc and b.fil_id = p_fil and b.person_id = p_personne
       for update;
  end if;
  if courant.id is null then
    return query select 'bloc_introuvable', null::jsonb;
    return;
  end if;
  if courant.etat = 'attente' and courant.expire_a <= v_maintenant then
    update public.ia_bloc b set etat = 'expire', modifie_le = v_maintenant where b.id = p_bloc
    returning * into courant;
  end if;
  if courant.etat <> 'attente' then
    return query select case courant.etat when 'expire' then 'bloc_expire' else 'bloc_deja_traite' end,
      pg_catalog.to_jsonb(courant);
    return;
  end if;
  if courant.version <> p_version then
    return query select 'bloc_version_perimee', pg_catalog.to_jsonb(courant);
    return;
  end if;
  update public.ia_bloc b
     set version = b.version + 1, charge = p_charge, valide_possible = p_valide_possible,
         a_recomposer = p_a_recomposer, modifie_le = v_maintenant
   where b.id = p_bloc
  returning * into courant;
  return query select 'modifie', pg_catalog.to_jsonb(courant);
end $$;

-- La conclusion d'une validation prend le fil qui l'attend, avec un jeton neuf ; aucune ligne sinon.
create function private.ia_prend_la_conclusion(p_foyer uuid, p_personne uuid, p_fil uuid)
returns table (jeton uuid, generation integer)
language plpgsql volatile security definer set search_path = '' as $$
declare
  fil public.ia_fil := private.ia_fil_du_membre(p_foyer, p_personne, p_fil);
begin
  if fil.id is null or fil.etat <> 'conclusion_due' then
    return;
  end if;
  return query
  update public.ia_fil f
     set etat = 'en_cours', jeton = gen_random_uuid(), bail_jusqu_a = public.maintenant() + interval '90 seconds'
   where f.id = p_fil
  returning f.jeton, f.generation;
end $$;

-- Ferme ce que tient le jeton : le tour `p_tour` (null pour une conclusion), `fini` avec sa réponse et le point de
-- contrôle de sa fin, ou `interrompu` (la génération suivante repartira du dernier point complet). Faux si le jeton
-- n'est plus celui du fil.
create function private.ia_ferme_le_tour(
  p_foyer uuid, p_personne uuid, p_fil uuid, p_jeton uuid, p_tour uuid, p_etat text, p_issue text,
  p_reponse jsonb, p_point_complet uuid
)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  fil public.ia_fil;
  v_en_cours uuid;
begin
  if p_etat is null or p_etat not in ('fini', 'interrompu') then
    raise exception 'un tour se ferme fini ou interrompu' using errcode = 'invalid_parameter_value';
  end if;
  if p_etat = 'fini' and p_point_complet is null then
    raise exception 'un tour fini donne son point complet' using errcode = 'invalid_parameter_value';
  end if;
  fil := private.ia_fil_du_membre(p_foyer, p_personne, p_fil);
  if fil.id is null or fil.etat <> 'en_cours' or fil.jeton is distinct from p_jeton then
    return false;
  end if;
  select id into v_en_cours from public.ia_tour where fil_id = p_fil and etat = 'en_cours';
  if v_en_cours is distinct from p_tour then
    raise exception 'ce n''est pas le tour en cours du fil' using errcode = 'invalid_parameter_value';
  end if;
  update public.ia_tour set etat = p_etat, issue = p_issue, reponse = p_reponse, fini_le = v_maintenant
   where fil_id = p_fil and id = p_tour;
  update public.ia_fil f
     set etat = case when exists (select from public.ia_bloc b where b.fil_id = p_fil and b.etat = 'attente')
                     then 'attente_validation' else 'libre' end,
         jeton = null, bail_jusqu_a = null,
         generation = f.generation + (p_etat = 'interrompu')::integer,
         dernier_point_complet = coalesce(p_point_complet, f.dernier_point_complet),
         dernier_point_generation = case when p_point_complet is null then f.dernier_point_generation
                                         else f.generation end,
         derniere_activite = v_maintenant, expire_a = v_maintenant + interval '30 days'
   where f.id = p_fil;
  return true;
end $$;

-- Passe à `expire` les blocs dont minuit est passé, 200 fils au plus par appel ; un fil tenu est laissé au suivant.
create function private.ia_expire_les_blocs()
returns integer language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_nombre integer;
begin
  with fils as (
    select f.id from public.ia_fil f
     where f.id in (select b.fil_id from public.ia_bloc b where b.etat = 'attente' and b.expire_a <= v_maintenant)
     limit 200
       for update of f skip locked
  )
  update public.ia_bloc b set etat = 'expire', modifie_le = v_maintenant
    from fils
   where b.fil_id = fils.id and b.etat = 'attente' and b.expire_a <= v_maintenant;
  get diagnostics v_nombre = row_count;
  return v_nombre;
end $$;

revoke all on function private.ia_fil_du_membre(uuid, uuid, uuid),
  private.ia_cree_le_fil(uuid, uuid),
  private.ia_ouvre_tour(uuid, uuid, uuid, uuid, text, text),
  private.ia_renouvelle_le_bail(uuid, uuid, uuid, uuid),
  private.ia_cree_le_bloc(uuid, uuid, uuid, uuid, text, jsonb, boolean),
  private.ia_modifie_le_bloc(uuid, uuid, uuid, uuid, integer, jsonb, boolean, text),
  private.ia_prend_la_conclusion(uuid, uuid, uuid),
  private.ia_ferme_le_tour(uuid, uuid, uuid, uuid, uuid, text, text, jsonb, uuid),
  private.ia_expire_les_blocs()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_cree_le_fil(uuid, uuid),
  private.ia_ouvre_tour(uuid, uuid, uuid, uuid, text, text),
  private.ia_renouvelle_le_bail(uuid, uuid, uuid, uuid),
  private.ia_cree_le_bloc(uuid, uuid, uuid, uuid, text, jsonb, boolean),
  private.ia_modifie_le_bloc(uuid, uuid, uuid, uuid, integer, jsonb, boolean, text),
  private.ia_prend_la_conclusion(uuid, uuid, uuid),
  private.ia_ferme_le_tour(uuid, uuid, uuid, uuid, uuid, text, text, jsonb, uuid),
  private.ia_expire_les_blocs()
  to popote_api;
