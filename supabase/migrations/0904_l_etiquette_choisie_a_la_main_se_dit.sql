-- ═══════════════════════════════════════════════════════════════════════════
-- 0904 · L'ÉTIQUETTE CHOISIE À LA MAIN SE DIT (spec Budget § 8 ; défaut verif-monde-budget, « À ranger, charge fixe choisie
--        à la main »)
--
-- « charge du mois » dit que Popote a reconnu, au montant et au libellé, une charge posée. Rien ne distinguait une charge
-- fixe que la personne avait choisie elle-même : ni estimée, ni rangée par une règle, elle ressemblait à une charge
-- reconnue, et l'écran la marquait « charge du mois » alors que ni le montant ni le libellé ne correspondaient.
-- `budget_operation.label_chosen` le dit : posé par les deux fonctions où la personne choisit l'étiquette (le joint, son
-- perso, et leurs surcharges de bloc, qui les appellent). Le classement ne range que les opérations sans étiquette : il ne
-- le remet jamais à faux.
--
-- Redéfinies en entier, à signature égale, seule l'écriture de `label_chosen` en plus :
-- `public.budget_etiquette_une_operation(uuid, text, uuid, boolean, integer)` (0211) et
-- `public.budget_corrige_une_operation_perso(uuid, text, uuid, boolean, integer)` (0903).
--
-- NUMÉRO : tranche 0900-0909.
-- DROITS : `label_chosen` en `select` à `authenticated`, comme ses voisines ; `create or replace` garde ceux des fonctions.
-- COMPATIBLE avec l'appli en ligne : une colonne à faux par défaut ; mêmes réponses. Les opérations déjà rangées à la main
-- restent à faux : rien ne permet de les reconnaître.
-- RETOUR ARRIÈRE : remettre les deux fonctions (0211, 0903), puis `alter table public.budget_operation drop column
-- label_chosen`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.budget_operation add column label_chosen boolean not null default false;
grant select (label_chosen) on table public.budget_operation to authenticated;

-- ── L'étiquette du joint (0211) : choisie par la personne ───────────────────────────────────────────────
create or replace function public.budget_etiquette_une_operation(p_operation uuid, p_kind text, p_ref uuid, p_remember boolean,
                                                                 p_version integer)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_op public.budget_operation;
  v_avant public.budget_operation;
  v_motif text;
  v_regle uuid;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_operation is null or p_kind is null or p_remember is null or p_version is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_op from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'household' and o.state <> 'history'
     for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if not exists (select 1 from private.budget_etiquettes_permises(v_foyer, v_op.amount_cents) e
                  where e.kind = p_kind and e.ref is not distinct from p_ref) then
    return jsonb_build_object('status', 'etiquette_hors_liste');
  end if;
  if v_op.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_op.version);
  end if;
  if v_op.state = 'validated' and private.budget_point_valide(v_foyer, v_op.counted_month) then
    return jsonb_build_object('status', 'mois_valide');
  end if;
  -- Deux virements de ce montant : une seule personne ne range pas le crédit chez l'un d'eux (I-8).
  if v_op.household_question = 'whose_transfer' and p_kind = 'transfer' then
    return jsonb_build_object('status', 'virement_a_departager');
  end if;
  v_avant := v_op;

  -- Une règle de trop annule aussi l'étiquette : la personne qui a demandé de retenir n'a pas un rangement à moitié fait.
  begin
    update public.budget_operation
       set label_kind = p_kind,
           charge_id = case when p_kind in ('post', 'fixed') then p_ref end,
           transfer_seat_id = case when p_kind = 'transfer' then p_ref end,
           estimated = false, label_chosen = true, rule_id = null, household_question = null,
           counted_month = case when state = 'validated' then counted_month else private.budget_mois_compte(v_foyer, op_date) end,
           state = case when state = 'validated' then 'validated' else 'proposed' end,
           validated_at = case when state = 'validated' then public.maintenant() end,
           validated_by = case when state = 'validated' then v_personne end,
           version = version + 1
     where id = v_op.id
    returning * into v_op;

    if p_remember then
      v_motif := private.budget_motif(v_op.label);
      if private.budget_motif_valide(v_motif) then
        v_regle := private.budget_retient_une_regle(v_foyer, v_motif, p_kind, v_op.charge_id, v_op.transfer_seat_id, 'correction', v_personne);
      end if;
    end if;
  exception when check_violation then
    if sqlerrm <> 'trop_de_regles' then
      raise;
    end if;
    return jsonb_build_object('status', 'trop_de_regles');
  end;

  -- Le virement d'un crédit a changé : qui l'a dit, et quand.
  if 'transfer' in (v_avant.label_kind, p_kind)
     and (v_avant.label_kind, v_avant.transfer_seat_id) is distinct from (v_op.label_kind, v_op.transfer_seat_id) then
    insert into public.budget_transfer_claim (household_id, operation_id, seat_id, author_seat_id, claimed_at)
    select v_foyer, v_op.id, v_op.transfer_seat_id, s.id, public.maintenant()
      from public.budget_seat s where s.household_id = v_foyer and s.person_id = v_personne
    on conflict (operation_id, author_seat_id) do update set seat_id = excluded.seat_id, claimed_at = excluded.claimed_at;
  end if;
  return jsonb_build_object('status', 'ok', 'version', v_op.version, 'retained_rule', v_regle);
end $$;

-- ── L'étiquette du perso (0903) : choisie par la titulaire ──────────────────────────────────────────────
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
           estimated = false, label_chosen = true, rule_id = null, household_question = null, link_state = null,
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
