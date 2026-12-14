-- ═══════════════════════════════════════════════════════════════════════════
-- 0470 · DÉCLARER SES CHARGES À L'ASSISTANT : LE BROUILLON LU, LE BLOC `charges` VALIDÉ (plan socle 0.5 IA, I20)
--
-- 1. `public.budget_lit_brouillon()` : ce que le graphe `declarer_charges` relit à chaque tour, sous la session de la
--    personne (RLS du Budget) : l'état du plan, son thème courant et les charges déjà posées, celles à deux et les
--    siennes, sans identifiant ni place nommée. La base fait foi, jamais l'historique du fil. Sans plan : `etat` nul.
--    Une lecture du Budget (`budget_lit_*`), pas de l'assistant (`ia_lit_*`, qui ne porte aucun montant) : ses
--    montants ne servent qu'à reconnaître une charge déjà posée et ne partent jamais chez le modèle.
-- 2. Le genre de bloc `charges` : les lignes que la personne a dites, une par charge, chacune dans son thème.
-- 3. `public.ia_valide_le_bloc` (0326) écrit un bloc `charges` par `public.budget_pose_une_charge`, une fois par
--    ligne, dans une seule transaction : toutes les lignes ou aucune.
--    - Clé d'idempotence d'une ligne : l'identifiant de la charge, tiré du bloc et du numéro de ligne
--      (`private.ia_charge_de_la_ligne`). Une charge déjà posée à l'identique (la même dite dans deux thèmes, ou par
--      l'autre membre) est reconnue, jamais doublée.
--    - Verrous : le verrou Budget du foyer (`verrou_du_foyer`) AVANT la personne et le fil, l'ordre de la base
--      (foyer, personne, lignes) ; `budget_pose_une_charge` le reprend sans attendre. Le genre d'un bloc ne change
--      jamais : le lire avant de verrouiller est sûr.
--    - Un refus métier d'une ligne annule les lignes déjà écrites et rend `charges_refusees`, avec le motif et le
--      numéro de la ligne ; le bloc reste en attente, à abandonner ou à remplacer. Motifs : `charge_existe` (le
--      même nom à un autre montant), `budget_deja_pose` (un budget posé change ses charges depuis l'écran
--      Budget, par une proposition pour une charge à deux), `plan_non_modifiable` (en pause), `sans_place`,
--      `sans_plan`. Un autre refus (une ligne mal composée par le serveur) lève et annule tout.
--
-- COMPATIBLE avec l'appli en ligne : une lecture et deux fonctions neuves ; le genre ajouté n'est écrit par aucun
-- code en ligne ; `ia_valide_le_bloc` garde sa signature et son comportement pour les autres genres.
--
-- RETOUR ARRIÈRE :
--   rejouer `public.ia_valide_le_bloc` de 0326 ;
--   delete from public.ia_bloc where genre = 'charges';
--   alter table public.ia_bloc drop constraint ia_bloc_genre_check, add constraint ia_bloc_genre_check
--     check (genre in ('recapitulatif', 'navigation', 'fait', 'dosage'));
--   drop function public.budget_lit_brouillon(), private.ia_pose_les_charges(uuid, jsonb),
--     private.ia_charge_de_la_ligne(uuid, bigint);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

alter table public.ia_bloc drop constraint ia_bloc_genre_check;
alter table public.ia_bloc add constraint ia_bloc_genre_check
  check (genre in ('recapitulatif', 'navigation', 'fait', 'dosage', 'charges'));

create function public.budget_lit_brouillon()
returns jsonb
language sql stable security invoker set search_path = '' as $$
  select pg_catalog.jsonb_build_object(
    'etat', p.state,
    'theme', p.draft_theme,
    'charges', coalesce((
      select pg_catalog.jsonb_agg(
               pg_catalog.jsonb_build_object(
                 'label', c.label, 'code', c.code, 'theme', c.theme, 'amount_cents', c.amount_cents,
                 'period', c.period, 'due_month', c.due_month, 'nature', c.nature,
                 'scope', case c.scope when 'shared' then 'shared' else 'mine' end)
               order by c.theme, c.created_at, c.id)
        from public.budget_charge c
       where c.household_id = public.current_household()
         and (c.scope = 'shared'
              or c.owner_seat_id in (select s.id from public.budget_seat s
                                     where s.household_id = public.current_household() and s.person_id = auth.uid()))
    ), '[]'::jsonb))
    from (select 1) as un
    left join public.budget_plan p on p.household_id = public.current_household()
$$;

create function private.ia_charge_de_la_ligne(p_bloc uuid, p_ligne bigint)
returns uuid language sql immutable set search_path = '' as $$
  select pg_catalog.md5('ia_bloc:' || p_bloc::text || ':' || p_ligne::text)::uuid
$$;

-- Les lignes d'un bloc `charges`, toutes ou aucune. Rend `{status: ok, charges}` ou le premier refus
-- `{status, ligne}` ; l'appelant tient déjà le verrou Budget du foyer.
create function private.ia_pose_les_charges(p_bloc uuid, p_charge jsonb)
returns jsonb language plpgsql volatile security invoker set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_etat text;
  v_place uuid;
  v_ligne jsonb;
  v_numero bigint;
  v_pose jsonb;
  v_posees jsonb := '[]'::jsonb;
  v_refus jsonb;
begin
  select p.state into v_etat from public.budget_plan p where p.household_id = v_foyer;
  if v_etat = 'posed' then
    return pg_catalog.jsonb_build_object('status', 'budget_deja_pose', 'ligne', 1);
  end if;
  v_place := private.budget_ma_place(v_foyer, auth.uid());
  begin
    for v_ligne, v_numero in
      select l.value, l.n from pg_catalog.jsonb_array_elements(p_charge -> 'lines') with ordinality as l (value, n)
    loop
      if v_ligne ->> 'scope' = 'mine' and v_place is null then
        v_pose := pg_catalog.jsonb_build_object('status', 'sans_place');
      else
        v_pose := public.budget_pose_une_charge(
          private.ia_charge_de_la_ligne(p_bloc, v_numero),
          case v_ligne ->> 'scope' when 'shared' then 'shared' when 'mine' then 'seat' end,
          case v_ligne ->> 'scope' when 'mine' then v_place end,
          v_ligne ->> 'label', v_ligne ->> 'code', (v_ligne ->> 'theme')::smallint,
          (v_ligne ->> 'amount_cents')::bigint, v_ligne ->> 'period', (v_ligne ->> 'due_month')::smallint,
          v_ligne ->> 'nature');
      end if;
      if v_pose ->> 'status' <> 'ok' then
        v_refus := pg_catalog.jsonb_build_object('status', v_pose ->> 'status', 'ligne', v_numero);
        -- Annule les lignes déjà posées : les variables gardent le refus, la base revient au point de départ.
        raise exception using errcode = 'P0IA1';
      end if;
      v_posees := v_posees || pg_catalog.jsonb_build_array(v_pose -> 'charge');
    end loop;
  exception when sqlstate 'P0IA1' then
    return v_refus;
  end;
  return pg_catalog.jsonb_build_object('status', 'ok', 'charges', v_posees);
end $$;

-- 0326, plus le genre `charges` et son verrou.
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

revoke all on function public.budget_lit_brouillon(), private.ia_charge_de_la_ligne(uuid, bigint),
  private.ia_pose_les_charges(uuid, jsonb), public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_lit_brouillon(),
  public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text) to authenticated;
