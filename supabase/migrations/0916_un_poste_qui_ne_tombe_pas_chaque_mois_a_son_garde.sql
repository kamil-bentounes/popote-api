-- ═══════════════════════════════════════════════════════════════════════════
-- 0916 · UN POSTE QUI NE TOMBE PAS CHAQUE MOIS A SON GARDÉ, ET SON MONTANT ENTIER LE MOIS DE L'ÉCHÉANCE
--        (spec Budget § 4 « Gardé pour plus tard », § 10 ; vérification du monde Budget, tour 4 : les 1 100 € de
--        « Vacances » versés en novembre ne sont nulle part)
--
-- Un poste (une enveloppe) qui ne tombe pas chaque mois n'avait ni gardé ni enveloppe d'échéance : hors du mois de son
-- échéance, sa mensualité revenait au reste du point (reprise, déduite ou mise au coussin) ; le mois de l'échéance, son
-- enveloppe ne valait que la mensualité, sans le complément (`topup_cents`, 0862) ajouté aux virements. Vacances, 1 200 €
-- par an dus en novembre, posés en octobre, 1 100 € versés en plus : « 66,21 / 100 € », et les 1 100 € n'entraient ni
-- au reste, ni au coussin, ni dans un gardé.
--
-- Il est désormais gardé comme une charge fixe (décision du 17/12) :
-- - hors du mois de l'échéance, sa mensualité est mise de côté : le point la compte prévue et dépensée (elle ne
--   revient pas au reste) ; B1 la garde (« Pour finir » la retranche) et son enveloppe est ce que le joint a réuni pour
--   lui depuis l'échéance d'avant (`private.budget_collecte`, 0862), moins ce qui en est déjà sorti ;
-- - le mois de l'échéance, son enveloppe est le montant entier, contre tout ce qu'il a dépensé depuis l'échéance
--   d'avant (`private.budget_depense_du_poste`) : une dépense faite en avance compte une fois, à ce point-là ;
-- - chaque poste dit `due_month` (son prochain mois d'échéance), nul pour un poste mensuel.
-- Le complément ne change pas : il complète ce que les mensualités n'ont pas réuni.
--
-- Les deux corps longs (B1 et le point) sont repris de leur définition en place, comme en 0704, 0707, 0910 et 0915.
--
-- NUMÉRO : tranche 0910-0919 ; après 0862 (`private.budget_lignes_lues` reprise, deux colonnes de plus).
-- DROITS : `private.*` à personne ; `public.budget_lit_le_point` à `authenticated` seul (redits ci-dessous).
-- COMPATIBLE avec l'appli en ligne : chaque poste ne gagne qu'une clé ; seuls les montants d'un poste qui ne tombe pas
--   chaque mois changent.
-- RETOUR ARRIÈRE : rejouer `private.budget_lignes_lues` de 0862 (après `drop function`), puis, dans B1 et le point, les
--   fragments d'origine (le premier de chaque paire ci-dessous) ; `drop function private.budget_depense_du_poste`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Ce qu'un poste a dépensé du mois `p_du` au mois `p_au` compris : les opérations validées du joint, les totaux repris et
-- les avances confirmées, comme le point les compte (`private.budget_depenses_du_mois`).
create function private.budget_depense_du_poste(p_foyer uuid, p_charge uuid, p_du date, p_au date)
returns bigint
language sql stable set search_path = '' as $$
  select (coalesce((select sum(-o.amount_cents) from private.budget_ops_du_foyer(p_foyer) o
                     where o.state = 'validated' and o.label_kind = 'post' and o.charge_id = p_charge
                       and o.counted_month between p_du and p_au), 0)
          + coalesce((select sum(t.spent_cents) from public.budget_month_total t
                       where t.household_id = p_foyer and t.kind = 'post' and t.charge_id = p_charge
                         and t.month between p_du and p_au), 0)
          + coalesce((select sum(l.amount_cents) from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
                       where a.household_id = p_foyer and a.state = 'confirmed' and l.kind = 'post' and l.charge_id = p_charge
                         and a.counted_month between p_du and p_au), 0))::bigint $$;

-- Les lignes lues d'un mois (0862), avec, pour un poste, son enveloppe (`envelope_cents`) et, s'il ne tombe pas chaque
-- mois, ce qu'il a dépensé depuis l'échéance d'avant (`cycle_spent_cents`). Le changement de colonnes impose de la recréer.
drop function private.budget_lignes_lues(uuid, date, uuid[]);
create function private.budget_lignes_lues(p_foyer uuid, p_mois date, p_passees uuid[])
returns table (charge_id uuid, label text, nature text, period text, due_month smallint, amount_cents bigint, monthly_cents bigint,
               topup_cents bigint, reserve_cents bigint, due_ym text, tombe_ce_mois boolean, envelope_cents bigint,
               cycle_spent_cents bigint)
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
  ), avec_cycle as (
    -- `debut` : le premier mois du cycle qui finit à la prochaine échéance.
    select a.*, (p_mois - ((a.cycle - a.dans - 1) || ' months')::interval)::date as debut,
           a.nature = 'post' and a.period <> 'month' as poste_d_echeance
      from avec_echeance a
  ), postes as (
    select c.*,
           case when not c.poste_d_echeance then null
                when c.dans = 0 then c.amount_cents
                else least(c.amount_cents, c.monthly_cents + private.budget_collecte(p_foyer, c.charge_id, c.monthly_cents, c.debut,
                                                                                     (p_mois - interval '1 month')::date)) end as reuni,
           case when c.poste_d_echeance then private.budget_depense_du_poste(p_foyer, c.charge_id, c.debut, p_mois) end as depense_du_cycle
      from avec_cycle c
  )
  select p.charge_id, p.label, p.nature, p.period, p.due_month, p.amount_cents, p.monthly_cents, p.topup_cents,
         case when p.nature = 'post' and (p.period = 'month' or p.dans = 0) then 0
              when p.nature = 'post' then greatest(0, p.reuni - p.depense_du_cycle)
              when p.dans > 0
              then least(p.reserve_pleine, p.monthly_cents + private.budget_collecte(p_foyer, p.charge_id, p.monthly_cents, p.debut,
                                                                                      (p_mois - interval '1 month')::date))
              else p.reserve_pleine end,
         to_char((p_mois + (p.dans || ' months')::interval)::date, 'YYYY-MM'), p.dans = 0,
         case when p.nature = 'post' then coalesce(p.reuni, p.monthly_cents) end,
         p.depense_du_cycle
    from postes p $$;

do $migration$
declare
  v_fonction regprocedure;
  v_corps text;
  v_remplacement text[];
  -- Chaque fragment : sa fonction, le texte en place, sa forme nouvelle.
  v_remplacements constant text[][] := array[
    -- B1 : le gardé d'un poste entre dans les réserves de « Pour finir ».
    array['private.budget_etat_calcule(uuid, uuid, timestamptz)',
          $a$select coalesce(sum(l.reserve_cents) filter (where l.nature = 'fixed'), 0),$a$,
          $a$select coalesce(sum(l.reserve_cents), 0),$a$],
    array['private.budget_etat_calcule(uuid, uuid, timestamptz)',
          $a$filter (where l.nature = 'fixed' and l.reserve_cents > 0), '[]'::jsonb),$a$,
          $a$filter (where l.reserve_cents > 0), '[]'::jsonb),$a$],
    -- B1 : l'enveloppe d'un poste et sa dépense, sur le cycle pour un poste qui ne tombe pas chaque mois.
    array['private.budget_etat_calcule(uuid, uuid, timestamptz)',
          $a$                    'spent', private.budget_montant(coalesce((v_ops -> 'spent_by_post' ->> l.charge_id::text)::bigint, 0)),
                    'planned', private.budget_montant(l.monthly_cents),
                    'over_by', case when coalesce((v_ops -> 'spent_by_post' ->> l.charge_id::text)::bigint, 0) > l.monthly_cents
                                    then private.budget_montant(coalesce((v_ops -> 'spent_by_post' ->> l.charge_id::text)::bigint, 0) - l.monthly_cents) end)
                            order by l.label) filter (where l.nature = 'post'), '[]'::jsonb)
    into v_reserve, v_reserves, v_manques, v_fixes, v_postes
    from private.budget_lignes_lues(p_foyer, v_mois, v_passees) as l;$a$,
          $a$                    'spent', private.budget_montant(l.depense), 'planned', private.budget_montant(l.envelope_cents),
                    'over_by', case when l.depense > l.envelope_cents then private.budget_montant(l.depense - l.envelope_cents) end,
                    'due_month', case when l.period <> 'month' then l.due_ym end)
                            order by l.label) filter (where l.nature = 'post'), '[]'::jsonb)
    into v_reserve, v_reserves, v_manques, v_fixes, v_postes
    from (select l.*, coalesce(l.cycle_spent_cents, (v_ops -> 'spent_by_post' ->> l.charge_id::text)::bigint, 0) as depense
            from private.budget_lignes_lues(p_foyer, v_mois, v_passees) as l) as l;$a$],
    -- B1, sans banque : le gardé reporté du mois d'avant compte aussi celui des postes.
    array['private.budget_etat_calcule(uuid, uuid, timestamptz)',
          $a$where l.nature = 'fixed' and l.period <> 'month' and not l.tombe_ce_mois$a$,
          $a$where l.period <> 'month' and not l.tombe_ce_mois$a$],
    -- Le point : hors de son échéance, la mensualité mise de côté ; ce mois-là, le montant entier contre la dépense du cycle.
    array['public.budget_lit_le_point(date)',
          $a$  with lignes as (
    select l.charge_id, l.label, l.monthly_cents as prevu from public.budget_month_line l where l.month_id = v_mois.id and l.nature = 'post'
  ), depenses as ($a$,
          $a$  -- Un poste qui ne tombe pas chaque mois met sa mensualité de côté hors du mois de son échéance (ni reste, ni dépassement) ;
  -- ce mois-là, son enveloppe est le montant entier, contre tout ce qu'il a dépensé depuis l'échéance d'avant (0916).
  with lignes as (
    select l.charge_id, l.label, l.period <> 'month' as d_echeance, l.tombe_ce_mois, l.due_ym, l.cycle_spent_cents,
           case when l.period <> 'month' and l.tombe_ce_mois then l.envelope_cents else l.monthly_cents end as prevu
      from private.budget_lignes_lues(v_foyer, p_month, '{}'::uuid[]) l where l.nature = 'post'
  ), depenses as ($a$],
    array['public.budget_lit_le_point(date)',
          $a$           coalesce(l.prevu, 0) as prevu, coalesce(d.depense, 0) as depense
      from lignes l full join depenses d on d.charge_id = l.charge_id$a$,
          $a$           coalesce(l.prevu, 0) as prevu,
           case when not coalesce(l.d_echeance, false) then coalesce(d.depense, 0) when l.tombe_ce_mois then l.cycle_spent_cents
                else l.prevu end as depense,
           case when l.d_echeance then l.due_ym end as echeance
      from lignes l full join depenses d on d.charge_id = l.charge_id$a$],
    array['public.budget_lit_le_point(date)',
          $a$'spent', private.budget_montant(depense), 'gap', private.budget_montant(depense - prevu))$a$,
          $a$'spent', private.budget_montant(depense), 'gap', private.budget_montant(depense - prevu),
                                               'due_month', echeance)$a$]];
begin
  foreach v_remplacement slice 1 in array v_remplacements loop
    v_fonction := v_remplacement[1]::regprocedure;
    v_corps := pg_get_functiondef(v_fonction);
    if (length(v_corps) - length(replace(v_corps, v_remplacement[2], ''))) / length(v_remplacement[2]) <> 1 then
      raise exception '% : fragment non reconnu : %', v_fonction, left(v_remplacement[2], 60);
    end if;
    execute replace(v_corps, v_remplacement[2], v_remplacement[3]);
  end loop;
end $migration$;

revoke all on function private.budget_depense_du_poste(uuid, uuid, date, date), private.budget_lignes_lues(uuid, date, uuid[]),
  private.budget_etat_calcule(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_lit_le_point(date) from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_lit_le_point(date) to authenticated;
