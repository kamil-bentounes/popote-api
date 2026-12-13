-- ═══════════════════════════════════════════════════════════════════════════
-- 0223 · LE RESTE DU MOIS : REPRENDRE SA PART, LA RÈGLE À DEUX (voie Cœur C16c, migration C-M12 ; spec Budget § 8, § 10 ; B1, B10, B11 ; D45)
--
-- « Le reprendre » accepté met chaque part de côté sur le joint (0222). Un débit du joint étiqueté « Reprise du reste » (`leftover_take`) au
-- montant exact d'une part la reprend (`private.budget_reprise_du_reste`, déclencheur) : d'abord la part de qui étiquette, puis le reste le plus
-- ancien ; corriger l'étiquette la rend. L'étiquette n'est offerte que s'il reste une part à ce montant, ou pour le débit qui en tient une tant
-- qu'il n'est pas validé (la validation relit la liste). Au point suivant (`private.budget_ouvre_le_reste`), un « Le reprendre » accepté avant
-- le 1er du mois qui suit le mois du point est appliqué : ce qui n'est pas repris va au coussin, et `public.budget_reste_courant` le dit
-- (`untaken_to_cushion`). Une reprise corrigée après coup verse la part au coussin, au mois de la correction.
-- Changer la règle du reste (`budget_setting.leftover_rule`) est une proposition de genre `leftover_rule` que l'autre accepte
-- (`public.budget_propose_la_regle_du_reste`) ; elle vaut au point suivant et ne touche pas une question déjà ouverte.
-- Pas ici : une règle d'étiquette ne peut pas viser la reprise (`budget_label_rule.target_kind`, 0170), le classement ne la propose donc jamais.
--
-- Crochets redéfinis à signature égale : `private.budget_etiquettes_permises` (0210), `private.budget_reponse_du_point`,
-- `private.budget_ouvre_le_reste`, `private.budget_reste_en_json`, `public.budget_reste_courant` (0222).
--
-- DROITS : `public.budget_propose_la_regle_du_reste` à `authenticated` seul ; `private.*` à personne ; la colonne neuve suit les droits de
-- sa table (`select` à `authenticated`, 0222).
-- COMPATIBLE avec l'appli en ligne : une colonne nulle, des contraintes que les lignes existantes tiennent (aucune reprise n'a pu s'écrire
-- avant), une fonction neuve ; les fonctions redéfinies gardent leur signature, leurs réponses ne gagnent que des clés (`taken`,
-- `rule_proposal`, `untaken_to_cushion`) ; la liste fermée gagne `leftover_take`, que la route d'étiquette acceptait déjà (B7) ; une
-- proposition `leftover_rule` n'a jamais pu naître avant.
-- RETOUR ARRIÈRE : `drop trigger budget_operation_reprise_du_reste, budget_operation_reprise_a_l_insertion on public.budget_operation` ;
-- `drop function private.budget_reprise_du_reste(), public.budget_propose_la_regle_du_reste(text)` ; `alter table
-- public.budget_leftover_share drop constraint budget_leftover_share_reprise, drop column taken_operation_id` ; `create or replace` des
-- fonctions redéfinies avec leurs définitions de 0210 et 0222. Ce qui a été versé au coussin est irréversible : corriger en avant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── La part reprise ─────────────────────────────────────────────────────────────────────────────────────
-- Une part se reprend en entier, par un seul débit : effacé (la banque purgée), la reprise reste.
alter table public.budget_leftover_share
  add column taken_operation_id uuid references public.budget_operation (id) on delete set null,
  add constraint budget_leftover_share_un_debit unique (taken_operation_id),
  add constraint budget_leftover_share_reprise check (
    taken_cents in (0, share_cents) and (taken_cents = 0) = (taken_on is null) and (taken_cents > 0 or taken_operation_id is null));

-- ── La liste fermée du foyer ────────────────────────────────────────────────────────────────────────────
-- Comme 0210, et « Reprise du reste » après le remboursement d'une avance : pour un débit au montant d'une part encore à reprendre, ou d'une
-- part qu'un débit pas encore validé tient (sa validation relit cette liste, même une fois le reste appliqué).
create or replace function private.budget_etiquettes_permises(p_foyer uuid, p_montant bigint)
returns table (kind text, ref uuid, name text, rang bigint)
language sql stable set search_path = '' as $$
  select e.kind, e.ref, e.name, row_number() over (order by e.groupe, e.cle collate "C", e.ref)
    from (
      select 1 as groupe, c.nature as kind, c.id as ref, c.label as name, case c.nature when 'post' then '1' else '2' end || lower(c.label) as cle
        from public.budget_charge c
       where c.household_id = p_foyer and c.scope = 'shared' and p_montant < 0
      union all
      select 2, 'advance_refund', null, null, '' where p_montant < 0
      union all
      select 3, 'leftover_take', null, null, ''
       where p_montant < 0
         and exists (select 1 from public.budget_leftover_share p join public.budget_leftover l on l.id = p.leftover_id
                      where p.household_id = p_foyer and l.choice = 'take' and p.share_cents = -p_montant
                        and (l.status = 'decided' and p.taken_cents = 0
                             or exists (select 1 from private.budget_ops_du_foyer(p_foyer) o
                                         where o.id = p.taken_operation_id and o.state <> 'validated')))
      union all
      select 4, 'transfer', s.id, private.budget_prenom_de_place(s.id), lpad(s.slot::text, 2, '0')
        from public.budget_seat s where s.household_id = p_foyer and p_montant > 0
      union all
      select 5, 'not_shared', null, null, ''
      union all
      select 6, 'other', null, null, ''
    ) e $$;

-- ── Reprendre, rendre ───────────────────────────────────────────────────────────────────────────────────
-- Sous le verrou du foyer que tient la fonction qui étiquette. Le montant désigne la part ; à parts égales, celle de qui étiquette d'abord.
-- Rendue alors que son reste est appliqué, la part va au coussin, au mois de la correction : le point qui l'a crue reprise est validé.
create function private.budget_reprise_du_reste() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_part uuid;
  v_montant bigint;
  v_reste_applique boolean;
begin
  if tg_op = 'UPDATE' and old.label_kind = 'leftover_take' then
    update public.budget_leftover_share p set taken_cents = 0, taken_on = null, taken_operation_id = null
     where p.taken_operation_id = old.id
    returning p.id, p.share_cents, (select l.status = 'applied' from public.budget_leftover l where l.id = p.leftover_id)
      into v_part, v_montant, v_reste_applique;
    if v_reste_applique then
      insert into public.budget_cushion (household_id, month, kind, delta_cents, ref)
      values (old.household_id, date_trunc('month', public.maintenant() at time zone 'Europe/Paris')::date, 'leftover', v_montant, v_part);
    end if;
  end if;
  if new.label_kind = 'leftover_take' then
    select p.id into v_part
      from public.budget_leftover_share p
      join public.budget_leftover l on l.id = p.leftover_id
      join public.budget_seat s on s.id = p.seat_id
     where p.household_id = new.household_id and l.status = 'decided' and l.choice = 'take'
       and p.share_cents = -new.amount_cents and p.taken_cents = 0
     order by s.person_id is not distinct from auth.uid() desc, l.created_at, s.slot
     limit 1
       for update of p;
    if v_part is null then
      raise exception 'part_deja_reprise' using errcode = '23514';
    end if;
    update public.budget_leftover_share set taken_cents = share_cents, taken_on = new.op_date, taken_operation_id = new.id where id = v_part;
  end if;
  return null;
end $$;
create trigger budget_operation_reprise_du_reste after update of label_kind on public.budget_operation
  for each row when (old.label_kind is distinct from new.label_kind and 'leftover_take' in (old.label_kind, new.label_kind))
  execute function private.budget_reprise_du_reste();
create trigger budget_operation_reprise_a_l_insertion after insert on public.budget_operation
  for each row when (new.label_kind = 'leftover_take')
  execute function private.budget_reprise_du_reste();

-- ── Proposer la règle ───────────────────────────────────────────────────────────────────────────────────
-- Elle partage l'emplacement de la proposition du reste (0166) : l'une attend que l'autre soit réglée. Reproposer la même règle rend la même
-- proposition ; l'auteur qui change d'avis retire la sienne et en ouvre une autre.
create function public.budget_propose_la_regle_du_reste(p_rule text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_place uuid;
  v_regle text;
  v_ouverte public.budget_proposal;
  v_id uuid;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_rule is null or p_rule not in ('ask', 'take', 'cushion', 'deduct') then
    return jsonb_build_object('status', 'regle_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  v_place := private.budget_ma_place(v_foyer, auth.uid());
  if v_place is null then
    return jsonb_build_object('status', 'aucune_place');
  end if;
  if (select state from public.budget_plan where household_id = v_foyer) is distinct from 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  v_regle := coalesce((select leftover_rule from public.budget_setting where household_id = v_foyer), 'ask');
  if p_rule = v_regle then
    return jsonb_build_object('status', 'regle_inchangee');
  end if;
  select * into v_ouverte from public.budget_proposal
   where household_id = v_foyer and state = 'open' and kind in ('leftover', 'leftover_rule');
  if v_ouverte.kind = 'leftover_rule' and v_ouverte.author_seat_id = v_place and v_ouverte.changes -> 0 ->> 'after' = p_rule then
    return jsonb_build_object('status', 'ok', 'proposal_id', v_ouverte.id, 'replayed', true);
  end if;
  if v_ouverte.id is not null and (v_ouverte.kind <> 'leftover_rule' or v_ouverte.author_seat_id <> v_place) then
    return jsonb_build_object('status', 'proposition_en_cours');
  end if;
  if v_ouverte.id is not null then
    update public.budget_proposal set state = 'withdrawn', answered_at = v_now, answered_by_seat_id = v_place where id = v_ouverte.id;
  end if;
  insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)
  values (v_foyer, 'leftover_rule', v_place, (select version from public.budget_plan_baseline where household_id = v_foyer),
          jsonb_build_array(jsonb_build_object('type', 'leftover_rule', 'before', v_regle, 'after', p_rule)))
  returning id into v_id;
  return jsonb_build_object('status', 'ok', 'proposal_id', v_id, 'replayed', false);
end $$;

-- ── Répondre ────────────────────────────────────────────────────────────────────────────────────────────
-- Comme 0222, et une proposition de règle acceptée devient la règle du foyer ; elle n'a pas de mois d'effet : le prochain point la lit.
create or replace function private.budget_reponse_du_point(p_id uuid, p_reponse text, p_place uuid) returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_proposition public.budget_proposal;
  v_revue public.budget_review;
  v_now constant timestamptz := public.maintenant();
begin
  select * into v_proposition from public.budget_proposal where id = p_id;
  if v_proposition.kind not in ('review', 'leftover', 'leftover_rule') then
    return jsonb_build_object('status', 'genre_non_pris_en_charge');
  end if;
  if (select state from public.budget_plan where household_id = v_proposition.household_id) <> 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  if v_proposition.kind = 'leftover' then
    return private.budget_reponse_au_reste(v_proposition, p_reponse, p_place, v_now);
  end if;
  if v_proposition.kind = 'leftover_rule' then
    if p_reponse = 'accept' then
      insert into public.budget_setting (household_id, leftover_rule)
      values (v_proposition.household_id, v_proposition.changes -> 0 ->> 'after')
      on conflict (household_id) do update
        set leftover_rule = excluded.leftover_rule, version = public.budget_setting.version + 1;
    end if;
    update public.budget_proposal
       set state = case p_reponse when 'accept' then 'accepted' else 'refused' end, answered_at = v_now, answered_by_seat_id = p_place
     where id = p_id;
    return jsonb_build_object('status', 'ok', 'state', case p_reponse when 'accept' then 'accepted' else 'refused' end);
  end if;
  update public.budget_proposal
     set state = case p_reponse when 'accept' then 'accepted' else 'refused' end, answered_at = v_now, answered_by_seat_id = p_place,
         effective_month = private.budget_mois_d_effet(household_id)
   where id = p_id;
  select * into v_revue from public.budget_review where proposal_id = p_id;
  if p_reponse = 'refuse' and v_revue.validated_at is null then
    perform private.budget_leve_la_decision(v_revue.id, p_place, v_now);
  end if;
  return jsonb_build_object('status', 'ok', 'state', case p_reponse when 'accept' then 'accepted' else 'refused' end);
end $$;

-- ── Au point suivant ────────────────────────────────────────────────────────────────────────────────────
-- Comme 0222, et d'abord : un « Le reprendre » accepté avant la fin du mois du point (le point de novembre ferme ce qui a été accepté en
-- novembre ou avant) est appliqué ; chaque part pas reprise va au coussin sous sa clé, au mois du point.
create or replace function private.budget_ouvre_le_reste(p_household uuid, p_month date, p_leftover_cents bigint, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
declare
  v_regle constant text := coalesce((select leftover_rule from public.budget_setting where household_id = p_household), 'ask');
  v_fin_du_mois constant timestamptz := ((p_month + interval '1 month')::timestamp at time zone 'Europe/Paris');
  v_ouvert public.budget_leftover;
  v_mois public.budget_month;
  v_parts bigint[];
  v_id uuid;
begin
  update public.budget_leftover set status = 'applied', version = version + 1
   where household_id = p_household and status = 'decided' and choice = 'deduct'
     and effective_month <= date_trunc('month', p_now at time zone 'Europe/Paris')::date;
  insert into public.budget_cushion (household_id, month, kind, delta_cents, ref)
  select p_household, p_month, 'leftover', p.share_cents, p.id
    from public.budget_leftover_share p join public.budget_leftover l on l.id = p.leftover_id
   where l.household_id = p_household and l.status = 'decided' and l.choice = 'take' and l.accepted_at < v_fin_du_mois and p.taken_cents = 0;
  update public.budget_leftover set status = 'applied', version = version + 1
   where household_id = p_household and status = 'decided' and choice = 'take' and accepted_at < v_fin_du_mois;
  if p_leftover_cents is null or p_leftover_cents <= 0 then
    return;
  end if;
  select * into v_ouvert from public.budget_leftover where household_id = p_household and status in ('to_decide', 'proposed');
  if v_ouvert.id is null or v_regle <> 'ask' then
    select * into v_mois from public.budget_month where household_id = p_household and month = p_month;
    v_parts := private.budget_parts_du_reste_du_mois(v_mois, p_leftover_cents);
    if v_parts is not null and not public.budget_a_une_question(v_parts) then
      insert into public.budget_leftover (household_id, months, amount_cents, status, choice, created_at)
        values (p_household, array[p_month], p_leftover_cents, 'applied', 'cushion', p_now)
        returning id into v_id;
      insert into public.budget_cushion (household_id, month, kind, delta_cents, ref)
        values (p_household, p_month, 'leftover', p_leftover_cents, v_id);
      return;
    end if;
    if v_parts is not null and v_regle <> 'ask' then
      insert into public.budget_leftover (household_id, months, amount_cents, status, choice, by_rule, created_at)
        values (p_household, array[p_month], p_leftover_cents, 'decided', v_regle, true, p_now)
        returning id into v_id;
      perform private.budget_decide_le_reste(v_id, v_regle, true, p_now);
      return;
    end if;
  end if;
  if v_ouvert.id is not null then
    update public.budget_proposal set state = 'withdrawn', answered_at = p_now where id = v_ouvert.proposal_id and state = 'open';
    update public.budget_leftover
       set amount_cents = v_ouvert.amount_cents + p_leftover_cents, months = v_ouvert.months || p_month, status = 'to_decide',
           proposal_id = null, version = v_ouvert.version + 1
     where id = v_ouvert.id;
    return;
  end if;
  insert into public.budget_leftover (household_id, months, amount_cents, created_at) values (p_household, array[p_month], p_leftover_cents, p_now);
end $$;

-- ── Ce que le foyer en lit ──────────────────────────────────────────────────────────────────────────────
-- Comme 0222, et chaque part dit ce que sa place a déjà repris.
create or replace function private.budget_reste_en_json(p_reste public.budget_leftover, p_ma_place uuid) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_mois public.budget_month;
  v_parts bigint[];
  v_auteur uuid;
  v_derniere public.budget_proposal;
begin
  select * into v_mois from public.budget_month
   where household_id = p_reste.household_id and month = p_reste.months[cardinality(p_reste.months)];
  v_parts := private.budget_parts_du_reste_du_mois(v_mois, p_reste.amount_cents);
  if p_reste.status = 'proposed' then
    select author_seat_id into v_auteur from public.budget_proposal where id = p_reste.proposal_id;
  end if;
  if p_reste.status = 'to_decide' then
    select * into v_derniere from public.budget_proposal
     where household_id = p_reste.household_id and kind = 'leftover' and changes -> 0 ->> 'leftover_id' = p_reste.id::text
     order by created_at desc limit 1;
  end if;
  return jsonb_build_object(
    'id', p_reste.id, 'version', p_reste.version, 'state', p_reste.status,
    'months', (select jsonb_agg(to_char(m, 'YYYY-MM') order by rang) from unnest(p_reste.months) with ordinality as t (m, rang)),
    'amount', private.budget_montant(p_reste.amount_cents),
    'shares', coalesce((select jsonb_agg(jsonb_build_object('seat_id', s.place, 'slot', s.rang_de_place, 'amount', private.budget_montant(v_parts[s.rang]),
                                                           'taken', private.budget_montant(coalesce(
                                                             (select r.taken_cents from public.budget_leftover_share r
                                                               where r.leftover_id = p_reste.id and r.seat_id = s.place), 0)),
                                                           'person', jsonb_build_object('first_name', private.budget_prenom_de_place(s.place),
                                                                                        'is_me', s.place is not distinct from p_ma_place))
                                         order by s.rang)
                          from (select (e ->> 'seat_id')::uuid as place, (e ->> 'slot')::int as rang_de_place, rang
                                  from jsonb_array_elements(v_mois.plan_snapshot -> 'seats') with ordinality as t (e, rang)) s
                         where v_parts is not null), '[]'::jsonb),
    'to_cushion', private.budget_montant(p_reste.amount_cents - coalesce((select sum(p) from unnest(v_parts) as p), 0)::bigint),
    'deduct_month', to_char(private.budget_mois_d_effet(p_reste.household_id), 'YYYY-MM'),
    'choice', p_reste.choice,
    'by_rule', p_reste.by_rule,
    'proposer', case when v_auteur is not null then
                  jsonb_build_object('first_name', private.budget_prenom_de_place(v_auteur), 'is_me', v_auteur = p_ma_place) end,
    'proposal_id', case when p_reste.status = 'proposed' then p_reste.proposal_id end,
    'effective_month', to_char(p_reste.effective_month, 'YYYY-MM'),
    'last_refusal', case when v_derniere.state = 'refused' then
                      jsonb_build_object('choice', v_derniere.changes -> 0 ->> 'choice',
                                         'by', jsonb_build_object('first_name', private.budget_prenom_de_place(v_derniere.answered_by_seat_id),
                                                                  'is_me', v_derniere.answered_by_seat_id = p_ma_place)) end);
end $$;

-- Comme 0222, avec la proposition de règle ouverte et, jusqu'au point suivant, les parts que le dernier point validé a versées au coussin
-- faute d'avoir été reprises (par place).
create or replace function public.budget_reste_courant() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_place uuid;
  v_reste public.budget_leftover;
  v_regle public.budget_proposal;
  v_dernier_point date;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_place := private.budget_ma_place(v_foyer, v_moi);
  if v_place is null then
    return jsonb_build_object('status', 'aucune_place');
  end if;
  v_reste := private.budget_reste_en_cours(v_foyer, public.maintenant());
  select * into v_regle from public.budget_proposal where household_id = v_foyer and state = 'open' and kind = 'leftover_rule';
  v_dernier_point := (select max(month) from public.budget_review where household_id = v_foyer and validated_at is not null);
  return jsonb_build_object('status', 'ok',
    'leftover', case when v_reste.id is not null then private.budget_reste_en_json(v_reste, v_place) end,
    'rule', coalesce((select leftover_rule from public.budget_setting where household_id = v_foyer), 'ask'),
    'rule_proposal', case when v_regle.id is not null then jsonb_build_object(
      'id', v_regle.id, 'rule', v_regle.changes -> 0 ->> 'after',
      'proposer', jsonb_build_object('first_name', private.budget_prenom_de_place(v_regle.author_seat_id), 'is_me', v_regle.author_seat_id = v_place)) end,
    'untaken_to_cushion', (
      select jsonb_build_object('month', to_char(v_dernier_point, 'YYYY-MM'), 'shares', jsonb_agg(jsonb_build_object(
               'seat_id', v.seat_id, 'slot', v.slot, 'amount', private.budget_montant(v.verse),
               'person', jsonb_build_object('first_name', private.budget_prenom_de_place(v.seat_id), 'is_me', v.seat_id = v_place))
             order by v.slot))
        from (select p.seat_id, s.slot, sum(c.delta_cents)::bigint as verse
                from public.budget_cushion c
                join public.budget_leftover_share p on p.id = c.ref
                join public.budget_seat s on s.id = p.seat_id
               where c.household_id = v_foyer and c.kind = 'leftover' and c.month = v_dernier_point
               group by p.seat_id, s.slot) v
      having count(*) > 0));
end $$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_reprise_du_reste(),
  public.budget_propose_la_regle_du_reste(text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_propose_la_regle_du_reste(text) to authenticated;
