-- ═══════════════════════════════════════════════════════════════════════════
-- 0707 · UN VIREMENT REÇU EN PARTIE DEMANDE CE QUI MANQUE (spec Budget § 6, rangs 4 et 5 ; défaut l.55, #1247)
--
-- 433 € reçus sur 1 343 € sans « C'est fait » : la bulle (0169, 0704) rangeait `partly_received` avec `announced` et
-- disait « Merci ! Je regarde ce soir s'il est arrivé. » pour 1 343 €, une annonce que personne n'avait faite ; la tuile
-- l'ignorait. La spec est muette ; décision du 14/12 : c'est le rang 4 (`transfer_due`) pour ce qui manque (910 €),
-- en retard après l'échéance comme un virement pas fait, sans situation neuve.
--  - `private.budget_virement_a_dire` lit un virement reçu en partie comme à verser pour ce qui manque, ou comme annoncé
--    quand la personne a dit « C'est fait » pour le reste. La bulle et la tuile lisent leurs virements à travers elle ;
--    la ligne des virements (B1) garde « Reçu en partie ».
--  - Les faits de chaque virement (`private.budget_etat_calcule`) gagnent `received_cents`, `announced` et `overdue`
--    (l'échéance de `private.budget_virements_lus` : passé le 5 du mois).
--  - « C'est fait » (`public.budget_annonce_le_virement`) annonce le reste d'un virement reçu en partie ; « Pas encore
--    fait » (`public.budget_retire_l_annonce`) le retire, et ne fait rien sur un virement reçu en partie pas annoncé.
--    Les deux refusent toujours un virement reçu en entier (`virement_recu`). Sans cela, le bouton du rang 4 rendait 409.
--  - Une annonce faite avant qu'une partie arrive reste posée : la bulle dit alors le rang 5 pour ce qui manque, et
--    « Pas encore fait » ramène au rang 4.
--
-- Redéfinies en entier, à signature égale : `private.budget_la_bulle` (0704), `private.budget_la_tuile` (0169),
-- `public.budget_annonce_le_virement` et `public.budget_retire_l_annonce` (0219). `private.budget_etat_calcule`, longue,
-- est reprise de sa définition en place, trois faits ajoutés, comme en 0704.
--
-- DROITS : ceux des fonctions redéfinies sont redits ; la fonction neuve n'est à personne.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes clés ; seuls la situation et le montant de la bulle et de
-- la tuile changent pour un virement reçu en partie, et deux refus deviennent des réussites.
-- RETOUR ARRIÈRE : remettre `private.budget_la_bulle` de 0704, `private.budget_la_tuile` de 0169,
--   `public.budget_annonce_le_virement` et `public.budget_retire_l_annonce` de 0219 ; ôter du corps de
--   `private.budget_etat_calcule` le texte ajouté après `'amount_cents', e -> 'amount' ->> 'amount_cents',` ; puis
--   `drop function private.budget_virement_a_dire(jsonb);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.budget_virement_a_dire(p_virement jsonb) returns jsonb
language sql immutable set search_path = '' as $$
  select case when p_virement ->> 'state' = 'partly_received' then p_virement || jsonb_build_object(
                'state', case when coalesce((p_virement ->> 'announced')::boolean, false) then 'announced'
                              when coalesce((p_virement ->> 'overdue')::boolean, false) then 'late'
                              else 'to_pay' end,
                'amount_cents', (p_virement ->> 'amount_cents')::bigint - coalesce((p_virement ->> 'received_cents')::bigint, 0))
              else p_virement end $$;

do $migration$
declare
  v_corps text := pg_get_functiondef('private.budget_etat_calcule(uuid, uuid, timestamptz)'::regprocedure);
  v_fait constant text := '''state'', e ->> ''state'', ''amount_cents'', e -> ''amount'' ->> ''amount_cents'',';
  v_ajout constant text := ' ''received_cents'', e -> ''received'' ->> ''amount_cents'', ''announced'', e ->> ''announced_at'' is not null,'
                           ' ''overdue'', v_aujourdhui > to_date(e ->> ''month'', ''YYYY-MM'') + 4,';
begin
  if (length(v_corps) - length(replace(v_corps, v_fait, ''))) / length(v_fait) <> 1 then
    raise exception 'budget_etat_calcule : les faits des virements n''ont pas été reconnus';
  end if;
  execute replace(v_corps, v_fait, v_fait || v_ajout);
end $migration$;

-- 0704, ses virements lus par `budget_virement_a_dire` ; le rang 5 n'a plus que `announced`.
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
  for v_virement in select private.budget_virement_a_dire(e) from jsonb_array_elements(coalesce(p_faits -> 'virements', '[]'::jsonb)) as e loop
    if v_virement ->> 'state' in ('to_pay', 'late') then
      return v_vide || jsonb_build_object(
        'situation', 'transfer_due', 'amount', private.budget_montant((v_virement ->> 'amount_cents')::bigint),
        'late', v_virement ->> 'state' = 'late', 'other_already_paid', v_virement ->> 'other_state' = 'received',
        'month', v_virement -> 'month', 'since', v_virement -> 'since');
    end if;
  end loop;
  for v_virement in select private.budget_virement_a_dire(e) from jsonb_array_elements(coalesce(p_faits -> 'virements', '[]'::jsonb)) as e loop
    if v_virement ->> 'state' = 'announced' then
      return v_vide || jsonb_build_object('situation', 'transfer_announced', 'amount', private.budget_montant((v_virement ->> 'amount_cents')::bigint),
                                          'month', v_virement -> 'month');
    end if;
  end loop;
  for v_virement in select private.budget_virement_a_dire(e) from jsonb_array_elements(coalesce(p_faits -> 'virements', '[]'::jsonb)) as e loop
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

-- 0169, ses virements lus par `budget_virement_a_dire`.
create or replace function private.budget_la_tuile(p_faits jsonb) returns jsonb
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
  for v_virement in select private.budget_virement_a_dire(e) from jsonb_array_elements(coalesce(p_faits -> 'virements', '[]'::jsonb)) as e loop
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

-- 0219, et le reste d'un virement reçu en partie s'annonce.
create or replace function public.budget_annonce_le_virement(p_transfer uuid, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_maintenant constant timestamptz := public.maintenant();
  v_virement public.budget_transfer;
  v_place public.budget_seat;
  v_plan_etat text;
  v_resultat text := 'done';
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  perform private.verrouille_la_personne(v_personne);
  select * into v_virement from public.budget_transfer where id = p_transfer and household_id = v_foyer;
  select * into v_place from public.budget_seat where household_id = v_foyer and person_id = v_personne;
  if v_virement.id is null or v_place.id is null or v_virement.seat_id <> v_place.id then
    return jsonb_build_object('status', 'virement_inconnu');
  end if;
  select state into v_plan_etat from public.budget_plan where household_id = v_foyer;
  if v_plan_etat is distinct from 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  if v_place.share_accepted_at is null then
    return jsonb_build_object('status', 'part_a_confirmer');
  end if;
  if v_virement.announced_at is not null then
    v_resultat := 'already_done';
  else
    if v_virement.received_on is not null then
      return jsonb_build_object('status', 'virement_recu');
    end if;
    if p_version is distinct from v_virement.version then
      return jsonb_build_object('status', 'virement_perime');
    end if;
    perform private.budget_marque_annonce(v_virement.id, 'declared');
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', v_resultat,
                            'transfer', private.budget_virement_lu(v_foyer, v_virement.id, v_place.id, v_maintenant));
end $$;

-- 0219, et l'annonce du reste d'un virement reçu en partie se retire.
create or replace function public.budget_retire_l_annonce(p_transfer uuid, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_maintenant constant timestamptz := public.maintenant();
  v_virement public.budget_transfer;
  v_place public.budget_seat;
  v_plan_etat text;
  v_resultat text := 'done';
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  perform private.verrouille_la_personne(v_personne);
  select * into v_virement from public.budget_transfer where id = p_transfer and household_id = v_foyer;
  select * into v_place from public.budget_seat where household_id = v_foyer and person_id = v_personne;
  if v_virement.id is null or v_place.id is null or v_virement.seat_id <> v_place.id then
    return jsonb_build_object('status', 'virement_inconnu');
  end if;
  select state into v_plan_etat from public.budget_plan where household_id = v_foyer;
  if v_plan_etat is distinct from 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  if v_virement.announced_at is null and v_virement.received_on is null then
    v_resultat := 'already_done';
  else
    if v_virement.received_on is not null then
      return jsonb_build_object('status', 'virement_recu');
    end if;
    if p_version is distinct from v_virement.version then
      return jsonb_build_object('status', 'virement_perime');
    end if;
    perform private.budget_autorise('annonce', true);
    update public.budget_transfer set announced_at = null, announced_source = null, auto_announce_closed = true where id = v_virement.id;
    perform private.budget_autorise('annonce', false);
    update public.budget_operation set transfer_link_dismissed = true
     where linked_transfer_id = v_virement.id and household_id = v_foyer and scope = 'personal' and owner_person_id = v_personne;
    perform private.budget_rend_au_classement(v_foyer, v_personne, array(
      select o.id from public.budget_operation o
       where o.linked_transfer_id = v_virement.id and o.household_id = v_foyer and o.scope = 'personal'
         and o.owner_person_id = v_personne and o.state in ('to_tell', 'proposed')
         and (o.label_kind = 'transfer_to_joint' or o.household_question = 'transfer_to_joint')));
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', v_resultat,
                            'transfer', private.budget_virement_lu(v_foyer, v_virement.id, v_place.id, v_maintenant));
end $$;

revoke all on function private.budget_virement_a_dire(jsonb), private.budget_la_bulle(jsonb), private.budget_la_tuile(jsonb),
  private.budget_etat_calcule(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_annonce_le_virement(uuid, int), public.budget_retire_l_annonce(uuid, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_annonce_le_virement(uuid, int), public.budget_retire_l_annonce(uuid, int) to authenticated;
