-- ═══════════════════════════════════════════════════════════════════════════
-- 0211 · LES VIREMENTS REÇUS (voie Cœur C7b, migration C-M5 ; spec Budget § 7 ; décisions D21, D38, D46, I-8, A-6)
--
-- Un crédit du compte joint rangé comme le virement d'une place compte dans un virement de cette place : le plus ancien qui n'est pas
-- encore reçu et dont le reste attendu a exactement son montant (D46), sinon le plus ancien qui attend encore, sinon le dernier (un
-- surplus, qui reste sur le compte). Seuls comptent les virements préparés avant le crédit : un virement de décembre, préparé le 29
-- novembre, reçoit un crédit du 30. La somme des crédits fait `received` ; le jour où elle atteint le montant est `received_on`.
--
-- Une seule porte : `budget_operation_virement`, un déclencheur sur l'étiquette. Classement, reconnaissance, correction ou réponse à
-- « C'est le tien ? » : tout changement d'étiquette retire le crédit du virement qu'il comptait et l'ajoute à celui qu'il vise, sous le
-- réglage `reception` (0163). Une opération effacée (un compte débranché) laisse le virement reçu : l'argent est arrivé.
--
-- Reconnaître (après une lecture) : un crédit sans règle, d'un seul virement possible, lui est attribué ; deux places possibles, le
-- prénom de la place dans le libellé départage, puis l'annonce, mais seulement si le libellé ne nomme personne du foyer (A-6) ; sinon la
-- question `whose_transfer`, et les deux virements se lisent `tied` (« 1 virement reçu, à départager »). La question ne se tranche que
-- par les réponses de chacun, pour soi seul (`public.budget_attribue_un_virement`) : un « le mien » et un « pas le mien » attribuent ; deux « le mien »
-- contestent ; l'annonce d'une place vaut sa réponse tant qu'elle n'a pas répondu. Chaque réponse, et chaque correction ultérieure d'un
-- virement par l'étiquette, garde son auteur et sa date (`budget_transfer_claim`).
--
-- Redéfinis à signature égale : `private.budget_reconnait_un_virement` (le crochet vide de 0210), `public.budget_etiquette_une_operation`
-- (0210 : la question ouverte ne se tranche pas par une étiquette, une correction de virement est tracée), `private.budget_virements_lus`
-- (0169 : l'état `tied`).
--
-- DROITS : la table en `select` à `authenticated` (lecture du foyer par RLS), aucune écriture directe ; `transfer_id` en `select` à
-- `authenticated` ; la fonction publique à `authenticated` seul ; `private.*` à personne.
-- COMPATIBLE avec l'appli en ligne : une table et une colonne nulle neuves ; les fonctions redéfinies gardent leur signature et leur
-- forme de réponse (l'étiquette gagne le refus `virement_a_departager`, que l'appli en ligne n'atteint pas : elle ne pose pas la question
-- autrement que par ce refus) ; `public.export_my_data()` gagne une clé et un champ.
-- RETOUR ARRIÈRE : `drop trigger budget_operation_virement on public.budget_operation` ; `drop function` des fonctions créées
-- ci-dessous ; `drop table public.budget_transfer_claim` ; `alter table public.budget_operation drop column transfer_id` ; `delete from
-- private.budget_lecteur_inscrit` des trois lignes ajoutées ; `create or replace` de `private.budget_reconnait_un_virement` et
-- `public.budget_etiquette_une_operation` (0210), `private.budget_virements_lus` (0169) et de `public.export_my_data()` (sans la clé ni le
-- champ). Les reçus déjà comptés restent : corriger en avant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Le virement d'un crédit ─────────────────────────────────────────────────────────────────────────────
alter table public.budget_operation
  -- Le virement où ce crédit compte ; nul pour toute autre étiquette.
  add column transfer_id uuid references public.budget_transfer (id) on delete set null,
  add constraint budget_operation_virement check (transfer_id is null or label_kind = 'transfer');
create index budget_operation_virement_idx on public.budget_operation (transfer_id) where transfer_id is not null;
grant select (transfer_id) on table public.budget_operation to authenticated;

-- ── Les réponses à « C'est le tien ? » ──────────────────────────────────────────────────────────────────
create table public.budget_transfer_claim (
  id             uuid primary key default gen_random_uuid(),
  household_id   uuid not null,
  operation_id   uuid not null references public.budget_operation (id) on delete cascade,
  -- La place dont l'auteur dit que c'est le virement ; nulle : « pas le mien ».
  seat_id        uuid,
  author_seat_id uuid not null,
  claimed_at     timestamptz not null,
  constraint budget_transfer_claim_unique unique (operation_id, author_seat_id),
  constraint budget_transfer_claim_place foreign key (seat_id, household_id)
    references public.budget_seat (id, household_id) on delete cascade,
  constraint budget_transfer_claim_auteur foreign key (author_seat_id, household_id)
    references public.budget_seat (id, household_id) on delete cascade
);
create index budget_transfer_claim_place_idx on public.budget_transfer_claim (seat_id, household_id) where seat_id is not null;
create index budget_transfer_claim_auteur_idx on public.budget_transfer_claim (author_seat_id, household_id);

alter table public.budget_transfer_claim enable row level security;
alter table public.budget_transfer_claim force row level security;
create policy budget_transfer_claim_lecture on public.budget_transfer_claim for select to authenticated
  using (household_id = (select public.current_household()));
revoke all on table public.budget_transfer_claim from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_transfer_claim to authenticated;

-- ── Le virement d'une place ─────────────────────────────────────────────────────────────────────────────
-- Le plus ancien virement de la place, préparé au jour du crédit, pas encore reçu, dont le reste attendu est exactement `p_cents` (D46).
create function private.budget_virement_du_montant(p_seat uuid, p_date date, p_cents bigint) returns uuid
language sql stable set search_path = '' as $$
  select t.id from public.budget_transfer t
   where t.seat_id = p_seat and t.received_on is null and t.amount_cents - t.received_cents = p_cents
     and p_date >= public.budget_jour_de_preparation((t.month - interval '1 month')::date)
   order by t.month
   limit 1 $$;

-- Le virement où compte un crédit rangé chez la place : celui de son montant, sinon le plus ancien qui attend encore, sinon le dernier
-- (un surplus). Nul si aucun virement de la place n'était préparé au jour du crédit.
create function private.budget_virement_vise(p_seat uuid, p_date date, p_cents bigint) returns uuid
language sql stable set search_path = '' as $$
  select coalesce(
    private.budget_virement_du_montant(p_seat, p_date, p_cents),
    (select t.id from public.budget_transfer t
      where t.seat_id = p_seat and t.received_on is null
        and p_date >= public.budget_jour_de_preparation((t.month - interval '1 month')::date)
      order by t.month limit 1),
    (select t.id from public.budget_transfer t
      where t.seat_id = p_seat and p_date >= public.budget_jour_de_preparation((t.month - interval '1 month')::date)
      order by t.month desc limit 1)) $$;

-- Ajoute (ou retire, `p_cents` négatif) un crédit à un virement. Atteint, il est reçu le jour du dernier crédit qui le compose : un
-- acompte retiré puis rendu ne rajeunit pas la réception. Il ne l'est plus dès que la somme redescend sous son montant.
create function private.budget_compte_un_credit(p_transfer uuid, p_cents bigint, p_date date) returns void
language plpgsql set search_path = '' as $$
begin
  perform private.budget_autorise('reception', true);
  update public.budget_transfer t
     set received_cents = t.received_cents + p_cents,
         received_on = case when t.received_cents + p_cents < t.amount_cents then null
                            else coalesce(t.received_on,
                                          greatest(p_date, (select max(o.op_date) from public.budget_operation o where o.transfer_id = t.id)))
                       end
   where t.id = p_transfer;
  perform private.budget_autorise('reception', false);
end $$;

create function private.budget_compte_le_virement() returns trigger
language plpgsql set search_path = '' as $$
begin
  if old.transfer_id is not null then
    perform private.budget_compte_un_credit(old.transfer_id, -old.amount_cents, old.op_date);
  end if;
  new.transfer_id := case when new.scope = 'household' and new.label_kind = 'transfer' and new.transfer_seat_id is not null
                          then private.budget_virement_vise(new.transfer_seat_id, new.op_date, new.amount_cents) end;
  if new.transfer_id is not null then
    perform private.budget_compte_un_credit(new.transfer_id, new.amount_cents, new.op_date);
  end if;
  return new;
end $$;
create trigger budget_operation_virement before update of label_kind, transfer_seat_id on public.budget_operation
  for each row when (old.label_kind is distinct from new.label_kind or old.transfer_seat_id is distinct from new.transfer_seat_id)
  execute function private.budget_compte_le_virement();

-- ── Reconnaître (I3, après le classement) ───────────────────────────────────────────────────────────────
-- Les nouveaux crédits du joint sans règle, sans étiquette ou rangés comme un virement : le classement n'a regardé que le mois compté, la
-- reconnaissance regarde tous les virements préparés (D46) et a le dernier mot.
create or replace function private.budget_reconnait_un_virement(p_household uuid, p_new_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
declare
  v_op record;
  v_possibles uuid[];
  v_nommees uuid[];
  v_annoncees uuid[];
  v_place uuid;
begin
  if p_household is null or coalesce(cardinality(p_new_operations), 0) = 0 then
    return;
  end if;
  for v_op in
    select o.id, o.label, o.amount_cents, o.op_date, o.label_kind, o.transfer_seat_id, o.transfer_id from public.budget_operation o
     where o.id = any (p_new_operations) and o.household_id = p_household and o.scope = 'household' and o.amount_cents > 0
       and o.state in ('to_tell', 'proposed') and o.rule_id is null and coalesce(o.label_kind, 'transfer') = 'transfer'
     -- Le même jour, un crédit qui nomme quelqu'un passe d'abord : il libère le montant pour l'autre.
     order by o.op_date,
              exists (select 1 from public.budget_seat s
                       where s.household_id = p_household
                         and coalesce(private.budget_contient(private.budget_normalise(o.label),
                                                              private.budget_normalise(private.budget_prenom_de_place(s.id))), false)) desc,
              o.id
       for update of o
  loop
    -- Le classement a pu compter le crédit dans un virement : il ne doit pas s'écarter lui-même des virements possibles.
    if v_op.transfer_id is not null then
      update public.budget_operation set label_kind = null, transfer_seat_id = null where id = v_op.id;
    end if;
    v_possibles := array(select s.id from public.budget_seat s
                          where s.household_id = p_household
                            and private.budget_virement_du_montant(s.id, v_op.op_date, v_op.amount_cents) is not null);
    if cardinality(v_possibles) = 0 then
      if v_op.transfer_id is not null then
        update public.budget_operation set label_kind = v_op.label_kind, transfer_seat_id = v_op.transfer_seat_id where id = v_op.id;
      end if;
      continue;
    end if;
    v_place := null;
    if cardinality(v_possibles) = 1 then
      v_place := v_possibles[1];
    else
      v_nommees := array(select s.id from public.budget_seat s
                          where s.household_id = p_household
                            and coalesce(private.budget_contient(private.budget_normalise(v_op.label),
                                                                 private.budget_normalise(private.budget_prenom_de_place(s.id))), false));
      v_annoncees := array(select p.id from unnest(v_possibles) as p (id)
                            join public.budget_transfer t on t.id = private.budget_virement_du_montant(p.id, v_op.op_date, v_op.amount_cents)
                           where t.announced_at is not null);
      if cardinality(v_nommees) = 1 and v_nommees[1] = any (v_possibles) then
        v_place := v_nommees[1];
      -- A-6 : un libellé qui nomme quelqu'un du foyer ne s'attribue jamais par l'annonce d'un autre.
      elsif cardinality(v_nommees) = 0 and cardinality(v_annoncees) = 1 then
        v_place := v_annoncees[1];
      end if;
    end if;
    if v_place is null then
      update public.budget_operation
         set state = 'to_tell', label_kind = null, transfer_seat_id = null, estimated = false, household_question = 'whose_transfer'
       where id = v_op.id;
    else
      update public.budget_operation
         set state = 'proposed', label_kind = 'transfer', transfer_seat_id = v_place, estimated = false, household_question = null
       where id = v_op.id;
    end if;
  end loop;
end $$;

-- ── « C'est le tien ? » ─────────────────────────────────────────────────────────────────────────────────
-- La réponse de l'appelant pour un crédit à départager : `p_seat` sa place (« le mien ») ou nulle (« pas le mien ») ; personne ne répond
-- pour l'autre (`pas_ta_place`). Une réponse se change ; chaque place occupée répond une fois, son annonce vaut « le mien » tant
-- qu'elle n'a pas répondu. `outcome` : `waiting` (une place n'a pas répondu), `attributed` (un seul « le mien »), `contested` (deux, ou
-- aucun).
create function public.budget_attribue_un_virement(p_operation uuid, p_seat uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_auteur uuid;
  v_op public.budget_operation;
  v_sans_reponse bigint;
  v_nommees uuid[];
  v_issue text;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_operation is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select s.id into v_auteur from public.budget_seat s where s.household_id = v_foyer and s.person_id = v_personne;
  if v_auteur is null then
    return jsonb_build_object('status', 'aucune_place');
  end if;
  select * into v_op from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'household' and o.state <> 'history' and o.amount_cents > 0
     for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if p_seat is not null and not exists (select 1 from public.budget_seat s where s.id = p_seat and s.household_id = v_foyer) then
    return jsonb_build_object('status', 'place_inconnue');
  end if;
  if p_seat <> v_auteur then
    return jsonb_build_object('status', 'pas_ta_place');
  end if;
  if v_op.household_question is distinct from 'whose_transfer' then
    return jsonb_build_object('status', 'question_close');
  end if;

  insert into public.budget_transfer_claim (household_id, operation_id, seat_id, author_seat_id, claimed_at)
  values (v_foyer, v_op.id, p_seat, v_auteur, public.maintenant())
  on conflict (operation_id, author_seat_id) do update set seat_id = excluded.seat_id, claimed_at = excluded.claimed_at;

  -- La réponse de chaque place occupée ; sans réponse, l'annonce de son virement de ce montant vaut « le mien ». Une correction tracée
  -- par l'étiquette ne se lit pas ici : elle ne s'écrit que sur un crédit sans question.
  select count(*) filter (where not r.a_repondu), array_agg(distinct r.nommee) filter (where r.nommee is not null)
    into v_sans_reponse, v_nommees
    from (select c.id is not null or t.announced_at is not null as a_repondu,
                 case when c.id is not null then c.seat_id when t.announced_at is not null then s.id end as nommee
            from public.budget_seat s
            left join public.budget_transfer_claim c on c.operation_id = v_op.id and c.author_seat_id = s.id
            left join public.budget_transfer t on t.id = private.budget_virement_du_montant(s.id, v_op.op_date, v_op.amount_cents)
           where s.household_id = v_foyer and s.person_id is not null) as r;
  v_issue := case when v_sans_reponse > 0 then 'waiting' when cardinality(v_nommees) = 1 then 'attributed' else 'contested' end;

  if v_issue = 'attributed' then
    update public.budget_operation
       set state = 'proposed', label_kind = 'transfer', transfer_seat_id = v_nommees[1], estimated = false, household_question = null,
           version = version + 1
     where id = v_op.id;
  else
    update public.budget_operation set version = version + 1 where id = v_op.id;
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', v_issue);
end $$;

-- ── L'étiquette (0210) : la question ouverte se tranche par les réponses ; une correction de virement est tracée ───────────────────
create or replace function public.budget_etiquette_une_operation(p_operation uuid, p_kind text, p_ref uuid, p_remember boolean,
                                                                 p_version integer)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_op public.budget_operation;
  v_avant public.budget_operation;
  v_motif text;
  v_regle uuid;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_operation is null or p_kind is null or p_remember is null or p_version is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_op from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'household' and o.state <> 'history'
     for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if not exists (select 1 from private.budget_etiquettes_permises(v_foyer, v_op.amount_cents) e
                  where e.kind = p_kind and e.ref is not distinct from p_ref) then
    return jsonb_build_object('status', 'etiquette_hors_liste');
  end if;
  if v_op.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_op.version);
  end if;
  if v_op.state = 'validated' and private.budget_point_valide(v_foyer, v_op.counted_month) then
    return jsonb_build_object('status', 'mois_valide');
  end if;
  -- Deux virements de ce montant : une seule personne ne range pas le crédit chez l'un d'eux (I-8).
  if v_op.household_question = 'whose_transfer' and p_kind = 'transfer' then
    return jsonb_build_object('status', 'virement_a_departager');
  end if;
  v_avant := v_op;

  -- Une règle de trop annule aussi l'étiquette : la personne qui a demandé de retenir n'a pas un rangement à moitié fait.
  begin
    update public.budget_operation
       set label_kind = p_kind,
           charge_id = case when p_kind in ('post', 'fixed') then p_ref end,
           transfer_seat_id = case when p_kind = 'transfer' then p_ref end,
           estimated = false, rule_id = null, household_question = null,
           counted_month = case when state = 'validated' then counted_month else private.budget_mois_compte(v_foyer, op_date) end,
           state = case when state = 'validated' then 'validated' else 'proposed' end,
           validated_at = case when state = 'validated' then public.maintenant() end,
           validated_by = case when state = 'validated' then v_personne end,
           version = version + 1
     where id = v_op.id
    returning * into v_op;

    if p_remember then
      v_motif := private.budget_motif(v_op.label);
      if private.budget_motif_valide(v_motif) then
        v_regle := private.budget_retient_une_regle(v_foyer, v_motif, p_kind, v_op.charge_id, v_op.transfer_seat_id, 'correction', v_personne);
      end if;
    end if;
  exception when check_violation then
    if sqlerrm <> 'trop_de_regles' then
      raise;
    end if;
    return jsonb_build_object('status', 'trop_de_regles');
  end;

  -- Le virement d'un crédit a changé : qui l'a dit, et quand.
  if 'transfer' in (v_avant.label_kind, p_kind)
     and (v_avant.label_kind, v_avant.transfer_seat_id) is distinct from (v_op.label_kind, v_op.transfer_seat_id) then
    insert into public.budget_transfer_claim (household_id, operation_id, seat_id, author_seat_id, claimed_at)
    select v_foyer, v_op.id, v_op.transfer_seat_id, s.id, public.maintenant()
      from public.budget_seat s where s.household_id = v_foyer and s.person_id = v_personne
    on conflict (operation_id, author_seat_id) do update set seat_id = excluded.seat_id, claimed_at = excluded.claimed_at;
  end if;
  return jsonb_build_object('status', 'ok', 'version', v_op.version, 'retained_rule', v_regle);
end $$;

-- ── Les virements lus (0169) : `tied` ───────────────────────────────────────────────────────────────────
-- `tied` : un crédit à départager a le montant de ce virement ; après `received`, avant `partly_received`.
create or replace function private.budget_virements_lus(p_foyer uuid, p_mois date, p_moi uuid, p_aujourdhui date, p_courant date)
returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_plan public.budget_plan;
  v_base jsonb;
  v_prepare boolean;
  v_prevision jsonb;
  v_a_departager uuid[];
begin
  select * into v_plan from public.budget_plan where household_id = p_foyer;
  select snapshot into v_base from public.budget_plan_baseline where household_id = p_foyer;
  if v_plan.state is distinct from 'posed' or v_base is null or p_mois < v_plan.transfers_from or p_mois < v_plan.tracking_from
     or jsonb_array_length(v_base -> 'seats') <> 2
     or exists (select 1 from jsonb_array_elements(v_base -> 'seats') as e where e ->> 'income_cents' is null) then
    return '[]'::jsonb;
  end if;
  v_prepare := exists (select 1 from public.budget_month where household_id = p_foyer and month = p_mois and prepared_at is not null);
  if not v_prepare then
    v_prevision := private.budget_prevision(p_foyer, p_mois, v_base);
  else
    v_a_departager := array(select private.budget_virement_du_montant(s.id, o.op_date, o.amount_cents)
                              from private.budget_ops_du_foyer(p_foyer) o
                              join public.budget_seat s on s.household_id = p_foyer
                             where o.household_question = 'whose_transfer');
  end if;
  return coalesce((
    select jsonb_agg(jsonb_build_object(
             'id', r.id, 'version', r.version, 'forecast', not v_prepare,
             'calendar', case when not v_prepare then 'forecast' when p_mois > p_courant then 'prepared' else 'open' end,
             'month', to_char(p_mois, 'YYYY-MM'),
             'person', jsonb_build_object('first_name', private.budget_prenom_de_place(r.seat_id), 'is_me', r.seat_id is not distinct from p_moi),
             'amount', private.budget_montant(r.amount_cents),
             'state', case when s.person_id is null then 'waiting_for_partner'
                           when s.share_accepted_at is null then 'to_confirm'
                           when r.received_on is not null then 'received'
                           when r.id = any (v_a_departager) then 'tied'
                           when r.received_cents > 0 then 'partly_received'
                           when r.announced_at is not null then 'announced'
                           when v_prepare and p_aujourdhui > p_mois + 4 then 'late'
                           else 'to_pay' end,
             'announced_at', r.announced_at, 'announced_source', null,
             'received', private.budget_montant(r.received_cents), 'received_on', r.received_on)
           order by (r.seat_id is not distinct from p_moi) desc, s.slot)
      from (select t.id, t.version, t.seat_id, t.amount_cents, t.announced_at, t.received_cents, t.received_on
              from public.budget_transfer t where v_prepare and t.household_id = p_foyer and t.month = p_mois
            union all
            select null::uuid, null::int, f.seat_id, f.amount_cents, null::timestamptz, 0::bigint, null::date
              from jsonb_to_recordset(coalesce(v_prevision, '[]'::jsonb)) as f (seat_id uuid, amount_cents bigint) where not v_prepare) as r
      join public.budget_seat s on s.id = r.seat_id), '[]'::jsonb);
end $$;

-- ── Le registre des lecteurs d'opérations (0210) ────────────────────────────────────────────────────────
insert into private.budget_lecteur_inscrit (signature, perimetre, raison) values
  ('private.budget_reconnait_un_virement(uuid, uuid[])', 'household', 'reconnaître les crédits du joint qu''une lecture apporte'),
  ('private.budget_compte_un_credit(uuid, bigint, date)', 'household', 'dater la réception d''un virement par ses crédits'),
  ('public.budget_attribue_un_virement(uuid, uuid)', 'household', 'répondre à « C''est le tien ? » pour un crédit du joint');

-- ── L'export de la personne connaît les réponses ────────────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_avant constant text := E'\'transfer_seat_id\', o.transfer_seat_id,';
  v_apres constant text := E'\'transfer_seat_id\', o.transfer_seat_id, \'transfer_id\', o.transfer_id,';
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_transfer_claims\', (select coalesce(jsonb_agg(to_jsonb(c)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_transfer_claim c, hh where c.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_transfer_claims%' then
    v_corps := replace(replace(v_corps, v_avant, v_apres), v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_transfer_claims%' or v_corps not like '%''transfer_id'', o.transfer_id%' then
      raise exception 'export_my_data : les opérations ou la fin de la définition n''ont pas été reconnues';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_virement_du_montant(uuid, date, bigint),
  private.budget_virement_vise(uuid, date, bigint),
  private.budget_compte_un_credit(uuid, bigint, date),
  private.budget_compte_le_virement(),
  private.budget_reconnait_un_virement(uuid, uuid[]),
  private.budget_virements_lus(uuid, date, uuid, date, date),
  public.budget_attribue_un_virement(uuid, uuid),
  public.budget_etiquette_une_operation(uuid, text, uuid, boolean, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_attribue_un_virement(uuid, uuid), public.budget_etiquette_une_operation(uuid, text, uuid, boolean, integer)
  to authenticated;
