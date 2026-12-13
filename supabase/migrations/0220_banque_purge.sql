-- ═══════════════════════════════════════════════════════════════════════════
-- 0220 · LA GARDE D'UN AN ET LA PURGE (voie Banque K8, migration K-M5 ; D29, D50 ; B-C3)
--
-- Un foyer garde un an d'opérations (`BUDGET_GARDE_MOIS`, D50), joint et perso. Au-delà, `public.budget_purge_les_operations` agrège le
-- validé du joint par mois et par poste dans `budget_month_total` (des nombres, aucun libellé ; jamais un perso), puis supprime, dans la
-- même instruction : le point d'un mois validé ne bouge pas, `private.budget_depenses_du_mois` lit les opérations et les totaux ensemble.
-- La même passe efface l'historique brut de plus de 24 heures (D29, le filet de C4/C6), les lectures de plus de 30 jours (sauf la
-- dernière réussie d'une connexion vivante : elle date les chiffres), les sessions en fermeture échues (`purge_at`), les candidates
-- abandonnées depuis 24 heures (session en fermeture, comptes avec elles) et toute demande d'accord un jour après son échéance. Un lot par
-- appel et par genre ; `more` dit qu'un lot était plein. Planifiée chaque nuit à 03:41 UTC (tolérante sans `pg_cron`).
--
-- `public.budget_efface_le_foyer_d_essai` est la seule voie pour effacer l'historique validé du foyer d'essai (K9), une fois l'accès
-- coupé et la session fermée chez la banque. `budget_setting` naît ici, vide, avec la règle du reste (`leftover_rule`) : C16 l'écrit.
--
-- `budget_month_total.charge_id` n'a pas de clé étrangère : une charge supprimée y laisserait un nul qui heurterait la ligne « sans
-- charge » du même mois. Le lecteur rend nulle une charge disparue, comme la clé `on delete set null` des opérations : elle compte en
-- « autres dépenses », comme elles.
--
-- Redéfini à signature égale : `public.budget_lit_le_point` (0214), qui lit `private.budget_depenses_du_mois`.
--
-- DROITS : `budget_setting` et `budget_month_total` en `select` à `authenticated` (lecture du foyer par RLS), aucune écriture directe ;
-- `public.budget_purge_les_operations` et `public.budget_efface_le_foyer_d_essai` à `service_role` seul ; `private.*` à personne.
-- COMPATIBLE avec l'appli en ligne : des tables et des fonctions neuves ; le point garde sa signature et ses chiffres ;
-- `public.export_my_data()` gagne deux clés.
-- RETOUR ARRIÈRE : `select cron.unschedule('budget-purge')` ; `create or replace` de `public.budget_lit_le_point` (0214) et de
-- `public.export_my_data()` (sans `budget_settings` ni `budget_month_totals`) ; `delete from private.budget_lecteur_inscrit` des deux
-- signatures ci-dessous ; `drop function public.budget_purge_les_operations(timestamptz, int),
-- public.budget_efface_le_foyer_d_essai(uuid), private.budget_depenses_du_mois(uuid, date)` ; `drop table public.budget_month_total,
-- public.budget_setting`. Les opérations purgées ne reviennent pas : irréversible, leurs totaux restent.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Les tables ──────────────────────────────────────────────────────────────────────────────────────────
-- Les réglages du foyer. Plus de durée de mémoire (D50) : la garde est une constante.
create table public.budget_setting (
  household_id  uuid primary key references public.household (id) on delete cascade,
  leftover_rule text not null default 'ask' check (leftover_rule in ('ask', 'take', 'cushion', 'deduct')),
  version       integer not null default 1 check (version >= 1)
);

-- Le dépensé validé du joint d'un mois purgé, par poste ; `charge_id` nul pour les autres dépenses et les postes sans charge.
create table public.budget_month_total (
  id           uuid primary key default gen_random_uuid(),
  household_id uuid not null references public.household (id) on delete cascade,
  month        date not null check (month = date_trunc('month', month)::date),
  kind         text not null check (kind in ('post', 'fixed', 'other')),
  charge_id    uuid,
  spent_cents  bigint not null,
  constraint budget_month_total_du_poste unique nulls not distinct (household_id, month, kind, charge_id)
);

alter table public.budget_setting enable row level security;
alter table public.budget_setting force row level security;
create policy budget_setting_lecture on public.budget_setting for select to authenticated
  using (household_id = (select public.current_household()));
alter table public.budget_month_total enable row level security;
alter table public.budget_month_total force row level security;
create policy budget_month_total_lecture on public.budget_month_total for select to authenticated
  using (household_id = (select public.current_household()));

revoke all on table public.budget_setting, public.budget_month_total
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_setting, public.budget_month_total to authenticated;

-- ── Ce que le foyer a dépensé dans un mois ──────────────────────────────────────────────────────────────
-- Les opérations validées du joint et les totaux des opérations purgées : une charge disparue y est nulle.
create function private.budget_depenses_du_mois(p_household uuid, p_month date)
returns table (label_kind text, charge_id uuid, spent_cents bigint)
language sql stable set search_path = '' as $$
  select o.label_kind, o.charge_id, -o.amount_cents
    from private.budget_ops_du_foyer(p_household) o
   where o.state = 'validated' and o.counted_month = p_month and o.label_kind in ('post', 'fixed', 'other')
  union all
  select t.kind, c.id, t.spent_cents
    from public.budget_month_total t
    left join public.budget_charge c on c.id = t.charge_id and c.household_id = t.household_id
   where t.household_id = p_household and t.month = p_month $$;

-- ── Le point lit aussi les totaux ───────────────────────────────────────────────────────────────────────
-- Le corps de 0214, qui lisait les opérations du joint, lit `private.budget_depenses_du_mois` : les opérations et les totaux purgés.
-- Seul le validé du joint compte (jamais une opération perso), avec les avances confirmées du mois ; une opération à ranger n'y entre
-- pas, le point y renvoie (`to_sort_count`).
create or replace function public.budget_lit_le_point(p_month date) returns jsonb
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
      from (select o.charge_id, o.spent_cents as centimes from private.budget_depenses_du_mois(v_foyer, p_month) o
             where o.label_kind = 'post' and o.charge_id is not null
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
      from (select o.charge_id, o.spent_cents as centimes from private.budget_depenses_du_mois(v_foyer, p_month) o
             where o.label_kind = 'fixed' and o.charge_id is not null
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
  select coalesce(sum(o.spent_cents), 0) into v_autres
    from private.budget_depenses_du_mois(v_foyer, p_month) o
   where o.label_kind = 'other' or o.charge_id is null;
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

-- ── La purge ────────────────────────────────────────────────────────────────────────────────────────────
-- Un lot par appel et par genre, idempotente ; rend des nombres et n'écrit que des nombres au journal.
create function public.budget_purge_les_operations(p_now timestamptz, p_lot integer) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  -- BUDGET_GARDE_MOIS (D50) : un an d'opérations, joint et perso ; au-delà, le foyer ne garde que ses totaux.
  c_garde_mois constant integer := 12;
  v_limite date;
  v_operations uuid[];
  v_candidates uuid[];
  v_foyer uuid;
  v_connexion uuid;
  v_nb_operations integer;
  v_nb_lectures integer;
  v_nb_fermetures integer;
  v_nb_candidates integer := 0;
  v_nb_demandes integer;
begin
  if p_now is null or p_lot is null or p_lot < 1 then
    raise exception 'budget_purge_les_operations : une date et un lot positif' using errcode = 'invalid_parameter_value';
  end if;
  v_limite := ((p_now at time zone 'Europe/Paris')::date - make_interval(months => c_garde_mois))::date;

  select coalesce(array_agg(x.id), '{}') into v_operations
    from (select o.id from public.budget_operation o
           where o.op_date < v_limite or (o.state = 'history' and o.created_at < p_now - interval '24 hours')
           order by o.op_date, o.id limit p_lot) x;
  select coalesce(array_agg(x.id), '{}') into v_candidates
    from (select c.id from public.budget_bank_connection c
           where c.state = 'choosing_account' and c.created_at < p_now - interval '24 hours'
           order by c.created_at, c.id limit p_lot) x;

  -- Les foyers d'abord, avant toute ligne (l'ordre des verrous), dans l'ordre de leurs identifiants.
  for v_foyer in
    select o.household_id from public.budget_operation o where o.id = any(v_operations)
    union
    select c.household_id from public.budget_bank_connection c where c.id = any(v_candidates)
    order by 1
  loop
    perform public.verrou_du_foyer(v_foyer);
  end loop;

  -- Agréger et supprimer dans la même instruction ; les critères relus sous le verrou. Une opération que le point n'a jamais comptée
  -- (perso, pas validée, sans mois compté, ni poste ni charge ni autre dépense) ne laisse aucun total.
  with parties as (
    delete from public.budget_operation o
     where o.id = any(v_operations)
       and (o.op_date < v_limite or (o.state = 'history' and o.created_at < p_now - interval '24 hours'))
    returning o.household_id, o.scope, o.state, o.label_kind, o.charge_id, o.counted_month, o.amount_cents
  ), totaux as (
    insert into public.budget_month_total as t (household_id, month, kind, charge_id, spent_cents)
    select p.household_id, p.counted_month, p.label_kind, p.charge_id, sum(-p.amount_cents)
      from parties p
     where p.scope = 'household' and p.state = 'validated' and p.counted_month is not null
       and p.label_kind in ('post', 'fixed', 'other')
     group by p.household_id, p.counted_month, p.label_kind, p.charge_id
    on conflict (household_id, month, kind, charge_id) do update set spent_cents = t.spent_cents + excluded.spent_cents
  )
  select count(*) into v_nb_operations from parties;

  for v_connexion in
    select c.id from public.budget_bank_connection c
     where c.id = any(v_candidates) and c.state = 'choosing_account' and c.created_at < p_now - interval '24 hours'
     order by c.id
       for update
  loop
    perform private.budget_ferme_la_session(v_connexion);
    delete from public.budget_bank_connection where id = v_connexion;
    v_nb_candidates := v_nb_candidates + 1;
  end loop;

  delete from public.budget_bank_read r
   where r.id in (
     select v.id from public.budget_bank_read v
      where v.finished_at < p_now - interval '30 days'
        and (v.outcome not in ('ok', 'partial')
             or exists (select 1 from public.budget_bank_read n
                         where n.connection_id = v.connection_id and n.outcome in ('ok', 'partial') and n.finished_at > v.finished_at)
             or not exists (select 1 from public.budget_bank_connection c
                             where c.id = v.connection_id and c.state in ('reading', 'connected', 'unreachable')))
      order by v.finished_at, v.id limit p_lot);
  get diagnostics v_nb_lectures = row_count;

  delete from public.budget_bank_closure f
   where f.id in (select x.id from public.budget_bank_closure x where x.purge_at <= p_now order by x.purge_at, x.id limit p_lot);
  get diagnostics v_nb_fermetures = row_count;

  delete from public.budget_bank_authorization d
   where d.id in (select x.id from public.budget_bank_authorization x
                   where x.expires_at + interval '24 hours' <= p_now order by x.expires_at, x.id limit p_lot);
  get diagnostics v_nb_demandes = row_count;

  raise notice 'purge du budget : % opération(s), % lecture(s), % fermeture(s), % candidate(s), % demande(s)',
    v_nb_operations, v_nb_lectures, v_nb_fermetures, v_nb_candidates, v_nb_demandes;
  return jsonb_build_object(
    'operations', v_nb_operations, 'reads', v_nb_lectures, 'closures', v_nb_fermetures, 'candidates', v_nb_candidates,
    'authorizations', v_nb_demandes,
    -- Un lot plein : il en reste peut-être, la passe suivante le dira.
    'more', p_lot in (cardinality(v_operations), cardinality(v_candidates), v_nb_lectures, v_nb_fermetures, v_nb_demandes));
end $$;

-- ── L'effacement du foyer d'essai (K9) ──────────────────────────────────────────────────────────────────
-- Ce qu'aucune personne seule ne peut effacer : l'historique validé, les soldes, les comptes, les demandes. Restent la connexion coupée,
-- ses lectures (des nombres, 30 jours), les totaux (12 mois) et la file de fermeture (7 jours). Jamais tant qu'un accès est ouvert ou
-- qu'une session coupée n'est pas fermée chez la banque ; celle d'une candidate abandonnée n'a plus de connexion : le script de K9
-- la vérifie chez la banque.
create function public.budget_efface_le_foyer_d_essai(p_household uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_nb_operations integer;
  v_nb_soldes integer;
  v_nb_comptes integer;
  v_nb_demandes integer;
begin
  if p_household is null then
    raise exception 'budget_efface_le_foyer_d_essai : un foyer' using errcode = 'invalid_parameter_value';
  end if;
  perform public.verrou_du_foyer(p_household);
  if not exists (select 1 from public.household where id = p_household) then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if exists (select 1 from public.budget_bank_connection c
              where c.household_id = p_household
                and (c.state in ('choosing_account', 'reading', 'connected', 'unreachable')
                     or exists (select 1 from public.budget_bank_secret s where s.connection_id = c.id))) then
    return jsonb_build_object('status', 'acces_ouvert');
  end if;
  if exists (select 1 from public.budget_bank_closure f
               join public.budget_bank_connection c on f.aad = 'budget_bank_secret|session|' || c.id::text
              where c.household_id = p_household and f.done_at is null) then
    return jsonb_build_object('status', 'fermeture_en_cours');
  end if;

  delete from public.budget_operation where household_id = p_household;
  get diagnostics v_nb_operations = row_count;
  delete from public.budget_balance b
   using public.budget_bank_account a, public.budget_bank_connection c
   where b.account_id = a.id and a.connection_id = c.id and c.household_id = p_household;
  get diagnostics v_nb_soldes = row_count;
  delete from public.budget_bank_account a
   using public.budget_bank_connection c
   where a.connection_id = c.id and c.household_id = p_household;
  get diagnostics v_nb_comptes = row_count;
  delete from public.budget_bank_authorization where household_id = p_household;
  get diagnostics v_nb_demandes = row_count;
  return jsonb_build_object('status', 'ok', 'operations', v_nb_operations, 'balances', v_nb_soldes, 'accounts', v_nb_comptes,
                            'authorizations', v_nb_demandes);
end $$;

insert into private.budget_lecteur_inscrit (signature, perimetre, raison) values
  ('public.budget_purge_les_operations(timestamptz, integer)', 'all', 'la garde d''un an : totaux du joint, joint et perso supprimés'),
  ('public.budget_efface_le_foyer_d_essai(uuid)', 'all', 'l''historique du foyer d''essai, après la fermeture vérifiée');

-- ── L'export de la personne connaît les réglages et les totaux ──────────────────────────────────────────
-- Les clés ouvrent un objet concaténé (comme 0283) : le dernier `jsonb_build_object` est presque plein (100 arguments
-- au plus), et les greffes suivantes, qui visent la même fin, s'ajoutent à celui-ci.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'  ) || jsonb_build_object(\n    \'budget_settings\', (select coalesce(jsonb_agg(to_jsonb(s)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_setting s, hh where s.household_id = hh.id)\n'
    || E'    ,\n    \'budget_month_totals\', (select coalesce(jsonb_agg(to_jsonb(t) order by t.month, t.kind, t.charge_id), \'[]\'::jsonb)\n'
    || E'                                from public.budget_month_total t, hh where t.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_month_totals%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_month_totals%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_depenses_du_mois(uuid, date),
  public.budget_purge_les_operations(timestamptz, integer),
  public.budget_efface_le_foyer_d_essai(uuid),
  public.budget_lit_le_point(date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_purge_les_operations(timestamptz, integer), public.budget_efface_le_foyer_d_essai(uuid)
  to service_role;
grant execute on function public.budget_lit_le_point(date) to authenticated;

-- ── La planification : chaque nuit à 03:41 UTC ──────────────────────────────────────────────────────────
-- Sans `pg_cron`, la migration passe et un avertissement le dit (comme 0153).
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('budget-purge', '41 3 * * *', 'select public.budget_purge_les_operations(now(), 500)')$q$;
    exception when others then
      raise warning 'LA PURGE DU BUDGET N''EST PAS PLANIFIÉE : % (job « budget-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DU BUDGET N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > Extensions), puis : '
      'select cron.schedule(''budget-purge'', ''41 3 * * *'', ''select public.budget_purge_les_operations(now(), 500)'').';
  end if;
end $$;
