-- ═══════════════════════════════════════════════════════════════════════════
-- 0905 · LE COUSSIN PERD LE MANQUE AU CENTIME (spec Budget § 2 « Les arrondis », § 4, § 10 ; défaut verif-monde-budget,
--        « point de février, Prendre sur le coussin »)
--
-- Le point montre le manque à l'euro supérieur (`public.budget_point`, 0156) : c'est le chiffre de la question. Mais
-- « Prendre sur le coussin » tirait ce chiffre arrondi : pour 503,51 € de manque, le coussin perdait 504 €, et les 0,49 €
-- restaient sur le joint sans être comptés nulle part. § 2 : « L'écart ne disparaît pas : il va au coussin. »
-- `public.budget_valide_le_point` tire maintenant l'écart réel, dépensé moins prévu, au centime. Le coussin doit toujours
-- couvrir le manque affiché : la condition reste celle que l'écran propose (`cover_from_cushion` de 0220).
--
-- Le reste du corps est celui de 0706, à l'identique.
--
-- NUMÉRO : tranche 0900-0909.
-- DROITS : `authenticated`, comme dans 0706 ; redits.
-- COMPATIBLE avec l'appli en ligne : même signature, même réponse ; la ligne `drawn` perd les centimes d'arrondi.
-- RETOUR ARRIÈRE : remettre le corps de `public.budget_valide_le_point` de 0706. Ce qui a été tiré du coussin y reste
--   (registre sans réécriture) : corriger en avant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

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
         version = v_revue.version + 1
   where id = v_revue.id;
  return jsonb_build_object('status', 'ok', 'replayed', false);
end $$;

revoke all on function public.budget_valide_le_point(date, int) from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_valide_le_point(date, int) to authenticated;
