-- ═══════════════════════════════════════════════════════════════════════════
-- 0704 · « LÉA A DIT NON » DANS LA BULLE DE CELUI QUI A PROPOSÉ (spec Budget § 12.1 ; défaut l.18, popote-web #677)
--
-- § 12.1 : « "Non" la retire, et celui qui l'a faite le lit dans sa bulle : "Léa a dit non pour l'électricité à 65 €." »
-- La bulle (0169) n'avait pas de situation pour ce refus : l'auteur lisait « Tout est rangé. ».
--  - `budget_proposal.answer_seen_at` : quand l'auteur a lu le refus. Le garde de la proposition (0166) laisse l'écrire
--    une fois, sur une proposition refusée, sans rien changer d'autre.
--  - `public.budget_prend_acte_du_refus(id)` (route `POST /budget/proposals/{id}/acknowledgements`) : l'auteur seul, une
--    proposition refusée seulement ; rejouée, elle le redit.
--  - La situation `proposal_refused`, avec `proposal_id`, se lit tant que la dernière proposition de budget répondue
--    ou retirée du foyer (genres `plan` et `review`) est un refus de la proposition de l'appelant qu'il n'a pas
--    encore lu, et qu'aucune n'est ouverte. C'est celle que `GET /budget/proposals/current` rend dans `last_answered`
--    pour le détail, aux mêmes conditions (0609) : un budget posé et une réponse d'après sa pose ; ainsi le refus
--    qu'un départ écrit (0225) ne se dit pas au retour. Une nouvelle proposition, de l'un ou de l'autre, le rend
--    caduc. Le refus d'une proposition du reste (§ 10) ne s'y lit pas : la question du reste revient pour les deux,
--    avec `last_refusal`.
--  - Rang : juste après `plan_change_to_answer`, l'autre proposition qui attend une lecture. La spec ne le range pas
--    dans le § 6 : c'est un choix, révisable.
--
-- `private.budget_la_bulle` est redite en entier (0169, sa seule définition) ; `private.budget_etat_calcule`, longue,
-- est reprise de sa définition en place, un seul fait ajouté, comme 0225 l'a fait pour l'export.
--
-- DROITS : la colonne suit ceux de la table (lecture du foyer, aucune écriture directe). Ceux des fonctions sont
-- redits ou écrits.
-- COMPATIBLE avec l'appli en ligne : une colonne nulle, une fonction neuve ; la bulle gagne une clé `proposal_id`
-- (nulle hors du refus) et une situation que l'ancienne appli ne reçoit que pour l'auteur d'un refus.
-- RETOUR ARRIÈRE : remettre `private.budget_la_bulle` et `private.budget_garde_la_proposition` de 0169 et 0166, ôter
--   `'refus_a_lire', private.budget_refus_a_lire(p_foyer, p_personne), ` du corps de `private.budget_etat_calcule`,
--   puis `drop function public.budget_prend_acte_du_refus(uuid), private.budget_refus_a_lire(uuid, uuid);
--   alter table public.budget_proposal drop column answer_seen_at;`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.budget_proposal add column answer_seen_at timestamptz,
  add constraint budget_proposal_refus_vu check (answer_seen_at is null or state = 'refused');

-- 0166, et une exception : sur une proposition refusée, `answer_seen_at` s'écrit une fois, rien d'autre ne change.
create or replace function private.budget_garde_la_proposition() returns trigger
language plpgsql set search_path = '' as $$
begin
  if coalesce(current_setting('popote.budget_efface', true), '') = 'on'
     and (new.id, new.household_id, new.kind, new.author_seat_id, new.base_version, new.state, new.created_at, new.answered_at)
         is not distinct from (old.id, old.household_id, old.kind, old.author_seat_id, old.base_version, old.state, old.created_at, old.answered_at) then
    return new;
  end if;
  if old.state = 'refused' and old.answer_seen_at is null and new.answer_seen_at is not null
     and (to_jsonb(new) - 'answer_seen_at') = (to_jsonb(old) - 'answer_seen_at') then
    return new;
  end if;
  if (new.id, new.household_id, new.kind, new.author_seat_id, new.base_version, new.changes, new.created_at)
     is distinct from (old.id, old.household_id, old.kind, old.author_seat_id, old.base_version, old.changes, old.created_at)
     or (old.state <> 'open' and new.* is distinct from old.*) then
    raise exception 'proposition_figee' using errcode = '23514';
  end if;
  return new;
end $$;

-- Le refus que la personne n'a pas encore lu : sa proposition de budget, celle que `last_answered` redit (0609 : la
-- dernière répondue ou retirée, sur un budget posé, depuis la pose en cours), quand aucune n'est ouverte.
create function private.budget_refus_a_lire(p_foyer uuid, p_personne uuid) returns uuid
language sql stable set search_path = '' as $$
  select d.id
    from (select p.id, p.state, p.author_seat_id, p.answer_seen_at
            from public.budget_proposal p
           where p.household_id = p_foyer and p.kind in ('plan', 'review') and p.state <> 'open'
             and exists (select 1 from public.budget_plan b where b.household_id = p_foyer and b.state = 'posed')
             and p.answered_at >= coalesce((select min(s.share_accepted_at) from public.budget_seat s
                                             where s.household_id = p_foyer), '-infinity')
           order by p.answered_at desc, p.created_at desc
           limit 1) as d
   where d.state = 'refused' and d.answer_seen_at is null
     and d.author_seat_id = private.budget_ma_place(p_foyer, p_personne)
     and not exists (select 1 from public.budget_proposal o
                      where o.household_id = p_foyer and o.kind in ('plan', 'review') and o.state = 'open') $$;

create function public.budget_prend_acte_du_refus(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_proposition public.budget_proposal;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select * into v_proposition from public.budget_proposal where id = p_id and household_id = v_foyer for update;
  if not found then
    return jsonb_build_object('status', 'proposition_inconnue');
  end if;
  if private.budget_ma_place(v_foyer, v_personne) is distinct from v_proposition.author_seat_id then
    return jsonb_build_object('status', 'seul_l_auteur_lit_le_refus');
  end if;
  if v_proposition.state <> 'refused' then
    return jsonb_build_object('status', 'proposition_pas_refusee', 'state', v_proposition.state);
  end if;
  if v_proposition.answer_seen_at is not null then
    return jsonb_build_object('status', 'ok', 'state', 'refused', 'replayed', true);
  end if;
  update public.budget_proposal set answer_seen_at = public.maintenant() where id = p_id;
  return jsonb_build_object('status', 'ok', 'state', 'refused');
end $$;

-- 0169, et le rang `proposal_refused` après `plan_change_to_answer`.
create or replace function private.budget_la_bulle(p_faits jsonb) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare
  v_vide constant jsonb := jsonb_build_object('amount', null, 'count', null, 'days', null, 'other_already_paid', false, 'months', null,
                                              'month', null, 'late', false, 'since', null, 'proposal_id', null);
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
  elsif p_faits ->> 'refus_a_lire' is not null then
    return v_vide || jsonb_build_object('situation', 'proposal_refused', 'proposal_id', p_faits -> 'refus_a_lire');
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

do $migration$
declare
  v_corps text := pg_get_functiondef('private.budget_etat_calcule(uuid, uuid, timestamptz)'::regprocedure);
  v_fait constant text := '''part_a_confirmer'', v_a_confirmer, ''changement_a_repondre'', v_a_repondre,';
  v_ajout constant text := ' ''refus_a_lire'', private.budget_refus_a_lire(p_foyer, p_personne),';
begin
  if (length(v_corps) - length(replace(v_corps, v_fait, ''))) / length(v_fait) <> 1 then
    raise exception 'budget_etat_calcule : les faits de la bulle n''ont pas été reconnus';
  end if;
  execute replace(v_corps, v_fait, v_fait || v_ajout);
end $migration$;

revoke all on function private.budget_la_bulle(jsonb), private.budget_etat_calcule(uuid, uuid, timestamptz),
  private.budget_garde_la_proposition(), private.budget_refus_a_lire(uuid, uuid), public.budget_prend_acte_du_refus(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_prend_acte_du_refus(uuid) to authenticated;
