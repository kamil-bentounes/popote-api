-- ═══════════════════════════════════════════════════════════════════════════
-- 0542 · RÉGLER EN PARLANT (plan Foyer et réglages, G22, migration GM9b ; spec Foyer § 9.4)
--
-- « Mets-moi 2 200 kcal » : l'assistant propose un bloc `reglage`, et rien ne change avant que la personne le
-- valide d'un toucher. Trois changements :
--  1. Le genre de bloc `reglage`, dont la charge porte l'action (l'une des quatre de 0541), et `de`, `a`, `effet`
--     tels que `private.recapitule_un_reglage` les a rendus.
--  2. `public.ia_recapitule_un_reglage(demande)` : ce que l'outil `proposer_reglage` lit, sous la personne de la
--     session (`auth.uid()`), jamais une autre. La demande est une action de 0541 à qui peuvent manquer les
--     valeurs que la personne n'a pas dites (un objectif, un repas) et le jour d'effet : ils sont repris de `de`
--     et de `effet`, lus dans la même fonction. Rend l'action complète avec `de`, `a` et `effet` ; nul pour un
--     premier objectif sans ses deux valeurs, ou quand la valeur reprise est hors des bornes d'aujourd'hui (un
--     objectif écrit avant elles). Une demande mal formée lève (`22023`) : l'outil n'en envoie pas.
--  3. `public.ia_valide_le_bloc` (0470) valide aussi un bloc `reglage` : `private.applique_un_reglage`, avec
--     l'identifiant du bloc (un double appui n'écrit qu'une fois) et le `de` que la personne a vu. Le réglage a
--     changé depuis (`reglage_change`), ou la couleur vient d'être prise (`couleur_prise`) : rien ne s'écrit, le
--     bloc passe `a_recomposer` avec ce motif, comme un repas changé. Verrous : pour un bloc `reglage`, le foyer
--     puis la personne avant le fil et le bloc (l'ordre de `docs/securite.md` § 4.14 ; `applique_un_reglage` les
--     reprend, ils sont réentrants). Le genre d'un bloc ne change jamais : le lire avant de verrouiller est sûr.
--     Les autres genres, `charges` (0470) compris, gardent leur comportement et leurs verrous.
--
-- DROITS : `ia_recapitule_un_reglage`, à `authenticated` seul ; `ia_valide_le_bloc` garde les siens (0470).
-- COMPATIBLE avec l'appli en ligne : un genre qu'aucun code en ligne n'écrit, une fonction neuve, et une
-- validation qui garde sa signature et son comportement pour les genres existants.
-- RETOUR ARRIÈRE :
--   delete from public.ia_bloc where genre = 'reglage';
--   alter table public.ia_bloc drop constraint ia_bloc_genre_check, add constraint ia_bloc_genre_check
--     check (genre in ('recapitulatif', 'navigation', 'fait', 'dosage', 'charges'));
--   drop function public.ia_recapitule_un_reglage(jsonb);
--   puis recréer `public.ia_valide_le_bloc` telle que 0470 l'écrit.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le genre ─────────────────────────────────────────────────────────────────────────────────────────────
alter table public.ia_bloc drop constraint ia_bloc_genre_check;
alter table public.ia_bloc add constraint ia_bloc_genre_check
  check (genre in ('recapitulatif', 'navigation', 'fait', 'dosage', 'charges', 'reglage'));

-- ── 2. Le récapitulatif d'une demande ───────────────────────────────────────────────────────────────────────
create function public.ia_recapitule_un_reglage(p_demande jsonb)
returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_me constant uuid := auth.uid();
  v_kind constant text := p_demande ->> 'kind';
  v_lu jsonb;
  v_action jsonb := p_demande;
begin
  if v_me is null then
    raise exception 'Une personne est obligatoire.' using errcode = 'insufficient_privilege';
  end if;
  if v_kind in ('set_goals', 'set_meals_to_fill') then
    -- `de` et `effet` ne dépendent pas des valeurs demandées : une lecture sans elles les donne.
    v_lu := private.recapitule_un_reglage(v_me, pg_catalog.jsonb_build_object('kind', v_kind));
    if v_kind = 'set_goals' then
      v_action := v_action || pg_catalog.jsonb_build_object(
        'energy_kcal', coalesce(p_demande -> 'energy_kcal', v_lu #> '{de,energy_kcal}'),
        'protein_g', coalesce(p_demande -> 'protein_g', v_lu #> '{de,protein_g}'),
        'effective_from', v_lu #> '{effet,effective_from}');
      -- `->>` : une valeur absente de `de` est un `null` JSON, que `->` rendrait tel quel.
      if v_action ->> 'energy_kcal' is null or v_action ->> 'protein_g' is null then
        return null;
      end if;
    else
      v_action := v_action || pg_catalog.jsonb_build_object(
        'lunch', coalesce(p_demande -> 'lunch', v_lu #> '{de,lunch}'),
        'dinner', coalesce(p_demande -> 'dinner', v_lu #> '{de,dinner}'));
    end if;
  end if;
  if not private.reglage_bien_forme(v_action) then
    raise exception 'reglage_hors_liste' using errcode = 'invalid_parameter_value';
  end if;
  -- L'outil n'envoie que des valeurs dans les bornes : une valeur hors d'elles est reprise d'un objectif écrit
  -- avant elles, que `regle_mes_objectifs` refuserait à la validation. La personne dit alors les deux.
  if v_kind = 'set_goals' and exists (
       select from private.bornes_des_objectifs() b
         join (values ('energy_kcal', (v_action ->> 'energy_kcal')::int),
                      ('protein_g', (v_action ->> 'protein_g')::int)) as v (goal, value) on v.goal = b.goal
        where v.value not between b.minimum and b.maximum or (v.value - b.minimum) % b.step <> 0) then
    return null;
  end if;
  return private.recapitule_un_reglage(v_me, v_action) || pg_catalog.jsonb_build_object('action', v_action);
end $$;
comment on function public.ia_recapitule_un_reglage(jsonb) is
  'Ce que l''outil `proposer_reglage` propose à la personne connectée : l''action complète, avec `de`, `a` et'
  ' `effet` (0541). Nul pour un objectif dont une valeur manque, ou reprise hors des bornes.';

revoke all on function public.ia_recapitule_un_reglage(jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_recapitule_un_reglage(jsonb) to authenticated;

-- ── 3. La validation ────────────────────────────────────────────────────────────────────────────────────────
-- 0470, plus le genre `reglage` et ses verrous.
create or replace function public.ia_valide_le_bloc(
  p_fil uuid, p_bloc uuid, p_version integer, p_action text, p_today_day date, p_today_meal text
)
returns jsonb language plpgsql volatile security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_maintenant constant timestamptz := public.maintenant();
  fil public.ia_fil;
  bloc public.ia_bloc;
  v_ecrit jsonb;
  v_motif text;
  v_conclusion boolean;
begin
  if p_action is null or p_action not in ('valider', 'abandonner') then
    raise exception 'action_invalide' using errcode = '22023';
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;
  if v_personne is null or v_foyer is null then
    return pg_catalog.jsonb_build_object('issue', 'bloc_introuvable');
  end if;

  -- Le verrou Budget du foyer passe avant la personne et le fil.
  if p_action = 'valider' and exists (
       select from public.ia_bloc b where b.id = p_bloc and b.person_id = v_personne and b.genre = 'charges') then
    perform public.verrou_du_foyer(v_foyer);
  end if;
  -- Le foyer (une couleur est unique dans le foyer), puis la personne, passent avant le fil et le bloc.
  if p_action = 'valider' and exists (
       select from public.ia_bloc b where b.id = p_bloc and b.person_id = v_personne and b.genre = 'reglage') then
    perform private.verrouille_mon_foyer();
    perform private.verrouille_la_personne(v_personne);
  end if;

  fil := private.ia_fil_du_membre(v_foyer, v_personne, p_fil);
  if fil.id is not null then
    select * into bloc from public.ia_bloc b
     where b.id = p_bloc and b.fil_id = p_fil and b.person_id = v_personne
       for update;
  end if;
  if bloc.id is null then
    return pg_catalog.jsonb_build_object('issue', 'bloc_introuvable');
  end if;

  -- Le même appel, déjà fait : ce qui a été écrit, sans rien écrire ni conclure de nouveau.
  if bloc.version = p_version
     and (bloc.etat, p_action) in (('valide', 'valider'), ('abandonne', 'abandonner')) then
    return pg_catalog.jsonb_build_object('issue', bloc.etat, 'replay', true, 'conclusion', false,
                                         'bloc', pg_catalog.to_jsonb(bloc));
  end if;
  if bloc.etat = 'attente' and bloc.expire_a <= v_maintenant then
    update public.ia_bloc b set etat = 'expire', modifie_le = v_maintenant where b.id = p_bloc
    returning * into bloc;
  end if;
  if bloc.etat <> 'attente' then
    return pg_catalog.jsonb_build_object(
      'issue', case bloc.etat when 'expire' then 'bloc_expire' else 'bloc_deja_traite' end,
      'bloc', pg_catalog.to_jsonb(bloc));
  end if;
  if bloc.version <> p_version then
    return pg_catalog.jsonb_build_object('issue', 'bloc_version_perimee', 'bloc', pg_catalog.to_jsonb(bloc));
  end if;

  if p_action = 'valider' then
    -- Il attend sa recomposition : rien ne s'écrit d'une charge que le repas a dépassée.
    if bloc.a_recomposer is not null then
      return pg_catalog.jsonb_build_object('issue', 'a_recomposer', 'bloc', pg_catalog.to_jsonb(bloc));
    end if;
    if not bloc.valide_possible then
      return pg_catalog.jsonb_build_object('issue', 'bloc_incomplet', 'bloc', pg_catalog.to_jsonb(bloc));
    end if;
    case bloc.genre
      when 'recapitulatif' then
        v_ecrit := public.note_un_repas(
          p_bloc, (bloc.charge #>> '{target,day}')::date,
          case bloc.charge #>> '{target,meal}' when 'lunch' then 'dejeuner' when 'dinner' then 'diner' end,
          p_today_day, p_today_meal, null, private.ia_lignes_du_recapitulatif(bloc.charge));
        -- L'identifiant du bloc, que la personne lit, a déjà servi à une autre saisie : rien de ce bloc ne s'écrira.
        if v_ecrit ->> 'status' = 'identifiant_deja_utilise' then
          return pg_catalog.jsonb_build_object('issue', 'bloc_deja_traite', 'bloc', pg_catalog.to_jsonb(bloc));
        end if;
        v_motif := case v_ecrit ->> 'status'
                     when 'ok' then null
                     when 'cible_impossible' then 'moment_change'
                     when 'repas_change' then 'repas_change'
                     when 'part_plus_disponible' then 'part_plus_disponible'
                     when 'aucun_plat_prevu' then 'aucun_plat_prevu'
                     when 'part_non_eligible' then 'part_non_eligible'
                     when 'repas_deja_note' then 'repas_deja_note'
                   end;
        -- Le reste (une charge que l'écriture ne lit pas, une saisie d'un autre envoi) : une erreur du serveur.
        if v_motif is null and v_ecrit ->> 'status' is distinct from 'ok' then
          raise exception 'ia_recapitulatif_refuse: %', v_ecrit ->> 'status' using errcode = 'P0001';
        end if;
      when 'reglage' then
        v_ecrit := private.applique_un_reglage(p_bloc, bloc.charge -> 'action', bloc.charge -> 'de');
        if v_ecrit ->> 'status' = 'identifiant_deja_utilise' then
          return pg_catalog.jsonb_build_object('issue', 'bloc_deja_traite', 'bloc', pg_catalog.to_jsonb(bloc));
        end if;
        v_motif := case v_ecrit ->> 'status'
                     when 'ok' then null
                     when 'reglage_change' then 'reglage_change'
                     when 'couleur_prise' then 'couleur_prise'
                   end;
        -- Le reste (`action_hors_liste`, `hors_bornes`, `aucun_foyer`) : une charge que le serveur n'écrit pas.
        if v_motif is null and v_ecrit ->> 'status' is distinct from 'ok' then
          raise exception 'ia_reglage_refuse: %', v_ecrit ->> 'status' using errcode = 'P0001';
        end if;
        v_ecrit := v_ecrit || pg_catalog.jsonb_build_object('reglage', bloc.charge -> 'action');
      when 'fait' then
        v_ecrit := pg_catalog.jsonb_build_object(
          'status', 'ok', 'fait', private.ia_enregistre_le_fait(v_personne, v_foyer, p_bloc));
      when 'navigation' then
        v_ecrit := pg_catalog.jsonb_build_object('status', 'ok');
      when 'charges' then
        v_ecrit := private.ia_pose_les_charges(p_bloc, bloc.charge);
        if v_ecrit ->> 'status' in ('charge_existe', 'budget_deja_pose', 'plan_non_modifiable', 'sans_place',
                                    'sans_plan') then
          return pg_catalog.jsonb_build_object('issue', 'charges_refusees', 'motif', v_ecrit ->> 'status',
                                               'ligne', (v_ecrit ->> 'ligne')::integer,
                                               'bloc', pg_catalog.to_jsonb(bloc));
        end if;
        if v_ecrit ->> 'status' <> 'ok' then
          raise exception 'ia_charges_refusees: % (ligne %)', v_ecrit ->> 'status', v_ecrit ->> 'ligne'
            using errcode = 'P0001';
        end if;
      else
        raise exception 'ia_genre_non_validable: %', bloc.genre using errcode = '22023';
    end case;

    if v_motif is not null then
      update public.ia_bloc b
         set version = b.version + 1, valide_possible = false, a_recomposer = v_motif, modifie_le = v_maintenant
       where b.id = p_bloc
      returning * into bloc;
      return pg_catalog.jsonb_build_object('issue', 'a_recomposer', 'bloc', pg_catalog.to_jsonb(bloc));
    end if;
    update public.ia_bloc b set etat = 'valide', resultat = v_ecrit, modifie_le = v_maintenant
     where b.id = p_bloc
    returning * into bloc;
  else
    update public.ia_bloc b set etat = 'abandonne', modifie_le = v_maintenant where b.id = p_bloc
    returning * into bloc;
  end if;

  v_conclusion := fil.etat in ('libre', 'attente_validation');
  if v_conclusion then
    update public.ia_fil f
       set etat = 'conclusion_due', bail_jusqu_a = v_maintenant + interval '30 seconds',
           derniere_activite = v_maintenant, expire_a = v_maintenant + interval '30 days'
     where f.id = p_fil;
  end if;
  return pg_catalog.jsonb_build_object('issue', bloc.etat, 'replay', false, 'conclusion', v_conclusion,
                                       'bloc', pg_catalog.to_jsonb(bloc));
end $$;

revoke all on function public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text) to authenticated;
