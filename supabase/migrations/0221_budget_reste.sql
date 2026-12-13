-- ═══════════════════════════════════════════════════════════════════════════
-- 0221 · LE RESTE DU MOIS : LA QUESTION NAÎT (voie Cœur C16a, migration C-M8 ; spec Budget § 10 ; B1, B11 ; D45)
--
-- Le reste d'un mois bouclé naît quand son point est validé (`public.budget_valide_le_point`), pas à son ouverture : les chiffres se
-- corrigent jusque-là, comme le manque. Il est mis de côté sur le joint jusqu'à la réponse. Réparti selon la règle du mois bouclé, chaque
-- part à l'euro inférieur (l'écart irait au coussin) : si personne ne reçoit au moins 1 €, il va au coussin sans question ; sinon il devient
-- la question du foyer (`budget_leftover`, une seule ouverte). Un second point validé avant la réponse s'ajoute à la même question (les
-- mois s'accumulent, les parts se recalculent sur la règle du dernier mois) et retire la proposition ouverte : on répond sur le total.
-- Répondre, la règle « toujours » et ce que chaque choix devient viennent avec C16b.
--
-- `GET /me/budget` lit le reste (`private.budget_etat_du_reste`) : ce qui est à décider est mis de côté, et le point reste dû, raison
-- `leftover`, tant que la question est ouverte (`private.budget_etat_du_point`). `public.budget_reste_courant` rend la question ouverte
-- avec les parts, l'écart au coussin, le mois où « Le déduire » vaudrait, et la règle du foyer.
--
-- Crochets : `private.budget_ouvre_le_reste` (0214) change de signature (le reste validé, plus le seul mois) ; `private.budget_ouvre_le_point`
-- ne l'appelle plus. Remplis : `private.budget_etat_du_reste` (0169). Redéfinis à signature égale : `private.budget_etat_du_point` (0214),
-- `public.budget_valide_le_point` (0215). `budget_transfer_deduction.leftover_id` (0163) gagne sa clé étrangère.
--
-- DROITS : `budget_leftover` en `select` à `authenticated` (lecture du foyer par RLS), aucune écriture directe ;
-- `public.budget_reste_courant` à `authenticated` seul ; `private.*` à personne.
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves ; les fonctions redéfinies gardent leur signature et leurs réponses,
-- le point peut rester dû pour la raison `leftover` (déjà prévue par B1) ; `public.export_my_data()` gagne une clé.
-- RETOUR ARRIÈRE : `alter table public.budget_transfer_deduction drop constraint budget_transfer_deduction_reste` ;
-- `drop function public.budget_reste_courant(), private.budget_reste_en_json(public.budget_leftover, uuid),
-- private.budget_parts_du_reste_du_mois(public.budget_month, bigint), private.budget_ouvre_le_reste(uuid, date, bigint, timestamptz)` ;
-- `drop table public.budget_leftover` (et sa garde `private.budget_garde_le_reste()`) ; recréer `private.budget_ouvre_le_reste(uuid, date,
-- timestamptz)` vide et `create or replace` de `private.budget_ouvre_le_point`, `private.budget_etat_du_point` (0214),
-- `public.budget_valide_le_point` (0215), `private.budget_etat_du_reste` (0169) et de `public.export_my_data()` (sans `budget_leftovers`).
-- Les restes déjà versés au coussin y restent : irréversibles, ils se corrigent en avant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── La table ────────────────────────────────────────────────────────────────────────────────────────────
-- Un reste par question : à décider, proposé, décidé (l'argent attend d'être pris ou déduit) ou appliqué. Seule une question ouverte grandit.
create table public.budget_leftover (
  id              uuid primary key default gen_random_uuid(),
  household_id    uuid not null references public.household (id) on delete cascade,
  -- Les mois bouclés dont le reste s'est accumulé, dans l'ordre.
  months          date[] not null check (cardinality(months) >= 1 and array_ndims(months) = 1),
  amount_cents    bigint not null check (amount_cents > 0),
  status          text not null default 'to_decide' check (status in ('to_decide', 'proposed', 'decided', 'applied')),
  choice          text check (choice in ('take', 'cushion', 'deduct')),
  proposal_id     uuid references public.budget_proposal (id) on delete set null,
  accepted_at     timestamptz,
  effective_month date,
  created_at      timestamptz not null default now(),
  version         integer not null default 1 check (version >= 1),
  constraint budget_leftover_du_foyer unique (id, household_id),
  constraint budget_leftover_choix check ((choice is not null) = (status in ('decided', 'applied')))
);
create unique index budget_leftover_ouvert on public.budget_leftover (household_id) where status in ('to_decide', 'proposed');
create index budget_leftover_foyer_idx on public.budget_leftover (household_id, created_at desc);
create index budget_leftover_proposition_idx on public.budget_leftover (proposal_id) where proposal_id is not null;

alter table public.budget_leftover enable row level security;
alter table public.budget_leftover force row level security;
create policy budget_leftover_lecture on public.budget_leftover for select to authenticated
  using (household_id = (select public.current_household()));
revoke all on table public.budget_leftover from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_leftover to authenticated;

-- Le montant et les mois ne bougent que sur une question rendue à décider ; une décision ne se rouvre pas ; un reste appliqué est figé.
create function private.budget_garde_le_reste() returns trigger
language plpgsql set search_path = '' as $$
begin
  if (new.id, new.household_id, new.created_at) is distinct from (old.id, old.household_id, old.created_at)
     or old.status = 'applied' and new.* is distinct from old.*
     or old.status = 'decided' and new.status not in ('decided', 'applied')
     or (new.amount_cents, new.months) is distinct from (old.amount_cents, old.months) and new.status <> 'to_decide' then
    raise exception 'reste_fige' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_leftover_garde before update on public.budget_leftover
  for each row execute function private.budget_garde_le_reste();

alter table public.budget_transfer_deduction
  add constraint budget_transfer_deduction_reste foreign key (leftover_id, household_id)
    references public.budget_leftover (id, household_id) on delete cascade;
create index budget_transfer_deduction_reste_idx on public.budget_transfer_deduction (leftover_id) where leftover_id is not null;

-- ── Les parts ───────────────────────────────────────────────────────────────────────────────────────────
-- Le reste réparti selon la règle du mois, chaque part à l'euro inférieur. Nul au-delà de ce que `budget_repartit` sait répartir (un million
-- d'euros) : la question se pose alors sans parts, tout l'écart au coussin.
create function private.budget_parts_du_reste_du_mois(p_mois public.budget_month, p_reste bigint) returns bigint[]
language sql stable set search_path = '' as $$
  select case when p_reste <= 100000000
              then (select r.parts from public.budget_parts_du_reste(p_reste, private.budget_poids_de(p_mois.plan_snapshot), 'bas') as r) end $$;

-- Le reste tel que le foyer le lit (B1, B11) : les parts calculées sur la règle du dernier mois accumulé.
create function private.budget_reste_en_json(p_reste public.budget_leftover, p_ma_place uuid) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_mois public.budget_month;
  v_parts bigint[];
  v_auteur uuid;
begin
  select * into v_mois from public.budget_month
   where household_id = p_reste.household_id and month = p_reste.months[cardinality(p_reste.months)];
  v_parts := private.budget_parts_du_reste_du_mois(v_mois, p_reste.amount_cents);
  select author_seat_id into v_auteur from public.budget_proposal where id = p_reste.proposal_id;
  return jsonb_build_object(
    'id', p_reste.id, 'version', p_reste.version, 'state', p_reste.status,
    'months', (select jsonb_agg(to_char(m, 'YYYY-MM') order by rang) from unnest(p_reste.months) with ordinality as t (m, rang)),
    'amount', private.budget_montant(p_reste.amount_cents),
    'shares', coalesce((select jsonb_agg(jsonb_build_object('seat_id', s.place, 'slot', s.rang_de_place, 'amount', private.budget_montant(v_parts[s.rang]),
                                                           'person', jsonb_build_object('first_name', private.budget_prenom_de_place(s.place),
                                                                                        'is_me', s.place is not distinct from p_ma_place))
                                         order by s.rang)
                          from (select (e ->> 'seat_id')::uuid as place, (e ->> 'slot')::int as rang_de_place, rang
                                  from jsonb_array_elements(v_mois.plan_snapshot -> 'seats') with ordinality as t (e, rang)) s
                         where v_parts is not null), '[]'::jsonb),
    'to_cushion', private.budget_montant(p_reste.amount_cents - coalesce((select sum(p) from unnest(v_parts) as p), 0)::bigint),
    'deduct_month', to_char(private.budget_mois_d_effet(p_reste.household_id), 'YYYY-MM'),
    'choice', p_reste.choice,
    'proposer', case when v_auteur is not null then
                  jsonb_build_object('first_name', private.budget_prenom_de_place(v_auteur), 'is_me', v_auteur = p_ma_place) end,
    'proposal_id', p_reste.proposal_id,
    'effective_month', to_char(p_reste.effective_month, 'YYYY-MM'));
end $$;

-- ── La question naît à la validation ────────────────────────────────────────────────────────────────────
drop function private.budget_ouvre_le_reste(uuid, date, timestamptz);

-- Le reste validé de `p_month` (D45), sous le verrou du foyer que l'appelant tient : ajouté à la question ouverte (dont la proposition est
-- retirée), sinon au coussin si personne n'en reçoit 1 €, sinon une question neuve.
create function private.budget_ouvre_le_reste(p_household uuid, p_month date, p_leftover_cents bigint, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
declare
  v_ouvert public.budget_leftover;
  v_mois public.budget_month;
  v_parts bigint[];
  v_id uuid;
begin
  if p_leftover_cents is null or p_leftover_cents <= 0 then
    return;
  end if;
  select * into v_ouvert from public.budget_leftover where household_id = p_household and status in ('to_decide', 'proposed');
  if found then
    update public.budget_proposal set state = 'withdrawn', answered_at = p_now where id = v_ouvert.proposal_id and state = 'open';
    update public.budget_leftover
       set amount_cents = v_ouvert.amount_cents + p_leftover_cents, months = v_ouvert.months || p_month, status = 'to_decide',
           proposal_id = null, version = v_ouvert.version + 1
     where id = v_ouvert.id;
    return;
  end if;
  select * into v_mois from public.budget_month where household_id = p_household and month = p_month;
  v_parts := private.budget_parts_du_reste_du_mois(v_mois, p_leftover_cents);
  if v_parts is not null and not public.budget_a_une_question(v_parts) then
    insert into public.budget_leftover (household_id, months, amount_cents, status, choice, created_at)
      values (p_household, array[p_month], p_leftover_cents, 'applied', 'cushion', p_now)
      returning id into v_id;
    insert into public.budget_cushion (household_id, month, kind, delta_cents, ref) values (p_household, p_month, 'leftover', p_leftover_cents, v_id);
  else
    insert into public.budget_leftover (household_id, months, amount_cents, created_at) values (p_household, array[p_month], p_leftover_cents, p_now);
  end if;
end $$;

-- Comme 0214, sans le reste : il attend la validation.
create or replace function private.budget_ouvre_le_point(p_household uuid, p_month date, p_now timestamptz) returns boolean
language plpgsql set search_path = '' as $$
declare
  v_id uuid;
begin
  perform public.verrou_du_foyer(p_household);
  perform private.budget_clot_le_mois(p_household, p_month, p_now);
  insert into public.budget_review (household_id, month, opened_at) values (p_household, p_month, p_now)
    on conflict (household_id, month) do nothing
    returning id into v_id;
  return v_id is not null;
end $$;

-- Comme 0215, et le reste du point validé devient la question (une fois : une validation rejouée ne compte rien).
create or replace function public.budget_valide_le_point(p_month date, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_point jsonb;
  v_place uuid;
  v_revue public.budget_review;
  v_manque bigint;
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
    insert into public.budget_cushion (household_id, month, kind, delta_cents, ref) values (v_foyer, p_month, 'drawn', -v_manque, v_revue.id);
  end if;
  perform private.budget_ouvre_le_reste(v_foyer, p_month, (v_point -> 'leftover' ->> 'amount_cents')::bigint, v_now);
  select * into v_joint from private.budget_le_joint(v_foyer, v_now);
  update public.budget_review
     set validated_at = v_now, validated_by_seat_id = v_place, figures_read_at = case when v_joint.branche then v_joint.lu_le end,
         version = v_revue.version + 1
   where id = v_revue.id;
  return jsonb_build_object('status', 'ok', 'replayed', false);
end $$;

-- ── Ce que le foyer en lit ──────────────────────────────────────────────────────────────────────────────
-- Comme 0214, et une question du reste ouverte garde le point dû (raison `leftover`) : son premier mois, combien de mois elle porte, et la
-- date des chiffres de son dernier point.
create or replace function private.budget_etat_du_point(p_foyer uuid, p_mois date, p_now timestamptz) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_du constant date := private.budget_point_du(p_foyer, p_now);
  v_premier date;
  v_nombre int;
  v_joint record;
  v_revue public.budget_review;
  v_reste public.budget_leftover;
begin
  if v_du is not null then
    select min(m.month), count(*) into v_premier, v_nombre
      from public.budget_month m join public.budget_plan p on p.household_id = m.household_id
     where m.household_id = p_foyer and m.month between p.transfers_from and v_du
       and not private.budget_point_valide(p_foyer, m.month);
    if v_nombre > 0 then
      select * into v_joint from private.budget_le_joint(p_foyer, p_now);
      return jsonb_build_object('state', 'due', 'month', v_premier, 'months', v_nombre, 'defaulted', false, 'reason', 'review',
                                'figures_read_at', case when v_joint.branche then v_joint.lu_le end);
    end if;
  end if;
  select * into v_reste from public.budget_leftover where household_id = p_foyer and status in ('to_decide', 'proposed');
  if found then
    return jsonb_build_object('state', 'due', 'month', v_reste.months[1], 'months', cardinality(v_reste.months), 'defaulted', false,
                              'reason', 'leftover',
                              'figures_read_at', (select r.figures_read_at from public.budget_review r
                                                   where r.household_id = p_foyer and r.month = v_reste.months[cardinality(v_reste.months)]));
  end if;
  if v_du is not null then
    select * into v_revue from public.budget_review where household_id = p_foyer and month = v_du;
    if v_revue.validated_at is not null then
      return jsonb_build_object('state', 'done', 'month', v_du, 'months', 0, 'defaulted', false, 'reason', 'review',
                                'figures_read_at', v_revue.figures_read_at);
    end if;
  end if;
  return jsonb_build_object('state', 'not_due', 'month', null, 'months', 0, 'defaulted', false, 'reason', 'review', 'figures_read_at', null);
end $$;

-- Le bloc de B1 : la question ouverte est mise de côté en entier. Prendre et déduire viennent avec C16b.
create or replace function private.budget_etat_du_reste(p_foyer uuid, p_personne uuid, p_now timestamptz) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_regle constant text := coalesce((select leftover_rule from public.budget_setting where household_id = p_foyer), 'ask');
  v_reste public.budget_leftover;
begin
  select * into v_reste from public.budget_leftover where household_id = p_foyer and status in ('to_decide', 'proposed');
  return jsonb_build_object(
    'set_aside', jsonb_build_object('total_cents', coalesce(v_reste.amount_cents, 0), 'leftover_to_decide_cents', coalesce(v_reste.amount_cents, 0),
                                    'to_take_cents', 0, 'to_deduct_cents', 0),
    'leftover', case when v_reste.id is null
                     then jsonb_build_object('state', 'none', 'months', '[]'::jsonb, 'amount', null, 'shares', '[]'::jsonb, 'choice', null,
                                             'proposer', null, 'effective_month', null, 'rule', v_regle)
                     else private.budget_reste_en_json(v_reste, private.budget_ma_place(p_foyer, p_personne))
                          || jsonb_build_object('rule', v_regle) end);
end $$;

-- B11 : la question ouverte du foyer (nulle sans question) et la règle du reste.
create function public.budget_reste_courant() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_place uuid;
  v_reste public.budget_leftover;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_place := private.budget_ma_place(v_foyer, v_moi);
  if v_place is null then
    return jsonb_build_object('status', 'aucune_place');
  end if;
  select * into v_reste from public.budget_leftover where household_id = v_foyer and status in ('to_decide', 'proposed');
  return jsonb_build_object('status', 'ok',
                            'leftover', case when v_reste.id is not null then private.budget_reste_en_json(v_reste, v_place) end,
                            'rule', coalesce((select leftover_rule from public.budget_setting where household_id = v_foyer), 'ask'));
end $$;

-- ── L'export de la personne connaît les restes du foyer ─────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_leftovers\', (select coalesce(jsonb_agg(to_jsonb(l) order by l.created_at), \'[]\'::jsonb)\n'
    || E'                             from public.budget_leftover l, hh where l.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_leftovers%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_leftovers%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_garde_le_reste(),
  private.budget_parts_du_reste_du_mois(public.budget_month, bigint),
  private.budget_reste_en_json(public.budget_leftover, uuid),
  private.budget_ouvre_le_reste(uuid, date, bigint, timestamptz),
  public.budget_reste_courant()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_reste_courant() to authenticated;
