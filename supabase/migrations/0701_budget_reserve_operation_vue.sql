-- ═══════════════════════════════════════════════════════════════════════════
-- 0701 · UNE CHARGE FIXE VUE SUR LE JOINT N'EST PLUS RÉSERVÉE (spec Budget § 4)
--
-- « Pour finir le mois » retranche du solde lu la réserve de chaque charge fixe. Spec § 4 : cette réserve vaut 0 dès
-- que Popote a vu l'opération de la charge sur le compte joint, validée ou encore « estimée ». `budget_lignes_lues`
-- (0169) le lisait dans `budget_month_line.seen_operation_id`, qu'aucun code n'écrit : une charge passée restait
-- réservée, alors que le solde de la banque ne la contenait déjà plus. Une fois les charges du mois prélevées, chacune
-- était retranchée deux fois, et la bulle annonçait un manque qui n'existait pas.
--
-- La réserve lit désormais les opérations du joint rangées sur la charge (`proposed` ou `validated`) et comptées dans
-- le mois : la même définition d'une charge passée que l'avance (`deja_passee`, 0212). « Passées » (`fixed.passed`)
-- ne compte toujours que les validées (§ 6). `seen_operation_id` n'est plus lu ; la colonne reste, pour que l'appli
-- en ligne lise le même schéma (à retirer dans une migration suivante).
--
-- L'appel sur le mois précédent (`budget_etat_calcule`, solde estimé sans banque) lit les opérations comptées dans ce
-- mois-là : une charge non mensuelle vue ce mois-là n'y garde plus rien (§ 4, dernière ligne du tableau).
--
-- DROITS : `create or replace` garde ceux de 0169 ; ils sont redits (`private.*` à personne).
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes colonnes ; seule la réserve d'une charge vue change.
-- RETOUR ARRIÈRE : `create or replace` de `private.budget_lignes_lues` avec sa définition de 0169.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.budget_lignes_lues(p_foyer uuid, p_mois date, p_passees uuid[])
returns table (charge_id uuid, label text, nature text, period text, due_month smallint, amount_cents bigint, monthly_cents bigint,
               topup_cents bigint, reserve_cents bigint, due_ym text, tombe_ce_mois boolean)
language sql stable set search_path = '' as $$
  with source as (
    select l.charge_id, l.label, l.nature, l.period, l.due_month, l.amount_cents, l.monthly_cents, l.topup_cents
      from public.budget_month_line l join public.budget_month b on b.id = l.month_id
     where b.household_id = p_foyer and b.month = p_mois
    union all
    select l.charge_id, l.label, l.nature, l.period, l.due_month, l.amount_cents, l.monthly_cents, l.topup_cents
      from private.budget_lignes_du_mois(p_foyer, p_mois, (select snapshot from public.budget_plan_baseline where household_id = p_foyer), false) as l
     where not exists (select 1 from public.budget_month b where b.household_id = p_foyer and b.month = p_mois)
  ), vues as (
    select distinct o.charge_id from private.budget_ops_du_foyer(p_foyer) as o
     where o.label_kind = 'fixed' and o.state in ('validated', 'proposed') and o.counted_month = p_mois and o.charge_id is not null
  ), avec_echeance as (
    select s.*, case s.period when 'quarter' then 3 when 'year' then 12 else 1 end as cycle,
           case when s.period = 'month' then 0
                else ((s.due_month - extract(month from p_mois)::int) % (case s.period when 'quarter' then 3 else 12 end)
                      + (case s.period when 'quarter' then 3 else 12 end)) % (case s.period when 'quarter' then 3 else 12 end) end as dans
      from source s
  )
  select a.charge_id, a.label, a.nature, a.period, a.due_month, a.amount_cents, a.monthly_cents, a.topup_cents,
         case when a.nature = 'fixed'
              then public.budget_reserve(a.amount_cents, a.period, a.due_month::int, extract(month from p_mois)::int,
                                         a.charge_id in (select v.charge_id from vues v) or a.charge_id = any (p_passees))
              else 0 end,
         to_char((p_mois + (a.dans || ' months')::interval)::date, 'YYYY-MM'), a.dans = 0
    from avec_echeance a $$;

revoke all on function private.budget_lignes_lues(uuid, date, uuid[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;
