-- ═══════════════════════════════════════════════════════════════════════════
-- 0560 · LE CHEMIN D'UN TOUR DE L'ASSISTANT (plan des évaluations de l'IA, § 5.2, I14c)
--
-- `ia_appel` (0311) dit chaque appel au modèle ; rien ne disait quel tour l'avait fait, ni par quels nœuds le tour
-- était passé. Trois pièces, sans aucun contenu :
--
-- 1. `ia_appel.tour_id` : le `turn_id` du tour qui a fait l'appel. Une colonne neuve, nulle pour les traces déjà
--    écrites et pour celles de l'appli qui tourne encore (l'ancienne `ia_trace_appel` reste, à retirer une version
--    plus tard) ; la nouvelle signature la prend en plus.
-- 2. `ia_trace` : une ligne par pas du graphe (un nœud qui a fini), écrite quand il finit, dans l'ordre du tour,
--    avec sa durée et les chiffres sans source qu'il a retirés d'une réponse ; le pas qui a rendu la réponse porte
--    le délai du premier mot depuis le début du tour. Le graphe d'un pas est la branche qui l'a joué, `fil` à la
--    racine : les mêmes noms que `ia_appel.graphe` et `ia_appel.noeud`.
-- 3. `ia_chemin_du_tour` : le chemin reconstitué, pas par pas, avec les appels de chaque nœud (maillon servi, repli,
--    essais, issue).
--
-- Gardé 90 jours comme `ia_appel`, par la même purge. Aucune personne : le pas n'est nommé que par son tour, qui
-- ne mène à elle que par `ia_tour` tant que le fil vit ; le fil effacé (0318), le chemin n'est plus à personne.
-- Ce que la personne a dit, et ce qui lui a été répondu, restent dans `ia_tour`.
--
-- COMPATIBLE avec l'appli en ligne : une colonne nullable, une table, une vue et des fonctions neuves ; la purge
-- garde son nom et sa signature.
--
-- Retour arrière (les chemins sont perdus, les traces d'appel restent) :
--   drop view public.ia_chemin_du_tour;
--   drop function private.ia_trace_appel(uuid, text, text, text, text, text, text, text, boolean, integer, text,
--     integer, integer, integer, integer, bigint, bigint, bigint, integer, text, uuid),
--     private.ia_trace_le_pas(uuid, text, text, integer, integer, integer);
--   drop table public.ia_trace;
--   drop index public.ia_appel_tour;
--   alter table public.ia_appel drop column tour_id;
--   puis recréer private.ia_appel_purge() telle que 0311 l'écrit.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

alter table public.ia_appel add column tour_id uuid;
create index ia_appel_tour on public.ia_appel (tour_id) where tour_id is not null;

create table public.ia_trace (
  tour_id        uuid not null,
  rang           smallint not null check (rang between 1 and 200),
  cree_le        timestamptz not null,
  graphe         text not null check (graphe ~ '^[a-z][a-z0-9_]{0,62}$'),
  noeud          text not null check (noeud ~ '^[a-z][a-z0-9_]{0,62}$'),
  duree_ms       integer not null check (duree_ms >= 0),
  premier_mot_ms integer check (premier_mot_ms >= 0),
  chiffres_retires smallint not null check (chiffres_retires >= 0),
  primary key (tour_id, rang)
);
create index ia_trace_cree_le on public.ia_trace (cree_le);

alter table public.ia_trace enable row level security;
alter table public.ia_trace force row level security;
revoke all on table public.ia_trace from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── Les écritures ───────────────────────────────────────────────────────────
-- La personne d'abord (`for key share`), comme 0311 : une suppression de compte en cours est attendue, et la trace
-- s'écrit ensuite sans personne.
create function private.ia_trace_appel(
  p_personne uuid, p_graphe text, p_noeud text, p_tache text, p_maillon_demande text, p_maillon_servi text,
  p_fournisseur text, p_mode text, p_cache boolean, p_tentatives integer, p_motif text, p_jetons_entree integer,
  p_jetons_cache integer, p_jetons_sortie integer, p_jetons_reflexion integer, p_reserve_microusd bigint,
  p_cout_microusd bigint, p_cout_vise_microusd bigint, p_duree_ms integer, p_issue text, p_tour uuid)
returns void language plpgsql volatile security definer set search_path = '' as $$
declare v_personne uuid;
begin
  select u.id into v_personne from public.user_profile u where u.id = p_personne for key share;
  insert into public.ia_appel (cree_le, person_id, graphe, noeud, tache, maillon_demande, maillon_servi, fournisseur,
                               mode, cache, tentatives, motif, jetons_entree, jetons_cache, jetons_sortie,
                               jetons_reflexion, reserve_microusd, cout_microusd, cout_vise_microusd, duree_ms, issue,
                               tour_id)
  values (public.maintenant(), v_personne, p_graphe, p_noeud, p_tache, p_maillon_demande, p_maillon_servi,
          p_fournisseur, p_mode, p_cache, p_tentatives, p_motif, p_jetons_entree, p_jetons_cache, p_jetons_sortie,
          p_jetons_reflexion, p_reserve_microusd, p_cout_microusd, p_cout_vise_microusd, p_duree_ms, p_issue, p_tour);
end $$;

-- Un pas s'écrit quand il finit, pendant le tour : son heure, celle de la base comme celle des appels, range
-- chaque appel dans le pas de son nœud qui l'a suivi, même quand un nœud joue deux fois. Le rang suit le dernier
-- pas du tour : « Réessayer » rejoue le même `turn_id` après une coupure, et son chemin continue celui de
-- l'essai coupé. Au-delà de 200 pas, rien ne s'écrit. Un tour rejoué (la réponse gardée) ne joue aucun pas.
-- Deux essais du même tour ne tournent pas ensemble (le bail du fil) ; s'ils se croisaient, la clé primaire
-- refuserait le pas de l'un, et l'API cesse alors de tracer ce tour.
create function private.ia_trace_le_pas(
  p_tour uuid, p_graphe text, p_noeud text, p_duree_ms integer, p_premier_mot_ms integer,
  p_chiffres_retires integer)
returns void language sql volatile security definer set search_path = '' as $$
  insert into public.ia_trace (tour_id, rang, cree_le, graphe, noeud, duree_ms, premier_mot_ms, chiffres_retires)
  select p_tour, coalesce(pg_catalog.max(t.rang), 0) + 1, public.maintenant(), p_graphe, p_noeud, p_duree_ms,
         p_premier_mot_ms, p_chiffres_retires
    from public.ia_trace t
   where t.tour_id = p_tour
  having coalesce(pg_catalog.max(t.rang), 0) < 200
$$;

-- ── La purge ────────────────────────────────────────────────────────────────
-- Comme les appels (0311) : les pas partent à 90 jours, par le même job.

create or replace function private.ia_appel_purge()
returns void language sql volatile security definer set search_path = '' as $$
  delete from public.ia_appel where cree_le < public.maintenant() - interval '90 days';
  delete from public.ia_trace where cree_le < public.maintenant() - interval '90 days';
$$;

revoke all on function
  private.ia_trace_appel(uuid, text, text, text, text, text, text, text, boolean, integer, text, integer, integer,
    integer, integer, bigint, bigint, bigint, integer, text, uuid),
  private.ia_trace_le_pas(uuid, text, text, integer, integer, integer), private.ia_appel_purge()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function
  private.ia_trace_appel(uuid, text, text, text, text, text, text, text, boolean, integer, text, integer, integer,
    integer, integer, bigint, bigint, bigint, integer, text, uuid),
  private.ia_trace_le_pas(uuid, text, text, integer, integer, integer)
  to popote_api;

-- ── La vue ──────────────────────────────────────────────────────────────────
-- Un pas par ligne, ses appels en tableau dans l'ordre : ceux de son nœud, écrits après le pas précédent du même
-- nœud et avant lui. Une branche jouée d'un seul nœud racine (`aider`, `declarer_charges`) trace ses appels sous
-- son propre graphe, où aucun pas ne s'écrit : ils vont au nœud racine qui porte ce nom. Un tour écrit par
-- l'ancienne fonction a ses pas sans appels.
create view public.ia_chemin_du_tour with (security_invoker = true) as
select t.tour_id,
       t.cree_le,
       t.rang,
       t.graphe,
       t.noeud,
       t.duree_ms,
       t.premier_mot_ms,
       t.chiffres_retires,
       coalesce(
         (select pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
                   'tache', a.tache, 'maillon_servi', a.maillon_servi, 'mode', a.mode, 'cache', a.cache,
                   'tentatives', a.tentatives, 'motif', a.motif, 'duree_ms', a.duree_ms, 'issue', a.issue)
                 order by a.cree_le, a.id)
            from public.ia_appel a
           where a.tour_id = t.tour_id
             and ((a.graphe = t.graphe and a.noeud = t.noeud)
                  or (t.graphe = 'fil' and t.noeud = a.graphe
                      and not exists (select from public.ia_trace b
                                       where b.tour_id = t.tour_id and b.graphe = a.graphe)))
             and a.cree_le <= t.cree_le
             and a.cree_le > coalesce((select pg_catalog.max(p.cree_le) from public.ia_trace p
                                        where p.tour_id = t.tour_id and p.graphe = t.graphe and p.noeud = t.noeud
                                          and p.rang < t.rang), '-infinity')),
         '[]'::jsonb) as appels
  from public.ia_trace t;

revoke all on table public.ia_chemin_du_tour
  from public, anon, authenticated, service_role, popote_api, popote_internal;
