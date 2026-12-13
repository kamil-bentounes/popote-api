-- ═══════════════════════════════════════════════════════════════════════════
-- 0326 · VALIDER UN BLOC DE L'ASSISTANT (plan socle 0.5 IA, I13b1)
--
-- `public.ia_valide_le_bloc(fil, bloc, version, action, jour, repas)` : la personne valide (ou abandonne) le bloc que
-- l'assistant lui a proposé, sous sa propre session (`auth.uid()`, `current_household()`). La fonction relit la
-- charge écrite par le serveur : ce qui s'écrit est ce que la personne a vu, à la version qu'elle a vue.
--  - Verrous : le foyer et la personne (`for key share`), le fil, puis le bloc (`for update`), comme 0317 ; puis
--    l'écriture, qui prend les siens (le repas de `note_un_repas`). Un nouveau message attend le fil, jamais l'inverse.
--  - Vérifié avant d'écrire : le bloc est à elle, dans son fil, en attente, à cette version, pas échu (minuit de son
--    jour) ; `valider` exige `valide_possible` (`bloc_incomplet` sinon).
--  - L'écriture par genre : `recapitulatif` → `public.note_un_repas`, la saisie portant l'identifiant du bloc (un
--    rejeu n'écrit rien deux fois) et la cible lue dans la charge ; `fait` → `private.ia_enregistre_le_fait` ;
--    `navigation` → rien. Le bloc ne passe `valide`, avec la réponse de l'écriture (`resultat`), qu'après elle.
--  - Un repas qui a changé depuis le récapitulatif (`repas_change`, `part_plus_disponible`, …, `moment_change` pour une
--    cible sortie de la semaine) : rien n'est écrit, le bloc passe à la version suivante, `a_recomposer` porte le
--    motif ; tant qu'il n'est pas recomposé, le valider rend encore `a_recomposer` (l'abandonner reste possible). Un
--    conflit est rendu ; seule une vraie erreur lève, et annule tout : le bloc reste en attente. Son identifiant
--    déjà pris par une autre saisie (`identifiant_deja_utilise`) : `bloc_deja_traite`, rien d'écrit.
--  - Le fil libre ou qui attendait la validation passe `conclusion_due` pour 30 secondes : l'API prend la conclusion
--    (`private.ia_prend_la_conclusion`) et reprend le graphe. Un tour en cours garde son jeton et conclut lui-même.
--  - Rejouée (même bloc, même version, même action), elle rend ce qui a été écrit, sans rien écrire.
-- Issues : `valide`, `abandonne`, `a_recomposer`, `bloc_introuvable`, `bloc_version_perimee`, `bloc_expire`,
-- `bloc_deja_traite`, `bloc_incomplet` ; sauf `bloc_introuvable`, avec le bloc.
--
-- COMPATIBLE avec l'appli en ligne : deux fonctions neuves, que rien n'appelle encore.
--
-- Retour arrière :
--   drop function public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text),
--     private.ia_lignes_du_recapitulatif(jsonb);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Les lignes d'un récapitulatif dans la forme de `note_un_repas` (0236) : le plat prévu par sa part (celle de la
-- cible), un aliment du foyer au gramme (ses valeurs, recalculées par l'écriture), le reste en ligne libre. Une ligne
-- illisible donne une ligne que `note_un_repas` refuse (`donnees_invalides`).
create function private.ia_lignes_du_recapitulatif(p_charge jsonb)
returns jsonb language sql immutable security invoker set search_path = '' as $$
  select pg_catalog.jsonb_agg(
           case l.value ->> 'source'
             when 'plat_prevu' then
               pg_catalog.jsonb_build_object('type', 'planned_dish', 'portion_id', p_charge #> '{target,portion_id}')
             when 'foyer' then
               pg_catalog.jsonb_build_object('type', 'food', 'food_id', l.value -> 'food_id', 'quantity',
                 pg_catalog.jsonb_build_object('amount', round((l.value #>> '{quantity,value}')::numeric, 1),
                                               'unit', 'g'))
             else
               pg_catalog.jsonb_build_object('type', 'free', 'label', l.value -> 'label', 'kcal', l.value -> 'kcal',
                 'protein_g', round((l.value ->> 'protein_g')::numeric, 1),
                 'grams', case when l.value #>> '{quantity,unit}' = 'g'
                               then round((l.value #>> '{quantity,value}')::numeric, 1) end,
                 'estimated', l.value ->> 'mark' = 'estime')
           end
           order by l.n)
    from pg_catalog.jsonb_array_elements(p_charge -> 'lines') with ordinality as l (value, n)
$$;

create function public.ia_valide_le_bloc(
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
      when 'fait' then
        v_ecrit := pg_catalog.jsonb_build_object(
          'status', 'ok', 'fait', private.ia_enregistre_le_fait(v_personne, v_foyer, p_bloc));
      when 'navigation' then
        v_ecrit := pg_catalog.jsonb_build_object('status', 'ok');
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

revoke all on function private.ia_lignes_du_recapitulatif(jsonb),
  public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text) to authenticated;
