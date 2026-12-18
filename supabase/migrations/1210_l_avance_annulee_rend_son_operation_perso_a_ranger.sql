-- ═══════════════════════════════════════════════════════════════════════════
-- 1210 · L'AVANCE ANNULÉE REND À RANGER L'OPÉRATION PERSO QUI L'AVAIT NOTÉE (spec Budget § 9 « Annuler » et « Payée
--        deux fois ? » ; défaut verif-monde-budget, « compte perso, avance Pour le foyer annulée »)
--
-- 0903 traitait un sens : ranger autrement l'opération perso « pour le foyer » annule son avance. L'autre sens restait
-- ouvert : annuler l'avance (« Annuler » dans « Les dernières opérations », ou « Je m'étais trompé » de « Payée deux
-- fois ? ») laissait l'opération « pour le foyer », validée, liée à une avance annulée. La dépense ne comptait plus
-- nulle part : ni au mois perso de sa titulaire, ni remboursée par le joint. L'annulation rend maintenant l'opération
-- à ranger, sans étiquette ni question, dans la même transaction : sa titulaire dit ce qu'elle était.
--
-- Reprise : une opération perso encore liée à une avance annulée redevient à ranger de la même façon. Ranger autrement
-- (0903) oublie l'avance avant de l'annuler : seule l'annulation par l'avance laissait ce lien.
--
-- Redéfinie en entier, à signature égale : `public.budget_annule_une_avance(uuid)` (0212), qui écrit maintenant
-- `budget_operation` et s'inscrit donc au registre des lecteurs d'opérations (0210).
--
-- NUMÉRO : tranche 1210-1219.
-- DROITS : `create or replace` garde ceux de la fonction (`authenticated` seul).
-- COMPATIBLE avec l'appli en ligne : même réponse ; l'opération perso change d'état et de version, comme à un rangement.
-- RETOUR ARRIÈRE : remettre la fonction de 0212 et `delete from private.budget_lecteur_inscrit where signature =
-- 'public.budget_annule_une_avance(uuid)'`. Les opérations reprises restent à ranger.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Annuler une avance (0212) : l'opération perso qui l'a notée redevient à ranger ─────────────────────
create or replace function public.budget_annule_une_avance(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_avance public.budget_advance;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_avance from public.budget_advance where id = p_id and household_id = v_foyer for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_avance.created_by is distinct from v_moi
     and not exists (select 1 from public.budget_seat s where s.id = v_avance.payer_seat_id and s.person_id = v_moi) then
    return jsonb_build_object('status', 'reserve_au_payeur');
  end if;
  if v_avance.state = 'cancelled' then
    return private.budget_avance_en_json(v_avance) || jsonb_build_object('replayed', true);
  end if;
  if private.budget_point_valide(v_foyer, v_avance.counted_month) then
    return jsonb_build_object('status', 'mois_valide');
  end if;
  update public.budget_advance set state = 'cancelled', cancelled_at = public.maintenant(), version = version + 1 where id = p_id;
  if v_avance.state = 'confirmed' and v_avance.mode = 'deduct' then
    perform private.budget_rend_l_avance(v_avance);
  end if;
  update public.budget_operation
     set label_kind = null, charge_id = null, estimated = false, label_chosen = false, rule_id = null, household_question = null,
         state = 'to_tell', validated_at = null, validated_by = null, household_advance_id = null, version = version + 1
   where household_advance_id = p_id and household_id = v_foyer and scope = 'personal';
  select * into v_avance from public.budget_advance where id = p_id;
  return private.budget_avance_en_json(v_avance);
end $$;

insert into private.budget_lecteur_inscrit (signature, perimetre, raison) values
  ('public.budget_annule_une_avance(uuid)', 'personal', 'l''opération perso qui avait noté l''avance annulée redevient à ranger');

-- ── Reprise : les opérations restées liées à une avance annulée ─────────────────────────────────────────
update public.budget_operation o
   set label_kind = null, charge_id = null, estimated = false, label_chosen = false, rule_id = null, household_question = null,
       state = 'to_tell', validated_at = null, validated_by = null, household_advance_id = null, version = o.version + 1
  from public.budget_advance a
 where a.id = o.household_advance_id and a.state = 'cancelled' and o.scope = 'personal';
