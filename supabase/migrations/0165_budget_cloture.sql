-- ═══════════════════════════════════════════════════════════════════════════
-- 0165 · LA CLÔTURE DU MOIS ET LE COUSSIN (voie Cœur C4c ; spec Budget § 4 « Le coussin », « Le mois » ; décisions D23, D36)
--
-- Le mois se clôt le dernier jour à minuit, heure de Paris, avec ou sans banque. `private.budget_clot_le_mois` écrit `closed_at` et fait entrer
-- au coussin ce que le mois laisse sans destination : l'écart d'arrondi (les parts arrondies à l'euro supérieur moins les lignes du mois) et le
-- virement versé en trop. Elle ne touche à aucun virement. `budget_month.closed_at` ne s'écrit qu'une fois.
--
-- Le coussin est un REGISTRE au centime (`budget_cushion`) : `rounding`, `leftover` (le reste qu'on y laisse, C16), `overpayment`, `drawn` (négatif :
-- on y prend, C9). Il n'a qu'un sens par type, il ne se réécrit jamais et sa somme ne devient jamais négative. Un mois n'a au plus qu'une ligne
-- d'arrondi et une de trop-versé : clore deux fois n'écrit rien de plus.
--
-- DROITS : `select` à `authenticated` ; la fonction de clôture, à personne.
-- COMPATIBLE avec l'appli en ligne : une colonne nulle, une table et une fonction remplacée.
-- RETOUR ARRIÈRE : `drop table public.budget_cushion`, `alter table public.budget_month drop column closed_at`, puis `create or replace` de
-- `private.budget_clot_le_mois(uuid, date, timestamptz)`, `private.budget_garde_le_mois()`, `private.budget_garde_la_ligne()`,
-- `private.budget_garde_le_virement()` et `private.budget_prepare_les_virements(uuid, date, timestamptz)` (0163) et de `public.export_my_data()` (0163).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.budget_month add column closed_at timestamptz;

create table public.budget_cushion (
  id           uuid primary key default gen_random_uuid(),
  household_id uuid not null references public.household (id) on delete cascade,
  month        date not null check (month = date_trunc('month', month)::date),
  kind         text not null check (kind in ('rounding', 'leftover', 'overpayment', 'drawn')),
  delta_cents  bigint not null check (delta_cents <> 0),
  created_at   timestamptz not null default now(),
  -- Clé d'idempotence des écritures rejouables (reste laissé, coussin tiré) : la même clé n'écrit qu'une fois.
  ref          uuid,
  -- On y prend (`drawn`, négatif) ou on y met (les autres, positifs).
  constraint budget_cushion_sens check ((kind = 'drawn') = (delta_cents < 0))
);
create unique index budget_cushion_par_mois on public.budget_cushion (household_id, month, kind)
  where kind in ('rounding', 'overpayment');
create unique index budget_cushion_par_ref on public.budget_cushion (household_id, kind, ref) where ref is not null;
create index budget_cushion_foyer_idx on public.budget_cushion (household_id, month);

alter table public.budget_cushion enable row level security;
alter table public.budget_cushion force row level security;
create policy budget_cushion_lecture on public.budget_cushion for select to authenticated
  using (household_id = (select public.current_household()));
revoke all on table public.budget_cushion from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_cushion to authenticated;

-- Le registre ne se réécrit pas, ne porte que des mois connus (l'arrondi et le trop-versé seulement ceux qui sont clos), et sa somme ne devient
-- jamais négative : l'insertion prend le verrou du foyer, que ses appelants tiennent déjà.
create function private.budget_garde_le_coussin() returns trigger
language plpgsql set search_path = '' as $$
begin
  if tg_op = 'UPDATE' then
    raise exception 'coussin_registre' using errcode = '23514';
  end if;
  perform public.verrou_du_foyer(new.household_id);
  if not exists (select 1 from public.budget_month m where m.household_id = new.household_id and m.month = new.month) then
    raise exception 'coussin_sans_mois' using errcode = '23514';
  end if;
  if new.kind in ('rounding', 'overpayment') and not exists (
       select 1 from public.budget_month m
        where m.household_id = new.household_id and m.month = new.month and m.closed_at is not null) then
    raise exception 'coussin_mois_non_clos' using errcode = '23514';
  end if;
  if coalesce((select sum(c.delta_cents) from public.budget_cushion c where c.household_id = new.household_id), 0)
     + new.delta_cents < 0 then
    raise exception 'coussin_insuffisant' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_cushion_garde before insert or update on public.budget_cushion
  for each row execute function private.budget_garde_le_coussin();

-- La garde du mois (0163) apprend `closed_at` : il ne s'écrit qu'une fois.
create or replace function private.budget_garde_le_mois() returns trigger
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
  if (old.prepared_at is not null or old.closed_at is not null) and new.prepared_at is distinct from old.prepared_at then
    raise exception 'mois_prepare_fige' using errcode = '23514';
  end if;
  if old.prepared_at is not null and new.plan_snapshot is distinct from old.plan_snapshot
     and coalesce(current_setting('popote.budget_efface', true), '') <> 'on' then
    raise exception 'mois_prepare_fige' using errcode = '23514';
  end if;
  if old.opened_at is not null and new.opened_at is distinct from old.opened_at then
    raise exception 'mois_ouvert_fige' using errcode = '23514';
  end if;
  if old.closed_at is not null and new.closed_at is distinct from old.closed_at then
    raise exception 'mois_clos_fige' using errcode = '23514';
  end if;
  return new;
end $$;

-- Les lignes d'un mois préparé ne changent plus que par leur réserve et l'opération vue : la clôture en recalcule l'arrondi.
create or replace function private.budget_garde_la_ligne() returns trigger
language plpgsql set search_path = '' as $$
begin
  if not exists (select 1 from public.budget_month m where m.id = old.month_id and m.prepared_at is not null) then
    return new;
  end if;
  if (new.month_id, new.charge_id, new.label, new.amount_cents, new.monthly_cents, new.nature, new.period, new.due_month, new.topup_cents)
     is distinct from (old.month_id, old.charge_id, old.label, old.amount_cents, old.monthly_cents, old.nature, old.period, old.due_month, old.topup_cents) then
    raise exception 'ligne_figee' using errcode = '23514';
  end if;
  return new;
end $$;

-- Un virement d'un mois clos ne change plus de montant, et ce qui est reçu ne change plus ce que le coussin a pris au trop-versé.
create or replace function private.budget_garde_le_virement() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_virement constant boolean := coalesce(current_setting('popote.budget_virement', true), '') = 'on';
  v_reception constant boolean := coalesce(current_setting('popote.budget_reception', true), '') = 'on';
  v_annonce constant boolean := coalesce(current_setting('popote.budget_annonce', true), '') = 'on';
  v_clos constant boolean := exists (select 1 from public.budget_month m
                                      where m.household_id = old.household_id and m.month = old.month and m.closed_at is not null);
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
    if v_clos then
      raise exception 'mois_clos_fige' using errcode = '23514';
    end if;
    if not v_virement then
      raise exception 'virement_fige' using errcode = '23514';
    end if;
    if old.announced_at is not null or old.received_on is not null then
      raise exception 'virement_annonce_ou_recu' using errcode = '23514';
    end if;
  end if;
  if (new.received_cents, new.received_on) is distinct from (old.received_cents, old.received_on) then
    if not v_reception then
      raise exception 'reception_reservee' using errcode = '23514';
    end if;
    if v_clos and greatest(new.received_cents - new.amount_cents, 0) is distinct from greatest(old.received_cents - old.amount_cents, 0) then
      raise exception 'mois_clos_fige' using errcode = '23514';
    end if;
  end if;
  if new.announced_at is distinct from old.announced_at and not v_annonce then
    raise exception 'annonce_reservee' using errcode = '23514';
  end if;
  if new.* is distinct from old.* then
    new.version := old.version + 1;
  end if;
  return new;
end $$;

-- Un mois clos ne se prépare plus.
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
  return private.budget_fige_le_mois(p_foyer, p_mois, p_now, true);
end $$;

-- Clôt les mois : `closed_at`, puis le coussin. Elle clôt `p_mois` et tout mois plus ancien resté ouvert (un calendrier raté, un budget mis en
-- pause). Idempotente ; elle ne clôt pas un mois qui n'est pas fini (heure de Paris) ni un mois sans ligne, et ne touche à aucun virement.
-- Appelée par l'ouverture du mois suivant et, plus tard, par le point.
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

-- ── L'export de la personne connaît le coussin ──────────────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_cushions\', (select coalesce(jsonb_agg(to_jsonb(c)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_cushion c, hh where c.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_cushions%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_cushions%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

revoke all on function private.budget_garde_le_coussin(), private.budget_garde_le_mois(),
  private.budget_clot_le_mois(uuid, date, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
