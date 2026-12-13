-- ═══════════════════════════════════════════════════════════════════════════
-- 0322 · LE JUGEMENT DE CHAQUE MAILLON DANS LE MIROIR DES CHAÎNES (plan socle 0.5 IA, I4b)
--
-- Ce que la limite du foyer (0323) juge sans le YAML, publié par l'API au démarrage avec le reste du miroir
-- (`maillons.chain_rows`) : `selectionnable` (la tâche peut le choisir), `reduit` (sous son niveau, ou une variante
-- privée d'une capacité), `pire_cas_unites` (requêtes, jetons, secondes, neurones d'un appel), `lignes_requises` (les
-- lignes datées qui ouvrent son palier et la classe de la tâche) et `lignes_sante` (celles qui lui ouvrent D5 ; nul :
-- jamais). Les quatre premières vont ensemble ; `ia_publie_les_chaines` vérifie les unités comme une réservation.
--
-- COMPATIBLE avec l'appli en ligne : des colonnes nullables ; la publication d'avant (sans les nouvelles clés) reste
-- acceptée, ses lignes restent sans jugement. L'API qui démarre la republie (l'empreinte change).
--
-- Retour arrière : `ia_publie_les_chaines` avec le corps de 0312, puis
--   alter table public.ia_chaine_maillon drop constraint ia_chaine_maillon_jugement_entier,
--     drop column selectionnable, drop column reduit, drop column pire_cas_unites, drop column lignes_requises,
--     drop column lignes_sante;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Les lignes datées s'écrivent comme dans `ia_route_etat` ; `array_position(…, null)` : `array_to_string` sauterait
-- un élément nul.
alter table public.ia_chaine_maillon
  add column selectionnable  boolean,
  add column reduit          boolean,
  add column pire_cas_unites jsonb check (pg_catalog.jsonb_typeof(pire_cas_unites) = 'object'),
  add column lignes_requises text[] check (
    pg_catalog.array_position(lignes_requises, null) is null
    and pg_catalog.array_to_string(lignes_requises, ',') ~ '^(ia_[a-z0-9_]{1,60}_le(,ia_[a-z0-9_]{1,60}_le)*)?$'),
  add column lignes_sante    text[] check (
    pg_catalog.array_position(lignes_sante, null) is null
    and pg_catalog.array_to_string(lignes_sante, ',') ~ '^(ia_[a-z0-9_]{1,60}_le(,ia_[a-z0-9_]{1,60}_le)*)?$'),
  add constraint ia_chaine_maillon_jugement_entier check (
    (selectionnable is null) = (reduit is null)
    and (reduit is null) = (pire_cas_unites is null)
    and (pire_cas_unites is null) = (lignes_requises is null));

create or replace function private.ia_publie_les_chaines(p_config_version text, p_empreinte text, p_lignes jsonb,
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
  perform private.ia_maillon_quantites(l -> 'pire_cas_unites')
     from pg_catalog.jsonb_array_elements(p_lignes) l
    where coalesce(pg_catalog.jsonb_typeof(l -> 'pire_cas_unites'), 'null') <> 'null';
  delete from public.ia_chaine_maillon;
  delete from public.ia_maillon_limite;
  insert into public.ia_chaine_maillon (tache, rang, maillon, niveau, variante, pire_cas_microusd, selectionnable,
                                        reduit, pire_cas_unites, lignes_requises, lignes_sante)
  select x.tache, x.rang, x.maillon, x.niveau, x.variante, x.pire_cas_microusd, x.selectionnable, x.reduit,
         x.pire_cas_unites, x.lignes_requises, x.lignes_sante
    from pg_catalog.jsonb_to_recordset(p_lignes)
      as x(tache text, rang smallint, maillon text, niveau text, variante text, pire_cas_microusd bigint,
           selectionnable boolean, reduit boolean, pire_cas_unites jsonb, lignes_requises text[], lignes_sante text[]);
  insert into public.ia_maillon_limite (maillon, unite, fenetre, plafond)
  select x.maillon, x.unite, x.fenetre, x.plafond
    from pg_catalog.jsonb_to_recordset(p_limites) as x(maillon text, unite text, fenetre text, plafond bigint);
  insert into public.ia_config_miroir (seul, config_version, empreinte, publie_le)
  values (true, p_config_version, p_empreinte, public.maintenant())
  on conflict (seul) do update
    set config_version = excluded.config_version, empreinte = excluded.empreinte, publie_le = excluded.publie_le;
  return 'publie';
end $$;
