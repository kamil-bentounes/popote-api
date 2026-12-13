-- ═══════════════════════════════════════════════════════════════════════════
-- 0222 · LE RESTE DU MOIS : PROPOSER, RÉPONDRE, APPLIQUER (voie Cœur C16b, migration C-M12 ; spec Budget § 10 ; B1, B10, B11 ; D45)
--
-- L'un propose une réponse à la question du reste (`public.budget_propose_un_reste`), l'autre l'accepte ou la refuse
-- (`public.budget_repond_a_une_proposition`, 0166), l'auteur peut la retirer (`public.budget_retire_une_proposition`). La proposition du reste a
-- son propre emplacement (0166 : un index pour `plan` et `review`, un pour `leftover` et `leftover_rule`) : elle coexiste avec une proposition de
-- budget. Ce que l'accord applique (`private.budget_decide_le_reste`), sur les parts du dernier mois accumulé, chaque part à l'euro inférieur :
--   « Le reprendre » (`take`) : une part par place (`budget_leftover_share`), mise de côté sur le joint ; aucun virement ne change.
--   « Le garder en coussin » (`cushion`) : tout le reste au registre du coussin ; le reste est appliqué.
--   « Le déduire » (`deduct`) : une déduction par place sur le premier virement pas encore préparé au moment de l'ACCORD (la préparation du
--     29 les consomme, 0163) ; l'argent reste mis de côté jusqu'au 1er du mois visé, et le reste est appliqué au point validé suivant.
--   L'écart d'arrondi de `take` et de `deduct` va au coussin.
-- « Toujours pareil » accepté devient la règle du foyer (`budget_setting.leftover_rule`) : au point suivant, un reste qui pose une question est
-- décidé seul (`by_rule`), sans toucher à une question encore ouverte. Un refus rend la question ; l'auteur lit qui a dit non (`last_refusal`).
-- Viennent avec C16c : proposer de changer la règle, la reprise d'une part par un débit étiqueté, la part non reprise versée au coussin.
--
-- Crochets redéfinis à signature égale : `private.budget_ouvre_le_reste`, `private.budget_reste_en_json`, `private.budget_etat_du_reste`,
-- `public.budget_reste_courant` (0221) ; `private.budget_reponse_du_point`, `public.budget_retire_une_proposition` (0215).
--
-- DROITS : `budget_leftover_share` en `select` à `authenticated` (lecture du foyer par RLS), aucune écriture directe ;
-- `public.budget_propose_un_reste` à `authenticated` seul ; `private.*` à personne.
-- COMPATIBLE avec l'appli en ligne : une table, une colonne à défaut et des fonctions neuves ; les fonctions redéfinies gardent leur signature, et
-- leurs réponses ne gagnent que des clés (`by_rule`, `last_refusal`) ou l'état `decided`, déjà prévu par B1 ; une proposition `leftover` n'a
-- jamais pu naître avant : l'ancienne réponse (`genre_non_pris_en_charge`) ne concernait aucune ligne. `public.export_my_data()` gagne une clé,
-- `private.export_de_la_personne(uuid)` une section.
-- RETOUR ARRIÈRE : `drop function public.budget_propose_un_reste(uuid, text, boolean, int), private.budget_decide_le_reste(uuid, text, boolean,
-- timestamptz), private.budget_reponse_au_reste(public.budget_proposal, text, uuid, timestamptz), private.budget_reste_en_cours(uuid,
-- timestamptz), private.budget_garde_la_part()` ; `drop table public.budget_leftover_share` ; `alter table public.budget_leftover drop column
-- by_rule` ; `create or replace` des fonctions redéfinies avec leurs définitions de 0221 et 0215, de `public.export_my_data()` (sans
-- `budget_leftover_shares`) et de `private.export_de_la_personne(uuid)` (sans la section `budget_leftover_share`). Ce qui a été versé au coussin ou déduit d'un virement préparé est irréversible : corriger en avant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Les parts reprises ──────────────────────────────────────────────────────────────────────────────────
-- « Le reprendre » : la part de chaque place, mise de côté sur le joint jusqu'à ce qu'elle la reprenne (C16c).
create table public.budget_leftover_share (
  id           uuid primary key default gen_random_uuid(),
  leftover_id  uuid not null,
  household_id uuid not null,
  seat_id      uuid not null,
  share_cents  bigint not null check (share_cents > 0),
  taken_cents  bigint not null default 0 check (taken_cents >= 0 and taken_cents <= share_cents),
  taken_on     date,
  constraint budget_leftover_share_une_par_place unique (leftover_id, seat_id),
  constraint budget_leftover_share_reste foreign key (leftover_id, household_id)
    references public.budget_leftover (id, household_id) on delete cascade,
  constraint budget_leftover_share_place foreign key (seat_id, household_id)
    references public.budget_seat (id, household_id) on delete cascade
);
create index budget_leftover_share_foyer_idx on public.budget_leftover_share (household_id);
create index budget_leftover_share_place_idx on public.budget_leftover_share (seat_id, household_id);

alter table public.budget_leftover_share enable row level security;
alter table public.budget_leftover_share force row level security;
create policy budget_leftover_share_lecture on public.budget_leftover_share for select to authenticated
  using (household_id = (select public.current_household()));
revoke all on table public.budget_leftover_share from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_leftover_share to authenticated;

-- Une part ne change ni de reste, ni de place, ni de montant ; seule sa reprise s'écrit.
create function private.budget_garde_la_part() returns trigger
language plpgsql set search_path = '' as $$
begin
  if (new.id, new.leftover_id, new.household_id, new.seat_id, new.share_cents)
     is distinct from (old.id, old.leftover_id, old.household_id, old.seat_id, old.share_cents) then
    raise exception 'part_figee' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_leftover_share_garde before update on public.budget_leftover_share
  for each row execute function private.budget_garde_la_part();

-- Un reste décidé par la règle du foyer, sans proposition.
alter table public.budget_leftover add column by_rule boolean not null default false;

-- ── Appliquer une décision ──────────────────────────────────────────────────────────────────────────────
-- Sous le verrou du foyer que l'appelant tient. Les parts sont celles du dernier mois accumulé, dans l'ordre de ses places ; l'écart d'arrondi
-- va au coussin sous la clé du reste. « Le déduire » vise le premier virement pas encore préparé maintenant (la préparation prend le même
-- verrou). Un reste trop grand pour se partager (`budget_parts_du_reste_du_mois` nul) ne se reprend ni ne se déduit : l'appelant l'a refusé.
create function private.budget_decide_le_reste(p_reste uuid, p_choix text, p_par_regle boolean, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
declare
  v_reste public.budget_leftover;
  v_mois public.budget_month;
  v_parts bigint[];
  v_ecart bigint;
  v_effet date;
begin
  select * into strict v_reste from public.budget_leftover where id = p_reste;
  select * into strict v_mois from public.budget_month
   where household_id = v_reste.household_id and month = v_reste.months[cardinality(v_reste.months)];
  if p_choix <> 'cushion' then
    v_parts := private.budget_parts_du_reste_du_mois(v_mois, v_reste.amount_cents);
    if v_parts is null then
      raise exception 'reste_hors_bornes' using errcode = '23514';
    end if;
  end if;
  if p_choix = 'take' then
    insert into public.budget_leftover_share (leftover_id, household_id, seat_id, share_cents)
    select v_reste.id, v_reste.household_id, (s ->> 'seat_id')::uuid, v_parts[rang]
      from jsonb_array_elements(v_mois.plan_snapshot -> 'seats') with ordinality as t (s, rang)
     where v_parts[rang] > 0;
  elsif p_choix = 'deduct' then
    v_effet := private.budget_mois_d_effet(v_reste.household_id);
    insert into public.budget_transfer_deduction (household_id, seat_id, leftover_id, amount_cents, sign)
    select v_reste.household_id, (s ->> 'seat_id')::uuid, v_reste.id, v_parts[rang], 'deduct'
      from jsonb_array_elements(v_mois.plan_snapshot -> 'seats') with ordinality as t (s, rang)
     where v_parts[rang] > 0;
  end if;
  v_ecart := v_reste.amount_cents - coalesce((select sum(p) from unnest(v_parts) as p), 0);
  if v_ecart > 0 then
    insert into public.budget_cushion (household_id, month, kind, delta_cents, ref)
    values (v_reste.household_id, v_mois.month, 'leftover', v_ecart, v_reste.id);
  end if;
  update public.budget_leftover
     set status = case p_choix when 'cushion' then 'applied' else 'decided' end, choice = p_choix, by_rule = p_par_regle,
         accepted_at = p_now, effective_month = v_effet, version = v_reste.version + 1
   where id = v_reste.id;
end $$;

-- ── Proposer ────────────────────────────────────────────────────────────────────────────────────────────
-- L'un ou l'autre propose une réponse à la question ouverte, sur sa version. Reproposer la même chose rend la même proposition ; l'auteur qui
-- change d'avis retire la sienne et en ouvre une autre ; une proposition de l'autre, ou de règle, attend sa réponse.
create function public.budget_propose_un_reste(p_leftover uuid, p_choice text, p_always boolean, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_place uuid;
  v_reste public.budget_leftover;
  v_ouverte public.budget_proposal;
  v_mois public.budget_month;
  v_parts bigint[];
  v_id uuid;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_choice is null or p_choice not in ('take', 'cushion', 'deduct') or p_always is null then
    return jsonb_build_object('status', 'choix_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  v_place := private.budget_ma_place(v_foyer, auth.uid());
  if v_place is null then
    return jsonb_build_object('status', 'aucune_place');
  end if;
  select * into v_reste from public.budget_leftover where id = p_leftover and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'reste_inconnu');
  end if;
  if v_reste.status in ('decided', 'applied') then
    return jsonb_build_object('status', 'reste_decide');
  end if;
  select * into v_ouverte from public.budget_proposal
   where household_id = v_foyer and state = 'open' and kind in ('leftover', 'leftover_rule');
  if v_ouverte.id is not null and v_ouverte.id = v_reste.proposal_id and v_ouverte.author_seat_id = v_place
     and v_ouverte.changes -> 0 ->> 'choice' = p_choice and (v_ouverte.changes -> 0 ->> 'always')::boolean = p_always then
    return jsonb_build_object('status', 'ok', 'version', v_reste.version, 'proposal_id', v_ouverte.id, 'replayed', true);
  end if;
  if v_ouverte.id is not null and (v_ouverte.id is distinct from v_reste.proposal_id or v_ouverte.author_seat_id <> v_place) then
    return jsonb_build_object('status', 'proposition_en_cours');
  end if;
  if p_version is null or p_version <> v_reste.version then
    return jsonb_build_object('status', 'reste_perime', 'version', v_reste.version);
  end if;
  if (select state from public.budget_plan where household_id = v_foyer) <> 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  select * into v_mois from public.budget_month where household_id = v_foyer and month = v_reste.months[cardinality(v_reste.months)];
  if p_choice <> 'cushion' then
    v_parts := private.budget_parts_du_reste_du_mois(v_mois, v_reste.amount_cents);
    if v_parts is null then
      return jsonb_build_object('status', 'reste_hors_bornes');
    end if;
  end if;
  if v_ouverte.id is not null then
    update public.budget_proposal set state = 'withdrawn', answered_at = v_now, answered_by_seat_id = v_place where id = v_ouverte.id;
  end if;
  insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)
  values (v_foyer, 'leftover', v_place, (select version from public.budget_plan_baseline where household_id = v_foyer),
          jsonb_build_array(jsonb_build_object(
            'type', 'leftover', 'leftover_id', v_reste.id, 'choice', p_choice, 'always', p_always,
            'months', (select jsonb_agg(to_char(m, 'YYYY-MM') order by rang) from unnest(v_reste.months) with ordinality as t (m, rang)),
            'amount_cents', v_reste.amount_cents,
            'shares', coalesce((select jsonb_agg(jsonb_build_object('seat_id', s ->> 'seat_id', 'amount_cents', v_parts[rang]) order by rang)
                                  from jsonb_array_elements(v_mois.plan_snapshot -> 'seats') with ordinality as t (s, rang)
                                 where v_parts is not null), '[]'::jsonb),
            'to_cushion_cents', v_reste.amount_cents - coalesce((select sum(p) from unnest(v_parts) as p), 0))))
  returning id into v_id;
  update public.budget_leftover set status = 'proposed', proposal_id = v_id, version = v_reste.version + 1
   where id = v_reste.id
  returning * into v_reste;
  return jsonb_build_object('status', 'ok', 'version', v_reste.version, 'proposal_id', v_id, 'replayed', false);
end $$;

-- ── Répondre, retirer ───────────────────────────────────────────────────────────────────────────────────
-- La réponse de l'autre à une proposition du reste (0166 a vérifié la proposition, ouverte, et que l'autre répond ; 0215 que le plan est posé).
-- Acceptée : le reste est décidé, et « Toujours pareil » devient la règle. Refusée : la question revient.
create function private.budget_reponse_au_reste(p_proposition public.budget_proposal, p_reponse text, p_place uuid, p_now timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_reste public.budget_leftover;
  v_choix constant text := p_proposition.changes -> 0 ->> 'choice';
begin
  select * into strict v_reste from public.budget_leftover where proposal_id = p_proposition.id and status = 'proposed';
  if p_reponse = 'accept' then
    perform private.budget_decide_le_reste(v_reste.id, v_choix, false, p_now);
    if (p_proposition.changes -> 0 ->> 'always')::boolean then
      insert into public.budget_setting (household_id, leftover_rule) values (p_proposition.household_id, v_choix)
      on conflict (household_id) do update
        set leftover_rule = excluded.leftover_rule, version = public.budget_setting.version + 1;
    end if;
  else
    update public.budget_leftover set status = 'to_decide', proposal_id = null, version = v_reste.version + 1 where id = v_reste.id;
  end if;
  update public.budget_proposal
     set state = case p_reponse when 'accept' then 'accepted' else 'refused' end, answered_at = p_now, answered_by_seat_id = p_place,
         effective_month = (select effective_month from public.budget_leftover where id = v_reste.id)
   where id = p_proposition.id;
  return jsonb_build_object('status', 'ok', 'state', case p_reponse when 'accept' then 'accepted' else 'refused' end);
end $$;

-- Comme 0215, et une proposition du reste trouve sa réponse.
create or replace function private.budget_reponse_du_point(p_id uuid, p_reponse text, p_place uuid) returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_proposition public.budget_proposal;
  v_revue public.budget_review;
  v_now constant timestamptz := public.maintenant();
begin
  select * into v_proposition from public.budget_proposal where id = p_id;
  if v_proposition.kind not in ('review', 'leftover') then
    return jsonb_build_object('status', 'genre_non_pris_en_charge');
  end if;
  if (select state from public.budget_plan where household_id = v_proposition.household_id) <> 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  if v_proposition.kind = 'leftover' then
    return private.budget_reponse_au_reste(v_proposition, p_reponse, p_place, v_now);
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

-- Comme 0215, et le retrait d'une proposition du reste rend la question.
create or replace function public.budget_retire_une_proposition(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_proposition public.budget_proposal;
  v_revue public.budget_review;
  v_moi uuid;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_proposition from public.budget_proposal where id = p_id and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'proposition_inconnue');
  end if;
  v_moi := private.budget_ma_place(v_foyer, v_personne);
  if v_moi is distinct from v_proposition.author_seat_id then
    return jsonb_build_object('status', 'seul_l_auteur_retire');
  end if;
  if v_proposition.state = 'withdrawn' then
    return jsonb_build_object('status', 'ok', 'state', 'withdrawn', 'replayed', true);
  end if;
  if v_proposition.state <> 'open' then
    return jsonb_build_object('status', 'proposition_close', 'state', v_proposition.state);
  end if;
  if v_proposition.kind = 'plan' then
    if (select state from public.budget_plan where household_id = v_foyer) <> 'posed' then
      return jsonb_build_object('status', 'plan_non_pose');
    end if;
    perform private.budget_restaure_la_baseline(v_foyer);
  end if;
  if v_proposition.kind = 'review' then
    select * into v_revue from public.budget_review where proposal_id = p_id;
    if v_revue.validated_at is not null then
      return jsonb_build_object('status', 'point_valide');
    end if;
    perform private.budget_leve_la_decision(v_revue.id, v_moi, public.maintenant());
    return jsonb_build_object('status', 'ok', 'state', 'withdrawn');
  end if;
  if v_proposition.kind = 'leftover' then
    update public.budget_leftover set status = 'to_decide', proposal_id = null, version = version + 1
     where proposal_id = p_id and status = 'proposed';
  end if;
  update public.budget_proposal set state = 'withdrawn', answered_at = public.maintenant(), answered_by_seat_id = v_moi,
         effective_month = private.budget_mois_d_effet(v_foyer) where id = p_id;
  return jsonb_build_object('status', 'ok', 'state', 'withdrawn');
end $$;

-- ── La question naît, ou la règle décide ────────────────────────────────────────────────────────────────
-- Comme 0221, sous le verrou du foyer que l'appelant tient, et d'abord : un « Le déduire » dont le mois visé a commencé est appliqué (le virement
-- plus bas est parti, rien n'est plus mis de côté). Avec une règle, un reste qui poserait une question est décidé seul, même si une question
-- plus ancienne attend encore sa réponse ; sans règle, il s'y ajoute.
create or replace function private.budget_ouvre_le_reste(p_household uuid, p_month date, p_leftover_cents bigint, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
declare
  v_regle constant text := coalesce((select leftover_rule from public.budget_setting where household_id = p_household), 'ask');
  v_ouvert public.budget_leftover;
  v_mois public.budget_month;
  v_parts bigint[];
  v_id uuid;
begin
  update public.budget_leftover set status = 'applied', version = version + 1
   where household_id = p_household and status = 'decided' and choice = 'deduct'
     and effective_month <= date_trunc('month', p_now at time zone 'Europe/Paris')::date;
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
-- Le reste que le foyer voit : la question ouverte, sinon le dernier reste décidé dont l'argent attend encore (une part à reprendre, ou un
-- virement déduit dont le mois n'a pas commencé).
create function private.budget_reste_en_cours(p_foyer uuid, p_now timestamptz) returns public.budget_leftover
language sql stable set search_path = '' as $$
  select l.* from public.budget_leftover l
   where l.household_id = p_foyer
     and (l.status in ('to_decide', 'proposed')
          or l.status = 'decided'
             and (l.choice = 'take' or l.effective_month > date_trunc('month', p_now at time zone 'Europe/Paris')::date))
   order by l.status in ('to_decide', 'proposed') desc, l.created_at desc
   limit 1 $$;

-- Comme 0221 ; la proposition et son auteur ne se lisent que tant qu'elle est ouverte ; le dernier refus se lit tant que la question revient.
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

-- Le bloc de B1 : ce qui est mis de côté sur le joint, la question à décider, les parts pas encore reprises, les déductions dont le mois n'a pas
-- commencé ; et le reste en cours.
create or replace function private.budget_etat_du_reste(p_foyer uuid, p_personne uuid, p_now timestamptz) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_regle constant text := coalesce((select leftover_rule from public.budget_setting where household_id = p_foyer), 'ask');
  v_mois_courant constant date := date_trunc('month', p_now at time zone 'Europe/Paris')::date;
  v_reste constant public.budget_leftover := private.budget_reste_en_cours(p_foyer, p_now);
  v_a_decider bigint;
  v_a_reprendre bigint;
  v_a_deduire bigint;
begin
  v_a_decider := coalesce((select amount_cents from public.budget_leftover where household_id = p_foyer and status in ('to_decide', 'proposed')), 0);
  v_a_reprendre := coalesce((select sum(p.share_cents - p.taken_cents) from public.budget_leftover_share p
                               join public.budget_leftover l on l.id = p.leftover_id
                              where l.household_id = p_foyer and l.status = 'decided' and l.choice = 'take'), 0);
  v_a_deduire := coalesce((select sum(d.amount_cents) from public.budget_transfer_deduction d
                             join public.budget_leftover l on l.id = d.leftover_id
                            where l.household_id = p_foyer and l.status = 'decided' and l.choice = 'deduct'
                              and l.effective_month > v_mois_courant), 0);
  return jsonb_build_object(
    'set_aside', jsonb_build_object('total_cents', v_a_decider + v_a_reprendre + v_a_deduire, 'leftover_to_decide_cents', v_a_decider,
                                    'to_take_cents', v_a_reprendre, 'to_deduct_cents', v_a_deduire),
    'leftover', case when v_reste.id is null
                     then jsonb_build_object('state', 'none', 'months', '[]'::jsonb, 'amount', null, 'shares', '[]'::jsonb, 'choice', null,
                                             'proposer', null, 'effective_month', null, 'rule', v_regle)
                     else private.budget_reste_en_json(v_reste, private.budget_ma_place(p_foyer, p_personne))
                          || jsonb_build_object('rule', v_regle) end);
end $$;

-- Comme 0221, avec le reste en cours : la question ouverte, sinon le dernier reste décidé dont l'argent attend.
create or replace function public.budget_reste_courant() returns jsonb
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
  v_reste := private.budget_reste_en_cours(v_foyer, public.maintenant());
  return jsonb_build_object('status', 'ok',
                            'leftover', case when v_reste.id is not null then private.budget_reste_en_json(v_reste, v_place) end,
                            'rule', coalesce((select leftover_rule from public.budget_setting where household_id = v_foyer), 'ask'));
end $$;

-- ── L'export de la personne connaît les parts du reste ──────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_leftover_shares\', (select coalesce(jsonb_agg(to_jsonb(p) order by p.leftover_id, p.seat_id), \'[]\'::jsonb)\n'
    || E'                                   from public.budget_leftover_share p, hh where p.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_leftover_shares%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_leftover_shares%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- La copie de la personne (0184) porte ses propres parts, comme ses déductions : le garde-fou de l'export l'exige.
do $migration$
declare
  v_corps text := pg_get_functiondef('private.export_de_la_personne(uuid)'::regprocedure);
  v_fin constant text := E'  )\n  select l.section, l.seq, l.payload from lignes l';
  v_ajout constant text :=
    E'    union all\n'
    || E'    select \'budget_leftover_share\', row_number() over (order by r.leftover_id, r.id),\n'
    || E'           jsonb_build_object(\'id\', r.id, \'leftover_id\', r.leftover_id, \'share_cents\', r.share_cents,\n'
    || E'                              \'taken_cents\', r.taken_cents, \'taken_on\', r.taken_on)\n'
    || E'      from public.budget_leftover_share r join public.budget_seat s on s.id = r.seat_id\n'
    || E'     where s.person_id = p_person\n';
begin
  if v_corps not like '%''budget_leftover_share''%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%''budget_leftover_share''%' then
      raise exception 'export_de_la_personne : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_garde_la_part(),
  private.budget_decide_le_reste(uuid, text, boolean, timestamptz),
  private.budget_reponse_au_reste(public.budget_proposal, text, uuid, timestamptz),
  private.budget_reste_en_cours(uuid, timestamptz),
  public.budget_propose_un_reste(uuid, text, boolean, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_propose_un_reste(uuid, text, boolean, int) to authenticated;
