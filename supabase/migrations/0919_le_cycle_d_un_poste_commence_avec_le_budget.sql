-- ═══════════════════════════════════════════════════════════════════════════
-- 0919 · LE CYCLE D'UN POSTE QUI NE TOMBE PAS CHAQUE MOIS COMMENCE AVEC LE BUDGET
--        (spec Budget § 4 « Le premier mois » ; vérification du monde Budget, tour 5 : « Vacances 9,02 / 150 € » le
--        1er janvier, pour une dépense du 15 décembre faite avant le budget)
--
-- Depuis 0916, l'enveloppe d'un poste annuel ou trimestriel se lit contre ce qu'il a dépensé depuis l'échéance d'avant
-- (`private.budget_depense_du_poste`). Au premier cycle, cette échéance peut précéder le budget : Vacances, dus en
-- juillet, budget posé en décembre et commencé en janvier, comptait en janvier une dépense de décembre, faite quand
-- rien n'était encore gardé pour lui, et son gardé de janvier en baissait d'autant.
--
-- La dépense du cycle ne remonte plus avant le premier mois du budget (`budget_plan.transfers_from`, le 1er du mois
-- qui suit l'accord de l'autre). Avant ce mois, quand Popote montre déjà les postes, seul le mois lu compte. Un plan
-- pas encore accepté n'a pas de premier mois : rien ne change.
--
-- NUMÉRO : tranche 0910-0919 ; après 0916 (même signature, seul le corps change).
-- DROITS : `private.*` à personne (rappelés ci-dessous).
-- COMPATIBLE avec l'appli en ligne : mêmes colonnes ; seule la dépense d'un poste au premier cycle baisse.
-- RETOUR ARRIÈRE : rejouer `private.budget_depense_du_poste` de 0916 en `create or replace`, avec son `revoke`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Ce qu'un poste a dépensé du mois `p_du` au mois `p_au` compris, sans remonter avant le premier mois du budget : les
-- opérations validées du joint, les totaux repris et les avances confirmées, comme le point les compte
-- (`private.budget_depenses_du_mois`).
create or replace function private.budget_depense_du_poste(p_foyer uuid, p_charge uuid, p_du date, p_au date)
returns bigint
language sql stable set search_path = '' as $$
  with depuis as (
    select greatest(p_du, least(coalesce((select p.transfers_from from public.budget_plan p where p.household_id = p_foyer), p_du),
                                p_au)) as mois
  )
  select (coalesce((select sum(-o.amount_cents) from private.budget_ops_du_foyer(p_foyer) o, depuis d
                     where o.state = 'validated' and o.label_kind = 'post' and o.charge_id = p_charge
                       and o.counted_month between d.mois and p_au), 0)
          + coalesce((select sum(t.spent_cents) from public.budget_month_total t, depuis d
                       where t.household_id = p_foyer and t.kind = 'post' and t.charge_id = p_charge
                         and t.month between d.mois and p_au), 0)
          + coalesce((select sum(l.amount_cents) from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id,
                             depuis d
                       where a.household_id = p_foyer and a.state = 'confirmed' and l.kind = 'post' and l.charge_id = p_charge
                         and a.counted_month between d.mois and p_au), 0))::bigint $$;

revoke all on function private.budget_depense_du_poste(uuid, uuid, date, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
