-- ═══════════════════════════════════════════════════════════════════════════
-- 0879 · LA BANQUE DU PARTANT ET L'EFFORT DU PARTAGE (spec Budget § 5.4, § 11.4, § 11.5 ; défauts l.470 et l.471)
--
-- Deux lectures du Budget, corrigées par la vérification finale :
-- - `private.budget_etat_banque` (0443) lisait un joint révoqué sans donneur comme `stopped` : « Mon accès à ta banque s'est
--   arrêté. », sans bouton (personne ne peut renouveler l'accès d'un parti ni le reprendre), la tuile « Banque à
--   renouveler », et cette bulle de rang 1 cachait tout le reste, dont la part à confirmer une fois le budget reposé : le
--   premier virement ne pouvait plus partir. Le départ (0203) met à nul le donneur de TOUS ses joints, même déjà
--   débranchés : un joint débranché la veille revenait ainsi en « s'est arrêté », banque et date d'accès comprises. Le
--   § 11.5 coupe l'accès du partant comme au débranchement, et le § 11.4 efface alors la banque ; pendant la pause qui suit
--   le départ, la bulle et la tuile disent déjà « en pause ». Un joint révoqué, par son donneur ou par son départ, se lit
--   donc `none` : la ligne Banque des réglages offre « Brancher ». Seul le `case` de `etat` change.
-- - `public.budget_options_de_partage` (0609) donnait à chaque place de « Selon les revenus » le pourcentage de sa part
--   arrondie à l'euro supérieur : 1 359 € sur 3 200 € et 765 € sur 1 800 € disaient 42 % et 43 %, sous la bulle « Le même
--   effort. Chacun verse 43 % ». L'effort de cette règle est le sien, le même pour chacun (§ 5.4, « Chacun verse 27 % ») :
--   les charges à deux sur la somme des revenus. Une place sans revenu n'en a toujours pas ; les autres règles gardent
--   l'effort de chaque part.
--
-- Redéfinies en entier, à signature égale.
--
-- DROITS : redits (`private.budget_etat_banque` à personne, `public.budget_options_de_partage` à `authenticated`).
-- COMPATIBLE avec l'appli en ligne : mêmes formes de sortie ; un joint coupé par un départ passe de `stopped` à `none`, et
-- l'effort d'une place de « Selon les revenus » peut bouger d'un point : des valeurs que l'appli sait déjà dire.
-- RETOUR ARRIÈRE : remettre `private.budget_etat_banque` de 0443 et `public.budget_options_de_partage` de 0609, avec les mêmes
-- droits.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.budget_etat_banque(p_foyer uuid, p_personne uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = '' as $$
  with le_plus_recent as (
    select c.*,
           case when c.state <> 'revoked' then private.budget_etat_de_l_acces(c.state, c.valid_until, p_now) else 'none' end as etat,
           c.state in ('reading', 'connected', 'unreachable', 'expired') as lit
      from public.budget_bank_connection c
     where c.household_id = p_foyer and c.account_use = 'joint'
     order by case when c.state in ('reading', 'connected', 'unreachable') then 0
                   when c.state = 'choosing_account' then 1
                   when c.state = 'expired' then 2
                   else 3 end,
              c.created_at desc, c.id
     limit 1),
  -- Débranché par son donneur ou coupé par son départ : il n'y a plus de banque, et rien d'elle ne se montre.
  joint as (select * from le_plus_recent where etat <> 'none'),
  solde as (
    select b.* from joint j
      join public.budget_bank_account a on a.connection_id = j.id and a.chosen
      join public.budget_balance b on b.account_id = a.id),
  -- La dernière lecture finie : une lecture en cours ne dit pas encore si elle lira tout.
  derniere as (
    select r.outcome from joint j join public.budget_bank_read r on r.connection_id = j.id
     where r.outcome <> 'running' order by r.started_at desc, r.id limit 1),
  consentements as (
    select 0 as rang, j.id, j.account_use, j.granted_by, j.state, j.valid_until, j.last_ok_read_at, j.created_at
      from joint j where j.state <> 'revoked'
    union all
    select 1, c.id, c.account_use, c.granted_by, c.state, c.valid_until, c.last_ok_read_at, c.created_at
      from public.budget_bank_connection c
     where c.household_id = p_foyer and c.account_use = 'personal' and c.state <> 'revoked' and c.granted_by = p_personne)
  select jsonb_build_object(
    'bank', jsonb_build_object(
      'state', coalesce(j.etat, 'none'),
      'bank_name', j.aspsp_name,
      'granted_by', case when j.granted_by is not null then jsonb_build_object(
                      'first_name', (select u.display_name from public.user_profile u where u.id = j.granted_by),
                      'is_me', j.granted_by = p_personne) end,
      'valid_until', j.valid_until,
      'access_days_left', case when j.state <> 'revoked' then private.budget_jours_d_acces(j.valid_until, p_now) end,
      'can_take_over', coalesce(j.lit and j.granted_by is distinct from p_personne, false),
      'unreachable_since', j.unreachable_since,
      'consents', coalesce((
        select jsonb_agg(jsonb_build_object(
                 'account_use', c.account_use,
                 'owner', case when c.granted_by is not null then jsonb_build_object(
                            'first_name', (select u.display_name from public.user_profile u where u.id = c.granted_by),
                            'is_me', c.granted_by = p_personne) end,
                 'state', private.budget_etat_de_l_acces(c.state, c.valid_until, p_now),
                 'valid_until', c.valid_until,
                 'read_state', private.budget_fraicheur(c.last_ok_read_at, p_now)) order by c.rang, c.created_at, c.id)
          from consentements c), '[]'::jsonb)),
    'reading', jsonb_build_object(
      'connected', coalesce(j.lit, false),
      'read_state', case when j.lit then private.budget_fraicheur(j.last_ok_read_at, p_now) else 'none' end,
      'read_at', case when j.lit then j.last_ok_read_at end,
      'balance_cents', s.balance_cents,
      'balance_kind', s.balance_kind,
      'pending_debit_cents', coalesce(s.pending_debit_cents, 0),
      'pending_charge_ids', to_jsonb(coalesce(s.pending_charge_ids, '{}'::uuid[])),
      'partial', coalesce((select d.outcome = 'partial' from derniere d), false)))
    from (select 1) as un
    left join joint j on true
    left join solde s on true $$;

create or replace function public.budget_options_de_partage(p_custom_bps int default null) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_places public.budget_seat[];
  v_revenus bigint[];
  v_total bigint;
  v_somme_des_revenus bigint;
  v_regles jsonb := '[]'::jsonb;
  v_regle text;
  v_poids bigint[];
  v_parts bigint[];
  v_disponible boolean;
  v_pause boolean;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select state = 'paused' into v_pause from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if p_custom_bps is not null and p_custom_bps not between 0 and 10000 then
    return jsonb_build_object('status', 'parts_invalides');
  end if;
  v_places := array(select s from public.budget_seat s where s.household_id = v_foyer order by s.slot);
  v_revenus := array(select coalesce(p.income_cents, 0) from unnest(v_places) as p);
  v_total := coalesce((select sum(public.budget_mensualise(c.amount_cents, c.period)) from public.budget_charge c
                        where c.household_id = v_foyer and c.scope = 'shared'), 0);
  v_somme_des_revenus := coalesce((select sum(r) from unnest(v_revenus) as r), 0);
  foreach v_regle in array array['income', 'half', 'custom'] loop
    if v_regle = 'custom' and (p_custom_bps is null or cardinality(v_places) <> 2) then
      continue;
    end if;
    v_disponible := not v_pause and case v_regle
                                      when 'income' then v_somme_des_revenus > 0
                                      else cardinality(v_places) > 0
                                    end;
    v_parts := null;
    if v_disponible then
      v_poids := private.budget_poids(v_regle, v_revenus, array[p_custom_bps, 10000 - p_custom_bps]::bigint[]);
      v_parts := public.budget_repartit(v_total, v_poids, 'haut');
    end if;
    v_regles := v_regles || jsonb_build_object(
      'rule', v_regle,
      'available', v_disponible,
      'sum_cents', case when v_parts is null then null else (select sum(x) from unnest(v_parts) as x) end,
      'parts', case when v_parts is null then '[]'::jsonb else
        (select jsonb_agg(jsonb_build_object('seat_id', v_places[i].id, 'slot', v_places[i].slot, 'share_cents', v_parts[i],
                                              'effort_percent', case when v_regle = 'income' and v_revenus[i] > 0
                                                                      then public.budget_effort_percent(v_total, v_somme_des_revenus)
                                                                      else public.budget_effort_percent(v_parts[i], v_revenus[i]) end)
                                    order by i)
           from generate_subscripts(v_parts, 1) as i) end);
  end loop;
  return jsonb_build_object('status', 'ok', 'total_cents', v_total, 'custom_bps', p_custom_bps, 'rules', v_regles);
end $$;

revoke all on function private.budget_etat_banque(uuid, uuid, timestamptz), public.budget_options_de_partage(int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_options_de_partage(int) to authenticated;
