-- ═══════════════════════════════════════════════════════════════════════════
-- 0285 · CORRIGER ET RETIRER DES PARTS CHOISIES (plan Semaine et Frigo, W15c, MS10c sans « manger » ; spec § 4.2, § 4.3
-- et § 9 ; B3, M5 ; critères 25, 45 et 52)
--
-- Deux gestes de la fiche d'un plat, sans identifiant ni annulation : ils prennent les parts comme « Jeter » (0283) et
-- « Sortir » (0284), par identifiant et version, tout ou rien, sous les mêmes verrous (`private.verrouille_les_parts`),
-- puis refusent tout sur une part changée (`parts_changees`) ou qu'ils ne peuvent pas prendre (`part_non_eligible`,
-- `parts[{portion_id, reason}]`, triées). Chacun a un cœur `private` et une enveloppe `public` `security definer` qui
-- ajoute le plat relu (`public.plat_detail`) ; statut rendu, jamais une exception.
--
-- `public.corrige_des_parts(p_dish, p_parts, p_changes)` (B3) : `p_changes` porte `cooked_on`, `for_person_id`, ou les
-- deux (`for_person_id` nul : « Vous deux »). Une part bonne seulement (critère 25). Le jour de cuisson n'est jamais
-- dans le futur (`cible_impossible`) et ne fait que reculer (`correction_non_prudente`) : la date à manger ne s'éloigne
-- jamais. Elle suit le nouveau jour quand elle suivait la règle ; une part congelée, sortie ou à la date de l'emballage
-- garde la sienne (le jour change l'étiquette). `for_person_id` : un membre du foyer, verrouillé avant les parts (un
-- départ supprime la personne, puis délie ses parts : l'ordre inverse se croiserait).
--
-- `public.retire_des_parts(p_dish, p_parts, p_reason)` (« Il y en a moins ») : supprime les parts comme l'ancien
-- « retirer » (0122), jamais comptées jetées ; leurs cases prévues les lâchent (`released_meals`), les clés étrangères
-- font le reste. `fewer` : une part bonne. `ate_it` (« Je l'ai mangée », M5, critère 52) : une part à jeter dont aucun
-- repas n'est plus notable (`due_on <= aujourd'hui - 7`) ; sinon `still_notable`, raison neuve.
--
-- Le déclencheur des jours de la part (0270, 0283) lit un second drapeau, `popote.geste = 'corrige'` : la date que la
-- correction pose reste, même égale à l'ancienne, quand le jour de cuisson change.
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves que rien n'appelle encore ; le déclencheur redéfini ne change
-- rien sans le drapeau ; une date rapprochée rapproche aussi `expires_at`, que l'ancienne appli lit.
--
-- Retour arrière :
--   drop function public.retire_des_parts(uuid, jsonb, text), public.corrige_des_parts(uuid, jsonb, jsonb),
--     private.retire_les_parts(uuid, uuid, jsonb, text, timestamptz),
--     private.corrige_les_parts(uuid, uuid, jsonb, jsonb, timestamptz);
--   `create or replace private.tg_portion_z_avant_le()` avec la définition de 0283 ;
--   les parts corrigées le restent, les parts retirées ne reviennent pas.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Le déclencheur des jours de la part : la date que pose une correction reste ─────────────────────────
create or replace function private.tg_portion_z_avant_le() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  v_flag constant text := case when tg_op = 'UPDATE' then current_setting('popote.geste', true) end;
  v_undo constant boolean := v_flag is not distinct from 'annule';
  -- Une annulation ou une correction pose la date qu'il faut, même égale à l'ancienne : rien ne la recalcule.
  v_given constant boolean := coalesce(v_flag in ('annule', 'corrige'), false);
begin
  new.cooked_on := coalesce(new.cooked_on, private.jour_de_paris(new.prepared_at));
  new.dish_id := coalesce(new.dish_id,
    private.plat_par_defaut(new.household_id, new.cycle_id, new.recipe_id, new.label, new.cooked_on));
  -- `portion_peremption` décongèle une part qui quitte le congélateur ; une part ressortie prend le jour de CETTE sortie
  if (tg_op = 'INSERT' and new.state = 'decongelee' and new.taken_out_on is null)
     or (tg_op = 'UPDATE' and old.location = 'congelateur' and new.location = 'frigo'
         and new.taken_out_on is not distinct from old.taken_out_on) then
    new.taken_out_on := public.aujourdhui();
  end if;
  -- L'annulation d'une congélation (0283) n'est pas une décongélation : la part revient comme elle était partie.
  if v_undo and old.location = 'congelateur' and new.location = 'frigo' then
    new.state := 'au_frais';
    new.taken_out_on := old.taken_out_on;
  end if;
  -- posé s'il manque ; recalculé quand un fait change et que l'écrivain n'a pas posé le sien. Une annulation rend la date
  -- d'avant telle quelle, même égale à celle que le geste avait posée (une part sortie à deux jours de sa date).
  if new.due_on is null
     or (tg_op = 'UPDATE' and not v_given and new.due_on is not distinct from old.due_on
         and (new.location, new.cooked_on, new.frozen_at, new.taken_out_on)
             is distinct from (old.location, old.cooked_on, old.frozen_at, old.taken_out_on)) then
    new.due_on := private.jour_limite(new.location, new.state, new.cooked_on, private.jour_de_paris(new.frozen_at), new.taken_out_on);
  elsif tg_op = 'UPDATE' and not v_given and new.due_on is not distinct from old.due_on
        and new.expires_at is distinct from old.expires_at then
    -- l'ancienne appli corrige `expires_at` seul (une date d'emballage) : inclusive
    new.due_on := private.jour_de_paris(new.expires_at - interval '1 second') + 1;
  end if;
  if new.state = 'jetee' and (tg_op = 'INSERT' or old.state is distinct from 'jetee') then
    new.discarded_at := public.maintenant();
    new.state_before_discard := case when tg_op = 'UPDATE' and old.state in ('au_frais', 'decongelee') then old.state end;
  elsif new.state <> 'jetee' then
    new.discarded_at := null;
    new.state_before_discard := null;
  end if;
  return new;
end $$;

-- ── 2. Corriger ─────────────────────────────────────────────────────────────────────────────────────────────
create function private.corrige_les_parts(p_household uuid, p_dish uuid, p_parts jsonb, p_changes jsonb,
                                          p_now timestamptz) returns jsonb
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_ids constant uuid[] := private.identifiants_du_geste(p_parts);
  v_today constant date := private.jour_de_paris(p_now);
  v_cooked_on date;
  v_for_person uuid;
  v_ineligible jsonb;
begin
  if p_dish is null or v_ids is null or jsonb_typeof(p_changes) is distinct from 'object' or p_changes = '{}'
     or exists (select 1 from jsonb_object_keys(p_changes) k where k not in ('cooked_on', 'for_person_id'))
     or (p_changes ? 'cooked_on' and (jsonb_typeof(p_changes -> 'cooked_on') <> 'string'
                                      or not pg_input_is_valid(p_changes ->> 'cooked_on', 'date')))
     or (p_changes ? 'for_person_id' and jsonb_typeof(p_changes -> 'for_person_id') <> 'null'
         and (jsonb_typeof(p_changes -> 'for_person_id') <> 'string'
              or not pg_input_is_valid(p_changes ->> 'for_person_id', 'uuid'))) then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  v_cooked_on := p_changes ->> 'cooked_on';
  v_for_person := p_changes ->> 'for_person_id';
  if v_cooked_on > v_today then
    return jsonb_build_object('status', 'cible_impossible');
  end if;

  if not exists (select 1 from public.portion p where p.household_id = p_household and p.dish_id = p_dish) then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_for_person is not null then
    perform 1 from public.user_profile u where u.id = v_for_person and u.household_id = p_household for key share;
    if not found then
      return jsonb_build_object('status', 'donnees_invalides');
    end if;
  end if;

  perform private.verrouille_les_parts(p_household, v_ids);
  if private.parts_ont_change(p_household, p_dish, p_parts) then
    return jsonb_build_object('status', 'parts_changees');
  end if;
  -- Critère 25 : une part à jeter ne se corrige pas, même vers une date plus proche.
  select jsonb_agg(jsonb_build_object('portion_id', p.id, 'reason', r.reason) order by p.id)
    into v_ineligible
    from public.portion p
   cross join lateral (select case when p.state = 'mangee' then 'eaten'
                                   when p.state = 'jetee' then 'discarded'
                                   when p.due_on <= v_today then 'to_discard' end as reason) r
   where p.id = any(v_ids) and r.reason is not null;
  if v_ineligible is not null then
    return jsonb_build_object('status', 'part_non_eligible', 'parts', v_ineligible);
  end if;
  if exists (select 1 from public.portion p where p.id = any(v_ids) and p.cooked_on < v_cooked_on) then
    return jsonb_build_object('status', 'correction_non_prudente');
  end if;

  perform set_config('popote.geste', 'corrige', true);
  with corrigees as (
    select p.id, p.due_on as old_due_on,
           case when v_cooked_on is not null
                     and p.due_on = private.jour_limite(p.location, p.state, p.cooked_on,
                                                        private.jour_de_paris(p.frozen_at), p.taken_out_on)
                then private.jour_limite(p.location, p.state, v_cooked_on, private.jour_de_paris(p.frozen_at),
                                         p.taken_out_on)
                else p.due_on end as due_on
      from public.portion p
     where p.id = any(v_ids)
  )
  update public.portion p
     set cooked_on = coalesce(v_cooked_on, p.cooked_on),
         for_user_id = case when p_changes ? 'for_person_id' then v_for_person else p.for_user_id end,
         due_on = k.due_on,
         expires_at = case when k.due_on < k.old_due_on
                           then least(p.expires_at, k.due_on::timestamp at time zone 'Europe/Paris')
                           else p.expires_at end
    from corrigees k
   where p.id = k.id;
  perform set_config('popote.geste', '', true);

  return jsonb_build_object('status', 'ok');
end $$;

create function public.corrige_des_parts(p_dish uuid, p_parts jsonb, p_changes jsonb) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_result jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_result := private.corrige_les_parts(v_household, p_dish, p_parts, p_changes, public.maintenant());
  if v_result ->> 'status' in ('ok', 'parts_changees', 'part_non_eligible') then
    return v_result || jsonb_build_object('dish', public.plat_detail(p_dish));
  end if;
  return v_result;
end $$;
comment on function public.corrige_des_parts(uuid, jsonb, jsonb) is
  'Corrige le jour de cuisson (vers le passé seulement) ou la personne de parts choisies d''un plat, tout ou rien.';

-- ── 3. Retirer ──────────────────────────────────────────────────────────────────────────────────────────────
create function private.retire_les_parts(p_household uuid, p_dish uuid, p_parts jsonb, p_reason text,
                                         p_now timestamptz) returns jsonb
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_ids constant uuid[] := private.identifiants_du_geste(p_parts);
  v_today constant date := private.jour_de_paris(p_now);
  v_ineligible jsonb;
  v_released jsonb;
begin
  if p_dish is null or v_ids is null or p_reason is null or p_reason not in ('fewer', 'ate_it') then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  if not exists (select 1 from public.portion p where p.household_id = p_household and p.dish_id = p_dish) then
    return jsonb_build_object('status', 'introuvable');
  end if;

  perform private.verrouille_les_parts(p_household, v_ids);
  if private.parts_ont_change(p_household, p_dish, p_parts) then
    return jsonb_build_object('status', 'parts_changees');
  end if;
  -- M5 : une part à jeter depuis 7 jours au moins n'a plus de repas à noter ; plus récente, « Je l'ai mangée » note le repas.
  select jsonb_agg(jsonb_build_object('portion_id', p.id, 'reason', r.reason) order by p.id)
    into v_ineligible
    from public.portion p
   cross join lateral (select case when p.state = 'mangee' then 'eaten'
                                   when p.state = 'jetee' then 'discarded'
                                   when p_reason = 'fewer' and p.due_on <= v_today then 'to_discard'
                                   when p_reason = 'ate_it' and p.due_on > v_today - 7 then 'still_notable' end as reason) r
   where p.id = any(v_ids) and r.reason is not null;
  if v_ineligible is not null then
    return jsonb_build_object('status', 'part_non_eligible', 'parts', v_ineligible);
  end if;

  v_released := private.lache_les_cases(p_household, v_ids);
  delete from public.portion p where p.id = any(v_ids);
  return jsonb_build_object('status', 'ok', 'released_meals', v_released);
end $$;

create function public.retire_des_parts(p_dish uuid, p_parts jsonb, p_reason text) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_result jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_result := private.retire_les_parts(v_household, p_dish, p_parts, p_reason, public.maintenant());
  if v_result ->> 'status' in ('ok', 'parts_changees', 'part_non_eligible') then
    return v_result || jsonb_build_object('dish', public.plat_detail(p_dish));
  end if;
  return v_result;
end $$;
comment on function public.retire_des_parts(uuid, jsonb, text) is
  'Retire (supprime) des parts choisies d''un plat, jamais comptées jetées : « Il y en a moins » ou « Je l''ai mangée ».';

revoke all on function private.corrige_les_parts(uuid, uuid, jsonb, jsonb, timestamptz),
  private.retire_les_parts(uuid, uuid, jsonb, text, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.corrige_des_parts(uuid, jsonb, jsonb), public.retire_des_parts(uuid, jsonb, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.corrige_des_parts(uuid, jsonb, jsonb), public.retire_des_parts(uuid, jsonb, text)
  to authenticated;
