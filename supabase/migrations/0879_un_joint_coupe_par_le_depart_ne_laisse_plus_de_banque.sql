-- ═══════════════════════════════════════════════════════════════════════════
-- 0879 · UN JOINT COUPÉ PAR LE DÉPART DE SON DONNEUR NE LAISSE PLUS DE BANQUE (spec Budget § 11.4, § 11.5 ; défaut l.471)
--
-- 0443 lisait un joint révoqué sans donneur comme `stopped` : « Mon accès à ta banque s'est arrêté. », sans bouton (personne
-- ne peut renouveler l'accès d'un parti ni le reprendre), la tuile « Banque à renouveler », et cette bulle de rang 1 cachait
-- tout le reste, dont la part à confirmer une fois le budget reposé : le premier virement ne pouvait plus partir. Le départ
-- (0203) met à nul le donneur de TOUS ses joints, même déjà débranchés : un joint débranché la veille du départ revenait
-- ainsi en « s'est arrêté », banque et date d'accès comprises.
-- Le § 11.5 coupe l'accès du partant comme au débranchement, et le § 11.4 efface alors la banque. Pendant la pause qui suit
-- le départ, la bulle et la tuile disent déjà « en pause » ; après, « arrêté » n'a plus rien à dire. Un joint révoqué, par
-- son donneur ou par son départ, se lit donc `none` : la ligne Banque des réglages offre « Brancher ».
--
-- Redéfinie en entier, à signature égale : `private.budget_etat_banque` (0443) ; seul le `case` de `etat` change.
--
-- DROITS : redits, à personne (seule `public.budget_etat`, `security definer`, la lit).
-- COMPATIBLE avec l'appli en ligne : même forme de sortie ; un joint coupé par un départ passe de `stopped` à `none`, un état
-- que l'appli sait déjà dire.
-- RETOUR ARRIÈRE : remettre `private.budget_etat_banque` de 0443.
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

revoke all on function private.budget_etat_banque(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
