-- ═══════════════════════════════════════════════════════════════════════════
-- 0924 · L'ÉCRAN PARTAGÉ FAIT AGIR CHAQUE MEMBRE (défaut du test du monde Cuisiner, popote-api #1426 ; spec § 11.1)
--
--  - `private.cuisiner_rang_du_cuisinier` : « On partage cet écran » montre une carte par cuisinier, « chacune avec
--    son Fait » (la tablette posée sur le plan de travail). Le cuisinier d'un autre membre se lit et agit donc depuis
--    l'écran d'une personne du foyer : sa cuisine, « Fait », « Passer », « Aider », avec ou sans réseau. Un
--    cuisinier sans compte reste à qui l'a ajouté (sa carte est toujours sur son écran) ; un cuisinier inconnu ou
--    d'une autre session reste refusé (`geste_d_un_autre_compte`). Le geste garde la personne qui a appuyé : elle
--    seule le rejoue ou l'annule.
--
-- Chaque appelant (`public.cuisiner_cuisine`, `cuisiner_fait`, `cuisiner_passe`, `cuisiner_prend_une_etape`,
-- `cuisiner_annule_un_fait`, `cuisiner_geste_hors_ligne`) a déjà refusé une session hors du foyer de la personne
-- (`session_introuvable`) : le cuisinier d'un autre foyer ne s'atteint pas.
--
-- COMPATIBLE avec l'appli en ligne : même signature ; des gestes refusés `geste_d_un_autre_compte` sont acceptés.
-- RETOUR ARRIÈRE : `create or replace` de `private.cuisiner_rang_du_cuisinier` avec sa définition de 0347.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_rang_du_cuisinier(p_session uuid, p_cook uuid, p_person uuid)
returns int
language sql stable set search_path = '' as $$
  select c.rank
    from public.cook_session_cook c
   where c.session_id = p_session
     and case when p_cook is null then c.person_id = p_person
              else c.id = p_cook and (c.person_id is not null or c.added_by = p_person)
         end;
$$;
