-- ═══════════════════════════════════════════════════════════════════════════
-- 0564 · CE QUE LE MODÈLE A PROPOSÉ À LA BANQUE (plan des évaluations de l'IA, § 3.3, K9, I15e)
--
-- La mesure sur données réelles (`ops/ia_banque_mesure.py`, compte administrateur de la base) compte les
-- opérations du joint qu'une règle `model` a rangées puis que le foyer a validées : gardées telles quelles, ou
-- corrigées. Sans trace, rien ne le dit après coup : une étiquette posée efface `rule_id`, et une correction
-- retenue remplace la règle du modèle sur son motif.
--   - `budget_operation.model_charge_id` : la charge qu'une règle `model` a proposée. Une étiquette posée
--     ensuite ne la touche pas ; la mesure la compare à `charge_id` une fois l'opération validée. Une trace,
--     pas un lien : aucune clé étrangère, une charge retirée ne l'efface pas.
--   - `private.budget_classe_les_operations` : le corps de 0444, plus cette trace ; une opération rangée par
--     une autre règle la remet à nul.
--
-- Droits : aucun `grant` de colonne, `authenticated` lit `budget_operation` colonne par colonne depuis 0210 ;
-- seul le compte administrateur la lit, et seulement pour compter. La fonction remplacée garde ses droits.
-- Verrous : l'`alter table` prend la table un instant (d'où le délai de 3 s) ; le classement, les mêmes lignes
-- qu'en 0444.
--
-- COMPATIBLE avec l'appli en ligne : une colonne nulle de plus, qu'elle ne lit ni n'écrit ; le classement rend
-- les mêmes étiquettes.
--
-- Retour arrière (la mesure perd ses traces ; aucune étiquette ne change) :
--   `private.budget_classe_les_operations` de 0444 (create or replace), puis
--   alter table public.budget_operation drop column model_charge_id;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.budget_operation add column model_charge_id uuid;

-- ── Le classement du joint (0444), avec la charge proposée par une règle `model` ──────────────────────
create or replace function private.budget_classe_les_operations(p_foyer uuid, p_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
declare
  v_regles jsonb;
  v_charges jsonb;
  v_op record;
  v_mois date;
  v_c jsonb;
  v_titulaire uuid;
  v_modele boolean;
begin
  if p_foyer is null or coalesce(cardinality(p_operations), 0) = 0 then
    return;
  end if;
  select coalesce(jsonb_agg(jsonb_build_object('id', r.id, 'pattern', r.pattern, 'target_kind', r.target_kind, 'charge_id', r.charge_id,
                                               'seat_id', r.seat_id)), '[]'::jsonb)
    into v_regles from public.budget_label_rule r where r.household_id = p_foyer and r.owner_person_id is null;
  select coalesce(jsonb_agg(jsonb_build_object('id', c.id, 'label', c.label, 'code', c.code, 'nature', c.nature,
                                               'amount_cents', c.amount_cents)), '[]'::jsonb)
    into v_charges from public.budget_charge c where c.household_id = p_foyer and c.scope = 'shared';

  for v_op in
    select o.id, o.label, o.amount_cents, o.op_date from public.budget_operation o
     where o.id = any (p_operations) and o.household_id = p_foyer and o.scope = 'household' and o.state = 'to_tell' and o.label_kind is null
     order by o.op_date, o.id
       for update
  loop
    v_mois := private.budget_mois_compte(p_foyer, v_op.op_date);
    -- Chaque place, avec le reste attendu de son virement du mois compté (0 sans virement) : une règle vers une place reste connue.
    v_c := private.budget_classe(v_op.label, v_op.amount_cents, v_regles, v_charges, (
      select coalesce(jsonb_agg(jsonb_build_object('seat_id', s.id, 'seat_name', private.budget_prenom_de_place(s.id),
                                                   'remaining_cents', coalesce(t.amount_cents - t.received_cents, 0)) order by s.slot), '[]'::jsonb)
        from public.budget_seat s
        left join public.budget_transfer t on t.seat_id = s.id and t.household_id = p_foyer and t.month = v_mois
       where s.household_id = p_foyer));
    v_modele := exists (select 1 from public.budget_label_rule r
                         where r.id = (v_c ->> 'rule_id')::uuid and r.source = 'model');
    update public.budget_operation
       set counted_month = v_mois,
           state = case when v_c ->> 'kind' = 'to_tell' then 'to_tell' else 'proposed' end,
           label_kind = nullif(v_c ->> 'kind', 'to_tell'),
           charge_id = case when v_c ->> 'kind' in ('post', 'fixed') then (v_c ->> 'ref')::uuid end,
           transfer_seat_id = case when v_c ->> 'kind' = 'transfer' then (v_c ->> 'ref')::uuid end,
           estimated = (v_c ->> 'estimated')::boolean or v_modele,
           model_charge_id = case when v_modele then (v_c ->> 'ref')::uuid end,
           rule_id = (v_c ->> 'rule_id')::uuid,
           household_question = v_c ->> 'question'
     where id = v_op.id;
  end loop;

  for v_titulaire in
    select distinct o.owner_person_id from public.budget_operation o
     where o.id = any (p_operations) and o.household_id = p_foyer and o.scope = 'personal'
  loop
    perform private.budget_classe_le_perso(p_foyer, v_titulaire, p_operations);
  end loop;
end $$;
