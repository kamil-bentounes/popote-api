-- ═══════════════════════════════════════════════════════════════════════════
-- 0311 · LA TRACE DES APPELS DE L'ASSISTANT (plan socle 0.5 IA, I4d)
--
-- Une ligne `ia_appel` par appel du routeur : ce qu'il a demandé, ce qui l'a servi, ce que cela a coûté. Elle sert
-- au coût par nœud, au diagnostic des replis et aux alertes ; elle ne porte AUCUN contenu : la liste des colonnes est
-- fermée (un test la compare), et chaque texte suit le motif d'un identifiant, borné en longueur, si bien qu'un
-- message, une erreur du fournisseur ou un prénom n'y entrent pas. Gardée 90 jours ; la personne est détachée à
-- son départ (`private.efface_ia_appel`, que le répartiteur `private.efface_l_ia_de` appellera, 0.4ter F3) et à la
-- suppression de son compte (clé étrangère).
--
-- Le palier se déduit du maillon servi (`palier/modèle`, comme `llm-config.yaml`) : une colonne générée, qui ne
-- peut pas le contredire.
--
-- Les deux vues sont les « métriques » du plan (§ 9e, § 6) : des vues SQL lues par le propriétaire, pas un backend.
-- `security_invoker` : elles lisent avec les droits de qui les lit, et aucun rôle de l'API n'en a sur la table.
--
-- COMPATIBLE avec l'appli en ligne : table, vues et fonctions neuves.
--
-- Retour arrière (les traces sont perdues) :
--   select cron.unschedule('ia-appel-purge');   -- si pg_cron est là
--   drop view public.ia_repli_total, public.ia_cout_par_noeud;
--   drop function private.ia_trace_appel(uuid, text, text, text, text, text, text, text, boolean, integer, text,
--     integer, integer, integer, integer, bigint, bigint, bigint, integer, text),
--     private.efface_ia_appel(uuid), private.ia_appel_purge();
--   drop table public.ia_appel;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Les motifs de `llm_config.py` : `Name` pour un nom, `LinkId` pour un maillon, bornés ici en longueur.
create table public.ia_appel (
  id                 uuid primary key default gen_random_uuid(),
  cree_le            timestamptz not null,
  person_id          uuid references public.user_profile (id) on delete set null,
  graphe             text not null check (graphe ~ '^[a-z][a-z0-9_]{0,62}$'),
  noeud              text not null check (noeud ~ '^[a-z][a-z0-9_]{0,62}$'),
  tache              text not null check (tache ~ '^[a-z][a-z0-9_]{0,62}$'),
  maillon_demande    text not null check (maillon_demande ~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$'),
  maillon_servi      text check (maillon_servi ~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$'),
  palier             text generated always as (pg_catalog.split_part(maillon_servi, '/', 1)) stored,
  fournisseur        text check (fournisseur ~ '^[a-z][a-z0-9_]{0,62}$'),
  mode               text not null check (mode in ('normal', 'reduced', 'rest')),
  cache              boolean not null,
  -- Au plus trois essais par appel (§ 6 du routeur) ; 0 quand rien n'a été appelé (cache, repos).
  tentatives         smallint not null check (tentatives between 0 and 3),
  motif              text check (motif ~ '^[a-z][a-z0-9_]{0,62}$'),
  jetons_entree      integer not null check (jetons_entree >= 0),
  jetons_cache       integer not null check (jetons_cache >= 0),
  jetons_sortie      integer not null check (jetons_sortie >= 0),
  jetons_reflexion   integer not null check (jetons_reflexion >= 0),
  reserve_microusd   bigint not null check (reserve_microusd >= 0),
  cout_microusd      bigint not null check (cout_microusd >= 0),
  cout_vise_microusd bigint not null check (cout_vise_microusd >= 0),
  duree_ms           integer not null check (duree_ms >= 0),
  issue              text not null check (issue ~ '^[a-z][a-z0-9_]{0,62}$'),
  check ((maillon_servi is null) = (fournisseur is null))
);
create index ia_appel_cree_le on public.ia_appel (cree_le);
create index ia_appel_personne on public.ia_appel (person_id) where person_id is not null;

alter table public.ia_appel enable row level security;
alter table public.ia_appel force row level security;
revoke all on table public.ia_appel from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── Les vues ────────────────────────────────────────────────────────────────
-- Le jour est celui du quota (0310) : de 6 h à 6 h, heure de Paris. `au_dela_de_la_reserve` compte les appels dont le
-- coût a dépassé le pire cas réservé : un pire cas mal calculé, que l'alerte doit voir (le quota, lui, compte la
-- facture telle quelle).
create view public.ia_cout_par_noeud with (security_invoker = true) as
select ((a.cree_le at time zone 'Europe/Paris') - interval '6 hours')::date as jour,
       a.graphe,
       a.noeud,
       a.tache,
       pg_catalog.count(*)::integer as appels,
       pg_catalog.sum(a.cout_microusd)::bigint as cout_microusd,
       pg_catalog.round(pg_catalog.avg(a.cout_microusd))::bigint as cout_moyen_microusd,
       pg_catalog.round(pg_catalog.avg(a.cout_vise_microusd))::bigint as cout_vise_moyen_microusd,
       (pg_catalog.count(*) filter (where a.cout_microusd > a.reserve_microusd))::integer as au_dela_de_la_reserve
  from public.ia_appel a
 group by 1, a.graphe, a.noeud, a.tache;

-- Le compteur `ia_repli_total{tache,motif}` du § 6, sur les 90 jours gardés.
create view public.ia_repli_total with (security_invoker = true) as
select a.tache, a.motif, pg_catalog.count(*)::integer as total
  from public.ia_appel a
 where a.motif is not null
 group by a.tache, a.motif;

revoke all on table public.ia_cout_par_noeud, public.ia_repli_total
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── Écrire une trace ────────────────────────────────────────────────────────
-- La personne d'abord (`for key share`, l'ordre de 0310) : une suppression de compte en cours est attendue, et la
-- trace s'écrit ensuite sans personne au lieu d'échouer sur la clé étrangère. Une trace ne fait jamais échouer un
-- appel déjà payé.
create function private.ia_trace_appel(
  p_personne uuid, p_graphe text, p_noeud text, p_tache text, p_maillon_demande text, p_maillon_servi text,
  p_fournisseur text, p_mode text, p_cache boolean, p_tentatives integer, p_motif text, p_jetons_entree integer,
  p_jetons_cache integer, p_jetons_sortie integer, p_jetons_reflexion integer, p_reserve_microusd bigint,
  p_cout_microusd bigint, p_cout_vise_microusd bigint, p_duree_ms integer, p_issue text)
returns void language plpgsql volatile security definer set search_path = '' as $$
declare v_personne uuid;
begin
  select u.id into v_personne from public.user_profile u where u.id = p_personne for key share;
  insert into public.ia_appel (cree_le, person_id, graphe, noeud, tache, maillon_demande, maillon_servi, fournisseur,
                               mode, cache, tentatives, motif, jetons_entree, jetons_cache, jetons_sortie,
                               jetons_reflexion, reserve_microusd, cout_microusd, cout_vise_microusd, duree_ms, issue)
  values (public.maintenant(), v_personne, p_graphe, p_noeud, p_tache, p_maillon_demande, p_maillon_servi,
          p_fournisseur, p_mode, p_cache, p_tentatives, p_motif, p_jetons_entree, p_jetons_cache, p_jetons_sortie,
          p_jetons_reflexion, p_reserve_microusd, p_cout_microusd, p_cout_vise_microusd, p_duree_ms, p_issue);
end $$;

-- ── Le départ et la purge ───────────────────────────────────────────────────
-- Les traces restent, sans personne : le coût du foyer et de l'instance reste juste.
create function private.efface_ia_appel(p_person uuid)
returns void language sql volatile security definer set search_path = '' as $$
  update public.ia_appel set person_id = null where person_id = p_person
$$;

create function private.ia_appel_purge()
returns void language sql volatile security definer set search_path = '' as $$
  delete from public.ia_appel where cree_le < public.maintenant() - interval '90 days'
$$;

revoke all on function
  private.ia_trace_appel(uuid, text, text, text, text, text, text, text, boolean, integer, text, integer, integer,
    integer, integer, bigint, bigint, bigint, integer, text),
  private.efface_ia_appel(uuid), private.ia_appel_purge()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function
  private.ia_trace_appel(uuid, text, text, text, text, text, text, text, boolean, integer, text, integer, integer,
    integer, integer, bigint, bigint, bigint, integer, text)
  to popote_api;

/* Planification gardée comme 0191 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('ia-appel-purge', '17 4 * * *', 'select private.ia_appel_purge()')$q$;
    exception when others then
      raise warning 'LA PURGE DES TRACES DE L''ASSISTANT N''EST PAS PLANIFIÉE : % (job « ia-appel-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DES TRACES DE L''ASSISTANT N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le '
      '(Database > Extensions), puis : select cron.schedule(''ia-appel-purge'', ''17 4 * * *'', '
      '''select private.ia_appel_purge()'').';
  end if;
end $$;
