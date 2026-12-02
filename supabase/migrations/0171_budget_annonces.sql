-- Voie Cœur C7a : dire « C'est fait », revenir en arrière, rappeler l'autre.
--
-- Rien ici ne touche à ce qui est reçu : la reconnaissance d'un crédit du compte joint (C7b) attend la table des opérations.
-- `announced_at` n'est écrit que sous le réglage `annonce` (0163) ; `nudged_on` n'a pas de garde, la fonction de rappel est
-- la seule porte et une personne ne peut pas écrire la table.

-- Un rappel n'est pas un changement du virement : la version que la personne a lue reste valable pour « C'est fait ». Ce déclencheur passe
-- après `budget_transfer_garde` (ordre alphabétique) qui a déjà compté la modification.
create function private.budget_garde_le_rappel() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.nudged_on is distinct from old.nudged_on
     and (pg_catalog.to_jsonb(new) - 'nudged_on' - 'version') = (pg_catalog.to_jsonb(old) - 'nudged_on' - 'version') then
    new.version := old.version;
  end if;
  return new;
end $$;
create trigger budget_transfer_rappel before update on public.budget_transfer
  for each row execute function private.budget_garde_le_rappel();

-- Le virement tel que B1 le lit, pour la réponse d'une route : `state`, `announced_at`, `version`. Nul quand B1 ne le lit plus (le plan a
-- reculé le début des virements depuis la préparation du mois) : la réponse le dit, l'écriture reste valable.
create function private.budget_virement_lu(p_foyer uuid, p_virement uuid, p_moi uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = '' as $$
  select e from public.budget_transfer t,
       lateral jsonb_array_elements(private.budget_virements_lus(
         p_foyer, t.month, p_moi, (p_now at time zone 'Europe/Paris')::date,
         date_trunc('month', p_now at time zone 'Europe/Paris')::date)) as e
   where t.id = p_virement and t.household_id = p_foyer and (e ->> 'id')::uuid = t.id $$;

-- « C'est fait » : seule la personne de la place l'annonce. Rejouée, elle ne fait rien de plus (`outcome: already_done`).
create function public.budget_annonce_le_virement(p_transfer uuid, p_version int) returns jsonb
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
    if v_virement.received_on is not null or v_virement.received_cents > 0 then
      return jsonb_build_object('status', 'virement_recu');
    end if;
    if p_version is distinct from v_virement.version then
      return jsonb_build_object('status', 'virement_perime');
    end if;
    perform private.budget_autorise('annonce', true);
    update public.budget_transfer set announced_at = v_maintenant where id = v_virement.id;
    perform private.budget_autorise('annonce', false);
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', v_resultat,
                            'transfer', private.budget_virement_lu(v_foyer, v_virement.id, v_place.id, v_maintenant));
end $$;

-- « Pas encore fait » : tant que rien n'est reçu. Rejouée sur un virement qui n'est pas annoncé, elle ne fait rien de plus.
create function public.budget_retire_l_annonce(p_transfer uuid, p_version int) returns jsonb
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
  select * into v_virement from public.budget_transfer where id = p_transfer and household_id = v_foyer;
  select * into v_place from public.budget_seat where household_id = v_foyer and person_id = v_personne;
  if v_virement.id is null or v_place.id is null or v_virement.seat_id <> v_place.id then
    return jsonb_build_object('status', 'virement_inconnu');
  end if;
  select state into v_plan_etat from public.budget_plan where household_id = v_foyer;
  if v_plan_etat is distinct from 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  if v_virement.announced_at is null and v_virement.received_on is null and v_virement.received_cents = 0 then
    v_resultat := 'already_done';
  else
    if v_virement.received_on is not null or v_virement.received_cents > 0 then
      return jsonb_build_object('status', 'virement_recu');
    end if;
    if p_version is distinct from v_virement.version then
      return jsonb_build_object('status', 'virement_perime');
    end if;
    perform private.budget_autorise('annonce', true);
    update public.budget_transfer set announced_at = null where id = v_virement.id;
    perform private.budget_autorise('annonce', false);
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', v_resultat,
                            'transfer', private.budget_virement_lu(v_foyer, v_virement.id, v_place.id, v_maintenant));
end $$;

-- « Lui rappeler » : le virement de l'autre seulement, un rappel par jour (jour de Paris) et par virement. Le rappel n'a pas encore de
-- notification : C11d y ajoute l'envoi, dans cette même fonction.
create function public.budget_rappelle_le_virement(p_transfer uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_maintenant constant timestamptz := public.maintenant();
  v_aujourdhui constant date := (v_maintenant at time zone 'Europe/Paris')::date;
  v_virement public.budget_transfer;
  v_place public.budget_seat;
  v_de_l_autre public.budget_seat;
  v_plan_etat text;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_virement from public.budget_transfer where id = p_transfer and household_id = v_foyer;
  select * into v_place from public.budget_seat where household_id = v_foyer and person_id = v_personne;
  if v_virement.id is null or v_place.id is null then
    return jsonb_build_object('status', 'virement_inconnu');
  end if;
  if v_virement.seat_id = v_place.id then
    return jsonb_build_object('status', 'rappel_de_soi');
  end if;
  select * into v_de_l_autre from public.budget_seat where id = v_virement.seat_id;
  select state into v_plan_etat from public.budget_plan where household_id = v_foyer;
  if v_plan_etat is distinct from 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  if v_de_l_autre.person_id is null then
    return jsonb_build_object('status', 'autre_absent');
  end if;
  if v_de_l_autre.share_accepted_at is null then
    return jsonb_build_object('status', 'part_a_confirmer');
  end if;
  if v_virement.received_on is not null then
    return jsonb_build_object('status', 'virement_recu');
  end if;
  if v_virement.announced_at is not null then
    return jsonb_build_object('status', 'virement_deja_annonce');
  end if;
  if v_virement.nudged_on = v_aujourdhui then
    return jsonb_build_object(
      'status', 'rappel_deja_envoye',
      'retry_after_s', ceil(extract(epoch from (((v_aujourdhui + 1)::timestamp at time zone 'Europe/Paris') - v_maintenant)))::int);
  end if;
  update public.budget_transfer set nudged_on = v_aujourdhui where id = v_virement.id;
  return jsonb_build_object('status', 'ok', 'reminded_on', v_aujourdhui);
end $$;

revoke all on function private.budget_garde_le_rappel(), private.budget_virement_lu(uuid, uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_annonce_le_virement(uuid, int), public.budget_retire_l_annonce(uuid, int),
  public.budget_rappelle_le_virement(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_annonce_le_virement(uuid, int), public.budget_retire_l_annonce(uuid, int),
  public.budget_rappelle_le_virement(uuid) to authenticated;
