-- ═══════════════════════════════════════════════════════════════════════════
-- 0601 · « C'EST LE TIEN ? » : B1 DONNE DE QUOI RÉPONDRE (spec Budget § 7 ; B1, B8)
--
-- Deux virements attendus du même montant, un crédit que rien ne départage : les deux se lisent `tied` (0211), et
-- chacun répond pour lui par `POST /budget/operations/{id}/transfer-attributions` (`{seat_id | null}`). B1 donnait
-- l'état, pas de quoi répondre : chaque virement porte désormais sa place (`seat_id`, que « le mien » envoie) et,
-- quand il est `tied`, les crédits à départager (`tied_credits`), du plus ancien au plus récent, avec la réponse
-- déjà donnée par la personne qui lit (`my_answer` : `mine`, `not_mine`, nulle sans réponse) : l'écran ne repose
-- pas la question à qui y a répondu. Une seule route de réponse, celle de l'opération : aucune autre n'est créée.
--
-- Redéfinie à signature égale : `private.budget_virements_lus` (0219). Ses autres lecteurs (`private.budget_virement_lu`
-- 0178, les relances 0440) lisent les mêmes clés qu'avant.
--
-- DROITS : inchangés, rappelés ci-dessous (`private.*` à personne).
-- COMPATIBLE avec l'appli en ligne : chaque virement ne gagne que deux clés, qu'elle ignore.
-- RETOUR ARRIÈRE : `create or replace` de `private.budget_virements_lus` avec sa définition de 0219.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.budget_virements_lus(p_foyer uuid, p_mois date, p_moi uuid, p_aujourdhui date, p_courant date)
returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_plan public.budget_plan;
  v_base jsonb;
  v_prepare boolean;
  v_prevision jsonb;
  -- Un élément par crédit à départager et par virement qu'il pourrait payer (un par place) : `transfer_id` et ce que B1 en montre.
  v_a_departager jsonb := '[]'::jsonb;
begin
  select * into v_plan from public.budget_plan where household_id = p_foyer;
  select snapshot into v_base from public.budget_plan_baseline where household_id = p_foyer;
  if v_plan.state is distinct from 'posed' or v_base is null or p_mois < v_plan.transfers_from or p_mois < v_plan.tracking_from
     or jsonb_array_length(v_base -> 'seats') <> 2
     or exists (select 1 from jsonb_array_elements(v_base -> 'seats') as e where e ->> 'income_cents' is null) then
    return '[]'::jsonb;
  end if;
  v_prepare := exists (select 1 from public.budget_month where household_id = p_foyer and month = p_mois and prepared_at is not null);
  if not v_prepare then
    v_prevision := private.budget_prevision(p_foyer, p_mois, v_base);
  else
    select coalesce(jsonb_agg(jsonb_build_object('transfer_id', d.virement, 'operation_id', d.id, 'date', d.op_date,
                                                 'my_answer', d.ma_reponse)
                              order by d.op_date, d.id), '[]'::jsonb)
      into v_a_departager
      from (select o.id, o.op_date, private.budget_virement_du_montant(s.id, o.op_date, o.amount_cents) as virement,
                   (select case when c.seat_id is null then 'not_mine' else 'mine' end
                      from public.budget_transfer_claim c where c.operation_id = o.id and c.author_seat_id = p_moi) as ma_reponse
              from private.budget_ops_du_foyer(p_foyer) o
              join public.budget_seat s on s.household_id = p_foyer
             where o.household_question = 'whose_transfer') d
     where d.virement is not null;
  end if;
  return coalesce((
    select jsonb_agg(jsonb_build_object(
             'id', v.id, 'version', v.version, 'seat_id', v.seat_id, 'forecast', not v_prepare,
             'calendar', case when not v_prepare then 'forecast' when p_mois > p_courant then 'prepared' else 'open' end,
             'month', to_char(p_mois, 'YYYY-MM'),
             'person', jsonb_build_object('first_name', private.budget_prenom_de_place(v.seat_id), 'is_me', v.seat_id is not distinct from p_moi),
             'amount', private.budget_montant(v.amount_cents),
             'state', v.etat,
             'tied_credits', case when v.etat = 'tied' then v.credits else '[]'::jsonb end,
             'announced_at', v.announced_at, 'announced_source', v.announced_source,
             'received', private.budget_montant(v.received_cents), 'received_on', v.received_on)
           order by (v.seat_id is not distinct from p_moi) desc, v.slot)
      from (select r.*, s.slot, d.credits,
                   case when s.person_id is null then 'waiting_for_partner'
                        when s.share_accepted_at is null then 'to_confirm'
                        when r.received_on is not null then 'received'
                        when d.credits is not null then 'tied'
                        when r.received_cents > 0 then 'partly_received'
                        when r.announced_at is not null then 'announced'
                        when v_prepare and p_aujourdhui > p_mois + 4 then 'late'
                        else 'to_pay' end as etat
              from (select t.id, t.version, t.seat_id, t.amount_cents, t.announced_at, t.announced_source, t.received_cents, t.received_on
                      from public.budget_transfer t where v_prepare and t.household_id = p_foyer and t.month = p_mois
                    union all
                    select null::uuid, null::int, f.seat_id, f.amount_cents, null::timestamptz, null::text, 0::bigint, null::date
                      from jsonb_to_recordset(coalesce(v_prevision, '[]'::jsonb)) as f (seat_id uuid, amount_cents bigint) where not v_prepare) as r
              join public.budget_seat s on s.id = r.seat_id
              left join lateral (select jsonb_agg(c.credit - 'transfer_id' order by c.rang) as credits
                                   from jsonb_array_elements(v_a_departager) with ordinality as c (credit, rang)
                                  where (c.credit ->> 'transfer_id')::uuid = r.id) d on true) as v), '[]'::jsonb);
end $$;

revoke all on function private.budget_virements_lus(uuid, date, uuid, date, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
