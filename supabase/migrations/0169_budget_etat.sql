-- ═══════════════════════════════════════════════════════════════════════════
-- 0169 · L'ÉTAT DU BUDGET EN UNE LECTURE ET LA TUILE (voie Cœur C5, migration C-M3b ; spec Budget § 6, § 13 ; B1, I6 ; D20 à D22, D35 à D38, D46)
--
-- `public.budget_etat()` rend tout ce que l'écran Budget lit, en un appel : la mise en place, la part à confirmer, la proposition à accepter, la
-- bulle (une seule chose à faire), « Pour finir le mois », les deux virements (du mois et du suivant), les postes, les charges fixes, la banque,
-- la tuile. Elle OUVRE le mois courant (idempotent, une écriture la première fois) puis lit ; `private.etat_monde_budget` (I6) rend la tuile
-- seule, en lecture seule : si le mois n'est pas ouvert, elle lit la prévision, jamais une ligne de mois.
--
-- Le calcul est fait UNE fois, dans `private.budget_etat_calcule` (stable) ; la bulle et la tuile ne trient rien d'autre que des faits, dans deux
-- fonctions pures (`private.budget_la_bulle`, `private.budget_la_tuile`). Aucun texte rédigé : des codes, des nombres, des prénoms et des noms.
--
-- LES CROCHETS. Cette tâche ne lit que ce qui existe (le plan, les places, les charges, les mois, les virements, le coussin, les propositions).
-- Six fonctions rendent le reste, neutre tant que la tâche qui possède les tables ne les remplace pas par `create or replace` (même signature,
-- même forme de réponse) : `budget_etat_banque` (K3, K5 : la banque et la lecture), `budget_etat_operations` (C6 : à ranger, postes, charges
-- vues), `budget_etat_avances` (C8), `budget_etat_du_point` (C9), `budget_etat_du_reste` (C16 : mis de côté et reste), `budget_etat_du_perso` (C15a).
--
-- Précisions du contrat des crochets : `bank.state` dit aussi `expiring`, `stopped` et `unreachable` (la bulle d'accès passe avant la panne) ;
-- `reading.connected` reste vrai tant qu'un compte joint est lu ; `pending_debit_cents` est positif et vaut 0 quand le solde rendu est un solde
-- disponible ; `set_aside.total_cents` ne compte PAS le virement du mois suivant déjà reçu (cette lecture l'ajoute), mais compte le reste à décider
-- et le reste décidé pas encore repris ; `expenses_noted_cents` inclut les charges fixes vues ; `spent_by_post` est indexé par identifiant de
-- charge (texte) et ne compte que le validé ; `du_point.month` est un jour (le 1er du mois bouclé). Une clé de liste absente vaut une liste vide.
-- `private.budget_virements_lus` n'est pas un crochet : `tied` (C7) et `announced_source` (C7, C15c) s'y brancheront par `create or replace`.
--
-- L'ACCEPTATION D'OFFICE (revue de C4d) : un changement du plan n'est accepté d'office que s'il ne change le virement de personne d'autre que son
-- auteur, PART ET MANQUE D'ÉCHÉANCE compris, sur les douze mois à venir (`budget_pose_un_changement`, redéfinie).
--
-- DROITS : `budget_etat()` à `authenticated` seul ; les fonctions de `private`, à personne (la définition `security definer` les appelle).
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves ; seule `private.budget_pose_un_changement(uuid, uuid, jsonb)` (0166) est redéfinie à
-- signature égale.
-- RETOUR ARRIÈRE : `drop function` de chaque fonction ci-dessous, puis `create or replace private.budget_pose_un_changement` avec la définition de 0166.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Les crochets : ce que les tâches suivantes remplacent ───────────────────────────────────────────────
-- La banque : `bank` (la forme de B1) et `reading` (ce que le bloc du haut lit : connecté, fraîcheur, solde comptable, débits en attente, les
-- charges fixes en attente chez la banque, lecture partielle). K3 et K5 les remplacent ; `access` se lit dans `bank.state` (`expiring`, `stopped`).
create function private.budget_etat_banque(p_foyer uuid, p_personne uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
    'bank', jsonb_build_object('state', 'none', 'bank_name', null, 'granted_by', null, 'valid_until', null, 'access_days_left', null,
                               'can_take_over', false, 'unreachable_since', null, 'consents', '[]'::jsonb),
    'reading', jsonb_build_object('connected', false, 'read_state', 'none', 'read_at', null, 'balance_cents', null, 'balance_kind', null,
                                  'pending_debit_cents', 0, 'pending_charge_ids', '[]'::jsonb, 'partial', false)) $$;

-- Les opérations : ce qui est à ranger (foyer, et celles de la personne seule : D48), la dépense validée de chaque poste, les charges fixes dont
-- l'opération est validée, les dépenses notées du mois. C6 le remplace.
create function private.budget_etat_operations(p_foyer uuid, p_personne uuid, p_mois date) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('household', 0, 'personal_mine', 0, 'pending_at_bank', 0, 'spent_by_post', '{}'::jsonb,
                            'validated_fixed_ids', '[]'::jsonb, 'expenses_noted_cents', 0) $$;

-- Les avances : celles du mois (la forme de B1), celles à confirmer, les doubles paiements, les charges avancées (leur réserve vaut 0). C8.
create function private.budget_etat_avances(p_foyer uuid, p_personne uuid, p_mois date) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('advances', '[]'::jsonb, 'to_confirm', '[]'::jsonb, 'double_payments', '[]'::jsonb, 'advanced_charge_ids', '[]'::jsonb) $$;

-- Le point du mois : `state` ∈ `not_due`, `due`, `done`, `defaulted` ; `month` (celui qu'on boucle), `months` (combien de mois à boucler),
-- `reason` ∈ `review`, `leftover`, `figures_read_at`. C9.
create function private.budget_etat_du_point(p_foyer uuid, p_mois date, p_now timestamptz) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('state', 'not_due', 'month', null, 'months', 0, 'defaulted', false, 'reason', 'review', 'figures_read_at', null) $$;

-- Le reste du mois et ce qui est mis de côté (D45) : `set_aside` en centimes, `leftover` dans la forme de B1. C16.
create function private.budget_etat_du_reste(p_foyer uuid, p_personne uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
    'set_aside', jsonb_build_object('total_cents', 0, 'leftover_to_decide_cents', 0, 'to_take_cents', 0, 'to_deduct_cents', 0),
    'leftover', jsonb_build_object('state', 'none', 'months', '[]'::jsonb, 'amount', null, 'shares', '[]'::jsonb, 'choice', null, 'proposer', null,
                                   'effective_month', null, 'rule', 'ask')) $$;

-- Les comptes perso : une ligne « Mon compte », jamais un montant ni un agrégat du foyer. C15a.
create function private.budget_etat_du_perso(p_foyer uuid, p_personne uuid) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('any_connected', false, 'mine', jsonb_build_object('connected', false, 'to_sort', 0, 'read_state', 'none'),
                            'partner', jsonb_build_object('connected', false)) $$;

-- ── Petites aides ───────────────────────────────────────────────────────────────────────────────────────
create function private.budget_montant(p_cents bigint) returns jsonb
language sql immutable set search_path = '' as $$
  select case when p_cents is null then null else jsonb_build_object('amount_cents', p_cents, 'currency', 'EUR') end $$;

create function private.budget_prenom_de_place(p_place uuid) returns text
language sql stable set search_path = '' as $$
  select coalesce(u.display_name, s.display_name)
    from public.budget_seat s left join public.user_profile u on u.id = s.person_id where s.id = p_place $$;

create function private.budget_uuids(p_json jsonb) returns uuid[]
language sql immutable set search_path = '' as $$
  select coalesce(array(select e::uuid from jsonb_array_elements_text(case when jsonb_typeof(p_json) = 'array' then p_json else '[]'::jsonb end) as e),
                  '{}'::uuid[]) $$;

-- ── La bulle et la tuile : des fonctions pures sur des faits ────────────────────────────────────────────
-- Faits : `etat` (`not_posed`, `drafting`, `posed`, `paused`), `acces` (`ok`, `renew`, `stopped`) et `jours`, `part_a_confirmer`,
-- `changement_a_repondre`, `point` (nul, ou `{month, months}`), `virements` (les miens, à regarder dans l'ordre : `{month, state, amount_cents,
-- other_state, since}`), `a_ranger`, `muette` (la banque ne répond pas), `perimee` (dernière lecture réussie de plus de 24 h), `commence`,
-- `starts_on`, `remaining_cents`, `month`.
-- Bulle (spec § 6) : `paused` d'abord, puis les neuf priorités ; la proposition de l'autre est au rang 2.
create function private.budget_la_bulle(p_faits jsonb) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare
  v_vide constant jsonb := jsonb_build_object('amount', null, 'count', null, 'days', null, 'other_already_paid', false, 'months', null,
                                              'month', null, 'late', false, 'since', null);
  v_virement jsonb;
  v_etat text;
  v_autre text;
begin
  if p_faits ->> 'etat' = 'paused' then
    return v_vide || jsonb_build_object('situation', 'paused');
  end if;
  if p_faits ->> 'acces' = 'renew' then
    return v_vide || jsonb_build_object('situation', 'bank_access_expiring', 'days', p_faits -> 'jours');
  elsif p_faits ->> 'acces' = 'stopped' then
    return v_vide || jsonb_build_object('situation', 'bank_access_stopped');
  end if;
  if coalesce((p_faits ->> 'part_a_confirmer')::boolean, false) then
    return v_vide || jsonb_build_object('situation', 'share_to_confirm');
  elsif coalesce((p_faits ->> 'changement_a_repondre')::boolean, false) then
    return v_vide || jsonb_build_object('situation', 'plan_change_to_answer');
  end if;
  if jsonb_typeof(p_faits -> 'point') = 'object' then
    return v_vide || jsonb_build_object('situation', 'month_review', 'month', p_faits -> 'point' -> 'month',
                                        'months', p_faits -> 'point' -> 'months');
  end if;
  for v_virement in select e from jsonb_array_elements(coalesce(p_faits -> 'virements', '[]'::jsonb)) as e loop
    if v_virement ->> 'state' in ('to_pay', 'late') then
      return v_vide || jsonb_build_object(
        'situation', 'transfer_due', 'amount', private.budget_montant((v_virement ->> 'amount_cents')::bigint),
        'late', v_virement ->> 'state' = 'late', 'other_already_paid', v_virement ->> 'other_state' = 'received',
        'month', v_virement -> 'month', 'since', v_virement -> 'since');
    end if;
  end loop;
  for v_virement in select e from jsonb_array_elements(coalesce(p_faits -> 'virements', '[]'::jsonb)) as e loop
    if v_virement ->> 'state' in ('announced', 'partly_received') then
      return v_vide || jsonb_build_object('situation', 'transfer_announced', 'amount', private.budget_montant((v_virement ->> 'amount_cents')::bigint),
                                          'month', v_virement -> 'month');
    end if;
  end loop;
  for v_virement in select e from jsonb_array_elements(coalesce(p_faits -> 'virements', '[]'::jsonb)) as e loop
    v_etat := v_virement ->> 'state';
    v_autre := v_virement ->> 'other_state';
    if v_etat = 'received' and v_autre in ('to_pay', 'late', 'announced', 'partly_received') then
      return v_vide || jsonb_build_object('situation', 'transfer_received_other_pending',
                                          'amount', private.budget_montant((v_virement ->> 'amount_cents')::bigint), 'month', v_virement -> 'month');
    end if;
  end loop;
  if coalesce((p_faits ->> 'a_ranger')::int, 0) > 0 then
    return v_vide || jsonb_build_object('situation', 'to_sort', 'count', (p_faits ->> 'a_ranger')::int);
  end if;
  if coalesce((p_faits ->> 'muette')::boolean, false) then
    return v_vide || jsonb_build_object('situation', 'bank_unreachable');
  end if;
  return v_vide || jsonb_build_object('situation', 'all_sorted');
end $$;

-- Tuile (spec § 13) : dix états, dans l'ordre ; aucun montant avec `bank_stale` ni `not_started` ; jamais de mise en avant.
create function private.budget_la_tuile(p_faits jsonb) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare
  v_virement jsonb;
begin
  if p_faits ->> 'etat' in ('not_posed', 'drafting') then
    return jsonb_build_object('state', 'not_set');
  end if;
  if p_faits ->> 'etat' = 'paused' then
    return jsonb_build_object('state', 'paused');
  end if;
  if p_faits ->> 'acces' in ('renew', 'stopped') then
    return jsonb_build_object('state', 'bank_access', 'reason', p_faits ->> 'acces');
  end if;
  if coalesce((p_faits ->> 'part_a_confirmer')::boolean, false) then
    return jsonb_build_object('state', 'share_to_confirm', 'reason', 'share');
  elsif coalesce((p_faits ->> 'changement_a_repondre')::boolean, false) then
    return jsonb_build_object('state', 'share_to_confirm', 'reason', 'change');
  end if;
  if jsonb_typeof(p_faits -> 'point') = 'object' then
    return jsonb_build_object('state', 'monthly_review', 'month', p_faits -> 'point' -> 'month');
  end if;
  for v_virement in select e from jsonb_array_elements(coalesce(p_faits -> 'virements', '[]'::jsonb)) as e loop
    if v_virement ->> 'state' in ('to_pay', 'late') then
      return jsonb_build_object('state', 'transfer_due', 'amount_cents', (v_virement ->> 'amount_cents')::bigint,
                                'late', v_virement ->> 'state' = 'late');
    end if;
  end loop;
  if coalesce((p_faits ->> 'a_ranger')::int, 0) > 0 then
    return jsonb_build_object('state', 'to_sort', 'count', (p_faits ->> 'a_ranger')::int);
  end if;
  if coalesce((p_faits ->> 'perimee')::boolean, false) then
    return jsonb_build_object('state', 'bank_stale');
  end if;
  if not coalesce((p_faits ->> 'commence')::boolean, true) then
    return jsonb_build_object('state', 'not_started', 'starts_on', p_faits -> 'starts_on');
  end if;
  return jsonb_build_object('state', 'remaining', 'remaining_cents', p_faits -> 'remaining_cents', 'month', p_faits -> 'month');
end $$;

-- ── Les lignes du mois et les virements, tels qu'on les lit ─────────────────────────────────────────────
-- Les lignes d'un mois : celles du mois gelé s'il existe, sinon celles que la baseline donnerait. Chaque charge fixe a UNE réserve (spec § 4) :
-- 0 quand son opération est vue, qu'elle est avancée (`p_passees`), ou en attente chez la banque (`p_passees` aussi).
create function private.budget_lignes_lues(p_foyer uuid, p_mois date, p_passees uuid[])
returns table (charge_id uuid, label text, nature text, period text, due_month smallint, amount_cents bigint, monthly_cents bigint,
               topup_cents bigint, reserve_cents bigint, due_ym text, tombe_ce_mois boolean)
language sql stable set search_path = '' as $$
  with source as (
    select l.charge_id, l.label, l.nature, l.period, l.due_month, l.amount_cents, l.monthly_cents, l.topup_cents, l.seen_operation_id
      from public.budget_month_line l join public.budget_month b on b.id = l.month_id
     where b.household_id = p_foyer and b.month = p_mois
    union all
    select l.charge_id, l.label, l.nature, l.period, l.due_month, l.amount_cents, l.monthly_cents, l.topup_cents, null::uuid
      from private.budget_lignes_du_mois(p_foyer, p_mois, (select snapshot from public.budget_plan_baseline where household_id = p_foyer), false) as l
     where not exists (select 1 from public.budget_month b where b.household_id = p_foyer and b.month = p_mois)
  ), avec_echeance as (
    select s.*, case s.period when 'quarter' then 3 when 'year' then 12 else 1 end as cycle,
           case when s.period = 'month' then 0
                else ((s.due_month - extract(month from p_mois)::int) % (case s.period when 'quarter' then 3 else 12 end)
                      + (case s.period when 'quarter' then 3 else 12 end)) % (case s.period when 'quarter' then 3 else 12 end) end as dans
      from source s
  )
  select a.charge_id, a.label, a.nature, a.period, a.due_month, a.amount_cents, a.monthly_cents, a.topup_cents,
         case when a.nature = 'fixed'
              then public.budget_reserve(a.amount_cents, a.period, a.due_month::int, extract(month from p_mois)::int,
                                         a.seen_operation_id is not null or a.charge_id = any (p_passees))
              else 0 end,
         to_char((p_mois + (a.dans || ' months')::interval)::date, 'YYYY-MM'), a.dans = 0
    from avec_echeance a $$;

-- Les virements d'un mois pour la personne : ceux qui sont préparés, sinon la prévision tirée de la baseline (`forecast`). Vide avant le début des
-- virements, hors d'un budget posé, ou sans deux places aux revenus dits. La personne d'abord. `state` : la place sans personne attend (`waiting_for_partner`),
-- une place sans accord est `to_confirm`, puis `received`, `partly_received`, `announced`, `late` (après le 5), `to_pay`.
create function private.budget_virements_lus(p_foyer uuid, p_mois date, p_moi uuid, p_aujourdhui date, p_courant date) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_plan public.budget_plan;
  v_base jsonb;
  v_prepare boolean;
  v_prevision jsonb;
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

-- ── Le calcul : B1 sans rien écrire ─────────────────────────────────────────────────────────────────────
create function private.budget_etat_calcule(p_personne uuid, p_foyer uuid, p_now timestamptz) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_aujourdhui constant date := (p_now at time zone 'Europe/Paris')::date;
  v_mois constant date := date_trunc('month', v_aujourdhui)::date;
  v_suivant constant date := (v_mois + interval '1 month')::date;
  v_precedent constant date := (v_mois - interval '1 month')::date;
  v_plan public.budget_plan;
  v_etat text;
  v_base jsonb;
  v_moi public.budget_seat;
  v_autre public.budget_seat;
  v_proposition public.budget_proposal;
  v_a_confirmer boolean := false;
  v_a_repondre boolean := false;
  v_commence boolean := false;
  v_banque jsonb := private.budget_etat_banque(p_foyer, p_personne, p_now);
  v_lecture jsonb := v_banque -> 'reading';
  v_ops jsonb := private.budget_etat_operations(p_foyer, p_personne, v_mois);
  v_avances jsonb := private.budget_etat_avances(p_foyer, p_personne, v_mois);
  v_point jsonb := private.budget_etat_du_point(p_foyer, v_mois, p_now);
  v_reste jsonb := private.budget_etat_du_reste(p_foyer, p_personne, p_now);
  v_perso jsonb := private.budget_etat_du_perso(p_foyer, p_personne);
  v_courants jsonb := '[]'::jsonb;
  v_precedents jsonb := '[]'::jsonb;
  v_suivants jsonb := '[]'::jsonb;
  v_suivant_prepare boolean := false;
  v_prets boolean := false;
  v_focus text := 'current';
  v_prepare_le date;
  v_connecte boolean := coalesce((v_lecture ->> 'connected')::boolean, false);
  v_passees uuid[] := private.budget_uuids(v_lecture -> 'pending_charge_ids') || private.budget_uuids(v_avances -> 'advanced_charge_ids');
  v_vues uuid[] := private.budget_uuids(v_ops -> 'validated_fixed_ids') || private.budget_uuids(v_avances -> 'advanced_charge_ids');
  v_reserve bigint := 0;
  v_reserves jsonb := '[]'::jsonb;
  v_manques jsonb := '[]'::jsonb;
  v_fixes jsonb := '[]'::jsonb;
  v_postes jsonb := '[]'::jsonb;
  v_coussin bigint := 0;
  v_coussin_reporte bigint := 0;
  v_de_cote bigint := 0;
  v_solde bigint;
  v_finir record;
  v_mode text := 'finish';
  v_note text;
  v_recu_moi boolean;
  v_recu_autre boolean;
  v_dernier_recu date;
  v_etat_du_bloc text := 'ok';
  v_montant bigint;
  v_par_jour bigint;
  v_a_ranger int;
  v_mois_ouvert boolean;
  v_faits jsonb;
  v_to_finish jsonb;
  v_ligne jsonb;
begin
  select * into v_plan from public.budget_plan where household_id = p_foyer;
  v_etat := case when v_plan.household_id is null then 'not_posed' else v_plan.state end;
  select snapshot into v_base from public.budget_plan_baseline where household_id = p_foyer;
  select * into v_moi from public.budget_seat where household_id = p_foyer and person_id = p_personne;
  select * into v_autre from public.budget_seat where household_id = p_foyer and id is distinct from v_moi.id order by slot limit 1;
  v_commence := v_etat = 'posed' and v_plan.transfers_from is not null and v_aujourdhui >= v_plan.transfers_from;

  -- Ma part à confirmer ; une proposition de l'autre à accepter. Un membre pas encore lié à sa place n'a rien confirmé.
  if v_etat = 'posed' then
    v_a_confirmer := case when v_moi.id is not null then v_moi.share_accepted_at is null
                          else exists (select 1 from public.budget_seat where household_id = p_foyer and person_id is null) end;
    select * into v_proposition from public.budget_proposal where household_id = p_foyer and state = 'open'
     order by (author_seat_id is distinct from v_moi.id) desc, (kind in ('plan', 'review')) desc, created_at limit 1;
    v_a_repondre := v_proposition.id is not null and v_proposition.author_seat_id is distinct from v_moi.id;
  end if;

  -- Les virements : ceux du mois, ceux du suivant ; dès le jour de préparation, les lignes montrent le suivant (D46).
  v_courants := private.budget_virements_lus(p_foyer, v_mois, v_moi.id, v_aujourdhui, v_mois);
  v_suivants := private.budget_virements_lus(p_foyer, v_suivant, v_moi.id, v_aujourdhui, v_mois);
  v_precedents := private.budget_virements_lus(p_foyer, v_precedent, v_moi.id, v_aujourdhui, v_mois);
  v_suivant_prepare := exists (select 1 from public.budget_month where household_id = p_foyer and month = v_suivant and prepared_at is not null);
  if v_suivant_prepare and v_aujourdhui >= public.budget_jour_de_preparation(v_mois) then
    v_focus := 'next';
  end if;
  v_prepare_le := (select (prepared_at at time zone 'Europe/Paris')::date from public.budget_month
                    where household_id = p_foyer and month = case v_focus when 'next' then v_suivant else v_mois end);
  v_prets := jsonb_array_length(v_courants) = 2 and not (v_courants -> 0 ->> 'forecast')::boolean;
  v_mois_ouvert := exists (select 1 from public.budget_month where household_id = p_foyer and month = v_mois and opened_at is not null);

  -- Les lignes du mois : réserves (une par charge fixe), manques d'échéance, charges fixes tombant ce mois, postes.
  select coalesce(sum(l.reserve_cents) filter (where l.nature = 'fixed'), 0),
         coalesce(jsonb_agg(jsonb_build_object('charge_id', l.charge_id, 'label', l.label, 'due_month', l.due_ym,
                                               'amount', private.budget_montant(l.reserve_cents)) order by l.due_ym, l.label)
                  filter (where l.nature = 'fixed' and l.reserve_cents > 0), '[]'::jsonb),
         coalesce(jsonb_agg(jsonb_build_object('charge_id', l.charge_id, 'label', l.label, 'amount', private.budget_montant(l.topup_cents))
                            order by l.label) filter (where l.topup_cents > 0), '[]'::jsonb),
         coalesce(jsonb_agg(jsonb_build_object('charge_id', l.charge_id, 'label', l.label, 'passed', l.charge_id = any (v_vues))
                            order by l.label) filter (where l.nature = 'fixed' and l.tombe_ce_mois), '[]'::jsonb),
         coalesce(jsonb_agg(jsonb_build_object(
                    'charge_id', l.charge_id, 'label', l.label,
                    'spent', private.budget_montant(coalesce((v_ops -> 'spent_by_post' ->> l.charge_id::text)::bigint, 0)),
                    'planned', private.budget_montant(l.monthly_cents),
                    'over_by', case when coalesce((v_ops -> 'spent_by_post' ->> l.charge_id::text)::bigint, 0) > l.monthly_cents
                                    then private.budget_montant(coalesce((v_ops -> 'spent_by_post' ->> l.charge_id::text)::bigint, 0) - l.monthly_cents) end)
                            order by l.label) filter (where l.nature = 'post'), '[]'::jsonb)
    into v_reserve, v_reserves, v_manques, v_fixes, v_postes
    from private.budget_lignes_lues(p_foyer, v_mois, v_passees) as l;

  select coalesce(sum(delta_cents), 0), coalesce(sum(delta_cents) filter (where month < v_mois), 0) into v_coussin, v_coussin_reporte
    from public.budget_cushion where household_id = p_foyer;
  -- Un virement du mois suivant déjà reçu avant le 1er n'est pas à dépenser (mis de côté, D45).
  v_de_cote := coalesce((select sum((e -> 'received' ->> 'amount_cents')::bigint) from jsonb_array_elements(v_suivants) as e where not (e ->> 'forecast')::boolean), 0);
  v_a_ranger := coalesce((v_ops ->> 'household')::int, 0) + coalesce((v_ops ->> 'personal_mine')::int, 0);

  -- « Pour finir le mois » (B1, spec § 4 et § 6).
  v_recu_moi := coalesce((select e ->> 'state' = 'received' from jsonb_array_elements(v_courants) as e where (e -> 'person' ->> 'is_me')::boolean limit 1), false);
  v_recu_autre := coalesce((select e ->> 'state' = 'received' from jsonb_array_elements(v_courants) as e where not (e -> 'person' ->> 'is_me')::boolean limit 1), false);
  v_dernier_recu := (select max((e ->> 'received_on')::date) from jsonb_array_elements(v_courants) as e);
  if not v_commence then
    v_mode := 'not_started';
  elsif v_connecte and v_aujourdhui <= v_mois + 4 and v_prets
        and not (v_recu_moi and v_recu_autre and v_dernier_recu <> v_aujourdhui and not (v_dernier_recu < v_mois and v_aujourdhui = v_mois)) then
    if v_recu_moi and v_recu_autre then
      v_mode := 'whole_month';
      v_note := 'both_received_covered';
    else
      v_mode := 'on_account';
      v_note := case when v_recu_moi then 'missing_other_transfer' when v_recu_autre then 'other_paid_missing_mine' else 'awaiting_both_transfers' end;
    end if;
  end if;

  if v_mode in ('on_account', 'whole_month') then
    v_montant := coalesce((select sum((e -> 'received' ->> 'amount_cents')::bigint) from jsonb_array_elements(v_courants) as e), 0);
  elsif v_mode = 'finish' then
    if v_connecte then
      v_solde := (v_lecture ->> 'balance_cents')::bigint;
    elsif v_prets and (exists (select 1 from jsonb_array_elements(v_courants) as e where e ->> 'state' in ('announced', 'received', 'partly_received'))
                       or exists (select 1 from public.budget_month where household_id = p_foyer and month < v_mois and prepared_at is not null)) then
      v_solde := public.budget_solde_sans_banque(
        coalesce((select sum(case when e ->> 'state' = 'received' then (e -> 'received' ->> 'amount_cents')::bigint else (e -> 'amount' ->> 'amount_cents')::bigint end)
                    from jsonb_array_elements(v_courants) as e where e ->> 'state' in ('announced', 'received', 'partly_received')), 0)::bigint,
        coalesce((select sum(l.reserve_cents) from private.budget_lignes_lues(p_foyer, v_precedent, '{}'::uuid[]) as l
                   where l.nature = 'fixed' and l.period <> 'month' and not l.tombe_ce_mois
                     and exists (select 1 from public.budget_month b where b.household_id = p_foyer and b.month = v_precedent)), 0)::bigint,
        v_coussin_reporte, coalesce((v_ops ->> 'expenses_noted_cents')::bigint, 0));
    end if;
    if v_solde is null then
      v_etat_du_bloc := 'no_balance_yet';
    else
      select * into v_finir from public.budget_finir_le_mois(
        v_solde, case when v_connecte then coalesce((v_lecture ->> 'pending_debit_cents')::bigint, 0) else 0 end, v_reserve, v_coussin,
        coalesce((v_reste -> 'set_aside' ->> 'total_cents')::bigint, 0) + v_de_cote, public.budget_jours_restants(v_aujourdhui));
      v_montant := v_finir.amount_cents;
      v_par_jour := v_finir.per_day_cents;
      v_etat_du_bloc := case when v_montant < 0 then 'negative' else 'ok' end;
    end if;
  end if;

  v_to_finish := case when v_etat <> 'posed' then null else jsonb_build_object(
    'mode', v_mode, 'state', v_etat_du_bloc, 'note', v_note, 'starts_on', case when v_mode = 'not_started' then v_plan.transfers_from end,
    'amount', private.budget_montant(v_montant), 'per_day', private.budget_montant(v_par_jour),
    'balance', private.budget_montant(case when v_connecte then (v_lecture ->> 'balance_cents')::bigint else v_solde end),
    'balance_kind', case when v_connecte then v_lecture -> 'balance_kind' else to_jsonb('estimated'::text) end,
    'pending_debit', private.budget_montant(case when v_connecte then coalesce((v_lecture ->> 'pending_debit_cents')::bigint, 0) else 0 end),
    'reserved', jsonb_build_object('total', private.budget_montant(v_reserve), 'items', v_reserves),
    'cushion', private.budget_montant(v_coussin), 'shortfalls', v_manques,
    'partial', coalesce((v_lecture ->> 'partial')::boolean, false),
    'read_at', v_lecture -> 'read_at', 'read_state', coalesce(v_lecture ->> 'read_state', 'none')) end;

  -- Les faits de la bulle et de la tuile.
  v_faits := jsonb_build_object(
    'etat', v_etat,
    'acces', case v_banque -> 'bank' ->> 'state' when 'expiring' then 'renew' when 'stopped' then 'stopped' else 'ok' end,
    'jours', v_banque -> 'bank' -> 'access_days_left',
    'part_a_confirmer', v_a_confirmer, 'changement_a_repondre', v_a_repondre,
    'point', case when v_point ->> 'state' = 'due' then jsonb_build_object('month', to_char(coalesce((v_point ->> 'month')::date, v_precedent), 'YYYY-MM'),
                                                                            'months', coalesce((v_point ->> 'months')::int, 1)) end,
    'virements', (select coalesce(jsonb_agg(jsonb_build_object(
                           'month', e ->> 'month', 'state', e ->> 'state', 'amount_cents', e -> 'amount' ->> 'amount_cents',
                           'other_state', (select o ->> 'state' from jsonb_array_elements(src.lignes) as o where not (o -> 'person' ->> 'is_me')::boolean limit 1),
                           'since', case when e ->> 'calendar' = 'prepared' then 'prepared' else 'month_start' end) order by src.rang), '[]'::jsonb)
                    from (select 0 as rang, v_precedents as lignes
                          union all select 1, v_courants
                          union all select 2, v_suivants where v_suivant_prepare) as src
                    cross join lateral (select x from jsonb_array_elements(src.lignes) as x
                                         where (x -> 'person' ->> 'is_me')::boolean and not (x ->> 'forecast')::boolean) as m (e)),
    'a_ranger', v_a_ranger, 'muette', v_banque -> 'bank' ->> 'state' = 'unreachable',
    'perimee', v_connecte and v_lecture ->> 'read_state' = 'stale',
    'commence', v_commence, 'starts_on', to_jsonb(v_plan.transfers_from), 'month', to_char(v_mois, 'YYYY-MM'),
    'remaining_cents', case when v_mode = 'finish' and v_etat_du_bloc in ('ok', 'negative') then to_jsonb(v_montant) end);

  return jsonb_build_object(
    'today', v_aujourdhui, 'month', to_char(v_mois, 'YYYY-MM'), 'days_left', public.budget_jours_restants(v_aujourdhui), 'currency', 'EUR',
    'setup', jsonb_build_object('state', v_etat, 'started', v_commence, 'step', v_plan.draft_step, 'theme', v_plan.draft_theme,
                                'tracking_from', v_plan.tracking_from, 'transfers_from', v_plan.transfers_from),
    'partner', jsonb_build_object('joined', coalesce(v_autre.person_id is not null, false), 'first_name', private.budget_prenom_de_place(v_autre.id)),
    'my_share', case when v_etat in ('posed', 'paused') then jsonb_build_object(
        'state', case when v_a_confirmer then 'to_confirm' else 'accepted' end,
        'amount', private.budget_montant((case when v_a_confirmer then private.budget_parts_du(private.budget_instantane(p_foyer))
                                                 else private.budget_parts_du(v_base) end)[
          (select (t.rang)::int from jsonb_array_elements(coalesce(v_base, private.budget_instantane(p_foyer)) -> 'seats') with ordinality as t (e, rang)
            where (t.e ->> 'seat_id')::uuid = v_moi.id)])) end,
    'pending_for_me', jsonb_build_object(
        'proposal', case when v_a_repondre then jsonb_build_object(
            'id', v_proposition.id, 'kind', v_proposition.kind, 'created_at', v_proposition.created_at,
            'author', jsonb_build_object('first_name', private.budget_prenom_de_place(v_proposition.author_seat_id), 'is_me', false)) end,
        'advances_to_confirm', coalesce(v_avances -> 'to_confirm', '[]'::jsonb)),
    'double_payments', coalesce(v_avances -> 'double_payments', '[]'::jsonb),
    'bubble', case when v_etat in ('not_posed', 'drafting') then null else private.budget_la_bulle(v_faits) end,
    'to_finish', v_to_finish,
    'transfers', v_courants, 'next_transfers', v_suivants, 'transfers_focus', v_focus,
    'calendar', jsonb_build_object('state', case when v_focus = 'next' then 'prepared' when v_mois_ouvert then 'open' else 'forecast' end,
                                   'prepared_on', v_prepare_le,
                                   'next_prepare_on', case when v_aujourdhui < public.budget_jour_de_preparation(v_mois)
                                                           then public.budget_jour_de_preparation(v_mois)
                                                           else public.budget_jour_de_preparation(v_suivant) end),
    'month_paid', v_prets and not exists (select 1 from jsonb_array_elements(v_courants) as e where e ->> 'state' <> 'received'),
    'advances', coalesce(v_avances -> 'advances', '[]'::jsonb), 'posts', v_postes,
    'fixed', jsonb_build_object('passed', (select count(*) from jsonb_array_elements(v_fixes) as e where (e ->> 'passed')::boolean),
                                'total', jsonb_array_length(v_fixes), 'items', v_fixes),
    'to_sort', jsonb_build_object('count', v_a_ranger, 'pending_at_bank', coalesce((v_ops ->> 'pending_at_bank')::int, 0),
                                  'household', coalesce((v_ops ->> 'household')::int, 0), 'personal_mine', coalesce((v_ops ->> 'personal_mine')::int, 0)),
    'set_aside', jsonb_build_object(
        'total', private.budget_montant(coalesce((v_reste -> 'set_aside' ->> 'total_cents')::bigint, 0) + v_de_cote),
        'leftover_to_decide', private.budget_montant(coalesce((v_reste -> 'set_aside' ->> 'leftover_to_decide_cents')::bigint, 0)),
        'to_take', private.budget_montant(coalesce((v_reste -> 'set_aside' ->> 'to_take_cents')::bigint, 0)),
        'to_deduct', private.budget_montant(coalesce((v_reste -> 'set_aside' ->> 'to_deduct_cents')::bigint, 0)),
        'prepaid_transfers', private.budget_montant(v_de_cote)),
    'leftover', coalesce(v_reste -> 'leftover', private.budget_etat_du_reste(p_foyer, p_personne, p_now) -> 'leftover'),
    'personal', v_perso,
    'review', jsonb_build_object('month', to_char(coalesce((v_point ->> 'month')::date, v_mois), 'YYYY-MM'), 'state', v_point ->> 'state',
                                 'defaulted', coalesce((v_point ->> 'defaulted')::boolean, false), 'reason', v_point ->> 'reason',
                                 'figures_read_at', v_point -> 'figures_read_at'),
    'bank', v_banque -> 'bank',
    'tile', private.budget_la_tuile(v_faits));
end $$;

-- ── L'ouverture et la lecture publique ──────────────────────────────────────────────────────────────────
-- B1 : ouvre le mois courant s'il ne l'est pas (et prépare le suivant si le calendrier a manqué le jour de préparation), puis lit. Rend nul sans
-- foyer. Un échec de l'ouverture ne perd pas la lecture : le calendrier la reprend à l'heure suivante.
create function public.budget_etat() returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_aujourdhui constant date := (v_now at time zone 'Europe/Paris')::date;
  v_mois constant date := date_trunc('month', v_aujourdhui)::date;
  v_suivant constant date := (v_mois + interval '1 month')::date;
begin
  if v_personne is null or v_foyer is null then
    return null;
  end if;
  -- Le verrou du foyer ne se prend que si l'ouverture ou la préparation peut aboutir : une lecture ne ralentit pas les écritures pour rien.
  if exists (select 1 from public.budget_plan where household_id = v_foyer and state = 'posed') then
    begin
      if not exists (select 1 from public.budget_month where household_id = v_foyer and month = v_mois and opened_at is not null)
         and v_mois >= (select tracking_from from public.budget_plan where household_id = v_foyer) then
        perform private.budget_ouvre_le_mois(v_foyer, v_mois, v_now);
      end if;
      if v_aujourdhui >= public.budget_jour_de_preparation(v_mois) and private.budget_peut_virer(v_foyer, v_suivant)
         and not exists (select 1 from public.budget_month where household_id = v_foyer and month = v_suivant and prepared_at is not null) then
        perform private.budget_prepare_les_virements(v_foyer, v_suivant, v_now);
      end if;
    exception when others then
      raise warning 'budget : l''ouverture du mois a échoué pour le foyer % (% : %).', v_foyer, sqlstate, sqlerrm;
    end;
  end if;
  return private.budget_etat_calcule(v_personne, v_foyer, v_now);
end $$;

-- I6 : l'état de la tuile pour « Aujourd'hui » ; lecture seule, ne prépare ni n'ouvre rien. `p_day` et `p_meal` sont ceux de la signature commune
-- des mondes : le Budget n'en lit aucun.
create function private.etat_monde_budget(p_person uuid, p_household uuid, p_now timestamptz, p_day date, p_meal text) returns jsonb
language sql stable set search_path = '' as $$
  select private.budget_etat_calcule(p_person, p_household, p_now) -> 'tile' $$;

-- ── L'acceptation d'office compare aussi le manque d'échéance ──────────────────────────────────────────
-- Les virements que `p_courant` donnerait à chacune des autres places sur les douze mois à partir du premier mois pas encore préparé, comparés à
-- ceux de la baseline : la part, le manque d'échéance (réparti selon les mêmes poids, arrondi à part) et le montant.
create function private.budget_change_l_autre(p_foyer uuid, p_base jsonb, p_courant jsonb, p_auteur uuid) returns boolean
language sql stable set search_path = '' as $$
  select exists (
    select 1
      from generate_series(0, 11) as k
     cross join lateral (select coalesce(private.budget_mois_d_effet(p_foyer), public.budget_mois_courant()) + (k || ' months')::interval as m) as mois
     cross join lateral jsonb_to_recordset(private.budget_prevision(p_foyer, mois.m::date, p_base))
                        as a (seat_id uuid, share_cents bigint, topup_cents bigint, amount_cents bigint)
      join lateral jsonb_to_recordset(private.budget_prevision(p_foyer, mois.m::date, p_courant))
                   as b (seat_id uuid, share_cents bigint, topup_cents bigint, amount_cents bigint) on b.seat_id = a.seat_id
     where a.seat_id <> p_auteur
       and (a.share_cents, a.topup_cents, a.amount_cents) is distinct from (b.share_cents, b.topup_cents, b.amount_cents)) $$;

create or replace function private.budget_pose_un_changement(p_foyer uuid, p_auteur uuid, p_changes jsonb) returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_base constant jsonb := (select snapshot from public.budget_plan_baseline where household_id = p_foyer);
  v_courant constant jsonb := private.budget_instantane(p_foyer);
  v_avant constant bigint[] := private.budget_parts_du(v_base);
  v_apres constant bigint[] := private.budget_parts_du(v_courant);
  v_rang constant int := (select (t.rang)::int from jsonb_array_elements(v_courant -> 'seats') with ordinality as t (e, rang)
                           where (t.e ->> 'seat_id')::uuid = p_auteur);
  v_id uuid;
begin
  if v_avant is null or v_apres is null
     or (private.budget_signature_des_charges(v_base) = private.budget_signature_des_charges(v_courant)
         and not exists (select 1 from generate_subscripts(v_avant, 1) as i where i <> v_rang and v_avant[i] <> v_apres[i])
         and not private.budget_change_l_autre(p_foyer, v_base, v_courant, p_auteur)) then
    perform private.budget_adopte_le_plan(p_foyer);
    return jsonb_build_object('proposal_id', null, 'auto_accepted', true);
  end if;
  insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)
  values (p_foyer, 'plan', p_auteur, (select version from public.budget_plan_baseline where household_id = p_foyer), p_changes)
  returning id into v_id;
  return jsonb_build_object('proposal_id', v_id, 'auto_accepted', false);
end $$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function private.budget_etat_banque(uuid, uuid, timestamptz), private.budget_etat_operations(uuid, uuid, date),
  private.budget_etat_avances(uuid, uuid, date), private.budget_etat_du_point(uuid, date, timestamptz),
  private.budget_etat_du_reste(uuid, uuid, timestamptz), private.budget_etat_du_perso(uuid, uuid),
  private.budget_montant(bigint), private.budget_prenom_de_place(uuid), private.budget_uuids(jsonb),
  private.budget_la_bulle(jsonb), private.budget_la_tuile(jsonb), private.budget_lignes_lues(uuid, date, uuid[]),
  private.budget_virements_lus(uuid, date, uuid, date, date), private.budget_etat_calcule(uuid, uuid, timestamptz),
  private.etat_monde_budget(uuid, uuid, timestamptz, date, text), private.budget_change_l_autre(uuid, jsonb, jsonb, uuid),
  private.budget_pose_un_changement(uuid, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_etat() from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_etat() to authenticated;
