-- ═══════════════════════════════════════════════════════════════════════════
-- 0312 · LES COMPTEURS DE MAILLON DE L'ASSISTANT (plan socle 0.5 IA, I4c)
--
-- Un maillon (`palier/modèle`) gratuit a des limites de débit : requêtes, jetons, secondes d'audio par minute, par
-- heure ou par jour, et le pool de neurones commun à tout le palier Cloudflare. Le routeur réserve, avant l'appel,
-- le pire cas de chaque unité sur chaque fenêtre qui la borne (`private.ia_maillon_reserve`) ; un maillon dont une
-- fenêtre ne tient plus est sauté sans appel, jamais un `429` provoqué. Après l'appel, il règle le réel
-- (`private.ia_maillon_regle`) ; une réservation oubliée (processus tué) est imputée en entier au bout de 3 minutes
-- (`private.ia_maillon_expire`, pg_cron). Les en-têtes du fournisseur et ses `429` recalent le compteur
-- (`private.ia_maillon_recale`) : la clé est partagée avec l'ancienne appli, que nos compteurs ne voient pas.
-- L'état d'un maillon (`ok`, `repos`, `epuise`, `retire`) est posé par `private.ia_maillon_marque`.
--
-- Le miroir : au démarrage, l'API publie ses chaînes et ses limites (`private.ia_publie_les_chaines`), avec la
-- version et l'empreinte de sa configuration ; la base décide alors en SQL (X1 et `ia_limite()`, I4b) et
-- `ia_maillon_reserve` lit les plafonds sans qu'un appelant puisse les lui dicter. Les plafonds sont le `maximum`
-- du YAML, déjà pris à 60 % de la mesure là où l'ancienne appli partage la clé (Gemini gratuit). Le dernier
-- processus qui démarre publie, même une version plus ancienne : un retour arrière remet sa configuration.
--
-- Les fenêtres sont fixes et suivent l'heure du fournisseur : le jour de Gemini commence à minuit du Pacifique,
-- celui de Groq et de Cloudflare à 00:00 UTC ; la minute et l'heure, en UTC. Le compteur d'un pool porte le nom du
-- palier (`cloudflare`) au lieu de celui d'un maillon.
--
-- La réservation de maillon et celle de dépense (0310) ne sont jamais tenues ensemble : chaque appel est sa propre
-- transaction courte, et aucune fonction d'ici ne touche aux tables de 0310 (pas d'interblocage) ; si la dépense
-- refuse, l'API rend la réservation de maillon en la réglant à zéro.
--
-- Ordre des verrous : la réservation (`ia_maillon_regle`, `ia_maillon_expire`), puis les compteurs dans l'ordre
-- (maillon, unité, fenêtre, début), d'une seule passe, puis l'état du maillon (`ia_maillon_recale`, qui le met au
-- repos ; `ia_maillon_reserve` le lit sans le verrouiller). La publication ne prend que le miroir.
--
-- Aucune donnée de personne ni de foyer : des noms de maillon, des nombres et des motifs en identifiant.
--
-- COMPATIBLE avec l'appli en ligne : tables et fonctions neuves, que rien n'appelle encore.
--
-- Retour arrière (les réservations en vol sont perdues, les compteurs repartent de zéro) :
--   select cron.unschedule('ia-maillon-expire');   -- si pg_cron est là
--   drop function private.ia_publie_les_chaines(text, text, jsonb, jsonb), private.ia_maillon_reserve(text, jsonb),
--     private.ia_maillon_regle(text, uuid, jsonb), private.ia_maillon_recale(text, text, text, bigint, timestamptz, text),
--     private.ia_maillon_marque(text, text, timestamptz, text), private.ia_maillon_expire(),
--     private.ia_maillon_impute(uuid[], jsonb), private.ia_maillon_quantites(jsonb),
--     private.ia_maillon_fenetre(text, text, timestamptz);
--   drop table public.ia_maillon_reservation, public.ia_maillon_conso, public.ia_maillon_etat,
--     public.ia_maillon_limite, public.ia_chaine_maillon, public.ia_config_miroir;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le miroir de la configuration ────────────────────────────────────────
-- Les noms suivent `llm_config.py` : un maillon `palier/modèle`, une tâche et une variante en identifiant. Un
-- compteur de pool porte le palier seul.
create table public.ia_config_miroir (
  seul           boolean primary key default true check (seul),
  config_version text not null check (config_version ~ '^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$'),
  empreinte      text not null check (empreinte ~ '^[0-9a-f]{64}$'),
  publie_le      timestamptz not null
);

create table public.ia_chaine_maillon (
  tache             text not null check (tache ~ '^[a-z][a-z0-9_]{0,62}$'),
  rang              smallint not null check (rang between 1 and 100),
  maillon           text not null check (maillon ~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$'),
  -- Nul : pas encore admis par un rapport d'évaluation ; le routeur l'écarte.
  niveau            text check (niveau in ('equivalent', 'reduit')),
  variante          text check (variante ~ '^[a-z][a-z0-9_]{0,62}$'),
  pire_cas_microusd bigint not null check (pire_cas_microusd >= 0),
  primary key (tache, rang)
);

create table public.ia_maillon_limite (
  maillon text not null check (maillon ~ '^[a-z_]{1,40}(/@?[a-z0-9][a-z0-9./_-]{0,99})?$'),
  unite   text not null check (unite in ('requests', 'tokens', 'audio_seconds', 'neurons')),
  fenetre text not null check (fenetre in ('minute', 'hour', 'day')),
  plafond bigint not null check (plafond > 0),
  primary key (maillon, unite, fenetre)
);

-- ── 2. L'état, les compteurs, les réservations ──────────────────────────────
-- Indépendant du miroir : un maillon retiré le reste après un redémarrage, qui republie les chaînes.
create table public.ia_maillon_etat (
  maillon text primary key check (maillon ~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$'),
  etat    text not null check (etat in ('ok', 'repos', 'epuise', 'retire')),
  jusqu_a timestamptz,
  -- Un identifiant, jamais le texte d'une erreur du fournisseur : il pourrait citer la charge d'un appel.
  motif   text check (motif ~ '^[a-z][a-z0-9_]{0,62}$'),
  depuis  timestamptz not null,
  check ((jusqu_a is not null) = (etat in ('repos', 'epuise'))),
  check (motif is not null or etat = 'ok')
);

create table public.ia_maillon_conso (
  maillon  text not null check (maillon ~ '^[a-z_]{1,40}(/@?[a-z0-9][a-z0-9./_-]{0,99})?$'),
  unite    text not null check (unite in ('requests', 'tokens', 'audio_seconds', 'neurons')),
  fenetre  text not null check (fenetre in ('minute', 'hour', 'day')),
  debut    timestamptz not null,
  reserve  bigint not null default 0 check (reserve >= 0),
  -- Peut dépasser le plafond : le réel d'un appel est compté tel quel, comme un recalage sur le fournisseur.
  consomme bigint not null default 0 check (consomme >= 0),
  plafond  bigint not null check (plafond > 0),
  source   text not null default 'declaree' check (source in ('declaree', 'en_tete', '429')),
  primary key (maillon, unite, fenetre, debut)
);

-- `lignes` : les compteurs chargés, `[{maillon, unite, fenetre, debut, fin, plafond, quantite}]`, écrits par
-- `ia_maillon_reserve` seule.
create table public.ia_maillon_reservation (
  id       uuid primary key default gen_random_uuid(),
  maillon  text not null check (maillon ~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$'),
  lignes   jsonb not null check (jsonb_typeof(lignes) = 'array'),
  cree_le  timestamptz not null,
  expire_a timestamptz not null
);
create index ia_maillon_reservation_echeance on public.ia_maillon_reservation (expire_a);

alter table public.ia_config_miroir enable row level security;
alter table public.ia_config_miroir force row level security;
alter table public.ia_chaine_maillon enable row level security;
alter table public.ia_chaine_maillon force row level security;
alter table public.ia_maillon_limite enable row level security;
alter table public.ia_maillon_limite force row level security;
alter table public.ia_maillon_etat enable row level security;
alter table public.ia_maillon_etat force row level security;
alter table public.ia_maillon_conso enable row level security;
alter table public.ia_maillon_conso force row level security;
alter table public.ia_maillon_reservation enable row level security;
alter table public.ia_maillon_reservation force row level security;
revoke all on table public.ia_config_miroir, public.ia_chaine_maillon, public.ia_maillon_limite,
  public.ia_maillon_etat, public.ia_maillon_conso, public.ia_maillon_reservation
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 3. Publier le miroir ────────────────────────────────────────────────────
-- `publie` : remplacé en entier ; `deja` : la même empreinte, rien n'est réécrit. Le dernier processus qui démarre
-- publie, même une version plus ancienne : c'est le retour arrière d'un déploiement, qui doit rendre au miroir la
-- configuration de l'image remise en service.
create function private.ia_publie_les_chaines(p_config_version text, p_empreinte text, p_lignes jsonb,
                                              p_limites jsonb)
returns text language plpgsql volatile security definer set search_path = '' as $$
begin
  if p_config_version is null
     or p_config_version !~ '^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$'
     or p_empreinte is null or p_empreinte !~ '^[0-9a-f]{64}$'
     or pg_catalog.jsonb_typeof(p_lignes) is distinct from 'array'
     or pg_catalog.jsonb_typeof(p_limites) is distinct from 'array' then
    raise exception 'publication invalide' using errcode = 'invalid_parameter_value';
  end if;
  -- Plusieurs processus démarrent ensemble : un seul publie à la fois, les lectures ne l'attendent pas.
  lock table public.ia_config_miroir in share row exclusive mode;
  if exists (select from public.ia_config_miroir where empreinte = p_empreinte) then
    return 'deja';
  end if;
  delete from public.ia_chaine_maillon;
  delete from public.ia_maillon_limite;
  insert into public.ia_chaine_maillon (tache, rang, maillon, niveau, variante, pire_cas_microusd)
  select x.tache, x.rang, x.maillon, x.niveau, x.variante, x.pire_cas_microusd
    from pg_catalog.jsonb_to_recordset(p_lignes)
      as x(tache text, rang smallint, maillon text, niveau text, variante text, pire_cas_microusd bigint);
  insert into public.ia_maillon_limite (maillon, unite, fenetre, plafond)
  select x.maillon, x.unite, x.fenetre, x.plafond
    from pg_catalog.jsonb_to_recordset(p_limites) as x(maillon text, unite text, fenetre text, plafond bigint);
  insert into public.ia_config_miroir (seul, config_version, empreinte, publie_le)
  values (true, p_config_version, p_empreinte, public.maintenant())
  on conflict (seul) do update
    set config_version = excluded.config_version, empreinte = excluded.empreinte, publie_le = excluded.publie_le;
  return 'publie';
end $$;

-- ── 4. Les rouages ──────────────────────────────────────────────────────────
-- La fenêtre qui contient l'instant, à l'heure du fournisseur. Le jour du Pacifique dure 23 ou 25 heures aux
-- changements d'heure ; la minute et l'heure sont prises en UTC, où elles ne sautent jamais.
create function private.ia_maillon_fenetre(p_maillon text, p_fenetre text, p_instant timestamptz)
returns table (debut timestamptz, fin timestamptz)
language sql stable security definer set search_path = '' as $$
  with z as (
    select case when p_fenetre = 'day' and pg_catalog.split_part(p_maillon, '/', 1) in ('gemini_gratuit', 'gemini_payant')
                then 'America/Los_Angeles' else 'UTC' end as fuseau
  )
  select pg_catalog.date_trunc(p_fenetre, p_instant at time zone z.fuseau) at time zone z.fuseau,
         (pg_catalog.date_trunc(p_fenetre, p_instant at time zone z.fuseau) + ('1 ' || p_fenetre)::interval)
           at time zone z.fuseau
    from z
$$;

-- Des quantités par unité, `{"requests": 1, "tokens": 5600}` : des unités connues, des entiers positifs ou nuls.
create function private.ia_maillon_quantites(p_unites jsonb)
returns void language plpgsql immutable security definer set search_path = '' as $$
begin
  if pg_catalog.jsonb_typeof(p_unites) is distinct from 'object'
     or exists (select from pg_catalog.jsonb_each(p_unites) u
                 where u.key not in ('requests', 'tokens', 'audio_seconds', 'neurons')
                    -- `case` : SQL n'évalue pas un `or` dans l'ordre, et un texte ne se convertit pas en nombre.
                    or case when pg_catalog.jsonb_typeof(u.value) <> 'number' then true
                            else u.value::numeric < 0 or u.value::numeric <> pg_catalog.trunc(u.value::numeric)
                                 or u.value::numeric > 9223372036854775807 end) then
    raise exception 'quantités invalides' using errcode = 'invalid_parameter_value';
  end if;
end $$;

-- Rend la réserve des réservations et compte le réel : la quantité de `p_reel` pour son unité, ou, sans réel (une
-- réservation échue), toute la réserve. Les compteurs sont verrouillés d'une seule passe, dans l'ordre ; l'appelant
-- tient déjà les réservations.
create function private.ia_maillon_impute(p_reservations uuid[], p_reel jsonb)
returns void language plpgsql volatile security definer set search_path = '' as $$
begin
  perform from public.ia_maillon_conso c
    join (select distinct x.maillon, x.unite, x.fenetre, x.debut
            from public.ia_maillon_reservation r,
                 pg_catalog.jsonb_to_recordset(r.lignes) as x(maillon text, unite text, fenetre text, debut timestamptz)
           where r.id = any(p_reservations)) l
      on (c.maillon, c.unite, c.fenetre, c.debut) = (l.maillon, l.unite, l.fenetre, l.debut)
   order by c.maillon, c.unite, c.fenetre, c.debut
     for update of c;
  update public.ia_maillon_conso c
     set reserve = c.reserve - l.reserve, consomme = c.consomme + l.reel
    from (select x.maillon, x.unite, x.fenetre, x.debut, pg_catalog.sum(x.quantite) as reserve,
                 pg_catalog.sum(coalesce((p_reel ->> x.unite)::bigint, x.quantite)) as reel
            from public.ia_maillon_reservation r,
                 pg_catalog.jsonb_to_recordset(r.lignes)
                   as x(maillon text, unite text, fenetre text, debut timestamptz, quantite bigint)
           where r.id = any(p_reservations)
           group by x.maillon, x.unite, x.fenetre, x.debut) l
   where (c.maillon, c.unite, c.fenetre, c.debut) = (l.maillon, l.unite, l.fenetre, l.debut);
  delete from public.ia_maillon_reservation where id = any(p_reservations);
end $$;

-- ── 5. Réserver, régler, expirer ────────────────────────────────────────────
-- `p_unites` : le pire cas de l'appel, par unité. Chaque unité qui borne le maillon, ou son palier, est réservée
-- sur chacune de ses fenêtres, d'un coup : toutes, ou aucune. Une unité qui ne le borne pas est ignorée ; une unité
-- qui le borne et manque est une erreur, pas une limite sautée. Refus : `cause` parmi retire, repos, epuise, plein ;
-- `retour_a` dit quand le maillon revient (la plus tardive des fenêtres pleines ; nul pour un retrait).
create function private.ia_maillon_reserve(p_maillon text, p_unites jsonb)
returns table (ok boolean, reservation uuid, cause text, retour_a timestamptz)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_palier text := pg_catalog.split_part(p_maillon, '/', 1);
  v_etat public.ia_maillon_etat;
  v_manquante text;
  v_lignes jsonb;
  v_retour timestamptz;
  v_id uuid;
begin
  if p_maillon is null or p_maillon !~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$' then
    raise exception 'maillon invalide' using errcode = 'invalid_parameter_value';
  end if;
  perform private.ia_maillon_quantites(p_unites);

  select * into v_etat from public.ia_maillon_etat e where e.maillon = p_maillon;
  if v_etat.etat = 'retire' then
    return query select false, null::uuid, 'retire'::text, null::timestamptz;
    return;
  elsif v_etat.etat in ('repos', 'epuise') and v_etat.jusqu_a > v_maintenant then
    return query select false, null::uuid, v_etat.etat, v_etat.jusqu_a;
    return;
  end if;

  select l.unite into v_manquante from public.ia_maillon_limite l
   where l.maillon in (p_maillon, v_palier) and not p_unites ? l.unite
   limit 1;
  if found then
    raise exception 'l''unité % borne le maillon %, sa quantité manque', v_manquante, p_maillon
      using errcode = 'invalid_parameter_value';
  end if;

  select pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
           'maillon', l.maillon, 'unite', l.unite, 'fenetre', l.fenetre, 'debut', f.debut, 'fin', f.fin,
           'plafond', l.plafond, 'quantite', (p_unites ->> l.unite)::bigint)
           order by l.maillon, l.unite, l.fenetre)
    into v_lignes
    from public.ia_maillon_limite l
         cross join lateral private.ia_maillon_fenetre(l.maillon, l.fenetre, v_maintenant) f
   where l.maillon in (p_maillon, v_palier);
  if v_lignes is null then
    return query select true, null::uuid, null::text, null::timestamptz;
    return;
  end if;

  -- Créés dans l'ordre, puis verrouillés dans l'ordre : deux réservations du même pool ne se croisent pas.
  insert into public.ia_maillon_conso (maillon, unite, fenetre, debut, plafond)
  select x.maillon, x.unite, x.fenetre, x.debut, x.plafond
    from pg_catalog.jsonb_to_recordset(v_lignes)
      as x(maillon text, unite text, fenetre text, debut timestamptz, plafond bigint)
   order by x.maillon, x.unite, x.fenetre, x.debut
  on conflict do nothing;
  perform from public.ia_maillon_conso c
    join pg_catalog.jsonb_to_recordset(v_lignes) as x(maillon text, unite text, fenetre text, debut timestamptz)
      on (c.maillon, c.unite, c.fenetre, c.debut) = (x.maillon, x.unite, x.fenetre, x.debut)
   order by c.maillon, c.unite, c.fenetre, c.debut
     for update of c;

  select pg_catalog.max(x.fin) into v_retour
    from public.ia_maillon_conso c
    join pg_catalog.jsonb_to_recordset(v_lignes)
      as x(maillon text, unite text, fenetre text, debut timestamptz, fin timestamptz, plafond bigint, quantite bigint)
      on (c.maillon, c.unite, c.fenetre, c.debut) = (x.maillon, x.unite, x.fenetre, x.debut)
   where c.consomme + c.reserve + x.quantite > x.plafond;
  if v_retour is not null then
    return query select false, null::uuid, 'plein'::text, v_retour;
    return;
  end if;

  update public.ia_maillon_conso c set reserve = c.reserve + x.quantite, plafond = x.plafond
    from pg_catalog.jsonb_to_recordset(v_lignes)
      as x(maillon text, unite text, fenetre text, debut timestamptz, plafond bigint, quantite bigint)
   where (c.maillon, c.unite, c.fenetre, c.debut) = (x.maillon, x.unite, x.fenetre, x.debut);
  insert into public.ia_maillon_reservation (maillon, lignes, cree_le, expire_a)
  values (p_maillon, v_lignes, v_maintenant, v_maintenant + interval '3 minutes')
  returning id into v_id;
  return query select true, v_id, null::text, null::timestamptz;
end $$;

-- `p_reel` : une quantité pour chaque unité réservée ; une unité qui ne l'est pas est ignorée, comme à la
-- réservation. Zéro partout rend la réservation (la dépense a refusé). Faux si la réservation n'est plus là (réglée, ou échue et imputée en entier) : un réel n'est
-- jamais compté deux fois.
create function private.ia_maillon_regle(p_maillon text, p_reserve uuid, p_reel jsonb)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare v_reservation public.ia_maillon_reservation;
begin
  if p_maillon is null or p_reserve is null then
    raise exception 'règlement invalide' using errcode = 'invalid_parameter_value';
  end if;
  perform private.ia_maillon_quantites(p_reel);
  select * into v_reservation from public.ia_maillon_reservation where id = p_reserve for update;
  if not found then
    return false;
  end if;
  if v_reservation.maillon <> p_maillon then
    raise exception 'la réservation est celle d''un autre maillon' using errcode = 'invalid_parameter_value';
  end if;
  if exists (select from pg_catalog.jsonb_array_elements(v_reservation.lignes) l where not p_reel ? (l ->> 'unite'))
  then
    raise exception 'le réel ne porte pas toutes les unités réservées' using errcode = 'invalid_parameter_value';
  end if;
  perform private.ia_maillon_impute(array[p_reserve], p_reel);
  return true;
end $$;

-- Chaque minute : une réservation de plus de 3 minutes est imputée en entier (l'appel a pu partir et tout prendre).
-- Celle qu'un règlement tient en ce moment est laissée : il la règle. Un compteur ouvert il y a plus de deux jours
-- part : sa fenêtre, au plus d'un jour, est finie depuis un jour au moins.
create function private.ia_maillon_expire()
returns integer language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_echues uuid[];
begin
  select coalesce(pg_catalog.array_agg(r.id), '{}') into v_echues
    from (select id from public.ia_maillon_reservation where expire_a <= v_maintenant
             for update skip locked) r;
  perform private.ia_maillon_impute(v_echues, null);
  delete from public.ia_maillon_conso where debut < v_maintenant - interval '2 days' and reserve = 0;
  return pg_catalog.cardinality(v_echues);
end $$;

-- ── 6. Recaler, marquer ─────────────────────────────────────────────────────
-- Le fournisseur dit ce qui lui reste (`p_reste`) : le compteur monte pour que notre reste n'en dépasse jamais, il
-- ne descend jamais (l'ancienne appli consomme sans que nous le voyions). Seule la fenêtre en cours est recalée :
-- un reste n'a pas de sens pour toute la suivante. Un `429` est un reste de zéro ; si le fournisseur ne remet à
-- zéro qu'après la fin de notre fenêtre, le maillon est mis au repos jusque-là, borné à la fin de notre fenêtre
-- suivante (un en-tête faux ne l'arrête pas plus longtemps). Faux : l'unité ne borne ni le maillon ni son palier,
-- il n'y a rien à recaler.
create function private.ia_maillon_recale(p_maillon text, p_unite text, p_fenetre text, p_reste bigint,
                                          p_remis_a_zero_le timestamptz, p_source text)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_lignes jsonb;
  v_repos_jusqu_a timestamptz;
begin
  if p_maillon is null or p_maillon !~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$'
     or p_reste is null or p_reste < 0 or p_source is null or p_source not in ('en_tete', '429') then
    raise exception 'recalage invalide' using errcode = 'invalid_parameter_value';
  end if;
  select pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
           'maillon', l.maillon, 'unite', l.unite, 'fenetre', l.fenetre, 'debut', courante.debut,
           'plafond', l.plafond) order by l.maillon),
         pg_catalog.max(least(p_remis_a_zero_le, suivante.fin))
           filter (where p_reste = 0 and p_remis_a_zero_le > courante.fin)
    into v_lignes, v_repos_jusqu_a
    from public.ia_maillon_limite l
         cross join lateral private.ia_maillon_fenetre(l.maillon, l.fenetre, v_maintenant) courante
         cross join lateral private.ia_maillon_fenetre(l.maillon, l.fenetre, courante.fin) suivante
   where l.maillon in (p_maillon, pg_catalog.split_part(p_maillon, '/', 1))
     and l.unite = p_unite and l.fenetre = p_fenetre;
  if v_lignes is null then
    return false;
  end if;

  insert into public.ia_maillon_conso (maillon, unite, fenetre, debut, plafond)
  select x.maillon, x.unite, x.fenetre, x.debut, x.plafond
    from pg_catalog.jsonb_to_recordset(v_lignes)
      as x(maillon text, unite text, fenetre text, debut timestamptz, plafond bigint)
   order by x.maillon
  on conflict do nothing;
  perform from public.ia_maillon_conso c
    join pg_catalog.jsonb_to_recordset(v_lignes) as x(maillon text, unite text, fenetre text, debut timestamptz)
      on (c.maillon, c.unite, c.fenetre, c.debut) = (x.maillon, x.unite, x.fenetre, x.debut)
   order by c.maillon, c.unite, c.fenetre, c.debut
     for update of c;
  update public.ia_maillon_conso c
     set consomme = greatest(c.consomme, x.plafond - p_reste), plafond = x.plafond,
         source = case when x.plafond - p_reste > c.consomme then p_source else c.source end
    from pg_catalog.jsonb_to_recordset(v_lignes)
      as x(maillon text, unite text, fenetre text, debut timestamptz, plafond bigint)
   where (c.maillon, c.unite, c.fenetre, c.debut) = (x.maillon, x.unite, x.fenetre, x.debut);
  if v_repos_jusqu_a is not null then
    perform private.ia_maillon_marque(p_maillon, 'repos', v_repos_jusqu_a, 'limite_du_fournisseur');
  end if;
  return true;
end $$;

-- Une indisponibilité (`repos`, `epuise`) n'est jamais abrégée par une plus courte, ni posée sur un maillon retiré :
-- un retrait n'est levé que par un `ok` explicite. Faux : l'état n'a pas changé pour cette raison.
create function private.ia_maillon_marque(p_maillon text, p_etat text, p_jusqu_a timestamptz, p_motif text)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_courant public.ia_maillon_etat;
begin
  if p_maillon is null or p_maillon !~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$'
     or p_etat is null or p_etat not in ('ok', 'repos', 'epuise', 'retire')
     or (p_etat in ('repos', 'epuise')) <> (p_jusqu_a is not null)
     or p_jusqu_a <= v_maintenant
     or (p_motif is null and p_etat <> 'ok') or p_motif !~ '^[a-z][a-z0-9_]{0,62}$' then
    raise exception 'marque invalide' using errcode = 'invalid_parameter_value';
  end if;
  insert into public.ia_maillon_etat (maillon, etat, depuis) values (p_maillon, 'ok', v_maintenant)
  on conflict do nothing;
  select * into strict v_courant from public.ia_maillon_etat where maillon = p_maillon for update;
  if p_etat in ('repos', 'epuise')
     and (v_courant.etat = 'retire' or (v_courant.etat in ('repos', 'epuise') and v_courant.jusqu_a >= p_jusqu_a)) then
    return false;
  end if;
  update public.ia_maillon_etat
     set etat = p_etat, jusqu_a = p_jusqu_a, motif = p_motif,
         depuis = case when v_courant.etat = p_etat then v_courant.depuis else v_maintenant end
   where maillon = p_maillon;
  return true;
end $$;

revoke all on function private.ia_publie_les_chaines(text, text, jsonb, jsonb),
  private.ia_maillon_fenetre(text, text, timestamptz), private.ia_maillon_quantites(jsonb),
  private.ia_maillon_impute(uuid[], jsonb), private.ia_maillon_reserve(text, jsonb),
  private.ia_maillon_regle(text, uuid, jsonb), private.ia_maillon_expire(),
  private.ia_maillon_recale(text, text, text, bigint, timestamptz, text),
  private.ia_maillon_marque(text, text, timestamptz, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
-- L'expiration n'est qu'à pg_cron, qui l'exécute en propriétaire.
grant execute on function private.ia_publie_les_chaines(text, text, jsonb, jsonb),
  private.ia_maillon_reserve(text, jsonb), private.ia_maillon_regle(text, uuid, jsonb),
  private.ia_maillon_recale(text, text, text, bigint, timestamptz, text),
  private.ia_maillon_marque(text, text, timestamptz, text)
  to popote_api;

/* Planification gardée comme 0310 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('ia-maillon-expire', '* * * * *', 'select private.ia_maillon_expire()')$q$;
    exception when others then
      raise warning 'L''EXPIRATION DES RÉSERVATIONS DE MAILLON N''EST PAS PLANIFIÉE : % (job « ia-maillon-expire »).',
        sqlerrm;
    end;
  else
    raise warning 'L''EXPIRATION DES RÉSERVATIONS DE MAILLON N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le '
      '(Database > Extensions), puis : select cron.schedule(''ia-maillon-expire'', ''* * * * *'', '
      '''select private.ia_maillon_expire()'').';
  end if;
end $$;
