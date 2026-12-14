-- ═══════════════════════════════════════════════════════════════════════════
-- 0604 · DIRE À POPOTE UNE DÉPENSE EN LIQUIDE OU UNE AVANCE (spec Budget § 9 ; popote-web #557)
--
-- « J'ai payé 20 € en liquide au marché » ou « ce mois-ci j'ai payé l'électricité et internet » : l'assistant propose un
-- bloc `depense` ou `avance`, et rien n'est noté avant que la personne le valide d'un toucher. Trois changements :
--  1. Les genres de bloc `depense` et `avance`. Leur charge porte ce que la personne voit (le payeur, les lignes, ce
--     que le compte joint doit, le virement d'où l'avance se retire) et, sous `demande`, ce que la validation écrit :
--     la place, le jour et les lignes de `public.budget_note_une_avance` (0212), résolues par le serveur.
--  2. `public.ia_recapitule_une_avance(demande)` : ce que l'outil `proposer_avance` lit, sous la personne de la session
--     (`auth.uid()`). La demande dit le genre, le payeur (`me` ou `other`, jamais une place), le jour et les lignes par
--     leur libellé ; chaque libellé désigne une seule charge à deux du foyer, de la nature du genre (un poste pour une
--     dépense, une charge fixe pour une avance), comparée par `public.nom_comparable`. L'avance est notée pour essai
--     puis annulée (un bloc `begin … exception`) : le refus, l'état et le mois du virement sont ceux que la validation
--     rendrait, et le virement d'après se lit avant l'annulation. Rend le récapitulatif, ou un refus : `charge_inconnue`
--     et `charge_en_double` (`line`), ceux de `budget_note_une_avance` (`deja_passee` avec `op_date`, `deja_avancee`,
--     `budget_non_pose`, `date_invalide`, `place_sans_personne`, `charge_invalide`), et `aucun_foyer`. Une demande mal
--     formée lève (`22023`) : l'outil n'en envoie pas.
--  3. `public.ia_valide_le_bloc` (0542) valide aussi ces deux genres, et l'action `rembourser` (« Me rembourser
--     plutôt ») les note en remboursement ; sur un autre genre, elle rend `action_hors_liste` sans rien écrire.
--     L'identifiant du bloc est celui de l'avance : un double appui n'en note qu'une. Un refus du Budget (une charge
--     passée sur le joint depuis le récapitulatif…) rend `avance_refusee` avec son motif et sa ligne, et le bloc reste
--     à abandonner ou à redire. Le résultat garde la décision : rejouer `valider` après `rembourser` n'est pas un rejeu.
--     Verrou : le foyer d'abord (`verrou_du_foyer`, que `budget_note_une_avance` reprend), comme pour `charges`.
--
-- DROITS : `ia_recapitule_une_avance` à `authenticated` seul ; `private.ia_virement_de_la_place` à personne ;
-- `ia_valide_le_bloc` garde les siens (0542).
-- COMPATIBLE avec l'appli en ligne : deux genres qu'aucun code en ligne n'écrit, des fonctions neuves, et une validation
-- qui garde sa signature et son comportement pour les genres existants (un résultat sans `decision` est un `valider`).
-- RETOUR ARRIÈRE :
--   delete from public.ia_bloc where genre in ('depense', 'avance');
--   alter table public.ia_bloc drop constraint ia_bloc_genre_check, add constraint ia_bloc_genre_check
--     check (genre in ('recapitulatif', 'navigation', 'fait', 'dosage', 'charges', 'reglage'));
--   drop function public.ia_recapitule_une_avance(jsonb);
--   drop function private.ia_virement_de_la_place(uuid, uuid, date);
--   puis recréer `public.ia_valide_le_bloc` telle que 0542 l'écrit. Les avances notées restent dans le Budget.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les genres ───────────────────────────────────────────────────────────────────────────────────────────
alter table public.ia_bloc drop constraint ia_bloc_genre_check;
alter table public.ia_bloc add constraint ia_bloc_genre_check
  check (genre in ('recapitulatif', 'navigation', 'fait', 'dosage', 'charges', 'reglage', 'depense', 'avance'));

-- ── 2. Le récapitulatif d'une demande ───────────────────────────────────────────────────────────────────────
-- Le virement d'une place pour un mois : préparé, sinon prévu d'après la baseline (comme `budget_etat_avances`, 0213).
create function private.ia_virement_de_la_place(p_foyer uuid, p_place uuid, p_mois date)
returns table (amount_cents bigint, carry_out_cents bigint)
language sql stable set search_path = '' as $$
  select t.amount_cents, t.carry_out_cents from public.budget_transfer t
   where t.household_id = p_foyer and t.seat_id = p_place and t.month = p_mois
  union all
  select (f ->> 'amount_cents')::bigint, (f ->> 'carry_out_cents')::bigint
    from public.budget_plan_baseline b
   cross join lateral pg_catalog.jsonb_array_elements(private.budget_prevision(p_foyer, p_mois, b.snapshot)) as f
   where b.household_id = p_foyer and (f ->> 'seat_id')::uuid = p_place
     and not exists (select from public.budget_transfer t
                      where t.household_id = p_foyer and t.seat_id = p_place and t.month = p_mois)
  limit 1 $$;

create function public.ia_recapitule_une_avance(p_demande jsonb)
returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_genre constant text := p_demande ->> 'genre';
  v_nature constant text := case p_demande ->> 'genre' when 'depense' then 'post' when 'avance' then 'fixed' end;
  v_jour date;
  v_place public.budget_seat;
  v_ligne jsonb;
  v_rang integer := 0;
  v_charges uuid[];
  v_charge uuid;
  v_libelle text;
  v_lignes jsonb := '[]'::jsonb;
  v_vues jsonb := '[]'::jsonb;
  v_essai jsonb;
  v_mois date;
  v_avant bigint;
  v_apres bigint;
  v_report bigint;
begin
  if v_moi is null then
    raise exception 'Une personne est obligatoire.' using errcode = 'insufficient_privilege';
  end if;
  if v_nature is null or coalesce(p_demande ->> 'payer', '') not in ('me', 'other')
     or pg_catalog.jsonb_typeof(p_demande -> 'incurred_on') is distinct from 'string'
     or pg_catalog.jsonb_typeof(p_demande -> 'lines') is distinct from 'array'
     or pg_catalog.jsonb_array_length(p_demande -> 'lines') not between 1 and 10
     or (v_genre = 'depense' and pg_catalog.jsonb_array_length(p_demande -> 'lines') <> 1)
     or exists (select from pg_catalog.jsonb_array_elements(p_demande -> 'lines') as e
                 where pg_catalog.jsonb_typeof(e -> 'label') is distinct from 'string'
                    or pg_catalog.jsonb_typeof(e -> 'amount_cents') is distinct from 'number') then
    raise exception 'avance_mal_formee' using errcode = 'invalid_parameter_value';
  end if;
  v_jour := (p_demande ->> 'incurred_on')::date;
  if v_foyer is null then
    return pg_catalog.jsonb_build_object('status', 'aucun_foyer');
  end if;
  if not exists (select from public.budget_plan p where p.household_id = v_foyer and p.state = 'posed') then
    return pg_catalog.jsonb_build_object('status', 'budget_non_pose');
  end if;
  -- L'autre : la place du foyer qui n'est pas la mienne, que quelqu'un l'occupe ou pas encore.
  select * into v_place from public.budget_seat s
   where s.household_id = v_foyer
     and case p_demande ->> 'payer' when 'me' then s.person_id = v_moi else s.person_id is distinct from v_moi end
   order by s.slot
   limit 1;
  if not found then
    return pg_catalog.jsonb_build_object('status', 'place_sans_personne');
  end if;

  for v_ligne in select e from pg_catalog.jsonb_array_elements(p_demande -> 'lines') as e loop
    v_rang := v_rang + 1;
    select pg_catalog.array_agg(c.id), pg_catalog.min(c.label) into v_charges, v_libelle
      from public.budget_charge c
     where c.household_id = v_foyer and c.scope = 'shared' and c.nature = v_nature
       and public.nom_comparable(c.label) = public.nom_comparable(v_ligne ->> 'label');
    if pg_catalog.cardinality(v_charges) is distinct from 1 then
      return pg_catalog.jsonb_build_object('status', 'charge_inconnue', 'line', v_rang);
    end if;
    v_charge := v_charges[1];
    if v_lignes @> pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object('charge_id', v_charge)) then
      return pg_catalog.jsonb_build_object('status', 'charge_en_double', 'line', v_rang);
    end if;
    v_lignes := v_lignes || pg_catalog.jsonb_build_object(
      'kind', v_nature, 'charge_id', v_charge, 'amount_cents', v_ligne -> 'amount_cents');
    v_vues := v_vues || pg_catalog.jsonb_build_object('label', v_libelle, 'amount_cents', v_ligne -> 'amount_cents');
  end loop;

  -- L'essai : noter l'avance comme la validation le fera, lire le virement d'après, puis tout annuler.
  begin
    v_essai := public.budget_note_une_avance(pg_catalog.gen_random_uuid(), v_place.id, v_jour, v_lignes, 'deduct');
    if v_essai ->> 'status' = 'ok' and v_essai ->> 'state' = 'confirmed' then
      v_mois := (v_essai ->> 'deduct_month')::date;
      select v.amount_cents, v.carry_out_cents into v_apres, v_report
        from private.ia_virement_de_la_place(v_foyer, v_place.id, v_mois) as v;
    end if;
    raise exception 'ia_avance_essayee' using errcode = 'P0001';
  exception when raise_exception then
    if sqlerrm <> 'ia_avance_essayee' then
      raise;
    end if;
  end;
  if v_essai ->> 'status' = 'parametre_invalide' then
    raise exception 'avance_mal_formee' using errcode = 'invalid_parameter_value';
  end if;
  if v_essai ->> 'status' <> 'ok' then
    -- `deja_passee`, `deja_avancee` : la ligne, nommée comme le Budget la nomme.
    return v_essai || case when v_essai ? 'line' then pg_catalog.jsonb_build_object(
      'label', v_vues #> array[((v_essai ->> 'line')::integer - 1)::text, 'label']) else '{}'::jsonb end;
  end if;
  if v_mois is not null then
    select v.amount_cents into v_avant from private.ia_virement_de_la_place(v_foyer, v_place.id, v_mois) as v;
  end if;
  return pg_catalog.jsonb_build_object(
    'status', 'ok',
    'payer', pg_catalog.jsonb_build_object('first_name', private.budget_prenom_de_place(v_place.id),
                                           'is_me', v_place.person_id is not distinct from v_moi),
    'incurred_on', v_jour,
    'lines', v_vues,
    'total_cents', (v_essai ->> 'total_cents')::bigint,
    'state', v_essai ->> 'state',
    'deduct_month', v_mois,
    'transfer_before_cents', v_avant,
    'transfer_after_cents', v_apres,
    'carried_cents', nullif(v_report, 0),
    'demande', pg_catalog.jsonb_build_object('seat_id', v_place.id, 'incurred_on', v_jour, 'lines', v_lignes));
end $$;
comment on function public.ia_recapitule_une_avance(jsonb) is
  'Ce que l''outil `proposer_avance` propose à la personne connectée : la dépense ou l''avance telle que la validation'
  ' la noterait, essayée puis annulée, avec le virement d''où elle se retire ; ou le refus du Budget.';

revoke all on function private.ia_virement_de_la_place(uuid, uuid, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.ia_recapitule_une_avance(jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_recapitule_une_avance(jsonb) to authenticated;

-- ── 3. La validation ────────────────────────────────────────────────────────────────────────────────────────
-- 0542, plus les genres `depense` et `avance`, l'action `rembourser` et la décision gardée dans le résultat.
create or replace function public.ia_valide_le_bloc(
  p_fil uuid, p_bloc uuid, p_version integer, p_action text, p_today_day date, p_today_meal text
)
returns jsonb language plpgsql volatile security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_maintenant constant timestamptz := public.maintenant();
  v_ecrire constant boolean := p_action in ('valider', 'rembourser');
  fil public.ia_fil;
  bloc public.ia_bloc;
  v_ecrit jsonb;
  v_motif text;
  v_conclusion boolean;
  v_apres bigint;
  v_report bigint;
begin
  if p_action is null or p_action not in ('valider', 'abandonner', 'rembourser') then
    raise exception 'action_invalide' using errcode = '22023';
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;
  if v_personne is null or v_foyer is null then
    return pg_catalog.jsonb_build_object('issue', 'bloc_introuvable');
  end if;

  -- Le verrou Budget du foyer passe avant la personne et le fil.
  if v_ecrire and exists (
       select from public.ia_bloc b
        where b.id = p_bloc and b.person_id = v_personne and b.genre in ('charges', 'depense', 'avance')) then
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
  if p_action = 'rembourser' and bloc.genre not in ('depense', 'avance') then
    return pg_catalog.jsonb_build_object('issue', 'action_hors_liste', 'bloc', pg_catalog.to_jsonb(bloc));
  end if;

  -- Le même appel, déjà fait : ce qui a été écrit, sans rien écrire ni conclure de nouveau.
  if bloc.version = p_version
     and ((bloc.etat = 'abandonne' and p_action = 'abandonner')
          or (bloc.etat = 'valide' and p_action = coalesce(bloc.resultat ->> 'decision', 'valider'))) then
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

  if v_ecrire then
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
      when 'depense', 'avance' then
        v_ecrit := public.budget_note_une_avance(
          p_bloc, (bloc.charge #>> '{demande,seat_id}')::uuid, (bloc.charge #>> '{demande,incurred_on}')::date,
          bloc.charge #> '{demande,lines}', case p_action when 'rembourser' then 'reimburse' else 'deduct' end);
        if v_ecrit ->> 'status' in ('deja_passee', 'deja_avancee', 'budget_non_pose', 'date_invalide',
                                    'place_sans_personne', 'charge_invalide') then
          return pg_catalog.jsonb_build_object('issue', 'avance_refusee', 'motif', v_ecrit ->> 'status',
                                               'ligne', (v_ecrit ->> 'line')::integer,
                                               'bloc', pg_catalog.to_jsonb(bloc));
        end if;
        if v_ecrit ->> 'status' <> 'ok' then
          raise exception 'ia_avance_refusee: %', v_ecrit ->> 'status' using errcode = 'P0001';
        end if;
        if v_ecrit ->> 'state' = 'confirmed' and v_ecrit ->> 'mode' = 'deduct' then
          select v.amount_cents, v.carry_out_cents into v_apres, v_report
            from private.ia_virement_de_la_place(v_foyer, (bloc.charge #>> '{demande,seat_id}')::uuid,
                                                 (v_ecrit ->> 'deduct_month')::date) as v;
        end if;
        v_ecrit := pg_catalog.jsonb_build_object(
          'status', 'ok', 'decision', p_action, 'avance', v_ecrit - 'status', 'payer', bloc.charge -> 'payer',
          'transfer_after_cents', v_apres, 'carried_cents', nullif(v_report, 0));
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
