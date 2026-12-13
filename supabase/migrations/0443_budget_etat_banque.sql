-- ═══════════════════════════════════════════════════════════════════════════
-- 0443 · CE QUE B1 LIT DE LA BANQUE (Budget cœur C5 ; spec Budget § 6, § 11.2 à § 11.4, § 13 ; décisions D7, A-3, I-7)
--
-- 0169 a posé deux crochets en attente de la banque ; K3, K5 et C15a devaient les remplir, aucun ne l'a fait : B1 disait toujours « pas de
-- banque », la tuile ne disait jamais « Banque pas à jour » ni « Banque à renouveler », « pour finir » partait du solde estimé. Les deux
-- sont redéfinis ici, à signature égale.
--   `private.budget_etat_banque`    le joint du foyer : celui qui lit d'abord (lecture, connecté, en panne), sinon le choix de compte en
--                                   cours, sinon l'accès échu, le plus récent d'abord. `bank.state` : `expiring` quand l'accès s'arrête dans
--                                   7 jours de Paris ou moins, `stopped` quand il est échu, ou coupé par le départ de son donneur (0203 :
--                                   révoqué, donneur mis à nul) ; un joint débranché par son donneur, c'est `none`. `reading` : connecté
--                                   (lecture, lu, en panne, échu : les chiffres restent ceux de la dernière lecture, datés, § 11.4), la
--                                   fraîcheur de la dernière lecture réussie (24 h), le solde comptable du compte choisi, et si la dernière
--                                   lecture finie n'a pas tout lu. `consents` : le joint puis mes comptes perso ; jamais ceux de l'autre
--                                   (leur état et leur date ne regardent que leur titulaire, comme les réglages de 0225).
--   `private.budget_etat_du_perso`  les comptes perso branchés (lus, en panne, échus) : les miens, ce qui m'y attend (comme
--                                   `personal_mine` de 0219), la fraicheur du moins récent ; ceux de l'autre, sans rien d'autre que leur
--                                   existence. Une panne d'un perso ne change ni `bank` ni la tuile (§ 11.3).
--
-- DROITS : les deux crochets et les trois aides ne sont exécutables par personne (seule `public.budget_etat`, `security definer`, les lit).
-- COMPATIBLE avec l'appli en ligne : même forme de sortie que les crochets de 0169 ; seules les valeurs deviennent vraies.
--
-- RETOUR ARRIÈRE : `create or replace` des deux crochets avec les corps de 0169, puis
--   drop function private.budget_jours_d_acces(timestamptz, timestamptz), private.budget_etat_de_l_acces(text, timestamptz, timestamptz),
--     private.budget_fraicheur(timestamptz, timestamptz);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Les aides ───────────────────────────────────────────────────────────────────────────────────────────
-- Les jours qui restent, en dates de Paris : « 180 jours » du 13 novembre au 12 mai, quelle que soit l'heure.
create function private.budget_jours_d_acces(p_valid_until timestamptz, p_now timestamptz) returns integer
language sql immutable set search_path = '' as $$
  select greatest((p_valid_until at time zone 'Europe/Paris')::date - (p_now at time zone 'Europe/Paris')::date, 0) $$;

-- L'état d'un consentement non révoqué, tel que B1 le dit.
create function private.budget_etat_de_l_acces(p_state text, p_valid_until timestamptz, p_now timestamptz) returns text
language sql immutable set search_path = '' as $$
  select case
           when p_state = 'expired' or p_valid_until <= p_now then 'stopped'
           when p_state in ('reading', 'connected', 'unreachable') and private.budget_jours_d_acces(p_valid_until, p_now) <= 7
             then 'expiring'
           else p_state end $$;

create function private.budget_fraicheur(p_lu_a timestamptz, p_now timestamptz) returns text
language sql immutable set search_path = '' as $$
  select case when p_lu_a is null then 'none' when p_now - p_lu_a > interval '24 hours' then 'stale' else 'fresh' end $$;

-- ── Le joint ────────────────────────────────────────────────────────────────────────────────────────────
create or replace function private.budget_etat_banque(p_foyer uuid, p_personne uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = '' as $$
  with le_plus_recent as (
    select c.*,
           case when c.state <> 'revoked' then private.budget_etat_de_l_acces(c.state, c.valid_until, p_now)
                when c.granted_by is null then 'stopped'
                else 'none' end as etat,
           c.state in ('reading', 'connected', 'unreachable', 'expired') as lit
      from public.budget_bank_connection c
     where c.household_id = p_foyer and c.account_use = 'joint'
     order by case when c.state in ('reading', 'connected', 'unreachable') then 0
                   when c.state = 'choosing_account' then 1
                   when c.state = 'expired' then 2
                   else 3 end,
              c.created_at desc, c.id
     limit 1),
  -- Débranché par son donneur : il n'y a plus de banque, et rien d'elle ne se montre.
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

-- ── Les comptes perso ───────────────────────────────────────────────────────────────────────────────────
create or replace function private.budget_etat_du_perso(p_foyer uuid, p_personne uuid) returns jsonb
language sql stable set search_path = '' as $$
  with branches as (
    select c.granted_by, c.last_ok_read_at from public.budget_bank_connection c
     where c.household_id = p_foyer and c.account_use = 'personal' and c.state in ('reading', 'connected', 'unreachable', 'expired'))
  select jsonb_build_object(
    'any_connected', exists (select 1 from branches),
    'mine', jsonb_build_object(
      'connected', exists (select 1 from branches b where b.granted_by = p_personne),
      'to_sort', (select count(*) from private.budget_ops_perso_de(p_foyer, p_personne) o
                   where o.state in ('proposed', 'to_tell') and not public.budget_attend_le_credit(o.link_state, o.op_date)),
      -- Un compte jamais lu est le moins récent de tous : un autre, lu ce matin, ne le cache pas.
      'read_state', private.budget_fraicheur((select b.last_ok_read_at from branches b where b.granted_by = p_personne
                                               order by b.last_ok_read_at nulls first limit 1),
                                             public.maintenant())),
    'partner', jsonb_build_object('connected', exists (select 1 from branches b where b.granted_by is distinct from p_personne))) $$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function private.budget_jours_d_acces(timestamptz, timestamptz), private.budget_etat_de_l_acces(text, timestamptz, timestamptz),
  private.budget_fraicheur(timestamptz, timestamptz), private.budget_etat_banque(uuid, uuid, timestamptz),
  private.budget_etat_du_perso(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
