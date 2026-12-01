-- ═══════════════════════════════════════════════════════════════════════════
-- 0163 · LE MOIS GELÉ : PRÉPARATION LE 29, OUVERTURE LE 1ER (voie Cœur C4b ; spec Budget § 4, § 7 ; décisions D22, D35, D46)
--
-- Les virements d'un mois sont préparés et figés le 29 du mois d'avant à 0 h de Paris (le dernier jour du mois s'il n'a pas de 29), d'après
-- la baseline : le dernier budget accepté par les deux à cet instant. Le 1er, l'ouverture n'ajoute que ce qui bouge avec les opérations.
--
-- Tables : `budget_month` (un mois, son instantané), `budget_month_line` (une ligne par charge à deux), `budget_transfer` (un virement par
-- place), `budget_transfer_deduction` (les déductions du reste, que C16 alimente et que la préparation consomme).
-- Fonctions : `private.budget_prepare_les_virements`, `private.budget_ouvre_le_mois` (I5), `private.budget_tourne_le_calendrier` (pg_cron,
-- chaque heure, idempotente), `public.budget_virements_prevus`, `public.budget_prochain_virement`.
-- Les crochets que les tâches suivantes remplacent par `create or replace` : `private.budget_applique_les_avances` (C8),
-- `private.budget_decision_du_point` (C9), `private.budget_clot_le_mois` (C4c).
--
-- GEL : par déclencheurs. Après la préparation, la part, le mois et la place d'un virement ne changent plus ; son montant, ses avances et son
-- report ne changent que sous le réglage `popote.budget_virement` (C8) et jamais s'il est annoncé ou reçu ; la réception et l'annonce sous
-- `popote.budget_reception` et `popote.budget_annonce` (C7), posés par `private.budget_autorise`. Une garde sur `current_user` serait sans effet.
-- La préparation se déclenche aussi à l'accord : quand la baseline s'écrit, `private.budget_prepare_si_du` prépare le premier mois si le 29 est
-- passé et si les deux sont d'accord.
--
-- DROITS : `select` à `authenticated` sur les tables ; les fonctions publiques à `authenticated` seul ; celles de `private`, à personne.
-- COMPATIBLE avec l'appli en ligne : des tables et des fonctions neuves.
-- RETOUR ARRIÈRE : `cron.unschedule('budget-calendrier')`, `drop function` des fonctions ci-dessous, `drop table` des quatre tables,
-- puis `create or replace` de `private.budget_decale_le_debut(uuid, date)` (0162) et de `public.export_my_data()` (0162).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Les tables ──────────────────────────────────────────────────────────────────────────────────────────
create table public.budget_month (
  id            uuid primary key default gen_random_uuid(),
  household_id  uuid not null references public.household (id) on delete cascade,
  month         date not null check (month = date_trunc('month', month)::date),
  -- Le 29 d'avant : les virements et les lignes sont figés. Nul pour un mois sans virement.
  prepared_at   timestamptz,
  -- Le 1er.
  opened_at     timestamptz,
  -- Le budget accepté sur lequel la préparation s'est faite : l'ouverture n'en relit pas un autre.
  plan_snapshot jsonb check (jsonb_typeof(plan_snapshot) = 'object'),
  created_at    timestamptz not null default now(),
  constraint budget_month_unique unique (household_id, month),
  constraint budget_month_prepare check ((prepared_at is null) = (plan_snapshot is null))
);

-- Une ligne par charge à deux du mois : ce que le mois compte, figé à la préparation. Sans clé étrangère vers la charge : retirer une
-- charge ne change pas un mois passé.
create table public.budget_month_line (
  month_id          uuid not null references public.budget_month (id) on delete cascade,
  charge_id         uuid not null,
  label             text not null,
  amount_cents      bigint not null check (amount_cents > 0),
  monthly_cents     bigint not null check (monthly_cents > 0),
  nature            text not null check (nature in ('fixed', 'post')),
  period            text not null check (period in ('month', 'quarter', 'year')),
  due_month         smallint check (due_month between 1 and 12),
  reserve_cents     bigint not null default 0 check (reserve_cents >= 0),
  topup_cents       bigint not null default 0 check (topup_cents >= 0),
  seen_operation_id uuid,
  primary key (month_id, charge_id)
);

create table public.budget_transfer (
  id               uuid primary key default gen_random_uuid(),
  household_id     uuid not null,
  month            date not null,
  seat_id          uuid not null,
  share_cents      bigint not null check (share_cents >= 0),
  adjustment_cents bigint not null default 0,
  topup_cents      bigint not null default 0 check (topup_cents >= 0),
  advances_cents   bigint not null default 0 check (advances_cents >= 0),
  carry_in_cents   bigint not null default 0 check (carry_in_cents >= 0),
  amount_cents     bigint not null check (amount_cents >= 0),
  carry_out_cents  bigint not null default 0 check (carry_out_cents >= 0),
  announced_at     timestamptz,
  received_cents   bigint not null default 0 check (received_cents >= 0),
  received_on      date,
  nudged_on        date,
  version          int not null default 1 check (version >= 1),
  created_at       timestamptz not null default now(),
  -- Rien ne se perd : ce qui est dû, moins ce qui est reporté, est ce qui se verse.
  constraint budget_transfer_conservation check
    (amount_cents - carry_out_cents = share_cents + adjustment_cents + topup_cents - advances_cents - carry_in_cents),
  constraint budget_transfer_unique unique (month, seat_id, household_id),
  constraint budget_transfer_mois foreign key (household_id, month)
    references public.budget_month (household_id, month) on delete cascade,
  constraint budget_transfer_place foreign key (seat_id, household_id)
    references public.budget_seat (id, household_id) on delete cascade
);
create index budget_transfer_foyer_idx on public.budget_transfer (household_id, month);

-- Ce que le reste du mois retire ou ajoute au prochain virement pas encore préparé : C16 l'écrit, la préparation le consomme.
-- `leftover_id` n'a pas encore de clé étrangère : la table du reste vient avec C16.
create table public.budget_transfer_deduction (
  id                   uuid primary key default gen_random_uuid(),
  household_id         uuid not null,
  seat_id              uuid not null,
  leftover_id          uuid,
  amount_cents         bigint not null check (amount_cents > 0),
  sign                 text not null check (sign in ('deduct', 'add')),
  consumed_transfer_id uuid references public.budget_transfer (id) on delete set null,
  created_at           timestamptz not null default now(),
  constraint budget_transfer_deduction_place foreign key (seat_id, household_id)
    references public.budget_seat (id, household_id) on delete cascade
);
create index budget_transfer_deduction_place_idx on public.budget_transfer_deduction (household_id, seat_id)
  where consumed_transfer_id is null;

alter table public.budget_month enable row level security;
alter table public.budget_month force row level security;
alter table public.budget_month_line enable row level security;
alter table public.budget_month_line force row level security;
alter table public.budget_transfer enable row level security;
alter table public.budget_transfer force row level security;
alter table public.budget_transfer_deduction enable row level security;
alter table public.budget_transfer_deduction force row level security;

create policy budget_month_lecture on public.budget_month for select to authenticated
  using (household_id = (select public.current_household()));
create policy budget_month_line_lecture on public.budget_month_line for select to authenticated
  using (exists (select 1 from public.budget_month m
                  where m.id = month_id and m.household_id = (select public.current_household())));
create policy budget_transfer_lecture on public.budget_transfer for select to authenticated
  using (household_id = (select public.current_household()));
create policy budget_transfer_deduction_lecture on public.budget_transfer_deduction for select to authenticated
  using (household_id = (select public.current_household()));

revoke all on table public.budget_month, public.budget_month_line, public.budget_transfer, public.budget_transfer_deduction
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_month, public.budget_month_line, public.budget_transfer,
  public.budget_transfer_deduction to authenticated;

-- ── Les gardes ──────────────────────────────────────────────────────────────────────────────────────────
-- Pose ou retire un réglage de transaction qui autorise une écriture réservée : `virement` (le montant, par les avances), `reception`
-- (ce qui est reçu), `annonce` (la coche « C'est fait »).
create function private.budget_autorise(p_nom text, p_actif boolean) returns void
language plpgsql set search_path = '' as $$
begin
  if p_nom not in ('virement', 'reception', 'annonce') then
    raise exception 'reglage_inconnu' using errcode = '22023';
  end if;
  perform pg_catalog.set_config('popote.budget_' || p_nom, case when p_actif then 'on' else '' end, true);
end $$;

-- Un mois ne s'ouvre jamais avant le début du suivi ; une fois préparé, son instantané et sa date ne changent plus.
create function private.budget_garde_le_mois() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_suivi date;
begin
  if tg_op = 'INSERT' then
    select tracking_from into v_suivi from public.budget_plan where household_id = new.household_id;
    if v_suivi is null or new.month < v_suivi then
      raise exception 'mois_avant_le_suivi' using errcode = '23514';
    end if;
    return new;
  end if;
  if new.id is distinct from old.id or new.household_id is distinct from old.household_id or new.month is distinct from old.month then
    raise exception 'mois_immuable' using errcode = '23514';
  end if;
  if old.prepared_at is not null and new.prepared_at is distinct from old.prepared_at then
    raise exception 'mois_prepare_fige' using errcode = '23514';
  end if;
  if old.prepared_at is not null and new.plan_snapshot is distinct from old.plan_snapshot
     and coalesce(current_setting('popote.budget_efface', true), '') <> 'on' then
    raise exception 'mois_prepare_fige' using errcode = '23514';
  end if;
  if old.opened_at is not null and new.opened_at is distinct from old.opened_at then
    raise exception 'mois_ouvert_fige' using errcode = '23514';
  end if;
  return new;
end $$;

-- Une ligne d'un mois préparé ne change plus que par sa réserve, son manque d'échéance et l'opération vue.
create function private.budget_garde_la_ligne() returns trigger
language plpgsql set search_path = '' as $$
begin
  if not exists (select 1 from public.budget_month m where m.id = old.month_id and m.prepared_at is not null) then
    return new;
  end if;
  if (new.month_id, new.charge_id, new.label, new.amount_cents, new.monthly_cents, new.nature, new.period, new.due_month)
     is distinct from (old.month_id, old.charge_id, old.label, old.amount_cents, old.monthly_cents, old.nature, old.period, old.due_month) then
    raise exception 'ligne_figee' using errcode = '23514';
  end if;
  return new;
end $$;

-- Un virement préparé : la part, le mois et la place ne changent jamais. Le montant et ce qui le compose ne changent que sous
-- `popote.budget_virement`, et jamais une fois le virement annoncé ou reçu. La réception et l'annonce ne s'écrivent que sous leur réglage.
create function private.budget_garde_le_virement() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_virement constant boolean := coalesce(current_setting('popote.budget_virement', true), '') = 'on';
  v_reception constant boolean := coalesce(current_setting('popote.budget_reception', true), '') = 'on';
  v_annonce constant boolean := coalesce(current_setting('popote.budget_annonce', true), '') = 'on';
begin
  if (new.id, new.household_id, new.month, new.seat_id, new.share_cents)
     is distinct from (old.id, old.household_id, old.month, old.seat_id, old.share_cents) then
    raise exception 'virement_fige' using errcode = '23514';
  end if;
  if new.carry_out_cents is distinct from old.carry_out_cents and exists (
       select 1 from public.budget_transfer t where t.household_id = old.household_id and t.seat_id = old.seat_id
          and t.month = (old.month + interval '1 month')::date) then
    raise exception 'report_deja_pris' using errcode = '23514';
  end if;
  if (new.adjustment_cents, new.topup_cents, new.advances_cents, new.carry_in_cents, new.amount_cents, new.carry_out_cents)
     is distinct from (old.adjustment_cents, old.topup_cents, old.advances_cents, old.carry_in_cents, old.amount_cents, old.carry_out_cents) then
    if not v_virement then
      raise exception 'virement_fige' using errcode = '23514';
    end if;
    if old.announced_at is not null or old.received_on is not null then
      raise exception 'virement_annonce_ou_recu' using errcode = '23514';
    end if;
  end if;
  if (new.received_cents, new.received_on) is distinct from (old.received_cents, old.received_on) and not v_reception then
    raise exception 'reception_reservee' using errcode = '23514';
  end if;
  if new.announced_at is distinct from old.announced_at and not v_annonce then
    raise exception 'annonce_reservee' using errcode = '23514';
  end if;
  if new.* is distinct from old.* then
    new.version := old.version + 1;
  end if;
  return new;
end $$;

-- Une déduction consommée par un virement ne redevient jamais disponible.
create function private.budget_garde_la_deduction() returns trigger
language plpgsql set search_path = '' as $$
begin
  if old.consumed_transfer_id is not null and new.consumed_transfer_id is null then
    raise exception 'deduction_consommee' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_transfer_deduction_garde before update on public.budget_transfer_deduction
  for each row execute function private.budget_garde_la_deduction();

create trigger budget_month_garde before insert or update on public.budget_month
  for each row execute function private.budget_garde_le_mois();
create trigger budget_month_line_garde before update on public.budget_month_line
  for each row execute function private.budget_garde_la_ligne();
create trigger budget_transfer_garde before update on public.budget_transfer
  for each row execute function private.budget_garde_le_virement();

-- Le début des virements ne recule jamais et ne bouge plus quand son mois est préparé.
create or replace function private.budget_decale_le_debut(p_foyer uuid, p_debut date) returns void
language sql set search_path = '' as $$
  update public.budget_plan p set transfers_from = greatest(coalesce(p.transfers_from, p_debut), p_debut)
   where p.household_id = p_foyer
     and not exists (select 1 from public.budget_month m
                      where m.household_id = p_foyer and m.prepared_at is not null
                        and m.month >= coalesce(p.transfers_from, p_debut)) $$;

-- Une place qui perd sa personne perd aussi son revenu dans les instantanés des mois préparés : l'historique reste lisible, le revenu non.
create function private.budget_efface_les_revenus_des_mois() returns trigger
language plpgsql set search_path = '' as $$
begin
  perform pg_catalog.set_config('popote.budget_efface', 'on', true);
  update public.budget_month m
     set plan_snapshot = jsonb_set(m.plan_snapshot, '{seats}', (
           select coalesce(jsonb_agg(case when e ->> 'seat_id' = old.id::text then jsonb_set(e, '{income_cents}', 'null'::jsonb) else e end
                                     order by rang), '[]'::jsonb)
             from jsonb_array_elements(m.plan_snapshot -> 'seats') with ordinality as t (e, rang)))
   where m.household_id = old.household_id and m.plan_snapshot is not null;
  perform pg_catalog.set_config('popote.budget_efface', '', true);
  return null;
end $$;

create trigger budget_seat_efface_les_mois after update on public.budget_seat
  for each row when (old.person_id is not null and new.person_id is null)
  execute function private.budget_efface_les_revenus_des_mois();

-- ── Les crochets des tâches suivantes ───────────────────────────────────────────────────────────────────
-- Ce que les avances rattachées au virement de cette place retirent de ce mois-là (C8).
create function private.budget_applique_les_avances(p_foyer uuid, p_place uuid, p_mois date) returns bigint
language sql stable set search_path = '' as $$
  select 0::bigint $$;

-- Ce que la décision du point ajoute au virement de cette place (« Verser plus », C9).
create function private.budget_decision_du_point(p_foyer uuid, p_place uuid, p_mois date) returns bigint
language sql stable set search_path = '' as $$
  select 0::bigint $$;

-- La clôture du mois (C4c).
create function private.budget_clot_le_mois(p_foyer uuid, p_mois date, p_now timestamptz) returns void
language sql set search_path = '' as $$
  select $$;

-- ── Le calcul d'un mois, depuis un instantané ───────────────────────────────────────────────────────────
-- Un poids par place, dans l'ordre des places ; nul si la règle manque.
create function private.budget_poids_de(p_instantane jsonb) returns bigint[]
language sql immutable set search_path = '' as $$
  select private.budget_poids(
    p_instantane ->> 'share_rule',
    array(select coalesce((s ->> 'income_cents')::bigint, 0)
            from jsonb_array_elements(p_instantane -> 'seats') with ordinality as t (s, rang) order by rang),
    array(select (s ->> 'share_bps')::bigint
            from jsonb_array_elements(p_instantane -> 'seats') with ordinality as t (s, rang) order by rang)) $$;

-- Les lignes d'un mois : une par charge à deux de l'instantané. La réserve d'une charge fixe est unique (`budget_reserve`). Ce qui manquera à
-- l'échéance d'une charge qui ne tombe pas chaque mois n'est compté que si le mois porte des virements : le montant, moins ce qui a réellement
-- été collecté sur le dernier cycle (les mensualités figées des mois préparés, et celles des mois à venir que la prévision suppose collectés
-- au même taux), moins la mensualité de ce mois-ci. Une charge collectée tout un cycle ne manque de rien.
create function private.budget_lignes_du_mois(p_foyer uuid, p_mois date, p_instantane jsonb, p_avec_virements boolean)
returns table (charge_id uuid, label text, amount_cents bigint, monthly_cents bigint, nature text, period text, due_month smallint,
               reserve_cents bigint, topup_cents bigint)
language sql stable set search_path = '' as $$
  with charges as (
    select (c ->> 'id')::uuid as charge_id, c ->> 'label' as label, (c ->> 'amount_cents')::bigint as amount_cents,
           c ->> 'nature' as nature, c ->> 'period' as period, (c ->> 'due_month')::smallint as due_month,
           case c ->> 'period' when 'quarter' then 3 when 'year' then 12 else 1 end as cycle
      from jsonb_array_elements(p_instantane -> 'charges') as c
  ), mois as (
    -- `prochain` : le premier mois dont les virements ne sont pas encore préparés ; les mois d'ici à `p_mois` sont supposés collectés.
    select extract(month from p_mois)::int as numero,
           coalesce((select (max(b.month) + interval '1 month')::date from public.budget_month b
                      where b.household_id = p_foyer and b.prepared_at is not null),
                    (select transfers_from from public.budget_plan where household_id = p_foyer), p_mois) as prochain
  ), mensuel as (
    select c.*, public.budget_mensualise(c.amount_cents, c.period) as monthly_cents, m.numero, m.prochain,
           (p_mois - ((c.cycle - 1) || ' months')::interval)::date as debut_du_cycle
      from charges c cross join mois m
  )
  select c.charge_id, c.label, c.amount_cents, c.monthly_cents, c.nature, c.period, c.due_month,
         case when c.nature = 'fixed'
              then public.budget_reserve(c.amount_cents, c.period, c.due_month::int, c.numero, false) else 0 end,
         case when p_avec_virements and c.period <> 'month' and (c.numero - c.due_month + 12) % c.cycle = 0
              then greatest(0, c.amount_cents - c.monthly_cents
                   - coalesce((select sum(l.monthly_cents) from public.budget_month_line l
                                 join public.budget_month b on b.id = l.month_id
                                where b.household_id = p_foyer and l.charge_id = c.charge_id and b.prepared_at is not null
                                  and b.month < p_mois and b.month >= c.debut_du_cycle), 0)
                   - c.monthly_cents * (select count(*) from generate_series(
                         greatest(c.prochain, c.debut_du_cycle), (p_mois - interval '1 month')::date, interval '1 month') as g))
              else 0 end
    from mensuel c $$;

-- Les virements d'un mois : la part de chaque place sur le total des lignes, le manque d'échéance réparti de même (euro supérieur), les
-- déductions décidées, la décision du point, les avances rattachées et le report du mois d'avant. Ni les dépenses du mois ni son reste
-- n'y entrent : ils ne sont connus que le 1er.
create function private.budget_virements_du_mois(p_foyer uuid, p_mois date, p_instantane jsonb, p_total bigint, p_manque bigint)
returns table (seat_id uuid, share_cents bigint, topup_cents bigint, adjustment_cents bigint, advances_cents bigint,
               carry_in_cents bigint, amount_cents bigint, carry_out_cents bigint)
language plpgsql stable set search_path = '' as $$
declare
  v_places constant uuid[] := array(select (s ->> 'seat_id')::uuid
                                      from jsonb_array_elements(p_instantane -> 'seats') with ordinality as t (s, rang) order by rang);
  v_poids constant bigint[] := private.budget_poids_de(p_instantane);
  v_parts constant bigint[] := public.budget_repartit(p_total, v_poids, 'haut');
  v_manques constant bigint[] := public.budget_repartit(p_manque, v_poids, 'haut');
  v_rang int;
  v_ajustement bigint;
  v_avances bigint;
  v_report bigint;
begin
  for v_rang in 1 .. cardinality(v_places) loop
    v_ajustement := coalesce((select sum(case d.sign when 'deduct' then -d.amount_cents else d.amount_cents end)
                                from public.budget_transfer_deduction d
                               where d.household_id = p_foyer and d.seat_id = v_places[v_rang] and d.consumed_transfer_id is null), 0)
                    + private.budget_decision_du_point(p_foyer, v_places[v_rang], p_mois);
    v_avances := private.budget_applique_les_avances(p_foyer, v_places[v_rang], p_mois);
    v_report := coalesce((select t.carry_out_cents from public.budget_transfer t
                           where t.household_id = p_foyer and t.seat_id = v_places[v_rang] and t.month < p_mois
                           order by t.month desc limit 1), 0);
    seat_id := v_places[v_rang];
    share_cents := v_parts[v_rang];
    topup_cents := v_manques[v_rang];
    adjustment_cents := v_ajustement;
    advances_cents := v_avances;
    carry_in_cents := v_report;
    select v.amount_cents, v.carry_out_cents into amount_cents, carry_out_cents
      from public.budget_virement(v_parts[v_rang], v_ajustement, v_manques[v_rang], v_avances, v_report) as v;
    return next;
  end loop;
end $$;

-- Les virements de ce mois peuvent-ils exister ? Le budget est posé et accepté, le mois est celui du début des virements ou après, il y a deux
-- places, et toute place qui a une personne a dit « D'accord ». Une place sans personne attend : son virement existe, « En attente ».
create function private.budget_peut_virer(p_foyer uuid, p_mois date) returns boolean
language sql stable set search_path = '' as $$
  select coalesce(
    (select p.state = 'posed' and p_mois >= p.transfers_from and p_mois >= p.tracking_from
            and exists (select 1 from public.budget_plan_baseline b where b.household_id = p_foyer
                          and jsonb_array_length(b.snapshot -> 'seats') = 2 and b.snapshot ->> 'share_rule' is not null
                          and not exists (select 1 from jsonb_array_elements(b.snapshot -> 'seats') as e
                                           where e ->> 'income_cents' is null))
            and (select count(*) from public.budget_seat s where s.household_id = p_foyer) = 2
            and not exists (select 1 from public.budget_seat s
                             where s.household_id = p_foyer and s.person_id is not null and s.share_accepted_at is null)
       from public.budget_plan p where p.household_id = p_foyer), false) $$;

-- Fige un mois sur la baseline : ses lignes, et avec `p_prepare` ses virements. Rejouée, elle ne change pas un mois préparé ; sur un mois
-- ouvert sans virement, elle refait ses lignes avant de le préparer.
create function private.budget_fige_le_mois(p_foyer uuid, p_mois date, p_now timestamptz, p_prepare boolean) returns uuid
language plpgsql set search_path = '' as $$
declare
  v_baseline public.budget_plan_baseline;
  v_mois public.budget_month;
  v_total bigint;
  v_manque bigint;
  v_aujourdhui constant date := (p_now at time zone 'Europe/Paris')::date;
begin
  select * into v_baseline from public.budget_plan_baseline where household_id = p_foyer;
  select * into v_mois from public.budget_month where household_id = p_foyer and month = p_mois;
  if found and (v_mois.prepared_at is not null or (v_mois.opened_at is not null and not p_prepare)) then
    return v_mois.id;
  end if;
  if not found then
    insert into public.budget_month (household_id, month) values (p_foyer, p_mois) returning * into v_mois;
  end if;
  delete from public.budget_month_line l where l.month_id = v_mois.id
     and not exists (select 1 from jsonb_array_elements(v_baseline.snapshot -> 'charges') as e where (e ->> 'id')::uuid = l.charge_id);
  insert into public.budget_month_line (month_id, charge_id, label, amount_cents, monthly_cents, nature, period, due_month, reserve_cents, topup_cents)
  select v_mois.id, l.charge_id, l.label, l.amount_cents, l.monthly_cents, l.nature, l.period, l.due_month, l.reserve_cents, l.topup_cents
    from private.budget_lignes_du_mois(p_foyer, p_mois, v_baseline.snapshot, p_prepare) as l
  on conflict (month_id, charge_id) do update
    set label = excluded.label, amount_cents = excluded.amount_cents, monthly_cents = excluded.monthly_cents, nature = excluded.nature,
        period = excluded.period, due_month = excluded.due_month, reserve_cents = excluded.reserve_cents, topup_cents = excluded.topup_cents;
  if not p_prepare then
    return v_mois.id;
  end if;
  select coalesce(sum(monthly_cents), 0), coalesce(sum(topup_cents), 0) into v_total, v_manque
    from public.budget_month_line where month_id = v_mois.id;
  insert into public.budget_transfer (household_id, month, seat_id, share_cents, adjustment_cents, topup_cents, advances_cents,
                                       carry_in_cents, amount_cents, carry_out_cents, received_on)
  select p_foyer, p_mois, t.seat_id, t.share_cents, t.adjustment_cents, t.topup_cents, t.advances_cents, t.carry_in_cents,
         t.amount_cents, t.carry_out_cents, case when t.amount_cents = 0 then v_aujourdhui end
    from private.budget_virements_du_mois(p_foyer, p_mois, v_baseline.snapshot, v_total, v_manque) as t;
  update public.budget_transfer_deduction d set consumed_transfer_id = t.id
    from public.budget_transfer t
   where t.household_id = p_foyer and t.month = p_mois and d.household_id = p_foyer and d.seat_id = t.seat_id
     and d.consumed_transfer_id is null;
  update public.budget_month set prepared_at = p_now, plan_snapshot = v_baseline.snapshot where id = v_mois.id;
  return v_mois.id;
end $$;

-- ── La préparation du 29 ────────────────────────────────────────────────────────────────────────────────
-- Prépare les virements de `p_mois` : rend l'identifiant du mois, ou nul quand ils ne peuvent pas encore l'être (le 29 du mois d'avant n'est pas
-- atteint, le budget n'est pas posé, accepté ou commencé). Idempotente.
create function private.budget_prepare_les_virements(p_foyer uuid, p_mois date, p_now timestamptz) returns uuid
language plpgsql set search_path = '' as $$
begin
  if p_mois is null or p_mois <> date_trunc('month', p_mois)::date then
    return null;
  end if;
  perform public.verrou_du_foyer(p_foyer);
  if not private.budget_peut_virer(p_foyer, p_mois) then
    return null;
  end if;
  if (p_now at time zone 'Europe/Paris')::date < public.budget_jour_de_preparation((p_mois - interval '1 month')::date) then
    return null;
  end if;
  return private.budget_fige_le_mois(p_foyer, p_mois, p_now, true);
end $$;

-- Le premier mois : à l'accord de l'autre (ou à la pose), si le 29 est passé, le mois du début des virements se prépare tout de suite.
create function private.budget_prepare_si_du(p_foyer uuid, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
declare
  v_debut constant date := (select transfers_from from public.budget_plan where household_id = p_foyer);
begin
  if v_debut is not null then
    perform private.budget_prepare_les_virements(p_foyer, v_debut, p_now);
  end if;
end $$;

-- Une erreur de préparation ne doit jamais annuler l'accord qui l'a déclenchée : le calendrier ou l'ouverture du mois réessaie. Une baseline
-- sans revenu (après un départ) ne prépare rien et ne prend pas le verrou.
create function private.budget_apres_la_baseline() returns trigger
language plpgsql set search_path = '' as $$
begin
  if exists (select 1 from jsonb_array_elements(new.snapshot -> 'seats') as e where e ->> 'income_cents' is null) then
    return null;
  end if;
  begin
    perform private.budget_prepare_si_du(new.household_id, public.maintenant());
  exception when others then
    raise warning 'budget : la préparation après l''accord a échoué (%).', sqlerrm;
  end;
  return null;
end $$;

create trigger budget_plan_baseline_prepare after insert or update on public.budget_plan_baseline
  for each row execute function private.budget_apres_la_baseline();

-- ── L'ouverture du 1er ──────────────────────────────────────────────────────────────────────────────────
-- Ouvre un mois (I5) : rend son identifiant, ou nul s'il n'est pas à ouvrir (budget non posé, avant le début du suivi, mois futur). Prépare
-- les virements si le calendrier les a manqués, sinon ne fait que figer les lignes ; pose `opened_at` ; clôt le mois d'avant. Idempotente.
create function private.budget_ouvre_le_mois(p_foyer uuid, p_mois date, p_now timestamptz default null) returns uuid
language plpgsql set search_path = '' as $$
declare
  v_now constant timestamptz := coalesce(p_now, public.maintenant());
  v_courant constant date := date_trunc('month', v_now at time zone 'Europe/Paris')::date;
  v_plan public.budget_plan;
  v_id uuid;
begin
  if p_mois is null or p_mois <> date_trunc('month', p_mois)::date or p_mois > v_courant then
    return null;
  end if;
  perform public.verrou_du_foyer(p_foyer);
  select * into v_plan from public.budget_plan where household_id = p_foyer;
  if not found or v_plan.state <> 'posed' or p_mois < v_plan.tracking_from
     or not exists (select 1 from public.budget_plan_baseline where household_id = p_foyer) then
    return null;
  end if;
  v_id := private.budget_prepare_les_virements(p_foyer, p_mois, v_now);
  if v_id is null then
    v_id := private.budget_fige_le_mois(p_foyer, p_mois, v_now, false);
  end if;
  update public.budget_month set opened_at = coalesce(opened_at, v_now) where id = v_id;
  perform private.budget_clot_le_mois(p_foyer, (p_mois - interval '1 month')::date, v_now);
  return v_id;
end $$;

-- ── Le calendrier ───────────────────────────────────────────────────────────────────────────────────────
-- Chaque heure, pg_cron l'appelle. Pour chaque budget posé : à partir de 0 h de Paris le jour de préparation, le mois suivant est préparé ;
-- le mois courant est ouvert s'il ne l'est pas. Tout est idempotent et se rattrape : une heure manquée est reprise à la suivante. Un foyer en
-- échec n'arrête pas les autres ; ses échecs sont comptés et dits. Rend le nombre de mois préparés, ouverts et d'échecs.
create function private.budget_tourne_le_calendrier(p_now timestamptz default null) returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_now constant timestamptz := coalesce(p_now, public.maintenant());
  v_paris constant timestamp := v_now at time zone 'Europe/Paris';
  v_mois constant date := date_trunc('month', v_paris)::date;
  v_suivant constant date := (v_mois + interval '1 month')::date;
  v_foyer uuid;
  v_prepares int := 0;
  v_ouverts int := 0;
  v_echecs int := 0;
begin
  for v_foyer in select household_id from public.budget_plan where state = 'posed' order by household_id loop
    begin
      if not exists (select 1 from public.budget_month where household_id = v_foyer and month = v_suivant and prepared_at is not null)
         and private.budget_prepare_les_virements(v_foyer, v_suivant, v_now) is not null then
        v_prepares := v_prepares + 1;
      end if;
      if not exists (select 1 from public.budget_month where household_id = v_foyer and month = v_mois and opened_at is not null)
         and private.budget_ouvre_le_mois(v_foyer, v_mois, v_now) is not null then
        v_ouverts := v_ouverts + 1;
      end if;
    exception when others then
      v_echecs := v_echecs + 1;
      raise warning 'budget : le calendrier a échoué pour le foyer % (% : %).', v_foyer, sqlstate, sqlerrm;
    end;
  end loop;
  return jsonb_build_object('prepared', v_prepares, 'opened', v_ouverts, 'failed', v_echecs);
end $$;

do $migration$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('budget-calendrier', '0 * * * *', 'select private.budget_tourne_le_calendrier()')$q$;
    exception when others then
      raise warning 'LE CALENDRIER DU BUDGET N''EST PAS PLANIFIÉ : % (job « budget-calendrier »).', sqlerrm;
    end;
  else
    raise warning 'LE CALENDRIER DU BUDGET N''EST PAS PLANIFIÉ : pg_cron est absent. Active-le, puis : '
      'select cron.schedule(''budget-calendrier'', ''0 * * * *'', ''select private.budget_tourne_le_calendrier()'').';
  end if;
end $migration$;

-- ── Les lectures publiques ──────────────────────────────────────────────────────────────────────────────
-- La prévision d'un mois pour un instantané donné : les virements que `p_instantane` donnerait pour `p_mois`, sans rien écrire. La baseline en
-- donne la prévision ordinaire ; un plan changé et pas encore accepté, celle d'une proposition.
create function private.budget_prevision(p_foyer uuid, p_mois date, p_instantane jsonb) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_lignes record;
begin
  select coalesce(sum(monthly_cents), 0)::bigint as total, coalesce(sum(topup_cents), 0)::bigint as manque into v_lignes
    from private.budget_lignes_du_mois(p_foyer, p_mois, p_instantane, true);
  return coalesce((select jsonb_agg(jsonb_build_object(
             'seat_id', t.seat_id, 'share_cents', t.share_cents, 'topup_cents', t.topup_cents, 'adjustment_cents', t.adjustment_cents,
             'advances_cents', t.advances_cents, 'carry_in_cents', t.carry_in_cents, 'amount_cents', t.amount_cents,
             'carry_out_cents', t.carry_out_cents))
            from private.budget_virements_du_mois(p_foyer, p_mois, p_instantane, v_lignes.total, v_lignes.manque) as t), '[]'::jsonb);
end $$;

-- Les virements d'un mois pour le foyer de l'appelant : ceux qui sont préparés (`forecast: false`), sinon la prévision tirée de la baseline,
-- recalculée à chaque changement du budget accepté, des avances rattachées ou de la décision du point (`forecast: true`).
create function public.budget_virements_prevus(p_month date) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_baseline public.budget_plan_baseline;
  v_virements jsonb;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found or v_plan.state <> 'posed' then
    return jsonb_build_object('status', 'budget_non_pose');
  end if;
  if p_month is null or p_month <> date_trunc('month', p_month)::date then
    return jsonb_build_object('status', 'mois_invalide');
  end if;
  select * into v_baseline from public.budget_plan_baseline where household_id = v_foyer;
  if p_month < v_plan.transfers_from or p_month < v_plan.tracking_from
     or jsonb_array_length(v_baseline.snapshot -> 'seats') <> 2
     or exists (select 1 from jsonb_array_elements(v_baseline.snapshot -> 'seats') as e where e ->> 'income_cents' is null) then
    return jsonb_build_object('status', 'ok', 'month', p_month, 'forecast', false, 'transfers', '[]'::jsonb,
                              'transfers_from', v_plan.transfers_from);
  end if;
  if exists (select 1 from public.budget_month where household_id = v_foyer and month = p_month and prepared_at is not null) then
    select coalesce(jsonb_agg(jsonb_build_object(
             'seat_id', t.seat_id, 'share_cents', t.share_cents, 'topup_cents', t.topup_cents, 'adjustment_cents', t.adjustment_cents,
             'advances_cents', t.advances_cents, 'carry_in_cents', t.carry_in_cents, 'amount_cents', t.amount_cents,
             'carry_out_cents', t.carry_out_cents) order by s.slot), '[]'::jsonb)
      into v_virements
      from public.budget_transfer t join public.budget_seat s on s.id = t.seat_id
     where t.household_id = v_foyer and t.month = p_month;
    return jsonb_build_object('status', 'ok', 'month', p_month, 'forecast', false, 'transfers', v_virements,
                              'transfers_from', v_plan.transfers_from);
  end if;
  return jsonb_build_object('status', 'ok', 'month', p_month, 'forecast', true,
                            'transfers', private.budget_prevision(v_foyer, p_month, v_baseline.snapshot),
                            'transfers_from', v_plan.transfers_from);
end $$;

-- Le prochain virement d'une place (D24) : le premier, à partir de `p_from_month`, qui n'est ni annoncé ni reçu ; une prévision (pas encore
-- préparé) si le mois n'a pas de virement. Rien pour une place d'un autre foyer ou avant le début des virements.
create function public.budget_prochain_virement(p_seat uuid, p_from_month date)
returns table (month date, transfer_id uuid, prepared boolean)
language plpgsql stable security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_debut date;
  v_mois date;
  v_virement public.budget_transfer;
begin
  if auth.uid() is null or v_foyer is null or p_from_month is null
     or not exists (select 1 from public.budget_seat where id = p_seat and household_id = v_foyer) then
    return;
  end if;
  select transfers_from into v_debut from public.budget_plan where household_id = v_foyer and state = 'posed';
  if v_debut is null then
    return;
  end if;
  v_mois := greatest(date_trunc('month', p_from_month)::date, v_debut);
  for i in 0 .. 59 loop
    select * into v_virement from public.budget_transfer where household_id = v_foyer and seat_id = p_seat and public.budget_transfer.month = v_mois;
    if not found then
      month := v_mois;
      transfer_id := null;
      prepared := false;
      return next;
      return;
    end if;
    if v_virement.announced_at is null and v_virement.received_on is null then
      month := v_mois;
      transfer_id := v_virement.id;
      prepared := true;
      return next;
      return;
    end if;
    v_mois := (v_mois + interval '1 month')::date;
  end loop;
end $$;

-- ── L'export de la personne connaît les mois et les virements ───────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_months\', (select coalesce(jsonb_agg(to_jsonb(m)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_month m, hh where m.household_id = hh.id),\n'
    || E'    \'budget_month_lines\', (select coalesce(jsonb_agg(to_jsonb(l)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_month_line l join public.budget_month m on m.id = l.month_id, hh\n'
    || E'                            where m.household_id = hh.id),\n'
    || E'    \'budget_transfers\', (select coalesce(jsonb_agg(to_jsonb(t)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_transfer t, hh where t.household_id = hh.id),\n'
    || E'    \'budget_transfer_deductions\', (select coalesce(jsonb_agg(to_jsonb(d)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_transfer_deduction d, hh where d.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_months%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_months%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

revoke all on function private.budget_autorise(text, boolean), private.budget_garde_le_mois(), private.budget_garde_la_ligne(),
  private.budget_garde_la_deduction(),
  private.budget_garde_le_virement(), private.budget_applique_les_avances(uuid, uuid, date),
  private.budget_decision_du_point(uuid, uuid, date), private.budget_clot_le_mois(uuid, date, timestamptz),
  private.budget_poids_de(jsonb), private.budget_lignes_du_mois(uuid, date, jsonb, boolean),
  private.budget_virements_du_mois(uuid, date, jsonb, bigint, bigint), private.budget_peut_virer(uuid, date),
  private.budget_fige_le_mois(uuid, date, timestamptz, boolean), private.budget_prepare_les_virements(uuid, date, timestamptz),
  private.budget_prepare_si_du(uuid, timestamptz), private.budget_prevision(uuid, date, jsonb), private.budget_apres_la_baseline(), private.budget_efface_les_revenus_des_mois(),
  private.budget_ouvre_le_mois(uuid, date, timestamptz), private.budget_tourne_le_calendrier(timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_virements_prevus(date), public.budget_prochain_virement(uuid, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_virements_prevus(date), public.budget_prochain_virement(uuid, date) to authenticated;
