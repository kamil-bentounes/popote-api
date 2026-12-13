-- ═══════════════════════════════════════════════════════════════════════════
-- 0214 · LE POINT DU MOIS : QUAND IL EST DÛ, CE QU'IL COMPTE (voie Cœur C9a, migration C-M7 ; spec Budget § 10 ; B10 ; D25, D26, D36 ;
-- arbitrages A-1, A-4, I-3)
--
-- Le 1er, le mois d'avant est bouclé : son point est dû dès la lecture du matin réussie, à midi si elle a échoué ou manque, dès 0 h sans
-- banque (`private.budget_point_du`), jamais pour un mois d'avant le début des virements. Le calendrier l'ouvre une fois
-- (`private.budget_ouvre_le_point` : la clôture du mois, puis le reste, C16) ; `public.budget_lit_le_point` le lit : par poste le dépensé
-- validé du joint sur le prévu, les charges fixes (une charge qui ne tombe pas chaque mois compte pour sa mensualité, jamais pour son débit :
-- A-4), les autres dépenses, le reste ou le manque, le coussin au centime, de quand datent les chiffres, ce qui reste à ranger (le point y
-- renvoie), et pour un manque les choix et leurs montants calculés ici (« Verser plus » à l'euro supérieur, vers le premier virement pas
-- encore préparé ; « Prendre sur le coussin » seulement s'il couvre). Les décisions et la validation viennent avec C9b, le reste avec C16.
--
-- Une charge fixe mensuelle qui n'est pas passée compte 0 avec la banque (l'argent est resté sur le compte) et compte payée sans banque
-- (aucune opération ne la dirait jamais passée) : décision de ce plan, à relayer.
--
-- Crochets remplis : `private.budget_point_valide` (0210 : un point validé), `private.budget_etat_du_point` (0169). Redéfini à signature
-- égale : `private.budget_tourne_le_calendrier` (0163), qui ouvre aussi les points dus et les compte (`reviews`). Crochet créé ici et
-- rempli par C16 : `private.budget_ouvre_le_reste`.
--
-- DROITS : `budget_review` en `select` à `authenticated` (lecture du foyer par RLS), aucune écriture directe ; `public.budget_lit_le_point`
-- à `authenticated` seul ; `private.*` à personne.
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves ; les crochets et le calendrier gardent leur signature, le calendrier
-- rend une clé de plus ; `public.export_my_data()` gagne une clé.
-- RETOUR ARRIÈRE : `drop function` des fonctions créées ci-dessous ; `drop table public.budget_review` ; `create or replace` de
-- `private.budget_point_valide` (0210, `select false`), `private.budget_etat_du_point` (0169), `private.budget_tourne_le_calendrier` (0163)
-- et de `public.export_my_data()` (sans la clé `budget_reviews`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── La table ────────────────────────────────────────────────────────────────────────────────────────────
-- Un point par mois bouclé. La décision du manque (C9b) se fige à la validation, jamais les montants : le point se relit toujours.
create table public.budget_review (
  id                   uuid primary key default gen_random_uuid(),
  household_id         uuid not null references public.household (id) on delete cascade,
  month                date not null,
  opened_at            timestamptz not null,
  decision             text check (decision in ('cover_from_cushion', 'pay_more')),
  -- Le manque au moment de la décision : une décision prise sur d'autres chiffres se redemande.
  decision_cents       bigint check (decision_cents > 0),
  decided_by_seat_id   uuid,
  proposal_id          uuid references public.budget_proposal (id) on delete set null,
  validated_at         timestamptz,
  validated_by_seat_id uuid,
  figures_read_at      timestamptz,
  version              integer not null default 1 check (version >= 1),
  constraint budget_review_du_mois unique (household_id, month),
  constraint budget_review_mois foreign key (household_id, month)
    references public.budget_month (household_id, month) on delete cascade,
  constraint budget_review_decideur foreign key (decided_by_seat_id, household_id)
    references public.budget_seat (id, household_id) on delete set null (decided_by_seat_id),
  constraint budget_review_valideur foreign key (validated_by_seat_id, household_id)
    references public.budget_seat (id, household_id) on delete set null (validated_by_seat_id),
  constraint budget_review_decision check ((decision is null) = (decision_cents is null) and (decision is not null or decided_by_seat_id is null)),
  constraint budget_review_proposition check (proposal_id is null or decision = 'pay_more'),
  constraint budget_review_validation check (validated_at is not null or (validated_by_seat_id is null and figures_read_at is null))
);
create index budget_review_decideur_idx on public.budget_review (decided_by_seat_id, household_id) where decided_by_seat_id is not null;
create index budget_review_valideur_idx on public.budget_review (validated_by_seat_id, household_id) where validated_by_seat_id is not null;
create index budget_review_proposition_idx on public.budget_review (proposal_id) where proposal_id is not null;

alter table public.budget_review enable row level security;
alter table public.budget_review force row level security;
create policy budget_review_lecture on public.budget_review for select to authenticated
  using (household_id = (select public.current_household()));

revoke all on table public.budget_review from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_review to authenticated;

-- ── Le compte joint ─────────────────────────────────────────────────────────────────────────────────────
-- Le foyer a-t-il un compte joint branché, et de quand date sa dernière lecture qui a rapporté des chiffres (à `p_now` au plus tard) ?
create function private.budget_le_joint(p_household uuid, p_now timestamptz, out branche boolean, out lu_le timestamptz)
language sql stable set search_path = '' as $$
  with joint as (
    select c.id from public.budget_bank_connection c
     where c.household_id = p_household and c.account_use = 'joint' and c.state in ('reading', 'connected', 'unreachable'))
  select exists (select 1 from joint),
         (select max(r.finished_at) from public.budget_bank_read r join joint j on j.id = r.connection_id
           where r.outcome in ('ok', 'partial') and r.finished_at <= p_now) $$;

-- ── Quand le point est dû (D25) ─────────────────────────────────────────────────────────────────────────
-- Le dernier mois dont le point est dû à `p_now` : le mois d'avant dès que le 1er a sa lecture du matin réussie (une lecture qui a rapporté
-- des chiffres depuis 0 h), à midi si elle a échoué ou manque, dès 0 h sans banque ; sinon celui d'encore avant. Nul avant le début des
-- virements ou sans budget posé.
create function private.budget_point_du(p_household uuid, p_now timestamptz) returns date
language plpgsql stable set search_path = '' as $$
declare
  -- La fin du créneau de la lecture du matin (D6) : le point n'attend pas au-delà une lecture qui manque.
  v_heure_limite constant interval := interval '12 hours';
  v_paris constant timestamp := p_now at time zone 'Europe/Paris';
  v_premier constant date := date_trunc('month', v_paris)::date;
  v_depuis date;
  v_joint record;
  v_mois date;
begin
  select transfers_from into v_depuis from public.budget_plan where household_id = p_household and state <> 'drafting';
  if v_depuis is null then
    return null;
  end if;
  select * into v_joint from private.budget_le_joint(p_household, p_now);
  v_mois := case when v_paris >= v_premier + v_heure_limite or not v_joint.branche
                      or v_joint.lu_le >= (v_premier::timestamp at time zone 'Europe/Paris')
                 then v_premier - interval '1 month' else v_premier - interval '2 months' end;
  return case when v_mois >= v_depuis then v_mois end;
end $$;

-- Le point du mois est-il validé ? (0210 : une opération ou une avance de ce mois compte alors dans le mois ouvert.)
create or replace function private.budget_point_valide(p_foyer uuid, p_mois date) returns boolean
language sql stable set search_path = '' as $$
  select exists (select 1 from public.budget_review where household_id = p_foyer and month = p_mois and validated_at is not null) $$;

-- Le bloc du point de `GET /me/budget` : dû tant qu'un mois bouclé n'est pas validé (le plus ancien d'abord, avec le nombre de mois à
-- boucler), fait quand le dernier dû l'est. Plus de défaut du 5 : `defaulted` reste faux. La raison `leftover` vient avec C16.
create or replace function private.budget_etat_du_point(p_foyer uuid, p_mois date, p_now timestamptz) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_du constant date := private.budget_point_du(p_foyer, p_now);
  v_premier date;
  v_nombre int;
  v_joint record;
  v_revue public.budget_review;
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
    select * into v_revue from public.budget_review where household_id = p_foyer and month = v_du;
    if v_revue.validated_at is not null then
      return jsonb_build_object('state', 'done', 'month', v_du, 'months', 0, 'defaulted', false, 'reason', 'review',
                                'figures_read_at', v_revue.figures_read_at);
    end if;
  end if;
  return jsonb_build_object('state', 'not_due', 'month', null, 'months', 0, 'defaulted', false, 'reason', 'review', 'figures_read_at', null);
end $$;

-- ── Ouvrir le point ─────────────────────────────────────────────────────────────────────────────────────
-- Le reste du mois bouclé (D45) : C16 le remplace ; ici, rien.
create function private.budget_ouvre_le_reste(p_household uuid, p_month date, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
begin
  null;
end $$;

-- Ouvre le point de `p_month` une fois, sous le verrou du foyer : le mois est clos (idempotent), puis son reste se pose. Vrai s'il vient
-- d'être ouvert. L'appelant s'assure qu'il est dû.
create function private.budget_ouvre_le_point(p_household uuid, p_month date, p_now timestamptz) returns boolean
language plpgsql set search_path = '' as $$
declare
  v_id uuid;
begin
  perform public.verrou_du_foyer(p_household);
  perform private.budget_clot_le_mois(p_household, p_month, p_now);
  insert into public.budget_review (household_id, month, opened_at) values (p_household, p_month, p_now)
    on conflict (household_id, month) do nothing
    returning id into v_id;
  if v_id is null then
    return false;
  end if;
  perform private.budget_ouvre_le_reste(p_household, p_month, p_now);
  return true;
end $$;

-- ── Le calendrier ───────────────────────────────────────────────────────────────────────────────────────
-- Comme 0163, et chaque point dû qui n'est pas encore ouvert l'est (`reviews`) : après l'ouverture du mois courant, qui clôt le précédent.
create or replace function private.budget_tourne_le_calendrier(p_now timestamptz default null) returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_now constant timestamptz := coalesce(p_now, public.maintenant());
  v_paris constant timestamp := v_now at time zone 'Europe/Paris';
  v_mois constant date := date_trunc('month', v_paris)::date;
  v_suivant constant date := (v_mois + interval '1 month')::date;
  v_foyer uuid;
  v_du date;
  v_a_ouvrir date;
  v_prepares int := 0;
  v_ouverts int := 0;
  v_points int := 0;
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
      v_du := private.budget_point_du(v_foyer, v_now);
      for v_a_ouvrir in
        select m.month from public.budget_month m join public.budget_plan p on p.household_id = m.household_id
         where m.household_id = v_foyer and m.month between p.transfers_from and v_du
           and not exists (select 1 from public.budget_review r where r.household_id = v_foyer and r.month = m.month)
         order by m.month
      loop
        if private.budget_ouvre_le_point(v_foyer, v_a_ouvrir, v_now) then
          v_points := v_points + 1;
        end if;
      end loop;
    exception when others then
      v_echecs := v_echecs + 1;
      raise warning 'budget : le calendrier a échoué pour le foyer % (% : %).', v_foyer, sqlstate, sqlerrm;
    end;
  end loop;
  return jsonb_build_object('prepared', v_prepares, 'opened', v_ouverts, 'reviews', v_points, 'failed', v_echecs);
end $$;

-- ── Lire le point ───────────────────────────────────────────────────────────────────────────────────────
-- « Verser plus » : le manque réparti selon la règle du mois bouclé, chaque hausse à l'euro supérieur (A-1). Nul au-delà de ce que
-- `budget_repartit` sait répartir (un million d'euros) : aucun virement ne se règle ainsi.
create function private.budget_parts_du_manque(p_mois public.budget_month, p_manque bigint, p_ma_place uuid) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_parts bigint[];
begin
  if p_manque <= 0 or p_manque > 100000000 then
    return null;
  end if;
  v_parts := public.budget_repartit(p_manque, private.budget_poids_de(p_mois.plan_snapshot), 'haut');
  return (select jsonb_agg(jsonb_build_object('seat_id', s.place, 'slot', s.rang_de_place, 'amount', private.budget_montant(v_parts[s.rang]),
                                              'person', jsonb_build_object('first_name', private.budget_prenom_de_place(s.place),
                                                                           'is_me', s.place is not distinct from p_ma_place))
                           order by s.rang)
            from (select (e ->> 'seat_id')::uuid as place, (e ->> 'slot')::int as rang_de_place, rang
                    from jsonb_array_elements(p_mois.plan_snapshot -> 'seats') with ordinality as t (e, rang)) s);
end $$;

-- Le point de `p_month` (le 1er du mois bouclé), à `public.maintenant()`. Seul le validé du joint compte (`budget_ops_du_foyer` : jamais une
-- opération perso), avec les avances confirmées du mois ; une opération à ranger n'y entre pas, le point y renvoie (`to_sort_count`).
create function public.budget_lit_le_point(p_month date) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_suivant constant date := (p_month + interval '1 month')::date;
  v_place uuid;
  v_plan public.budget_plan;
  v_mois public.budget_month;
  v_revue public.budget_review;
  v_joint record;
  v_postes jsonb;
  v_postes_prevu bigint;
  v_postes_depense bigint;
  v_fixes_prevu bigint;
  v_fixes_compte bigint;
  v_autres bigint;
  v_prevu bigint;
  v_depense bigint;
  v_point record;
  v_coussin bigint;
  v_parts jsonb;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_place := private.budget_ma_place(v_foyer, v_moi);
  if v_place is null then
    return jsonb_build_object('status', 'aucune_place');
  end if;
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found or v_plan.state = 'drafting' or v_plan.transfers_from is null then
    return jsonb_build_object('status', 'budget_non_pose');
  end if;
  select * into v_mois from public.budget_month where household_id = v_foyer and month = p_month;
  if not found or p_month < v_plan.transfers_from then
    return jsonb_build_object('status', 'point_introuvable');
  end if;
  if p_month > coalesce(private.budget_point_du(v_foyer, v_now), '-infinity') then
    return jsonb_build_object('status', 'point_pas_encore_du');
  end if;
  select * into v_revue from public.budget_review where household_id = v_foyer and month = p_month;
  select * into v_joint from private.budget_le_joint(v_foyer, v_now);

  -- Les postes : ceux du mois, et ceux dépensés hors du mois figé (une charge posée ou retirée depuis), à 0 de prévu.
  with lignes as (
    select l.charge_id, l.label, l.monthly_cents as prevu from public.budget_month_line l where l.month_id = v_mois.id and l.nature = 'post'
  ), depenses as (
    select x.charge_id, sum(x.centimes)::bigint as depense
      from (select o.charge_id, -o.amount_cents as centimes from private.budget_ops_du_foyer(v_foyer) o
             where o.state = 'validated' and o.label_kind = 'post' and o.counted_month = p_month and o.charge_id is not null
            union all
            select l.charge_id, l.amount_cents
              from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
             where a.household_id = v_foyer and a.state = 'confirmed' and a.counted_month = p_month and l.kind = 'post'
               and l.charge_id is not null) x
     group by x.charge_id
  ), postes as (
    select coalesce(l.charge_id, d.charge_id) as charge_id, coalesce(l.label, c.label) as label, l.charge_id is null as hors_du_mois,
           coalesce(l.prevu, 0) as prevu, coalesce(d.depense, 0) as depense
      from lignes l full join depenses d on d.charge_id = l.charge_id
      left join public.budget_charge c on c.id = d.charge_id
  )
  select coalesce(jsonb_agg(jsonb_build_object('charge_id', charge_id, 'label', label, 'planned', private.budget_montant(prevu),
                                               'spent', private.budget_montant(depense), 'gap', private.budget_montant(depense - prevu))
                            order by hors_du_mois, label, charge_id), '[]'::jsonb),
         coalesce(sum(prevu), 0), coalesce(sum(depense), 0)
    into v_postes, v_postes_prevu, v_postes_depense
    from postes;

  -- Les charges fixes : chacune pour ce que `budget_compte_au_point` en retient (A-4). Passée, c'est son débit validé ou son avance ; pas
  -- passée, 0 avec la banque, son montant sans banque. Une charge débitée hors du mois figé compte pour son débit : rien ne l'a lissée.
  with debits as (
    select x.charge_id, sum(x.centimes)::bigint as debit
      from (select o.charge_id, -o.amount_cents as centimes from private.budget_ops_du_foyer(v_foyer) o
             where o.state = 'validated' and o.label_kind = 'fixed' and o.counted_month = p_month and o.charge_id is not null
            union all
            select l.charge_id, l.amount_cents
              from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
             where a.household_id = v_foyer and a.state = 'confirmed' and a.counted_month = p_month and l.kind = 'fixed'
               and l.charge_id is not null) x
     group by x.charge_id
  ), fixes as (
    select l.charge_id, l.monthly_cents as prevu,
           public.budget_compte_au_point(l.amount_cents, l.period,
                                         greatest(coalesce(d.debit, case when v_joint.branche then 0 else l.amount_cents end), 0)) as compte
      from public.budget_month_line l left join debits d on d.charge_id = l.charge_id
     where l.month_id = v_mois.id and l.nature = 'fixed'
    union all
    select d.charge_id, 0, d.debit from debits d
     where not exists (select 1 from public.budget_month_line l where l.month_id = v_mois.id and l.charge_id = d.charge_id)
  )
  select coalesce(sum(prevu), 0), coalesce(sum(compte), 0) into v_fixes_prevu, v_fixes_compte from fixes;

  -- Les autres dépenses à deux, nettes ; un poste ou une charge fixe dont la charge a disparu y tombe. Ni un virement, ni une dépense
  -- « pas à deux », ni le remboursement d'une avance (déjà comptée dans son poste), ni la reprise d'un reste ne sont des dépenses du mois.
  select coalesce(sum(-o.amount_cents), 0) into v_autres
    from private.budget_ops_du_foyer(v_foyer) o
   where o.state = 'validated' and o.counted_month = p_month
     and (o.label_kind = 'other' or (o.label_kind in ('post', 'fixed') and o.charge_id is null));
  v_autres := v_autres + coalesce((select sum(l.amount_cents) from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
                                     where a.household_id = v_foyer and a.state = 'confirmed' and a.counted_month = p_month
                                       and l.charge_id is null), 0);

  v_prevu := v_postes_prevu + v_fixes_prevu;
  v_depense := v_postes_depense + v_fixes_compte + v_autres;
  select * into v_point from public.budget_point(v_prevu, v_depense);
  v_coussin := coalesce((select sum(delta_cents) from public.budget_cushion where household_id = v_foyer), 0);
  v_parts := private.budget_parts_du_manque(v_mois, v_point.shortfall_cents, v_place);

  return jsonb_build_object(
    'status', 'ok',
    'month', to_char(p_month, 'YYYY-MM'),
    'state', case when v_revue.validated_at is not null then 'done' else 'due' end,
    'validated_at', v_revue.validated_at,
    'validated_by', case when v_revue.validated_at is not null and v_revue.validated_by_seat_id is not null then
                      jsonb_build_object('first_name', private.budget_prenom_de_place(v_revue.validated_by_seat_id),
                                         'is_me', v_revue.validated_by_seat_id = v_place) end,
    -- Validé, le point garde de quand dataient ses chiffres ; avant, c'est la dernière lecture du joint.
    'figures_read_at', case when v_revue.validated_at is not null then v_revue.figures_read_at when v_joint.branche then v_joint.lu_le end,
    'figures_outdated', v_revue.validated_at is null and v_joint.branche
                        and coalesce(v_joint.lu_le < (v_suivant::timestamp at time zone 'Europe/Paris'), true),
    'to_sort_count', (select count(*) from private.budget_ops_du_foyer(v_foyer) o
                       where o.state in ('proposed', 'to_tell') and o.op_date < v_suivant),
    'posts', v_postes,
    'fixed', jsonb_build_object('planned', private.budget_montant(v_fixes_prevu), 'counted', private.budget_montant(v_fixes_compte)),
    'other', private.budget_montant(v_autres),
    'planned', private.budget_montant(v_prevu),
    'spent', private.budget_montant(v_depense),
    'leftover', private.budget_montant(v_point.leftover_cents),
    'shortfall', private.budget_montant(v_point.shortfall_cents),
    'cushion', private.budget_montant(v_coussin),
    'set_aside', private.budget_montant(coalesce((private.budget_etat_du_reste(v_foyer, v_moi, v_now) -> 'set_aside' ->> 'total_cents')::bigint, 0)),
    'decision', case when v_revue.decision is not null then
                  jsonb_build_object('choice', v_revue.decision, 'amount', private.budget_montant(v_revue.decision_cents),
                                     'decided_by', case when v_revue.decided_by_seat_id is not null then
                                                     jsonb_build_object('first_name', private.budget_prenom_de_place(v_revue.decided_by_seat_id),
                                                                        'is_me', v_revue.decided_by_seat_id = v_place) end,
                                     'proposal_id', v_revue.proposal_id,
                                     'proposal_state', (select state from public.budget_proposal where id = v_revue.proposal_id)) end,
    'choices', jsonb_build_object(
      'pay_more', case when v_parts is not null then
                    jsonb_build_object('target_month', to_char(private.budget_mois_d_effet(v_foyer), 'YYYY-MM'), 'shares', v_parts) end,
      'cover_from_cushion', v_point.shortfall_cents > 0 and v_coussin >= v_point.shortfall_cents),
    'version', coalesce(v_revue.version, 1));
end $$;

-- ── L'export de la personne connaît les points ──────────────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_reviews\', (select coalesce(jsonb_agg(to_jsonb(r)), \'[]\'::jsonb)\n'
    || E'                           from public.budget_review r, hh where r.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_reviews%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_reviews%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_le_joint(uuid, timestamptz),
  private.budget_point_du(uuid, timestamptz),
  private.budget_point_valide(uuid, date),
  private.budget_etat_du_point(uuid, date, timestamptz),
  private.budget_ouvre_le_reste(uuid, date, timestamptz),
  private.budget_ouvre_le_point(uuid, date, timestamptz),
  private.budget_tourne_le_calendrier(timestamptz),
  private.budget_parts_du_manque(public.budget_month, bigint, uuid),
  public.budget_lit_le_point(date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_lit_le_point(date) to authenticated;
