-- ═══════════════════════════════════════════════════════════════════════════
-- 0212 · DÉPENSES EN LIQUIDE ET AVANCES (voie Cœur C8a, migration C-M6 ; spec Budget § 9 ; décisions D24, D25, D28, D43)
--
-- Une personne a payé pour le foyer de sa poche : une dépense en liquide (une ligne de poste) ou une avance (jusqu'à dix lignes de
-- charges à deux). Le bloc dit par Popote porte son identifiant : c'est la clé de l'avance, un rejeu ne note rien de plus. L'avance
-- compte dans le mois de sa date (`private.budget_mois_compte`, D25) : un poste y est dépensé, une charge fixe y est « passée ».
--
-- L'argent (D24) : une avance confirmée « à déduire » se retire du prochain virement de la place qui l'a payée, le premier qui n'est ni
-- annoncé ni reçu (même en partie) à partir du mois courant. Avant le 29, ce virement n'existe pas encore : l'avance s'y rattache et la
-- préparation la compte (`private.budget_applique_les_avances`). Un virement déjà préparé est recalculé
-- (`private.budget_recalcule_un_virement`, seule écriture d'un montant par une avance) ; s'il ne peut plus l'être sans changer un report
-- déjà pris par le mois d'après, l'avance se retire du virement suivant. Annuler, ou « Me rembourser plutôt », rend l'argent au même
-- virement s'il peut encore changer, sinon au prochain virement préparé (une déduction `add`, consommée par la préparation). Une avance
-- dite pour l'autre attend sa confirmation : rien ne bouge pour lui avant. Une avance répétée est recopiée à la préparation de chaque mois.
--
-- Pas deux fois (D28) : une charge fixe déjà passée sur le joint ce mois-ci (validée ou proposée) n'est pas notée (`deja_passee`) ; une
-- charge fixe déjà avancée ce mois-ci non plus (`deja_avancee`). Le double paiement constaté après coup (l'opération arrive après
-- l'avance) vient avec C8b, qui écrit `double_payment` et `budget_operation.conflict_advance_line_id`.
--
-- Crochets remplis : `private.budget_applique_les_avances` (0163), `private.budget_etat_avances` (0169). Redéfinis à signature égale :
-- `private.budget_prepare_les_virements` (0165, qui recopie les avances répétées avant de figer), `private.budget_etat_operations` (0210,
-- les lignes de poste des avances du mois entrent dans la dépense du poste), `public.budget_prochain_virement` (0163, qui délègue à
-- `private.budget_prochain_virement_de` : une seule définition, et un virement reçu en partie n'est plus le prochain).
--
-- DROITS : les deux tables en `select` à `authenticated` (lecture du foyer par RLS), aucune écriture directe ; les six fonctions publiques à
-- `authenticated` seul ; `private.*` à personne.
-- COMPATIBLE avec l'appli en ligne : deux tables et une colonne nulle neuves, des fonctions neuves ; les crochets et fonctions redéfinis
-- gardent leur signature et leur forme de réponse ; `public.export_my_data()` gagne deux clés.
-- RETOUR ARRIÈRE : `drop function` des fonctions créées ci-dessous ; `alter table public.budget_operation drop constraint
-- budget_operation_conflit` ; `alter table public.budget_transfer_deduction drop constraint budget_transfer_deduction_source, drop column
-- advance_id` ; `drop table public.budget_advance_line, public.budget_advance` ; `create or replace` de
-- `private.budget_applique_les_avances` et `public.budget_prochain_virement` (0163), `private.budget_prepare_les_virements` (0165),
-- `private.budget_etat_avances` (0169), `private.budget_etat_operations` (0210) et de `public.export_my_data()` (sans les deux clés).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Les tables ──────────────────────────────────────────────────────────────────────────────────────────
create table public.budget_advance (
  -- L'identifiant du bloc récapitulé : un rejeu retrouve l'avance.
  id             uuid primary key,
  household_id   uuid not null references public.household (id) on delete cascade,
  payer_seat_id  uuid not null,
  incurred_on    date not null,
  -- Le mois où l'avance compte (D25) : celui de sa date, ou le premier mois ouvert si son point est validé.
  counted_month  date not null check (counted_month = date_trunc('month', counted_month)::date),
  mode           text not null check (mode in ('deduct', 'reimburse')),
  -- Le virement dont l'avance se retire ; provisoire tant qu'elle attend sa confirmation.
  deduct_month   date check (deduct_month = date_trunc('month', deduct_month)::date),
  recurring      boolean not null default false,
  state          text not null check (state in ('pending_confirmation', 'confirmed', 'cancelled')),
  origin         text not null default 'said' check (origin in ('said', 'personal_account')),
  double_payment boolean not null default false,
  created_by     uuid references public.user_profile (id) on delete set null,
  -- La première avance de la série ; nulle pour elle.
  repeat_of      uuid references public.budget_advance (id) on delete set null,
  total_cents    bigint not null check (total_cents > 0),
  version        int not null default 1 check (version >= 1),
  created_at     timestamptz not null default now(),
  cancelled_at   timestamptz,
  constraint budget_advance_annulee check ((state = 'cancelled') = (cancelled_at is not null)),
  constraint budget_advance_deduite check ((mode = 'deduct') = (deduct_month is not null)),
  constraint budget_advance_place foreign key (payer_seat_id, household_id)
    references public.budget_seat (id, household_id) on delete cascade
);
-- Une série n'a qu'une avance par mois : la recopie ne double jamais.
create unique index budget_advance_serie_idx on public.budget_advance ((coalesce(repeat_of, id)), counted_month);
create index budget_advance_mois_idx on public.budget_advance (household_id, counted_month);
create index budget_advance_virement_idx on public.budget_advance (household_id, payer_seat_id, deduct_month)
  where state = 'confirmed';

-- Le libellé est gardé : une charge retirée plus tard ne fait pas perdre le nom de ce qui a été payé.
create table public.budget_advance_line (
  id           uuid primary key default gen_random_uuid(),
  advance_id   uuid not null references public.budget_advance (id) on delete cascade,
  position     smallint not null check (position between 1 and 10),
  kind         text not null check (kind in ('post', 'fixed')),
  charge_id    uuid references public.budget_charge (id) on delete set null,
  label        text not null check (char_length(label) <= 80),
  amount_cents bigint not null check (amount_cents > 0),
  constraint budget_advance_line_rang unique (advance_id, position)
);
create index budget_advance_line_charge_idx on public.budget_advance_line (charge_id);

alter table public.budget_operation
  add constraint budget_operation_conflit foreign key (conflict_advance_line_id)
    references public.budget_advance_line (id) on delete set null;

-- Ce qu'une avance annulée rend au prochain virement, quand celui dont elle se retirait ne peut plus changer.
alter table public.budget_transfer_deduction
  add column advance_id uuid references public.budget_advance (id) on delete set null,
  add constraint budget_transfer_deduction_source check (leftover_id is null or advance_id is null);

alter table public.budget_advance enable row level security;
alter table public.budget_advance force row level security;
alter table public.budget_advance_line enable row level security;
alter table public.budget_advance_line force row level security;

create policy budget_advance_lecture on public.budget_advance for select to authenticated
  using (household_id = (select public.current_household()));
create policy budget_advance_line_lecture on public.budget_advance_line for select to authenticated
  using (exists (select 1 from public.budget_advance a
                  where a.id = budget_advance_line.advance_id and a.household_id = (select public.current_household())));

revoke all on table public.budget_advance, public.budget_advance_line
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_advance, public.budget_advance_line to authenticated;

-- ── Le prochain virement (D24) : une seule définition ───────────────────────────────────────────────────
-- Le premier virement de la place, à partir de `p_depuis`, qui n'est ni annoncé ni reçu, même en partie ; une prévision (pas encore
-- préparé) si le mois n'a pas de virement. Rien pour une place d'un autre foyer, sans budget posé ou avant le début des virements.
create function private.budget_prochain_virement_de(p_foyer uuid, p_place uuid, p_depuis date)
returns table (month date, transfer_id uuid, prepared boolean)
language plpgsql stable set search_path = '' as $$
declare
  v_debut date;
  v_mois date;
  v_virement public.budget_transfer;
begin
  if p_depuis is null or not exists (select 1 from public.budget_seat s where s.id = p_place and s.household_id = p_foyer) then
    return;
  end if;
  select p.transfers_from into v_debut from public.budget_plan p where p.household_id = p_foyer and p.state = 'posed';
  if v_debut is null then
    return;
  end if;
  v_mois := greatest(date_trunc('month', p_depuis)::date, v_debut);
  for i in 0 .. 59 loop
    select * into v_virement from public.budget_transfer t where t.household_id = p_foyer and t.seat_id = p_place and t.month = v_mois;
    if not found then
      return query select v_mois, null::uuid, false;
      return;
    end if;
    if v_virement.announced_at is null and v_virement.received_on is null and v_virement.received_cents = 0 then
      return query select v_mois, v_virement.id, true;
      return;
    end if;
    v_mois := (v_mois + interval '1 month')::date;
  end loop;
end $$;

create or replace function public.budget_prochain_virement(p_seat uuid, p_from_month date)
returns table (month date, transfer_id uuid, prepared boolean)
language sql stable security definer set search_path = '' as $$
  select v.month, v.transfer_id, v.prepared
    from private.budget_prochain_virement_de(public.current_household(), p_seat, p_from_month) as v
   where auth.uid() is not null $$;

-- ── L'argent ────────────────────────────────────────────────────────────────────────────────────────────
-- Ce que les avances confirmées à déduire, rattachées au virement de ce mois, en retirent.
create or replace function private.budget_applique_les_avances(p_foyer uuid, p_place uuid, p_mois date) returns bigint
language sql stable set search_path = '' as $$
  select coalesce(sum(a.total_cents), 0)::bigint from public.budget_advance a
   where a.household_id = p_foyer and a.payer_seat_id = p_place and a.deduct_month = p_mois
     and a.state = 'confirmed' and a.mode = 'deduct' $$;

-- Recalcule le virement préparé de la place pour ce mois avec ses avances : `ok` (fait, rien à faire, ou pas encore préparé : la
-- préparation les comptera), `virement_parti` (annoncé ou reçu, même en partie), `mois_clos`, ou `report_deja_pris` (le report changerait
-- alors que le virement du mois d'après l'a déjà repris). Sans `ok`, rien n'est écrit.
create function private.budget_recalcule_un_virement(p_foyer uuid, p_place uuid, p_mois date) returns text
language plpgsql set search_path = '' as $$
declare
  v_virement public.budget_transfer;
  v_avances bigint;
  v_montant bigint;
  v_report bigint;
begin
  select * into v_virement from public.budget_transfer t
   where t.household_id = p_foyer and t.seat_id = p_place and t.month = p_mois for update;
  if not found then
    return 'ok';
  end if;
  v_avances := private.budget_applique_les_avances(p_foyer, p_place, p_mois);
  if v_avances = v_virement.advances_cents then
    return 'ok';
  end if;
  if v_virement.announced_at is not null or v_virement.received_on is not null or v_virement.received_cents > 0 then
    return 'virement_parti';
  end if;
  if exists (select 1 from public.budget_month m where m.household_id = p_foyer and m.month = p_mois and m.closed_at is not null) then
    return 'mois_clos';
  end if;
  select v.amount_cents, v.carry_out_cents into v_montant, v_report
    from public.budget_virement(v_virement.share_cents, v_virement.adjustment_cents, v_virement.topup_cents, v_avances,
                                v_virement.carry_in_cents) as v;
  if v_report <> v_virement.carry_out_cents and exists (
       select 1 from public.budget_transfer t
        where t.household_id = p_foyer and t.seat_id = p_place and t.month = (p_mois + interval '1 month')::date) then
    return 'report_deja_pris';
  end if;
  perform private.budget_autorise('virement', true);
  update public.budget_transfer set advances_cents = v_avances, amount_cents = v_montant, carry_out_cents = v_report
   where id = v_virement.id;
  perform private.budget_autorise('virement', false);
  return 'ok';
end $$;

-- Rattache une avance confirmée à déduire, encore retirée d'aucun virement, au prochain virement de sa place à partir du mois courant (un
-- mois passé ne se change plus), et le recalcule ; un virement qui ne peut plus changer la passe au suivant.
create function private.budget_rattache_l_avance(p_avance uuid, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
declare
  v_avance public.budget_advance;
  v_mois date;
begin
  select * into v_avance from public.budget_advance where id = p_avance;
  v_mois := greatest(v_avance.counted_month, date_trunc('month', p_now at time zone 'Europe/Paris')::date);
  for i in 1 .. 24 loop
    select v.month into v_mois from private.budget_prochain_virement_de(v_avance.household_id, v_avance.payer_seat_id, v_mois) as v;
    if v_mois is null then
      raise exception 'avance_sans_virement' using errcode = 'P0001';
    end if;
    update public.budget_advance set deduct_month = v_mois where id = p_avance;
    if private.budget_recalcule_un_virement(v_avance.household_id, v_avance.payer_seat_id, v_mois) = 'ok' then
      return;
    end if;
    v_mois := (v_mois + interval '1 month')::date;
  end loop;
  raise exception 'avance_sans_virement' using errcode = 'P0001';
end $$;

-- Rend ce que l'avance (telle qu'elle était, confirmée à déduire) retirait : son virement est recalculé ; s'il ne peut plus changer, la
-- somme s'ajoute au prochain virement préparé de la place. À appeler une fois l'avance annulée ou passée en remboursement.
create function private.budget_rend_l_avance(p_avance public.budget_advance) returns void
language plpgsql set search_path = '' as $$
begin
  if private.budget_recalcule_un_virement(p_avance.household_id, p_avance.payer_seat_id, p_avance.deduct_month) <> 'ok' then
    insert into public.budget_transfer_deduction (household_id, seat_id, amount_cents, sign, advance_id)
    values (p_avance.household_id, p_avance.payer_seat_id, p_avance.total_cents, 'add', p_avance.id);
  end if;
end $$;

-- ── Les lignes d'un bloc ────────────────────────────────────────────────────────────────────────────────
-- Un à dix objets `{kind, charge_id, amount_cents}` : `post` ou `fixed`, une charge chacun (jamais deux fois la même), de 1 centime à
-- 99 999 €. Chaque test est séparé : un texte qui n'est pas un nombre n'est jamais converti.
create function private.budget_lignes_valides(p_lignes jsonb) returns boolean
language plpgsql immutable set search_path = '' as $$
declare
  v_ligne jsonb;
begin
  if jsonb_typeof(p_lignes) is distinct from 'array' then
    return false;
  end if;
  if jsonb_array_length(p_lignes) not between 1 and 10 then
    return false;
  end if;
  for v_ligne in select e from jsonb_array_elements(p_lignes) as e loop
    if jsonb_typeof(v_ligne) is distinct from 'object' then
      return false;
    end if;
    if coalesce(v_ligne ->> 'kind', '') not in ('post', 'fixed') or jsonb_typeof(v_ligne -> 'charge_id') is distinct from 'string'
       or jsonb_typeof(v_ligne -> 'amount_cents') is distinct from 'number' then
      return false;
    end if;
    if (v_ligne ->> 'charge_id') !~* '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' or (v_ligne ->> 'amount_cents') !~ '^[1-9][0-9]{0,6}$' then
      return false;
    end if;
    if (v_ligne ->> 'amount_cents')::bigint > 9999900 then
      return false;
    end if;
  end loop;
  return (select count(distinct (e ->> 'charge_id')::uuid) from jsonb_array_elements(p_lignes) as e) = jsonb_array_length(p_lignes);
end $$;

-- Les lignes d'un bloc valide, numérotées dans l'ordre dit.
create function private.budget_lignes_d_avance(p_lignes jsonb)
returns table (rang smallint, kind text, charge_id uuid, amount_cents bigint)
language sql immutable set search_path = '' as $$
  select e.rang::smallint, e.ligne ->> 'kind', (e.ligne ->> 'charge_id')::uuid, (e.ligne ->> 'amount_cents')::bigint
    from jsonb_array_elements(p_lignes) with ordinality as e (ligne, rang) $$;

create function private.budget_avance_en_json(p_avance public.budget_advance) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('status', 'ok', 'id', p_avance.id, 'state', p_avance.state, 'mode', p_avance.mode,
                            'recurring', p_avance.recurring, 'counted_month', p_avance.counted_month,
                            'deduct_month', p_avance.deduct_month, 'total_cents', p_avance.total_cents, 'version', p_avance.version) $$;

-- ── Les avances répétées ────────────────────────────────────────────────────────────────────────────────
-- Recopie dans `p_mois` chaque série qui se répète et n'a encore rien pour ce mois ni après : la dernière avance confirmée d'avant, avec
-- les seules lignes dont la charge est encore à deux et de même nature (sans ligne, rien). La place doit avoir encore sa personne.
create function private.budget_repete_les_avances(p_foyer uuid, p_mois date, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
declare
  v_source public.budget_advance;
  v_copie uuid;
  v_total bigint;
begin
  for v_source in
    select distinct on (coalesce(a.repeat_of, a.id)) a.*
      from public.budget_advance a join public.budget_seat s on s.id = a.payer_seat_id
     where a.household_id = p_foyer and a.recurring and a.state = 'confirmed' and a.counted_month < p_mois and s.person_id is not null
       and not exists (select 1 from public.budget_advance b
                        where b.household_id = p_foyer and coalesce(b.repeat_of, b.id) = coalesce(a.repeat_of, a.id)
                          and b.counted_month >= p_mois)
     order by coalesce(a.repeat_of, a.id), a.counted_month desc
  loop
    select coalesce(sum(l.amount_cents), 0) into v_total
      from public.budget_advance_line l join public.budget_charge c on c.id = l.charge_id
     where l.advance_id = v_source.id and c.household_id = p_foyer and c.scope = 'shared' and c.nature = l.kind;
    continue when v_total = 0;
    v_copie := gen_random_uuid();
    insert into public.budget_advance (id, household_id, payer_seat_id, incurred_on, counted_month, mode, deduct_month, recurring, state,
                                       origin, created_by, repeat_of, total_cents)
    values (v_copie, p_foyer, v_source.payer_seat_id, p_mois, p_mois, v_source.mode, case when v_source.mode = 'deduct' then p_mois end,
            true, 'confirmed', v_source.origin, v_source.created_by, coalesce(v_source.repeat_of, v_source.id), v_total);
    insert into public.budget_advance_line (advance_id, position, kind, charge_id, label, amount_cents)
    select v_copie, l.position, l.kind, l.charge_id, c.label, l.amount_cents
      from public.budget_advance_line l join public.budget_charge c on c.id = l.charge_id
     where l.advance_id = v_source.id and c.household_id = p_foyer and c.scope = 'shared' and c.nature = l.kind;
    if v_source.mode = 'deduct' then
      perform private.budget_rattache_l_avance(v_copie, p_now);
    end if;
  end loop;
end $$;

-- La préparation recopie les avances répétées avant de figer : la copie du mois entre dans son virement.
create or replace function private.budget_prepare_les_virements(p_foyer uuid, p_mois date, p_now timestamptz) returns uuid
language plpgsql set search_path = '' as $$
begin
  if p_mois is null or p_mois <> date_trunc('month', p_mois)::date then
    return null;
  end if;
  perform public.verrou_du_foyer(p_foyer);
  if not private.budget_peut_virer(p_foyer, p_mois)
     or exists (select 1 from public.budget_month where household_id = p_foyer and month = p_mois and closed_at is not null) then
    return null;
  end if;
  if (p_now at time zone 'Europe/Paris')::date < public.budget_jour_de_preparation((p_mois - interval '1 month')::date) then
    return null;
  end if;
  perform private.budget_repete_les_avances(p_foyer, p_mois, p_now);
  return private.budget_fige_le_mois(p_foyer, p_mois, p_now, true);
end $$;

-- ── Noter ───────────────────────────────────────────────────────────────────────────────────────────────
-- Note le bloc `p_id` : ce que la place `p_seat` a payé le `p_incurred_on`. Dit par la personne de la place, l'avance est confirmée (et
-- retirée de son prochain virement si `deduct`) ; dite par l'autre, elle attend sa confirmation et rien ne bouge. Un rejeu rend l'avance
-- notée. Refus : `parametre_invalide`, `introuvable`, `budget_non_pose`, `place_sans_personne`, `date_invalide` (future, ou avant le
-- suivi), `charge_invalide` (pas une charge à deux du foyer de cette nature), `deja_passee` (`line`, `op_date`), `deja_avancee` (`line`).
create function public.budget_note_une_avance(p_id uuid, p_seat uuid, p_incurred_on date, p_lines jsonb, p_mode text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_aujourdhui constant date := (v_now at time zone 'Europe/Paris')::date;
  v_avance public.budget_advance;
  v_place public.budget_seat;
  v_plan public.budget_plan;
  v_mois date;
  v_rang smallint;
  v_le date;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or p_seat is null or p_incurred_on is null or p_mode is null or p_mode not in ('deduct', 'reimburse')
     or not private.budget_lignes_valides(p_lines) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_avance from public.budget_advance where id = p_id;
  if found then
    return case when v_avance.household_id = v_foyer then private.budget_avance_en_json(v_avance)
                else jsonb_build_object('status', 'introuvable') end;
  end if;
  select * into v_place from public.budget_seat where id = p_seat and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found or v_plan.state <> 'posed' or v_plan.transfers_from is null then
    return jsonb_build_object('status', 'budget_non_pose');
  end if;
  if v_place.person_id is null then
    return jsonb_build_object('status', 'place_sans_personne');
  end if;
  if p_incurred_on > v_aujourdhui or p_incurred_on < v_plan.tracking_from then
    return jsonb_build_object('status', 'date_invalide');
  end if;
  if exists (select 1 from private.budget_lignes_d_avance(p_lines) as x
              where not exists (select 1 from public.budget_charge c
                                 where c.id = x.charge_id and c.household_id = v_foyer and c.scope = 'shared' and c.nature = x.kind)) then
    return jsonb_build_object('status', 'charge_invalide');
  end if;
  v_mois := private.budget_mois_compte(v_foyer, p_incurred_on);
  select x.rang, o.op_date into v_rang, v_le
    from private.budget_lignes_d_avance(p_lines) as x join private.budget_ops_du_foyer(v_foyer) as o on o.charge_id = x.charge_id
   where x.kind = 'fixed' and o.label_kind = 'fixed' and o.state in ('validated', 'proposed') and o.counted_month = v_mois
   order by x.rang, o.op_date limit 1;
  if found then
    return jsonb_build_object('status', 'deja_passee', 'line', v_rang, 'op_date', v_le);
  end if;
  select x.rang into v_rang
    from private.budget_lignes_d_avance(p_lines) as x
   where x.kind = 'fixed' and exists (
           select 1 from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
            where a.household_id = v_foyer and a.state <> 'cancelled' and a.counted_month = v_mois and l.kind = 'fixed'
              and l.charge_id = x.charge_id)
   order by x.rang limit 1;
  if found then
    return jsonb_build_object('status', 'deja_avancee', 'line', v_rang);
  end if;
  insert into public.budget_advance (id, household_id, payer_seat_id, incurred_on, counted_month, mode, deduct_month, state, created_by,
                                     total_cents)
  select p_id, v_foyer, p_seat, p_incurred_on, v_mois, p_mode,
         case when p_mode = 'deduct' then (select v.month from private.budget_prochain_virement_de(
                                                                v_foyer, p_seat, greatest(v_mois, date_trunc('month', v_aujourdhui)::date)) as v) end,
         case when v_place.person_id = v_moi then 'confirmed' else 'pending_confirmation' end, v_moi,
         (select sum(x.amount_cents) from private.budget_lignes_d_avance(p_lines) as x);
  insert into public.budget_advance_line (advance_id, position, kind, charge_id, label, amount_cents)
  select p_id, x.rang, x.kind, x.charge_id, c.label, x.amount_cents
    from private.budget_lignes_d_avance(p_lines) as x join public.budget_charge c on c.id = x.charge_id;
  if v_place.person_id = v_moi and p_mode = 'deduct' then
    perform private.budget_rattache_l_avance(p_id, v_now);
  end if;
  select * into v_avance from public.budget_advance where id = p_id;
  return private.budget_avance_en_json(v_avance);
end $$;

-- Une dépense en liquide : une avance à une ligne de poste, à déduire.
create function public.budget_note_une_depense(p_id uuid, p_seat uuid, p_incurred_on date, p_charge_id uuid, p_amount_cents bigint)
returns jsonb
language sql security definer set search_path = '' as $$
  select public.budget_note_une_avance(p_id, p_seat, p_incurred_on,
                                       jsonb_build_array(jsonb_build_object('kind', 'post', 'charge_id', p_charge_id,
                                                                            'amount_cents', p_amount_cents)), 'deduct') $$;

-- ── Confirmer, annuler, régler, se faire rembourser ─────────────────────────────────────────────────────
-- « C'est ça » : seule la personne de la place qui a payé confirme. L'avance compte alors dans le mois où elle tombe aujourd'hui (D25)
-- et, à déduire, se retire de son prochain virement. Rejouée, elle ne fait rien de plus et le dit (`replayed`).
create function public.budget_confirme_une_avance(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_avance public.budget_advance;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_avance from public.budget_advance where id = p_id and household_id = v_foyer for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if not exists (select 1 from public.budget_seat s where s.id = v_avance.payer_seat_id and s.person_id = v_moi) then
    return jsonb_build_object('status', 'reserve_au_payeur');
  end if;
  if v_avance.state = 'cancelled' then
    return jsonb_build_object('status', 'annulee');
  end if;
  if v_avance.state = 'confirmed' then
    return private.budget_avance_en_json(v_avance) || jsonb_build_object('replayed', true);
  end if;
  if v_avance.mode = 'deduct' and not exists (select 1 from public.budget_plan p
                                                where p.household_id = v_foyer and p.state = 'posed' and p.transfers_from is not null) then
    return jsonb_build_object('status', 'budget_non_pose');
  end if;
  update public.budget_advance
     set state = 'confirmed', counted_month = private.budget_mois_compte(v_foyer, incurred_on), version = version + 1
   where id = p_id;
  if v_avance.mode = 'deduct' then
    perform private.budget_rattache_l_avance(p_id, v_now);
  end if;
  select * into v_avance from public.budget_advance where id = p_id;
  return private.budget_avance_en_json(v_avance);
end $$;

-- Annule une avance : la personne de la place qui a payé, ou celle qui l'a dite, tant que le point de son mois n'est pas validé. Ce
-- qu'elle retirait est rendu. Rejouée, elle ne fait rien de plus et le dit (`replayed`).
create function public.budget_annule_une_avance(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_avance public.budget_advance;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_avance from public.budget_advance where id = p_id and household_id = v_foyer for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_avance.created_by is distinct from v_moi
     and not exists (select 1 from public.budget_seat s where s.id = v_avance.payer_seat_id and s.person_id = v_moi) then
    return jsonb_build_object('status', 'reserve_au_payeur');
  end if;
  if v_avance.state = 'cancelled' then
    return private.budget_avance_en_json(v_avance) || jsonb_build_object('replayed', true);
  end if;
  if private.budget_point_valide(v_foyer, v_avance.counted_month) then
    return jsonb_build_object('status', 'mois_valide');
  end if;
  update public.budget_advance set state = 'cancelled', cancelled_at = public.maintenant(), version = version + 1 where id = p_id;
  if v_avance.state = 'confirmed' and v_avance.mode = 'deduct' then
    perform private.budget_rend_l_avance(v_avance);
  end if;
  select * into v_avance from public.budget_advance where id = p_id;
  return private.budget_avance_en_json(v_avance);
end $$;

-- « Me rembourser plutôt » : une avance confirmée à déduire ne se retire plus du virement (le joint la rembourse) ; seule la personne de
-- la place qui a payé le dit, tant que le point de son mois n'est pas validé. Ce qu'elle retirait est rendu.
create function public.budget_rembourse_une_avance(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_avance public.budget_advance;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_avance from public.budget_advance where id = p_id and household_id = v_foyer for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if not exists (select 1 from public.budget_seat s where s.id = v_avance.payer_seat_id and s.person_id = v_moi) then
    return jsonb_build_object('status', 'reserve_au_payeur');
  end if;
  if v_avance.state = 'cancelled' then
    return jsonb_build_object('status', 'annulee');
  end if;
  if v_avance.state = 'pending_confirmation' then
    return jsonb_build_object('status', 'a_confirmer');
  end if;
  if v_avance.mode = 'reimburse' then
    return private.budget_avance_en_json(v_avance) || jsonb_build_object('replayed', true);
  end if;
  if private.budget_point_valide(v_foyer, v_avance.counted_month) then
    return jsonb_build_object('status', 'mois_valide');
  end if;
  update public.budget_advance set mode = 'reimburse', deduct_month = null, version = version + 1 where id = p_id;
  perform private.budget_rend_l_avance(v_avance);
  select * into v_avance from public.budget_advance where id = p_id;
  return private.budget_avance_en_json(v_avance);
end $$;

-- « Je le refais chaque mois ? » : toute la série se répète, ou s'arrête. Seule la personne de la place qui a payé règle une avance
-- confirmée, à sa version. Dit après la préparation d'un mois, la copie de ce mois est faite tout de suite (mois courant et suivant).
create function public.budget_regle_une_avance(p_id uuid, p_recurring boolean, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_avance public.budget_advance;
  v_mois date;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or p_recurring is null or p_version is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_avance from public.budget_advance where id = p_id and household_id = v_foyer for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if not exists (select 1 from public.budget_seat s where s.id = v_avance.payer_seat_id and s.person_id = v_moi) then
    return jsonb_build_object('status', 'reserve_au_payeur');
  end if;
  if v_avance.state = 'cancelled' then
    return jsonb_build_object('status', 'annulee');
  end if;
  if v_avance.state = 'pending_confirmation' then
    return jsonb_build_object('status', 'a_confirmer');
  end if;
  if v_avance.recurring = p_recurring then
    return private.budget_avance_en_json(v_avance);
  end if;
  if v_avance.version <> p_version then
    return jsonb_build_object('status', 'version_perimee');
  end if;
  if p_recurring and not exists (select 1 from public.budget_plan p
                                  where p.household_id = v_foyer and p.state = 'posed' and p.transfers_from is not null) then
    return jsonb_build_object('status', 'budget_non_pose');
  end if;
  update public.budget_advance set recurring = p_recurring, version = version + 1
   where household_id = v_foyer and coalesce(repeat_of, id) = coalesce(v_avance.repeat_of, v_avance.id) and recurring <> p_recurring;
  if p_recurring then
    for v_mois in select m.month from public.budget_month m
                   where m.household_id = v_foyer and m.prepared_at is not null and m.closed_at is null and m.month > v_avance.counted_month
                     and m.month >= date_trunc('month', v_now at time zone 'Europe/Paris')::date
                   order by m.month loop
      perform private.budget_repete_les_avances(v_foyer, v_mois, v_now);
    end loop;
  end if;
  select * into v_avance from public.budget_advance where id = p_id;
  return private.budget_avance_en_json(v_avance);
end $$;

-- ── L'état du mois (0169, 0210) ─────────────────────────────────────────────────────────────────────────
-- Une carte par place qui a avancé ce mois-ci (confirmé) : ce qu'elle a avancé, et le virement dont c'est retiré (préparé, sinon prévu) ;
-- les avances dites pour la personne, à confirmer ; les charges fixes avancées du mois (passées, réserve 0). Les doubles paiements
-- viennent avec C8b.
create or replace function private.budget_etat_avances(p_foyer uuid, p_personne uuid, p_mois date) returns jsonb
language sql stable set search_path = '' as $$
  with base as (select b.snapshot from public.budget_plan_baseline b where b.household_id = p_foyer),
  cartes as (
    select a.payer_seat_id as seat_id, s.person_id, s.slot, sum(a.total_cents)::bigint as total,
           max(a.deduct_month) as deduct_month
      from public.budget_advance a join public.budget_seat s on s.id = a.payer_seat_id
     where a.household_id = p_foyer and a.counted_month = p_mois and a.state = 'confirmed'
     group by a.payer_seat_id, s.person_id, s.slot)
  select jsonb_build_object(
    'advances', coalesce((
      select jsonb_agg(jsonb_build_object(
               'person', jsonb_build_object('first_name', private.budget_prenom_de_place(c.seat_id),
                                            'is_me', c.person_id is not distinct from p_personne),
               'advanced', private.budget_montant(c.total),
               'next_month', to_char(c.deduct_month, 'YYYY-MM'),
               'next_transfer', private.budget_montant(coalesce(
                  (select t.amount_cents from public.budget_transfer t
                    where t.household_id = p_foyer and t.seat_id = c.seat_id and t.month = c.deduct_month),
                  (select (f ->> 'amount_cents')::bigint
                     from base, jsonb_array_elements(private.budget_prevision(p_foyer, c.deduct_month, base.snapshot)) as f
                    where c.deduct_month is not null and (f ->> 'seat_id')::uuid = c.seat_id))))
             order by c.person_id is not distinct from p_personne desc, c.slot)
        from cartes c), '[]'::jsonb),
    'to_confirm', coalesce((
      select jsonb_agg(jsonb_build_object(
               'id', a.id, 'version', a.version, 'incurred_on', a.incurred_on, 'mode', a.mode,
               'said_by', jsonb_build_object('first_name', (select u.display_name from public.user_profile u where u.id = a.created_by),
                                             'is_me', a.created_by is not distinct from p_personne),
               'total', private.budget_montant(a.total_cents),
               'lines', (select jsonb_agg(jsonb_build_object('kind', l.kind, 'charge_id', l.charge_id, 'label', l.label,
                                                             'amount', private.budget_montant(l.amount_cents)) order by l.position)
                           from public.budget_advance_line l where l.advance_id = a.id))
             order by a.created_at, a.id)
        from public.budget_advance a join public.budget_seat s on s.id = a.payer_seat_id
       where a.household_id = p_foyer and a.state = 'pending_confirmation' and s.person_id = p_personne), '[]'::jsonb),
    'double_payments', '[]'::jsonb,
    'advanced_charge_ids', coalesce((
      select jsonb_agg(distinct l.charge_id)
        from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
       where a.household_id = p_foyer and a.counted_month = p_mois and a.state = 'confirmed' and l.kind = 'fixed'
         and l.charge_id is not null), '[]'::jsonb)) $$;

-- La dépense de chaque poste : les opérations validées du joint et les lignes de poste des avances confirmées du mois.
create or replace function private.budget_etat_operations(p_foyer uuid, p_personne uuid, p_mois date) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
    'household', (select count(*) from private.budget_ops_du_foyer(p_foyer) o where o.state in ('proposed', 'to_tell')),
    'personal_mine', 0,
    'pending_at_bank', coalesce((
      select r.pending_count from public.budget_bank_read r join public.budget_bank_connection c on c.id = r.connection_id
       where c.household_id = p_foyer and c.account_use = 'joint' and c.state in ('reading', 'connected', 'unreachable')
         and r.outcome in ('ok', 'partial')
       order by r.finished_at desc limit 1), 0),
    'spent_by_post', coalesce((
      select jsonb_object_agg(d.charge_id::text, d.depense)
        from (select x.charge_id, sum(x.centimes)::bigint as depense
                from (select o.charge_id, -o.amount_cents as centimes from private.budget_ops_du_foyer(p_foyer) o
                       where o.state = 'validated' and o.label_kind = 'post' and o.counted_month = p_mois and o.charge_id is not null
                      union all
                      select l.charge_id, l.amount_cents
                        from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
                       where a.household_id = p_foyer and a.state = 'confirmed' and a.counted_month = p_mois and l.kind = 'post'
                         and l.charge_id is not null) x
               group by x.charge_id) d), '{}'::jsonb),
    'validated_fixed_ids', coalesce((
      select jsonb_agg(distinct o.charge_id) from private.budget_ops_du_foyer(p_foyer) o
       where o.state = 'validated' and o.label_kind = 'fixed' and o.counted_month = p_mois and o.charge_id is not null), '[]'::jsonb),
    'expenses_noted_cents', 0) $$;

-- ── L'export de la personne connaît les avances ─────────────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_advances\', (select coalesce(jsonb_agg(to_jsonb(a)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_advance a, hh where a.household_id = hh.id),\n'
    || E'    \'budget_advance_lines\', (select coalesce(jsonb_agg(to_jsonb(l)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id, hh\n'
    || E'                            where a.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_advances%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_advances%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_prochain_virement_de(uuid, uuid, date),
  private.budget_applique_les_avances(uuid, uuid, date),
  private.budget_recalcule_un_virement(uuid, uuid, date),
  private.budget_rattache_l_avance(uuid, timestamptz),
  private.budget_rend_l_avance(public.budget_advance),
  private.budget_lignes_valides(jsonb),
  private.budget_lignes_d_avance(jsonb),
  private.budget_avance_en_json(public.budget_advance),
  private.budget_repete_les_avances(uuid, date, timestamptz),
  private.budget_prepare_les_virements(uuid, date, timestamptz),
  private.budget_etat_avances(uuid, uuid, date),
  private.budget_etat_operations(uuid, uuid, date),
  public.budget_prochain_virement(uuid, date),
  public.budget_note_une_avance(uuid, uuid, date, jsonb, text),
  public.budget_note_une_depense(uuid, uuid, date, uuid, bigint),
  public.budget_confirme_une_avance(uuid),
  public.budget_annule_une_avance(uuid),
  public.budget_rembourse_une_avance(uuid),
  public.budget_regle_une_avance(uuid, boolean, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function
  public.budget_prochain_virement(uuid, date),
  public.budget_note_une_avance(uuid, uuid, date, jsonb, text),
  public.budget_note_une_depense(uuid, uuid, date, uuid, bigint),
  public.budget_confirme_une_avance(uuid),
  public.budget_annule_une_avance(uuid),
  public.budget_rembourse_une_avance(uuid),
  public.budget_regle_une_avance(uuid, boolean, integer)
  to authenticated;
