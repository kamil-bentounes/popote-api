-- ═══════════════════════════════════════════════════════════════════════════
-- 0325 · L'ASSISTANT DANS L'EXPORT DE LA PERSONNE (plan socle 0.5 IA, I11b ; amendement à 0.4ter F10a, 0253)
--
-- Trois sections de plus à `GET /api/v1/me/export/{section}`, cadrées sur `private.qui_exporte()` comme les autres :
--  - `mon_export_assistant_fils` : ses fils, clé `(cree_le, id)`, avec leurs tours (ce qu'elle a écrit, gardé deux
--    jours, et l'issue) et leurs blocs (ce que l'assistant lui a proposé, tel qu'elle l'a vu). Le dernier point
--    complet et sa génération sortent à côté de l'élément, jamais dedans : l'API lit les messages et le résumé du
--    fil dans les points de contrôle, que ces fonctions n'atteignent pas (`ia/export.py`). Ni le jeton, ni
--    l'empreinte d'une demande, ni l'identifiant d'un tour, ni la réponse rejouée d'un tour ou d'un bloc.
--  - `mon_export_assistant_faits` : ses faits (portée « moi »), clé `(cree_le, id)`, l'aliment par son nom. Les faits
--    du foyer sont des données du foyer : comme elles, ils ne sont pas dans son export.
--  - `mon_export_assistant_usage` : ses appels de l'assistant (`ia_appel`, 90 jours), clé `(cree_le, id)`, sans
--    contenu (il n'y en a aucun) ni identifiant. Le quota (`ia_quota`, `ia_reservation`) ne fait que sommer et
--    réserver ces mêmes appels.
--  - `mon_export_assistant_index` : le nombre d'éléments de chacune, pour l'index.
-- Sans foyer, il ne reste rien : quitter le foyer efface l'assistant de la personne (0318). Les sections rendent alors
-- des pages vides.
--
-- Hors de l'export, et pourquoi : le cache de résultats (0314), une copie de lectures qu'elle a déjà, validées, dans
-- ses recettes ; le réglage de modèle (0315) et son journal, un réglage du foyer.
--
-- DROITS : `authenticated` seul exécute, et seulement sous la connexion de l'API (`private.qui_exporte()`).
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves, rien d'autre.
--
-- RETOUR ARRIÈRE : retirer d'abord les sections `assistant_*` de l'API, puis :
--   drop function public.mon_export_assistant_index();
--   drop function public.mon_export_assistant_usage(timestamptz, uuid, integer);
--   drop function public.mon_export_assistant_faits(timestamptz, uuid, integer);
--   drop function public.mon_export_assistant_fils(timestamptz, uuid, integer);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

/* Chaque fonction prend la personne avant toute lecture : une condition sur une table vide ne s'évalue pas, et
   la fonction rendrait une page vide au lieu de refuser un contexte sans personne ou une autre connexion. Les
   colonnes rendues portent le nom des colonnes lues : `use_column` lève l'ambiguïté. */
create function public.mon_export_assistant_fils(p_apres_cree timestamptz, p_apres_id uuid, p_limite integer)
returns table (cree_le timestamptz, id uuid, point uuid, generation integer, item jsonb)
language plpgsql
stable
security definer
set search_path = ''
as $$
#variable_conflict use_column
declare
  v_moi constant uuid := private.qui_exporte();
begin
  return query
  select f.cree_le, f.id, f.dernier_point_complet, f.dernier_point_generation,
         pg_catalog.jsonb_build_object(
           'id', f.id, 'created_at', f.cree_le, 'last_activity_at', f.derniere_activite, 'expires_at', f.expire_a,
           'turns', coalesce((
             select pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
                      'state', t.etat, 'outcome', t.issue, 'text', t.texte, 'resumed', t.repris,
                      'created_at', t.cree_le, 'finished_at', t.fini_le) order by t.cree_le, t.id)
               from public.ia_tour t
              where t.fil_id = f.id), '[]'::jsonb),
           'blocks', coalesce((
             select pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
                      'id', b.id, 'version', b.version, 'kind', b.genre, 'state', b.etat, 'day', b.jour_bloc,
                      'content', b.charge, 'created_at', b.cree_le, 'updated_at', b.modifie_le,
                      'expires_at', b.expire_a) order by b.cree_le, b.id)
               from public.ia_bloc b
              where b.fil_id = f.id), '[]'::jsonb))
    from public.ia_fil f
   where f.person_id = v_moi
     and (p_apres_cree is null or (f.cree_le, f.id) > (p_apres_cree, p_apres_id))
   order by f.cree_le, f.id
   limit private.limite_d_export(p_limite);
end;
$$;

create function public.mon_export_assistant_faits(p_apres_cree timestamptz, p_apres_id uuid, p_limite integer)
returns table (cree_le timestamptz, id uuid, item jsonb)
language plpgsql
stable
security definer
set search_path = ''
as $$
#variable_conflict use_column
declare
  v_moi constant uuid := private.qui_exporte();
begin
  return query
  select f.cree_le, f.id,
         pg_catalog.jsonb_build_object('id', f.id, 'category', f.categorie, 'food', a.name, 'value', f.valeur,
                                       'created_at', f.cree_le, 'updated_at', f.modifie_le,
                                       'review_at', f.revoir_le)
    from public.ia_fait f
    left join public.food a on a.id = f.food_id
   where f.person_id = v_moi
     and (p_apres_cree is null or (f.cree_le, f.id) > (p_apres_cree, p_apres_id))
   order by f.cree_le, f.id
   limit private.limite_d_export(p_limite);
end;
$$;

create function public.mon_export_assistant_usage(p_apres_cree timestamptz, p_apres_id uuid, p_limite integer)
returns table (cree_le timestamptz, id uuid, item jsonb)
language plpgsql
stable
security definer
set search_path = ''
as $$
#variable_conflict use_column
declare
  v_moi constant uuid := private.qui_exporte();
begin
  return query
  select a.cree_le, a.id,
         pg_catalog.jsonb_build_object('at', a.cree_le, 'graph', a.graphe, 'node', a.noeud, 'task', a.tache,
                                       'model', a.maillon_servi, 'mode', a.mode, 'from_cache', a.cache,
                                       'input_tokens', a.jetons_entree, 'cached_tokens', a.jetons_cache,
                                       'output_tokens', a.jetons_sortie, 'reasoning_tokens', a.jetons_reflexion,
                                       'cost_microusd', a.cout_microusd, 'duration_ms', a.duree_ms,
                                       'outcome', a.issue)
    from public.ia_appel a
   where a.person_id = v_moi
     and (p_apres_cree is null or (a.cree_le, a.id) > (p_apres_cree, p_apres_id))
   order by a.cree_le, a.id
   limit private.limite_d_export(p_limite);
end;
$$;

create function public.mon_export_assistant_index()
returns table (assistant_fils bigint, assistant_faits bigint, assistant_usage bigint)
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_moi constant uuid := private.qui_exporte();
begin
  return query
  select (select count(*) from public.ia_fil f where f.person_id = v_moi),
         (select count(*) from public.ia_fait f where f.person_id = v_moi),
         (select count(*) from public.ia_appel a where a.person_id = v_moi);
end;
$$;

comment on function public.mon_export_assistant_fils(timestamptz, uuid, integer) is
  'Une page de ses fils de l''assistant et de leurs tours, après (cree_le, id) ; l''API y ajoute les messages. authenticated seul.';
comment on function public.mon_export_assistant_faits(timestamptz, uuid, integer) is
  'Une page de ses faits (portée moi), après (cree_le, id). authenticated seul.';
comment on function public.mon_export_assistant_usage(timestamptz, uuid, integer) is
  'Une page de ses appels de l''assistant, après (cree_le, id), sans contenu ni identifiant. authenticated seul.';
comment on function public.mon_export_assistant_index() is
  'Le nombre d''éléments de chaque section de l''assistant de son export. authenticated seul.';

revoke all on function public.mon_export_assistant_fils(timestamptz, uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_assistant_faits(timestamptz, uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_assistant_usage(timestamptz, uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.mon_export_assistant_index()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

grant execute on function public.mon_export_assistant_fils(timestamptz, uuid, integer) to authenticated;
grant execute on function public.mon_export_assistant_faits(timestamptz, uuid, integer) to authenticated;
grant execute on function public.mon_export_assistant_usage(timestamptz, uuid, integer) to authenticated;
grant execute on function public.mon_export_assistant_index() to authenticated;
