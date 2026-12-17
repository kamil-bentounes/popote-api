-- ═══════════════════════════════════════════════════════════════════════════
-- 0903 · UNE OPÉRATION PERSO « POUR LE FOYER » RANGÉE AUTREMENT ANNULE SON AVANCE (spec Budget § 8.1, § 9 ; défaut
--        verif-monde-budget, « compte perso, opération validée Pour le foyer puis rangée autrement »)
--
-- 0218 range une opération perso « pour le foyer » en notant son avance, dans la même transaction. La titulaire pouvait
-- ensuite la ranger autrement (« Presse », « Pas prévu ») : l'étiquette changeait, l'avance restait confirmée, et la
-- dépense comptait deux fois, dans le poste du foyer et dans son budget perso ; le joint lui remboursait une dépense
-- qu'elle venait de dire perso. Ranger autrement annule maintenant l'avance comme « Annuler » (§ 9 : le virement suivant
-- est recalculé), dans la même transaction ; le point de son mois validé, l'opération ne se range plus autrement
-- (`mois_valide`), comme l'annulation.
--
-- L'opération garde l'avance qu'elle a notée (`budget_operation.household_advance_id`) ; l'avance, elle, ne garde
-- toujours aucune clé vers l'opération (D43, D44) : débrancher ou partir efface l'opération, l'avance reste. Rangée
-- autrement, l'opération oublie l'avance ; une avance déjà annulée ne s'annule pas deux fois.
--
-- Reprise : une opération déjà « pour le foyer » retrouve son avance quand une seule la désigne sans doute possible : du
-- même foyer, née d'un compte perso, dite par la titulaire au plus 5 s avant la validation de l'opération (0218 écrit
-- les deux dans la même transaction), et aucune autre opération ne la désigne. Les autres gardent l'ancien comportement.
--
-- Redéfinies en entier, à signature égale : `public.budget_note_une_avance(uuid, uuid, date, jsonb, text, uuid)` (0218,
-- qui retient l'avance sur l'opération) et `public.budget_corrige_une_operation_perso(uuid, text, uuid, boolean, integer)`
-- (0219, qui l'annule).
--
-- NUMÉRO : tranche 0900-0909.
-- DROITS : `create or replace` garde ceux des deux fonctions ; la colonne neuve n'est lue par personne d'autre qu'elles.
-- COMPATIBLE avec l'appli en ligne : une colonne nulle par défaut ; mêmes réponses, plus `mois_valide` pour une opération
-- « pour le foyer » dont le point est validé.
-- RETOUR ARRIÈRE : remettre les deux fonctions (0218, 0219), puis `drop index public.budget_operation_avance_idx` et
-- `alter table public.budget_operation drop column household_advance_id`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── L'avance qu'une opération perso a notée ─────────────────────────────────────────────────────────────
alter table public.budget_operation
  add column household_advance_id uuid references public.budget_advance (id) on delete set null;
create index budget_operation_avance_idx on public.budget_operation (household_advance_id) where household_advance_id is not null;

with paires as (
  select o.id as operation_id, a.id as advance_id,
         count(*) over (partition by o.id) as avances, count(*) over (partition by a.id) as operations
    from public.budget_operation o
    join public.budget_advance a
      on a.household_id = o.household_id and a.origin = 'personal_account' and a.created_by = o.owner_person_id
     and a.created_at between o.validated_at - interval '5 seconds' and o.validated_at
   where o.scope = 'personal' and o.label_kind = 'for_household')
update public.budget_operation o
   set household_advance_id = p.advance_id
  from paires p
 where p.operation_id = o.id and p.avances = 1 and p.operations = 1;

-- ── Noter une avance depuis une opération (0218) : l'opération la retient ──────────────────────────────
create or replace function public.budget_note_une_avance(p_id uuid, p_seat uuid, p_incurred_on date, p_lines jsonb, p_mode text,
                                              p_depuis_operation uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_aujourdhui constant date := (v_now at time zone 'Europe/Paris')::date;
  v_avance public.budget_advance;
  v_place public.budget_seat;
  v_plan public.budget_plan;
  v_op public.budget_operation;
  v_mois date;
  v_rang smallint;
  v_le date;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or p_seat is null or p_incurred_on is null or p_mode is null or p_mode not in ('deduct', 'reimburse')
     or not private.budget_lignes_valides(p_lines) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_avance from public.budget_advance where id = p_id;
  if found then
    return case when v_avance.household_id = v_foyer then private.budget_avance_en_json(v_avance)
                else jsonb_build_object('status', 'introuvable') end;
  end if;
  select * into v_place from public.budget_seat where id = p_seat and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found or v_plan.state <> 'posed' or v_plan.transfers_from is null then
    return jsonb_build_object('status', 'budget_non_pose');
  end if;
  if v_place.person_id is null then
    return jsonb_build_object('status', 'place_sans_personne');
  end if;
  if p_depuis_operation is not null then
    select * into v_op from public.budget_operation o
     where o.id = p_depuis_operation and o.household_id = v_foyer and o.scope = 'personal' and o.state <> 'history'
       for update;
    if not found then
      return jsonb_build_object('status', 'operation_introuvable');
    end if;
    if v_op.owner_person_id <> v_moi then
      return jsonb_build_object('status', 'compte_d_un_autre');
    end if;
    if v_op.amount_cents >= 0 then
      return jsonb_build_object('status', 'etiquette_hors_liste');
    end if;
    if v_op.label_kind = 'for_household' then
      return jsonb_build_object('status', 'already_for_household');
    end if;
    if v_op.state = 'validated' and v_op.counted_month <> public.budget_mois_courant() then
      return jsonb_build_object('status', 'mois_clos');
    end if;
    if v_place.person_id <> v_moi then
      return jsonb_build_object('status', 'payeur_invalide');
    end if;
    if (select sum(x.amount_cents) from private.budget_lignes_d_avance(p_lines) as x) > -v_op.amount_cents then
      return jsonb_build_object('status', 'montant_au_dela');
    end if;
  end if;
  if p_incurred_on > v_aujourdhui or p_incurred_on < v_plan.tracking_from then
    return jsonb_build_object('status', 'date_invalide');
  end if;
  if exists (select 1 from private.budget_lignes_d_avance(p_lines) as x
              where not exists (select 1 from public.budget_charge c
                                 where c.id = x.charge_id and c.household_id = v_foyer and c.scope = 'shared' and c.nature = x.kind)) then
    return jsonb_build_object('status', 'charge_invalide');
  end if;
  v_mois := private.budget_mois_compte(v_foyer, p_incurred_on);
  select x.rang, o.op_date into v_rang, v_le
    from private.budget_lignes_d_avance(p_lines) as x join private.budget_ops_du_foyer(v_foyer) as o on o.charge_id = x.charge_id
   where x.kind = 'fixed' and o.label_kind = 'fixed' and o.state in ('validated', 'proposed') and o.counted_month = v_mois
   order by x.rang, o.op_date limit 1;
  if found then
    return jsonb_build_object('status', 'deja_passee', 'line', v_rang, 'op_date', v_le);
  end if;
  select x.rang into v_rang
    from private.budget_lignes_d_avance(p_lines) as x
   where x.kind = 'fixed' and exists (
           select 1 from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
            where a.household_id = v_foyer and a.state <> 'cancelled' and a.counted_month = v_mois and l.kind = 'fixed'
              and l.charge_id = x.charge_id)
   order by x.rang limit 1;
  if found then
    return jsonb_build_object('status', 'deja_avancee', 'line', v_rang);
  end if;
  insert into public.budget_advance (id, household_id, payer_seat_id, incurred_on, counted_month, mode, deduct_month, state, origin,
                                     created_by, total_cents)
  select p_id, v_foyer, p_seat, p_incurred_on, v_mois, p_mode,
         case when p_mode = 'deduct' then (select v.month from private.budget_prochain_virement_de(
                                                                v_foyer, p_seat, greatest(v_mois, date_trunc('month', v_aujourdhui)::date)) as v) end,
         case when v_place.person_id = v_moi then 'confirmed' else 'pending_confirmation' end,
         case when p_depuis_operation is null then 'said' else 'personal_account' end, v_moi,
         (select sum(x.amount_cents) from private.budget_lignes_d_avance(p_lines) as x);
  insert into public.budget_advance_line (advance_id, position, kind, charge_id, label, amount_cents)
  select p_id, x.rang, x.kind, x.charge_id, c.label, x.amount_cents
    from private.budget_lignes_d_avance(p_lines) as x join public.budget_charge c on c.id = x.charge_id;
  if v_place.person_id = v_moi and p_mode = 'deduct' then
    perform private.budget_rattache_l_avance(p_id, v_now);
  end if;
  if p_depuis_operation is not null then
    update public.budget_operation
       set label_kind = 'for_household', charge_id = null, estimated = false, rule_id = null, household_question = null,
           counted_month = date_trunc('month', op_date)::date, state = 'validated', validated_at = v_now, validated_by = v_moi,
           household_advance_id = p_id, version = version + 1
     where id = v_op.id;
  end if;
  select * into v_avance from public.budget_advance where id = p_id;
  return private.budget_avance_en_json(v_avance);
end $$;


-- ── L'étiquette du perso (0219) : ranger autrement une opération « pour le foyer » annule son avance ──────
create or replace function public.budget_corrige_une_operation_perso(p_operation uuid, p_kind text, p_ref uuid, p_remember boolean,
                                                                     p_version integer)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_op public.budget_operation;
  v_motif text;
  v_regle uuid;
  v_avance public.budget_advance;
  v_annulee jsonb;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_operation is null or p_kind is null or p_remember is null or p_version is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  perform private.verrouille_la_personne(v_personne);
  select * into v_op from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'personal' and o.state <> 'history'
     for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_op.owner_person_id <> v_personne then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  if not exists (select 1 from private.budget_etiquettes_perso(v_foyer, v_personne, v_op.amount_cents) e
                  where e.kind = p_kind and e.ref is not distinct from p_ref) then
    return jsonb_build_object('status', 'etiquette_hors_liste');
  end if;
  if v_op.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_op.version);
  end if;
  if v_op.state = 'validated' and v_op.counted_month <> public.budget_mois_courant() then
    return jsonb_build_object('status', 'mois_clos');
  end if;
  select * into v_avance from public.budget_advance a where a.id = v_op.household_advance_id and a.state <> 'cancelled' for update;
  if found and private.budget_point_valide(v_foyer, v_avance.counted_month) then
    return jsonb_build_object('status', 'mois_valide');
  end if;

  -- Une règle de trop annule aussi l'étiquette : la personne qui a demandé de retenir n'a pas un rangement à moitié fait.
  begin
    update public.budget_operation
       set label_kind = p_kind,
           charge_id = case when p_kind in ('post', 'fixed') then p_ref end,
           linked_transfer_id = case when p_kind = 'transfer_to_joint'
                                     then coalesce(linked_transfer_id,
                                                   private.budget_virement_du_montant(private.budget_ma_place(v_foyer, v_personne),
                                                                                      op_date, -amount_cents)) end,
           estimated = false, rule_id = null, household_question = null, link_state = null,
           counted_month = date_trunc('month', op_date)::date,
           state = case when state = 'validated' then 'validated' else 'proposed' end,
           validated_at = case when state = 'validated' then public.maintenant() end,
           validated_by = case when state = 'validated' then v_personne end,
           household_advance_id = null,
           version = version + 1
     where id = v_op.id
    returning * into v_op;

    if v_avance.id is not null then
      v_annulee := public.budget_annule_une_avance(v_avance.id);
      -- Vérifié plus haut sous le verrou du foyer : un refus ici serait une règle d'annulation changée sans cette fonction.
      if v_annulee ->> 'status' <> 'ok' or v_annulee ? 'replayed' then
        raise exception 'budget_corrige_une_operation_perso : annulation refusée (%)', v_annulee ->> 'status';
      end if;
    end if;

    perform private.budget_marque_annonce(t.id, 'personal_validation')
       from public.budget_transfer t where t.id = v_op.linked_transfer_id and t.received_on is null;

    -- Un virement vers le joint se reconnaît à son montant et au crédit du joint, jamais à son libellé : aucune règle.
    if p_remember and p_kind <> 'transfer_to_joint' then
      v_motif := private.budget_motif(v_op.label);
      if private.budget_motif_valide(v_motif) then
        v_regle := private.budget_retient_une_regle_perso(v_foyer, v_personne, v_motif, p_kind, v_op.charge_id, 'correction');
      end if;
    end if;
  exception when check_violation then
    if sqlerrm <> 'trop_de_regles' then
      raise;
    end if;
    return jsonb_build_object('status', 'trop_de_regles');
  end;
  return jsonb_build_object('status', 'ok', 'version', v_op.version, 'retained_rule', v_regle);
end $$;
