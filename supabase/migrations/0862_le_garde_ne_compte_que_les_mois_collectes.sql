-- ═══════════════════════════════════════════════════════════════════════════
-- 0862 · LE GARDÉ D'UNE CHARGE NE COMPTE QUE LES MOIS OÙ LE JOINT L'A REÇU
--        (vérification finale, verif-parcours : « Pour finir décembre » réserve 198 € pour une assurance posée ce mois-ci)
--
-- La réserve d'une charge qui ne tombe pas chaque mois était son gardé théorique (`public.budget_garde_du_mois`, 0156) :
-- la mensualité multipliée par les mois écoulés depuis la dernière échéance, même ceux d'avant le début des virements.
-- Une charge posée en cours de cycle n'a pourtant pas tout son gardé (spec Budget § 4) : le joint n'a reçu que les
-- mensualités des mois versés, et ce qui manque s'ajoute aux virements du mois d'échéance (`topup_cents`). Une
-- assurance de 216 € par an due en janvier, posée en décembre, réservait 198 € (onze mois) pour 18 € reçus, et
-- « Pour finir le mois » annonçait un manque qui n'existait pas.
--
-- La réserve, hors mois d'échéance, ne dépasse plus ce que le joint a reçu pour la charge depuis sa dernière
-- échéance : la mensualité de ce mois-ci, plus `private.budget_collecte` des mois d'avant. C'est le même compte que
-- celui du manque d'échéance, qui le lit désormais aussi : gardé reçu et manque font toujours le montant entier. Le
-- mois de l'échéance, la réserve reste le montant entier (le manque est ajouté aux virements de ce mois-là).
--
-- NUMÉRO : tranche 0860-0869 ; après 0163 et 0701 (les corps repris, seule la réserve change ; le manque est
--   réécrit à l'identique sur l'aide).
-- DROITS : `private.*` à personne (rappelés ci-dessous).
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes colonnes ; seule la réserve d'une charge posée en cours
--   de cycle baisse.
-- RETOUR ARRIÈRE : rejouer `private.budget_lignes_du_mois` de 0163 et `private.budget_lignes_lues` de 0701
--   (`create or replace`, avec leur `revoke`), puis `drop function private.budget_collecte(uuid, uuid, bigint, date, date);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Ce que le joint a reçu pour une charge du mois `p_du` au mois `p_au` compris : les mensualités figées des mois
-- préparés, et la mensualité de chaque mois que la prévision suppose collecté (dès le premier mois pas encore préparé,
-- ou le début des virements). Les mois d'avant le début des virements n'ont rien apporté.
create function private.budget_collecte(p_foyer uuid, p_charge uuid, p_mensualite bigint, p_du date, p_au date)
returns bigint
language sql stable set search_path = '' as $$
  with prochain as (
    select coalesce((select (max(b.month) + interval '1 month')::date from public.budget_month b
                      where b.household_id = p_foyer and b.prepared_at is not null),
                    (select transfers_from from public.budget_plan where household_id = p_foyer),
                    (p_au + interval '1 month')::date) as mois
  )
  select coalesce((select sum(l.monthly_cents) from public.budget_month_line l
                     join public.budget_month b on b.id = l.month_id
                    where b.household_id = p_foyer and l.charge_id = p_charge and b.prepared_at is not null
                      and b.month between p_du and p_au), 0)
         + p_mensualite * (select count(*) from prochain p, generate_series(greatest(p.mois, p_du), p_au, interval '1 month'))::bigint $$;

-- Les lignes d'un mois : une par charge à deux de l'instantané. La réserve d'une charge fixe est unique (`budget_reserve`) ;
-- hors mois d'échéance, celle d'une charge qui ne tombe pas chaque mois ne dépasse pas ce que le joint en a reçu. Ce qui
-- manquera à l'échéance n'est compté que si le mois porte des virements : le montant, moins ce qui a été collecté sur le
-- dernier cycle, moins la mensualité de ce mois-ci. Une charge collectée tout un cycle ne manque de rien.
create or replace function private.budget_lignes_du_mois(p_foyer uuid, p_mois date, p_instantane jsonb, p_avec_virements boolean)
returns table (charge_id uuid, label text, amount_cents bigint, monthly_cents bigint, nature text, period text, due_month smallint,
               reserve_cents bigint, topup_cents bigint)
language sql stable set search_path = '' as $$
  with charges as (
    select (c ->> 'id')::uuid as charge_id, c ->> 'label' as label, (c ->> 'amount_cents')::bigint as amount_cents,
           c ->> 'nature' as nature, c ->> 'period' as period, (c ->> 'due_month')::smallint as due_month,
           case c ->> 'period' when 'quarter' then 3 when 'year' then 12 else 1 end as cycle
      from jsonb_array_elements(p_instantane -> 'charges') as c
  ), mensuel as (
    -- `ecoules` : les mois depuis la dernière échéance, ce mois compris ; 0 le mois d'une échéance et pour une charge mensuelle.
    select c.*, public.budget_mensualise(c.amount_cents, c.period) as monthly_cents,
           public.budget_reserve(c.amount_cents, c.period, c.due_month::int, extract(month from p_mois)::int, false) as reserve_pleine,
           case when c.period = 'month' then 0
                else ((extract(month from p_mois)::int - c.due_month) % c.cycle + c.cycle) % c.cycle end as ecoules,
           (p_mois - ((c.cycle - 1) || ' months')::interval)::date as debut_du_cycle
      from charges c
  )
  select c.charge_id, c.label, c.amount_cents, c.monthly_cents, c.nature, c.period, c.due_month,
         case when c.nature <> 'fixed' then 0
              when c.ecoules > 0
              then least(c.reserve_pleine, c.monthly_cents + private.budget_collecte(p_foyer, c.charge_id, c.monthly_cents,
                           (p_mois - ((c.ecoules - 1) || ' months')::interval)::date, (p_mois - interval '1 month')::date))
              else c.reserve_pleine end,
         case when p_avec_virements and c.period <> 'month' and c.ecoules = 0
              then greatest(0, c.amount_cents - c.monthly_cents
                   - private.budget_collecte(p_foyer, c.charge_id, c.monthly_cents, c.debut_du_cycle, (p_mois - interval '1 month')::date))
              else 0 end
    from mensuel c $$;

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
    -- `dans` : les mois jusqu'à la prochaine échéance ; 0 le mois d'une échéance et pour une charge mensuelle.
    select s.*, case s.period when 'quarter' then 3 when 'year' then 12 else 1 end as cycle,
           case when s.period = 'month' then 0
                else ((s.due_month - extract(month from p_mois)::int) % (case s.period when 'quarter' then 3 else 12 end)
                      + (case s.period when 'quarter' then 3 else 12 end)) % (case s.period when 'quarter' then 3 else 12 end) end as dans,
           public.budget_reserve(s.amount_cents, s.period, s.due_month::int, extract(month from p_mois)::int,
                                 s.charge_id in (select v.charge_id from vues v) or s.charge_id = any (p_passees)) as reserve_pleine
      from source s
  )
  select a.charge_id, a.label, a.nature, a.period, a.due_month, a.amount_cents, a.monthly_cents, a.topup_cents,
         case when a.nature <> 'fixed' then 0
              when a.dans > 0
              then least(a.reserve_pleine, a.monthly_cents + private.budget_collecte(p_foyer, a.charge_id, a.monthly_cents,
                           (p_mois - ((a.cycle - a.dans - 1) || ' months')::interval)::date, (p_mois - interval '1 month')::date))
              else a.reserve_pleine end,
         to_char((p_mois + (a.dans || ' months')::interval)::date, 'YYYY-MM'), a.dans = 0
    from avec_echeance a $$;

revoke all on function private.budget_collecte(uuid, uuid, bigint, date, date), private.budget_lignes_du_mois(uuid, date, jsonb, boolean),
  private.budget_lignes_lues(uuid, date, uuid[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;
