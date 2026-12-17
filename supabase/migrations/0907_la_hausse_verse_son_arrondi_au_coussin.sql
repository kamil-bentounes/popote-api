-- ═══════════════════════════════════════════════════════════════════════════
-- 0907 · CE QUE LA HAUSSE VERSE DE PLUS QUE LE MANQUE VA AU COUSSIN (spec Budget § 2 « Les arrondis », § 4 ; défaut
--        verif-monde-budget, « point de novembre, Verser plus »)
--
-- « Verser plus » répartit le manque affiché, déjà à l'euro supérieur, puis arrondit encore chaque part à l'euro supérieur
-- (`budget_repartit(…, 'haut')`, 0166) : pour 48,51 € de manque, Sam et Léa versent 32 € + 18 € = 50 €. Les 1,49 € de
-- trop arrivaient sur le joint sans être comptés nulle part : la clôture ne met au coussin que l'arrondi des parts et des
-- manques d'échéance (0165, 0902). § 2 : « L'écart ne disparaît pas : il va au coussin. » 0706 laissait ces centimes au
-- joint « si le manque est couvert » ; ils y vont maintenant aussi.
--
-- Le point validé fige le manque au centime (`budget_review.shortfall_cents`, dépensé moins prévu) ; un point pas encore
-- validé garde le manque affiché au moment du choix (`decision_cents`). Quand le mois où la hausse est versée se clôt,
-- `private.budget_clot_le_mois` ajoute à sa ligne `rounding` ce que les hausses retenues versent au-delà de ce manque :
-- les mêmes hausses que le virement (`private.budget_decision_du_point`, 0215), une hausse refusée ou levée n'ajoute rien.
--
-- Redéfinies en entier, à signature égale : `public.budget_valide_le_point` (corps de 0905, plus `shortfall_cents`) et
-- `private.budget_clot_le_mois` (corps de 0165, plus la ligne qui appelle la nouvelle aide).
--
-- NUMÉRO : tranche 0900-0909.
-- DROITS : `budget_valide_le_point` à `authenticated` comme dans 0905 ; la clôture et l'aide à personne. Redits.
-- COMPATIBLE avec l'appli en ligne : même signature, même réponse ; `budget_review` gagne une colonne qui peut être vide
--   (les points validés avant cette migration gardent `decision_cents`, le manque affiché).
-- RETOUR ARRIÈRE : remettre `public.budget_valide_le_point` de 0905 et `private.budget_clot_le_mois` de 0165, supprimer
--   `private.budget_hausses_au_dela_du_manque` puis la colonne `budget_review.shortfall_cents`. Ce qui a été écrit au
--   coussin y reste (registre sans réécriture) : corriger en avant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Le manque au centime quand le point d'une hausse est validé : ce qu'elle verse au-delà va au coussin.
alter table public.budget_review add column shortfall_cents bigint check (shortfall_cents >= 0);

create or replace function public.budget_valide_le_point(p_month date, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_point jsonb;
  v_place uuid;
  v_revue public.budget_review;
  v_manque bigint;
  v_centimes bigint;
  v_joint record;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  v_point := public.budget_lit_le_point(p_month);
  if v_point ->> 'status' <> 'ok' then
    return jsonb_build_object('status', v_point ->> 'status');
  end if;
  if not exists (select 1 from public.budget_review where household_id = v_foyer and month = p_month) then
    perform private.budget_ouvre_le_point(v_foyer, p_month, v_now);
    v_point := public.budget_lit_le_point(p_month);
  end if;
  v_place := private.budget_ma_place(v_foyer, auth.uid());
  select * into v_revue from public.budget_review where household_id = v_foyer and month = p_month;
  if v_revue.validated_at is not null then
    return jsonb_build_object('status', 'ok', 'replayed', true);
  end if;
  if p_version is null or p_version <> v_revue.version then
    return jsonb_build_object('status', 'point_perime', 'version', v_revue.version);
  end if;
  v_manque := (v_point -> 'shortfall' ->> 'amount_cents')::bigint;
  if v_revue.decision is not null and v_revue.decision_cents <> v_manque and not private.budget_hausse_engagee(v_revue.proposal_id) then
    if v_manque > 0 then
      return jsonb_build_object('status', 'decision_perimee');
    end if;
    perform private.budget_leve_la_decision(v_revue.id, v_place, v_now);
    select * into v_revue from public.budget_review where id = v_revue.id;
  end if;
  if v_revue.decision = 'cover_from_cushion' then
    if (v_point -> 'cushion' ->> 'amount_cents')::bigint < v_manque then
      return jsonb_build_object('status', 'coussin_insuffisant');
    end if;
    insert into public.budget_cushion (household_id, month, kind, delta_cents, ref)
    values (v_foyer, p_month, 'drawn',
            (v_point -> 'planned' ->> 'amount_cents')::bigint - (v_point -> 'spent' ->> 'amount_cents')::bigint, v_revue.id);
  end if;
  v_centimes := (v_point -> 'planned' ->> 'amount_cents')::bigint - (v_point -> 'spent' ->> 'amount_cents')::bigint
                - (v_point -> 'leftover' ->> 'amount_cents')::bigint;
  if v_centimes > 0 then
    insert into public.budget_cushion (household_id, month, kind, delta_cents, ref) values (v_foyer, p_month, 'leftover', v_centimes, v_revue.id);
  end if;
  perform private.budget_ouvre_le_reste(v_foyer, p_month, (v_point -> 'leftover' ->> 'amount_cents')::bigint, v_now);
  select * into v_joint from private.budget_le_joint(v_foyer, v_now);
  update public.budget_review
     set validated_at = v_now, validated_by_seat_id = v_place, figures_read_at = case when v_joint.branche then v_joint.lu_le end,
         version = v_revue.version + 1,
         shortfall_cents = case when v_revue.decision = 'pay_more'
                                then greatest((v_point -> 'spent' ->> 'amount_cents')::bigint
                                              - (v_point -> 'planned' ->> 'amount_cents')::bigint, 0) end
   where id = v_revue.id;
  return jsonb_build_object('status', 'ok', 'replayed', false);
end $$;

revoke all on function public.budget_valide_le_point(date, int) from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_valide_le_point(date, int) to authenticated;

-- Ce que les hausses retenues pour les virements du mois versent au-delà du manque de leur point.
create function private.budget_hausses_au_dela_du_manque(p_foyer uuid, p_mois date) returns bigint
language sql stable set search_path = '' as $$
  select coalesce(sum(greatest(h.verse - h.manque, 0)), 0)::bigint
    from (select coalesce(r.shortfall_cents, r.decision_cents) as manque,
                 (select coalesce(sum((s ->> 'amount_cents')::bigint), 0)
                    from jsonb_array_elements(p.changes) as c
                   cross join jsonb_array_elements(c -> 'shares') as s
                   where c ->> 'type' = 'shortfall') as verse
            from public.budget_review r
            join public.budget_proposal p on p.id = r.proposal_id
           where r.household_id = p_foyer and r.decision = 'pay_more' and p.state = 'accepted' and p.effective_month = p_mois) as h $$;

revoke all on function private.budget_hausses_au_dela_du_manque(uuid, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function private.budget_clot_le_mois(p_foyer uuid, p_mois date, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
declare
  v_mois public.budget_month;
  v_arrondi bigint;
  v_trop_verse bigint;
begin
  perform public.verrou_du_foyer(p_foyer);
  for v_mois in select * from public.budget_month m
                 where m.household_id = p_foyer and m.month <= p_mois and m.closed_at is null
                   and (p_now at time zone 'Europe/Paris')::date >= (m.month + interval '1 month')::date
                 order by m.month loop
    begin
      update public.budget_month set closed_at = p_now where id = v_mois.id;
      if v_mois.prepared_at is not null then
        select public.budget_surplus_d_arrondi(
                 array_agg(t.share_cents + t.topup_cents),
                 (select coalesce(sum(l.monthly_cents + l.topup_cents), 0)::bigint from public.budget_month_line l
                   where l.month_id = v_mois.id)),
               coalesce(sum(greatest(t.received_cents - t.amount_cents, 0)), 0)
          into v_arrondi, v_trop_verse
          from public.budget_transfer t where t.household_id = p_foyer and t.month = v_mois.month;
        v_arrondi := v_arrondi + private.budget_hausses_au_dela_du_manque(p_foyer, v_mois.month);
        if v_arrondi > 0 then
          insert into public.budget_cushion (household_id, month, kind, delta_cents) values (p_foyer, v_mois.month, 'rounding', v_arrondi);
        end if;
        if v_trop_verse > 0 then
          insert into public.budget_cushion (household_id, month, kind, delta_cents) values (p_foyer, v_mois.month, 'overpayment', v_trop_verse);
        end if;
      end if;
    exception when others then
      raise warning 'budget : la clôture du mois % a échoué pour le foyer % (% : %).', v_mois.month, p_foyer, sqlstate, sqlerrm;
    end;
  end loop;
end $$;

revoke all on function private.budget_clot_le_mois(uuid, date, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
