-- ═══════════════════════════════════════════════════════════════════════════
-- 0159 · LA MISE EN PLACE DU BUDGET : LES CHARGES (voie Cœur C2b, seconde partie ; spec Budget § 5.2, amendement 25 du plan)
--
-- Cinq fonctions `security definer` écrivent et lisent `budget_charge` :
--   `budget_pose_une_charge`, `budget_corrige_une_charge`, `budget_modifie_une_charge` (appelée par la déclaration des charges de Popote),
--   `budget_retire_une_charge`, `budget_totaux`.
-- Comme celles de 0158 : `auth.uid()` et `current_household()` lus dans le corps, `public.verrou_du_foyer` d'abord, un STATUT rendu
-- pour chaque refus. L'un ou l'autre membre pose et change toute charge du foyer, celles de chacun comprises.
--
-- Identité d'une charge : sa portée (à deux, ou une place) et son nom comparable. `natural_key` est la pastille du catalogue (`code`) tant que
-- le foyer n'a pas déjà, pour la même portée, une autre charge de cette pastille sous un autre nom ; alors `code:nom`. Deux « Internet » dits
-- par les deux membres n'en font qu'une ; deux « Forfait mobile » de deux places restent deux ; deux assurances auto de noms différents aussi.
-- Même identité et même montant : `already_exists`. Même identité et montant ou périodicité différents : `exists_other_amount`, rien n'est écrit.
--
-- `natural_key` : `c:` + pastille, ou `c:pastille:nom` quand le foyer en a deux ; `l:` + nom pour une charge sans pastille (aucune collision entre les
-- deux familles). Un bloc de la conversation déjà appliqué ne change rien tant qu'il est le dernier à avoir modifié la charge ; rejoué après une
-- autre modification, il rend `charge_perimee` (sa version n'est plus celle de la charge).
--
-- Une charge à deux ne s'écrit que dans un brouillon (le changer après la pose sera une proposition : C4) ; une charge de place, sauf en pause.
--
-- DROITS : `authenticated` seul exécute les fonctions publiques ; l'aide de `private` n'est exécutable par aucun rôle.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves.
-- RETOUR ARRIÈRE : `drop function` des cinq fonctions `public.budget_*` puis de `private.budget_charge_en_json`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.budget_charge_en_json(p_charge public.budget_charge) returns jsonb
language sql immutable set search_path = '' as $$
  select jsonb_build_object('id', p_charge.id, 'scope', p_charge.scope, 'owner_seat_id', p_charge.owner_seat_id, 'label', p_charge.label,
                            'code', p_charge.code, 'theme', p_charge.theme, 'amount_cents', p_charge.amount_cents, 'period', p_charge.period,
                            'due_month', p_charge.due_month, 'nature', p_charge.nature, 'version', p_charge.version) $$;

-- Les contrôles communs à la pose et à la correction : rend le code du refus, ou NULL quand tout est valide.
create function private.budget_refus_de_charge(p_label text, p_code text, p_theme smallint, p_amount_cents bigint, p_period text,
                                                p_due_month smallint, p_nature text) returns text
language sql immutable set search_path = '' as $$
  select case
    when p_label is null or p_label !~ '\S' or char_length(p_label) > 80 or p_label ~ '[[:cntrl:]]' or public.nom_comparable(p_label) = '' then 'libelle_invalide'
    when p_code is not null and p_code !~ '^[a-z][a-z0-9_]{0,39}$' then 'code_invalide'
    when p_theme is null or p_theme not between 1 and 7 then 'theme_invalide'
    when p_amount_cents is null or p_amount_cents not between 1 and 9999900 then 'montant_invalide'
    when p_period is null or p_period not in ('month', 'quarter', 'year') then 'periode_invalide'
    when p_period <> 'month' and p_due_month is null then 'echeance_manquante'
    when p_period = 'month' and p_due_month is not null then 'echeance_inattendue'
    when p_due_month is not null and p_due_month not between 1 and 12 then 'echeance_invalide'
    when p_nature is null or p_nature not in ('fixed', 'post') then 'nature_invalide'
  end $$;

-- Pose une charge, ou reconnaît celle qui existe déjà.
create function public.budget_pose_une_charge(p_id uuid, p_scope text, p_owner_seat uuid, p_label text, p_code text, p_theme smallint,
                                               p_amount_cents bigint, p_period text, p_due_month smallint, p_nature text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_libelle constant text := btrim(p_label);
  v_nom constant text := public.nom_comparable(btrim(p_label));
  v_refus text;
  v_existante public.budget_charge;
  v_cle text;
  v_creee public.budget_charge;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if p_scope is null or p_scope not in ('shared', 'seat') or (p_scope = 'shared') <> (p_owner_seat is null) then
    return jsonb_build_object('status', 'portee_invalide');
  end if;
  if p_scope = 'seat' and not exists (select 1 from public.budget_seat where id = p_owner_seat and household_id = v_foyer) then
    return jsonb_build_object('status', 'place_inconnue');
  end if;
  if p_id is null then
    return jsonb_build_object('status', 'id_invalide');
  end if;
  v_refus := private.budget_refus_de_charge(v_libelle, p_code, p_theme, p_amount_cents, p_period, p_due_month, p_nature);
  if v_refus is not null then
    return jsonb_build_object('status', v_refus);
  end if;
  if exists (select 1 from public.budget_charge where id = p_id and household_id <> v_foyer) then
    return jsonb_build_object('status', 'conflit_de_cle');
  end if;
  select * into v_existante from public.budget_charge where id = p_id;
  if not found then
    select * into v_existante from public.budget_charge
     where household_id = v_foyer and scope = p_scope and coalesce(owner_seat_id, '00000000-0000-0000-0000-000000000000'::uuid)
           = coalesce(p_owner_seat, '00000000-0000-0000-0000-000000000000'::uuid) and public.nom_comparable(label) = v_nom
       and (code is null or p_code is null or code = p_code)
     order by created_at, id limit 1;
  end if;
  if found then
    if v_existante.amount_cents = p_amount_cents and v_existante.period = p_period
       and v_existante.due_month is not distinct from p_due_month then
      return jsonb_build_object('status', 'ok', 'outcome', 'already_exists', 'charge', private.budget_charge_en_json(v_existante));
    end if;
    return jsonb_build_object('status', 'charge_existe', 'outcome', 'exists_other_amount', 'charge', private.budget_charge_en_json(v_existante));
  end if;
  if p_scope = 'shared' and v_plan.state <> 'drafting' or p_scope = 'seat' and v_plan.state = 'paused' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  v_cle := case when p_code is null then 'l:' || v_nom else 'c:' || p_code end;
  if p_code is not null and exists (
       select 1 from public.budget_charge
        where household_id = v_foyer and scope = p_scope and code = p_code
          and coalesce(owner_seat_id, '00000000-0000-0000-0000-000000000000'::uuid) = coalesce(p_owner_seat, '00000000-0000-0000-0000-000000000000'::uuid)) then
    v_cle := 'c:' || p_code || ':' || v_nom;
  end if;
  begin
    insert into public.budget_charge (id, household_id, scope, owner_seat_id, label, code, theme, amount_cents, period, due_month, nature, natural_key)
    values (p_id, v_foyer, p_scope, p_owner_seat, v_libelle, p_code, p_theme, p_amount_cents, p_period, p_due_month, p_nature, v_cle)
    returning * into v_creee;
  exception when unique_violation then
    return jsonb_build_object('status', 'conflit_de_cle');
  end;
  return jsonb_build_object('status', 'ok', 'outcome', 'created', 'charge', private.budget_charge_en_json(v_creee));
end $$;

-- Corrige une charge (fusion : une clé absente ne change rien). La version est celle de la charge. Un bloc de la conversation déjà appliqué
-- ne change plus rien.
create function public.budget_corrige_une_charge(p_id uuid, p_version int, p_changes jsonb, p_bloc uuid default null) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_charge public.budget_charge;
  v_nouvelle public.budget_charge;
  v_refus text;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  select * into v_charge from public.budget_charge where id = p_id and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'charge_inconnue');
  end if;
  if p_changes is null or jsonb_typeof(p_changes) <> 'object' or exists (
       select 1 from jsonb_object_keys(p_changes) as k where k not in ('label', 'theme', 'amount_cents', 'period', 'due_month', 'nature')) then
    return jsonb_build_object('status', 'champ_inconnu');
  end if;
  if p_bloc is not null and v_charge.last_block_id = p_bloc then
    return jsonb_build_object('status', 'ok', 'replayed', true, 'charge', private.budget_charge_en_json(v_charge));
  end if;
  if p_version is null or v_charge.version <> p_version then
    return jsonb_build_object('status', 'charge_perimee', 'charge', private.budget_charge_en_json(v_charge));
  end if;
  if v_charge.scope = 'shared' and v_plan.state <> 'drafting' or v_charge.scope = 'seat' and v_plan.state = 'paused' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  if exists (select 1 from jsonb_each(p_changes) as e
              where (e.key in ('label', 'period', 'nature') and jsonb_typeof(e.value) <> 'string')
                 or (e.key in ('theme', 'amount_cents') and jsonb_typeof(e.value) <> 'number')
                 or (e.key = 'due_month' and jsonb_typeof(e.value) not in ('number', 'null'))) then
    return jsonb_build_object('status', 'valeur_invalide');
  end if;
  v_nouvelle := v_charge;
  begin
    if p_changes ? 'label' then v_nouvelle.label := btrim(p_changes ->> 'label'); end if;
    if p_changes ? 'theme' then v_nouvelle.theme := (p_changes ->> 'theme')::smallint; end if;
    if p_changes ? 'amount_cents' then v_nouvelle.amount_cents := (p_changes ->> 'amount_cents')::bigint; end if;
    if p_changes ? 'period' then v_nouvelle.period := p_changes ->> 'period'; end if;
    if p_changes ? 'due_month' then v_nouvelle.due_month := (p_changes ->> 'due_month')::smallint; end if;
    if p_changes ? 'nature' then v_nouvelle.nature := p_changes ->> 'nature'; end if;
  exception when others then
    return jsonb_build_object('status', 'valeur_invalide');
  end;
  if p_changes ? 'label' and exists (
       select 1 from public.budget_charge c where c.household_id = v_foyer and c.id <> p_id and c.scope = v_charge.scope
          and coalesce(c.owner_seat_id, '00000000-0000-0000-0000-000000000000'::uuid) = coalesce(v_charge.owner_seat_id, '00000000-0000-0000-0000-000000000000'::uuid)
          and public.nom_comparable(c.label) = public.nom_comparable(v_nouvelle.label)) then
    return jsonb_build_object('status', 'charge_existe');
  end if;
  if v_nouvelle.period = 'month' and not (p_changes ? 'due_month') then
    v_nouvelle.due_month := null;
  end if;
  v_refus := private.budget_refus_de_charge(v_nouvelle.label, v_nouvelle.code, v_nouvelle.theme, v_nouvelle.amount_cents, v_nouvelle.period,
                                             v_nouvelle.due_month, v_nouvelle.nature);
  if v_refus is not null then
    return jsonb_build_object('status', v_refus);
  end if;
  if (v_nouvelle.label, v_nouvelle.theme, v_nouvelle.amount_cents, v_nouvelle.period, v_nouvelle.due_month, v_nouvelle.nature)
     is not distinct from (v_charge.label, v_charge.theme, v_charge.amount_cents, v_charge.period, v_charge.due_month, v_charge.nature) then
    return jsonb_build_object('status', 'ok', 'charge', private.budget_charge_en_json(v_charge));
  end if;
  update public.budget_charge
     set label = v_nouvelle.label, theme = v_nouvelle.theme, amount_cents = v_nouvelle.amount_cents, period = v_nouvelle.period,
         due_month = v_nouvelle.due_month, nature = v_nouvelle.nature, version = version + 1, last_block_id = p_bloc
   where id = p_id returning * into v_charge;
  return jsonb_build_object('status', 'ok', 'charge', private.budget_charge_en_json(v_charge));
end $$;

-- Modifier une charge depuis la conversation (« l'électricité passe à 65 ») : l'identifiant du bloc est la clé d'idempotence.
create function public.budget_modifie_une_charge(p_bloc uuid, p_id uuid, p_version int, p_changes jsonb) returns jsonb
language plpgsql security definer set search_path = '' as $$
begin
  if p_bloc is null then
    return jsonb_build_object('status', 'bloc_manquant');
  end if;
  return public.budget_corrige_une_charge(p_id, p_version, p_changes, p_bloc);
end $$;

-- Retire une charge.
create function public.budget_retire_une_charge(p_id uuid, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_charge public.budget_charge;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  select * into v_charge from public.budget_charge where id = p_id and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'charge_inconnue');
  end if;
  if p_version is null or v_charge.version <> p_version then
    return jsonb_build_object('status', 'charge_perimee', 'charge', private.budget_charge_en_json(v_charge));
  end if;
  if v_charge.scope = 'shared' and v_plan.state <> 'drafting' or v_charge.scope = 'seat' and v_plan.state = 'paused' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  delete from public.budget_charge where id = p_id;
  return jsonb_build_object('status', 'ok');
end $$;

-- Les totaux par mois : « à deux », puis un total par place (« À toi », « À Léa »). Une charge de place ne compte que pour sa place.
create function public.budget_totaux() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  return jsonb_build_object(
    'status', 'ok',
    'shared_cents', coalesce((select sum(public.budget_mensualise(c.amount_cents, c.period)) from public.budget_charge c
                               where c.household_id = v_foyer and c.scope = 'shared'), 0),
    'seats', coalesce((select jsonb_agg(jsonb_build_object(
                         'seat_id', s.id, 'slot', s.slot,
                         'own_cents', coalesce((select sum(public.budget_mensualise(c.amount_cents, c.period)) from public.budget_charge c
                                                 where c.owner_seat_id = s.id), 0)) order by s.slot)
                         from public.budget_seat s where s.household_id = v_foyer), '[]'::jsonb));
end $$;

revoke all on function private.budget_charge_en_json(public.budget_charge), private.budget_refus_de_charge(text, text, smallint, bigint, text, smallint, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_pose_une_charge(uuid, text, uuid, text, text, smallint, bigint, text, smallint, text),
  public.budget_corrige_une_charge(uuid, int, jsonb, uuid), public.budget_modifie_une_charge(uuid, uuid, int, jsonb),
  public.budget_retire_une_charge(uuid, int), public.budget_totaux()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_pose_une_charge(uuid, text, uuid, text, text, smallint, bigint, text, smallint, text),
  public.budget_corrige_une_charge(uuid, int, jsonb, uuid), public.budget_modifie_une_charge(uuid, uuid, int, jsonb),
  public.budget_retire_une_charge(uuid, int), public.budget_totaux()
  to authenticated;
