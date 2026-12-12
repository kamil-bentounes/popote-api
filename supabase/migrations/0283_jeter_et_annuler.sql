-- ═══════════════════════════════════════════════════════════════════════════
-- 0283 · JETER DES PARTS CHOISIES, ANNULER UN GESTE (plan Semaine et Frigo, W15a, MS10a ; spec § 9 et § 10 ; D5, D10 ;
-- critères 27, 32, 43 et 50)
--
-- Un geste de la fiche d'un plat (« Jeter », puis « Sortir » et « Congeler » en MS10b) est une ligne `portion_gesture`
-- d'identifiant créé par le client, et une ligne `portion_gesture_item` par part changée : son état d'AVANT et la version
-- que le geste lui a laissée. Chaque geste a un cœur `private` (que la bulle d'« Aujourd'hui » appellera) et une
-- enveloppe `public` `security definer` pour la route, qui ajoute le plat relu (`public.plat_detail`). Statut rendu,
-- jamais une exception (convention de 0.4ter).
--
-- `public.jette_des_parts(p_gesture, p_dish, p_parts)`, `p_parts` = `[{portion_id, version}]` (1 à 50, sans doublon) :
--  1. le geste, comme les opérations de la semaine (0279) : déjà là, même personne, même sorte, même contenu,
--     `already_done` sans rien relire ni écrire ; sinon `identifiant_deja_utilise`. Un refus annule le bloc, geste compris ;
--  2. un plat sans aucune part du foyer : `introuvable` ;
--  3. les verrous, dans l'ordre de 0272 : les repas des cases qui portent les parts (lues sans verrou), triés ; les parts
--     triées ; ces cases triées. Sous les verrous, une part absente du plat, d'une autre version ou plus vivante refuse
--     tout (`parts_changees`, critère 27) ;
--  4. les cases `prevu` qui portaient les parts les lâchent (celles de l'autre membre comprises, et celle d'un repas passé
--     pas noté : jeter depuis la fiche y répond « Non »), une question « Et ta part ? » s'éteint, les parts passent à
--     `jetee` (`discarded_at` par le déclencheur), et chacune garde son avant.
-- Rendu : `gesture_id`, `undo_until`, `released_meals` (`day`, `meal` de l'API, `person_id`) ; rejoué : la même chose, sans
-- les repas lâchés, déjà rendus.
--
-- `public.annule_un_geste(p_gesture)` (D10) : un geste d'un autre foyer ou inconnu, `reglement_introuvable` ; déjà annulé,
-- la même réponse qu'à la première annulation, sans rien toucher, même plus tard ; au-delà de 30 s après le geste à
-- l'heure de la base (`private.fenetre_annuler_un_geste`), `annulation_trop_tard`. Sinon chaque part encore dans l'état
-- que le geste lui a laissé (sa version) retrouve son lieu, son état et ses dates d'avant, « à jeter » comprise ; les
-- autres sont dans `not_restored`. Les repas lâchés ne reprennent pas la part : elle revient libre. Verrou : le geste,
-- puis les parts par la mise à jour, qui relit leur version ; l'annulation ne prend ni repas ni case.
--
-- Le déclencheur des jours de la part (0270) apprend l'annulation, sous le drapeau transactionnel `popote.geste = annule`
-- que seule `annule_un_geste_core` pose : la part qui revient du congélateur au frigo (une congélation annulée) revient
-- `au_frais`, sans jour de sortie, au lieu d'être décongelée ; et la date d'avant est rendue telle quelle, même égale à
-- celle que le geste avait posée, au lieu d'être recalculée. Sans le drapeau, rien ne change. Limite assumée :
-- `tg_portion_peremption` (0047) recalcule `expires_at` quand la part change de lieu (l'ancienne appli voit 24 h au
-- frigo, 90 jours au congélateur) ; le journal note une `decongelee` parasite.
--
-- Données : un geste est à la personne qui l'a fait (`export_my_data`, clé `portion_gestures`, sans l'empreinte) ; il
-- part avec son profil et se purge 24 h après (`gestes-purge`, chaque heure). Les deux tables sont fermées au client.
--
-- COMPATIBLE avec l'appli en ligne : tables et fonctions neuves que rien n'appelle encore ; le déclencheur redéfini ne
-- change rien sans le drapeau ; les parts se jettent et les cases se lâchent comme `ecarte_des_parts` (0122) les écrit.
--
-- Retour arrière :
--   select cron.unschedule('gestes-purge');
--   drop function public.annule_un_geste(uuid), public.jette_des_parts(uuid, uuid, jsonb),
--     private.annule_un_geste_core(uuid, uuid, timestamptz), private.jette_les_parts(uuid, uuid, uuid, uuid, jsonb, timestamptz),
--     private.lache_les_cases(uuid, uuid[]), private.note_les_parts(uuid, uuid[], jsonb), private.avant_des_parts(uuid[]),
--     private.verrouille_les_parts(uuid, uuid[]), private.ouvre_un_geste(uuid, uuid, uuid, text, bytea, timestamptz),
--     private.identifiants_du_geste(jsonb), private.parts_du_geste(jsonb), private.fenetre_annuler_un_geste(),
--     private.purge_des_gestes(timestamptz);
--   `create or replace public.export_my_data()` avec la définition d'avant (sans la clé `portion_gestures`) ;
--   `create or replace private.tg_portion_z_avant_le()` avec la définition de 0270 ;
--   drop table public.portion_gesture_item, public.portion_gesture;
--   les parts jetées restent jetées.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Les gestes, fermés au client : seules les fonctions les lisent et les écrivent ─────────────────────────
create table public.portion_gesture (
  id           uuid primary key,
  household_id uuid not null references public.household (id) on delete cascade,
  person_id    uuid not null references public.user_profile (id) on delete cascade,
  kind         text not null check (kind in ('discard', 'take_out', 'freeze')),
  contenu      bytea not null check (octet_length(contenu) = 32),
  created_at   timestamptz not null,
  undone_at    timestamptz
);
create index portion_gesture_purge on public.portion_gesture (created_at);
comment on table public.portion_gesture is
  'D10 : un geste de la fiche d''un plat, rejouable par son identifiant (créé par le client), annulable 30 s.';
comment on column public.portion_gesture.contenu is 'SHA-256 du contenu envoyé : reconnaît le même envoi rejoué.';
comment on column public.portion_gesture.created_at is
  'L''heure de la base (`public.maintenant()`) : la fenêtre d''annulation en part.';

create table public.portion_gesture_item (
  gesture_id    uuid not null references public.portion_gesture (id) on delete cascade,
  portion_id    uuid not null,
  before        jsonb not null,
  version_after int not null,
  restored      boolean,
  primary key (gesture_id, portion_id)
);
comment on column public.portion_gesture_item.portion_id is 'Sans clé étrangère : « Il y en a moins » supprime la part.';
comment on column public.portion_gesture_item.before is
  'Lieu, état, `frozen_at`, `taken_out_on`, `due_on`, `expires_at` d''avant le geste : ce que l''annulation rend.';
comment on column public.portion_gesture_item.version_after is
  'La version que le geste a laissée : la part n''est rendue que si elle n''a pas bougé depuis.';
comment on column public.portion_gesture_item.restored is
  'Nul tant que le geste n''est pas annulé ; puis si l''annulation l''a rendue : la réponse rejouée en vient.';

alter table public.portion_gesture enable row level security;
alter table public.portion_gesture force row level security;
alter table public.portion_gesture_item enable row level security;
alter table public.portion_gesture_item force row level security;

revoke all on table public.portion_gesture, public.portion_gesture_item
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. Le déclencheur des jours de la part (0270), et l'annulation d'un geste ────────────────────────────────
create or replace function private.tg_portion_z_avant_le() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  v_undo constant boolean := tg_op = 'UPDATE' and current_setting('popote.geste', true) is not distinct from 'annule';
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
     or (tg_op = 'UPDATE' and not v_undo and new.due_on is not distinct from old.due_on
         and (new.location, new.cooked_on, new.frozen_at, new.taken_out_on)
             is distinct from (old.location, old.cooked_on, old.frozen_at, old.taken_out_on)) then
    new.due_on := private.jour_limite(new.location, new.state, new.cooked_on, private.jour_de_paris(new.frozen_at), new.taken_out_on);
  elsif tg_op = 'UPDATE' and not v_undo and new.due_on is not distinct from old.due_on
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

-- ── 3. Ce que les gestes partagent ──────────────────────────────────────────────────────────────────────────
-- D10 : l'écran offre « Annuler » 6 s ; la marge couvre le réseau sans laisser ressusciter une part.
create function private.fenetre_annuler_un_geste() returns interval
language sql immutable parallel safe set search_path = pg_catalog as $$
  select interval '30 seconds'
$$;

-- Une valeur illisible (un identifiant, une version) lève une `data_exception`, que l'appelant traduit en
-- `donnees_invalides`.
create function private.parts_du_geste(p_parts jsonb)
returns table (portion_id uuid, version int)
language sql immutable set search_path = pg_catalog as $$
  select c.portion_id, c.version from jsonb_to_recordset(p_parts) as c (portion_id uuid, version int)
$$;

-- Les identifiants triés de 1 à 50 parts, chacune une fois avec sa version ; null pour toute autre liste.
create function private.identifiants_du_geste(p_parts jsonb) returns uuid[]
language plpgsql immutable set search_path = pg_catalog as $$
declare
  v_valid boolean;
  v_ids uuid[];
begin
  if jsonb_typeof(p_parts) is distinct from 'array' then
    return null;
  end if;
  -- `count(distinct)` ne compte pas un identifiant nul : un doublon ou un nul rend le compte plus court.
  select count(*) between 1 and 50 and count(*) = count(distinct c.portion_id) and bool_and(coalesce(c.version >= 0, false)),
         array_agg(c.portion_id order by c.portion_id)
    into v_valid, v_ids
    from private.parts_du_geste(p_parts) c;
  return case when v_valid then v_ids end;
exception when data_exception then
  return null;
end $$;

-- Pose le geste. Neuf : null. Déjà là, de la même personne, de la même sorte et du même contenu : la réponse
-- `already_done`, sans rien relire ni écrire. Sinon `identifiant_deja_utilise`.
create function private.ouvre_un_geste(p_person uuid, p_household uuid, p_gesture uuid, p_kind text, p_contenu bytea,
                                       p_now timestamptz) returns jsonb
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_existing public.portion_gesture;
begin
  insert into public.portion_gesture (id, household_id, person_id, kind, contenu, created_at)
  values (p_gesture, p_household, p_person, p_kind, p_contenu, p_now)
  on conflict (id) do nothing;
  if found then
    return null;
  end if;
  select * into v_existing from public.portion_gesture g where g.id = p_gesture;
  if v_existing.person_id is distinct from p_person or v_existing.kind <> p_kind or v_existing.contenu <> p_contenu then
    return jsonb_build_object('status', 'identifiant_deja_utilise');
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'gesture_id', p_gesture,
                            'undo_until', v_existing.created_at + private.fenetre_annuler_un_geste());
end $$;

-- L'ordre de 0272 : les repas des cases qui portent les parts (lues sans verrou), triés ; les parts triées ; ces cases
-- triées. Une case qui prend une de ces parts entre la lecture et les verrous attend la part, qu'on tient déjà.
create function private.verrouille_les_parts(p_household uuid, p_ids uuid[]) returns void
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_meal record;
begin
  for v_meal in
    select distinct s.user_profile_id as person_id, s.day, s.meal
      from public.meal_slot s
     where s.household_id = p_household and s.portion_id = any(p_ids)
     order by 1, 2, 3
  loop
    perform private.verrouille_le_repas(v_meal.person_id, v_meal.day, v_meal.meal);
  end loop;
  perform 1 from public.portion p
   where p.household_id = p_household and p.id = any(p_ids)
   order by p.id
     for update;
  perform 1 from public.meal_slot s
   where s.household_id = p_household and s.portion_id = any(p_ids)
   order by s.id
     for update;
end $$;

-- Ce que l'annulation rend, lu avant d'écrire.
create function private.avant_des_parts(p_ids uuid[]) returns jsonb
language sql stable set search_path = public, pg_temp as $$
  select jsonb_object_agg(p.id, jsonb_build_object(
           'location', p.location, 'state', p.state, 'frozen_at', p.frozen_at, 'taken_out_on', p.taken_out_on,
           'due_on', p.due_on, 'expires_at', p.expires_at))
    from public.portion p
   where p.id = any(p_ids)
$$;

-- Une ligne par part changée : son avant, et la version lue APRÈS l'écriture du geste.
create function private.note_les_parts(p_gesture uuid, p_ids uuid[], p_before jsonb) returns void
language sql volatile set search_path = public, pg_temp as $$
  insert into public.portion_gesture_item (gesture_id, portion_id, before, version_after)
  select p_gesture, p.id, p_before -> p.id::text, p.version
    from public.portion p
   where p.id = any(p_ids)
$$;

-- Les cases `prevu` qui portaient les parts les lâchent ; rend les repas de l'API lâchés (un petit-déjeuner ou une
-- collation de l'ancienne appli lâche aussi la part, sans être un repas de l'API).
create function private.lache_les_cases(p_household uuid, p_ids uuid[]) returns jsonb
language sql volatile set search_path = public, pg_temp as $$
  with lachees as (
    update public.meal_slot s set portion_id = null
     where s.household_id = p_household and s.portion_id = any(p_ids) and s.state = 'prevu'
    returning s.user_profile_id, s.day, s.meal
  )
  select coalesce(jsonb_agg(jsonb_build_object('day', l.day, 'meal', private.repas_de_l_api(l.meal),
                                               'person_id', l.user_profile_id)
                            order by l.day, l.meal = 'diner', l.user_profile_id), '[]')
    from lachees l
   where l.meal in ('dejeuner', 'diner')
$$;

-- ── 4. Jeter ────────────────────────────────────────────────────────────────────────────────────────────────
create function private.jette_les_parts(p_person uuid, p_household uuid, p_gesture uuid, p_dish uuid, p_parts jsonb,
                                        p_now timestamptz) returns jsonb
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_ids constant uuid[] := private.identifiants_du_geste(p_parts);
  v_replay jsonb;
  v_before jsonb;
  v_released jsonb;
  v_refusal jsonb;
begin
  if p_gesture is null or p_dish is null or v_ids is null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;

  begin
    v_replay := private.ouvre_un_geste(p_person, p_household, p_gesture, 'discard',
                                       private.empreinte_d_envoi(jsonb_build_object('dish', p_dish, 'parts', p_parts)), p_now);
    if v_replay is not null then
      return v_replay || case when v_replay ->> 'status' = 'ok' then '{"released_meals": []}'::jsonb else '{}' end;
    end if;

    if not exists (select 1 from public.portion p where p.household_id = p_household and p.dish_id = p_dish) then
      v_refusal := jsonb_build_object('status', 'introuvable');
      raise exception 'introuvable' using errcode = 'PR001';
    end if;

    perform private.verrouille_les_parts(p_household, v_ids);
    if exists (select 1
                 from private.parts_du_geste(p_parts) c
                 left join public.portion p
                   on p.id = c.portion_id and p.household_id = p_household and p.dish_id = p_dish
                where p.id is null or p.version <> c.version or p.state not in ('au_frais', 'decongelee')) then
      v_refusal := jsonb_build_object('status', 'parts_changees');
      raise exception 'parts_changees' using errcode = 'PR001';
    end if;

    v_before := private.avant_des_parts(v_ids);
    v_released := private.lache_les_cases(p_household, v_ids);
    delete from public.part_fate_pending f where f.portion_id = any(v_ids);
    update public.portion p set state = 'jetee' where p.id = any(v_ids);
    perform private.note_les_parts(p_gesture, v_ids, v_before);

    return jsonb_build_object('status', 'ok', 'outcome', 'done', 'gesture_id', p_gesture,
                              'undo_until', p_now + private.fenetre_annuler_un_geste(), 'released_meals', v_released);
  -- `PR001` : un refus de cette fonction, dit dans `v_refusal` ; toute autre erreur remonte et annule l'appel entier.
  exception when sqlstate 'PR001' then
    null;
  end;
  return v_refusal;
end $$;

create function public.jette_des_parts(p_gesture uuid, p_dish uuid, p_parts jsonb) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_result jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_result := private.jette_les_parts(v_me, v_household, p_gesture, p_dish, p_parts, public.maintenant());
  if v_result ->> 'status' in ('ok', 'parts_changees') then
    return v_result || jsonb_build_object('dish', public.plat_detail(p_dish));
  end if;
  return v_result;
end $$;
comment on function public.jette_des_parts(uuid, uuid, jsonb) is
  'Jette des parts choisies d''un plat (identifiant et version), tout ou rien ; rejouable et annulable par son identifiant.';

-- ── 5. Annuler ──────────────────────────────────────────────────────────────────────────────────────────────
create function private.annule_un_geste_core(p_household uuid, p_gesture uuid, p_now timestamptz) returns jsonb
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_gesture public.portion_gesture;
begin
  perform 1 from public.portion_gesture g where g.id = p_gesture and g.household_id = p_household;
  if not found then
    return jsonb_build_object('status', 'reglement_introuvable');
  end if;

  -- Le verrou du geste sérialise deux annulations : la seconde relit `undone_at` posé par la première.
  select * into v_gesture from public.portion_gesture g where g.id = p_gesture for update;

  if v_gesture.undone_at is null then
    if p_now > v_gesture.created_at + private.fenetre_annuler_un_geste() then
      return jsonb_build_object('status', 'annulation_trop_tard');
    end if;
    perform set_config('popote.geste', 'annule', true);
    with rendues as (
      update public.portion p
         set location = i.before ->> 'location', state = i.before ->> 'state',
             frozen_at = (i.before ->> 'frozen_at')::timestamptz, taken_out_on = (i.before ->> 'taken_out_on')::date,
             due_on = (i.before ->> 'due_on')::date, expires_at = (i.before ->> 'expires_at')::timestamptz
        from public.portion_gesture_item i
       where i.gesture_id = p_gesture and p.id = i.portion_id and p.version = i.version_after
      returning p.id
    )
    update public.portion_gesture_item i set restored = i.portion_id in (select r.id from rendues r)
     where i.gesture_id = p_gesture;
    perform set_config('popote.geste', '', true);
    update public.portion_gesture g set undone_at = p_now where g.id = p_gesture;
  end if;

  return (select jsonb_build_object(
                   'status', 'ok',
                   'restored', coalesce(jsonb_agg(i.portion_id order by i.portion_id) filter (where i.restored), '[]'),
                   'not_restored', coalesce(jsonb_agg(i.portion_id order by i.portion_id) filter (where not i.restored),
                                            '[]'))
            from public.portion_gesture_item i
           where i.gesture_id = p_gesture);
end $$;

create function public.annule_un_geste(p_gesture uuid) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_result jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_result := private.annule_un_geste_core(v_household, p_gesture, public.maintenant());
  if v_result ->> 'status' = 'reglement_introuvable' then
    return v_result;
  end if;
  -- Le plat des parts du geste : une fiche ne jette, ne sort et ne congèle que les parts d'un seul plat.
  return v_result || jsonb_build_object('dish', public.plat_detail(
    (select p.dish_id from public.portion_gesture_item i join public.portion p on p.id = i.portion_id
      where i.gesture_id = p_gesture order by p.id limit 1)));
end $$;
comment on function public.annule_un_geste(uuid) is
  'Annule un geste dans les 30 s : chaque part intacte retrouve son état d''avant, sans ses repas ; rejouée, même réponse.';

-- ── 6. La purge, 24 h après le geste ────────────────────────────────────────────────────────────────────────
create function private.purge_des_gestes(p_now timestamptz) returns integer
language sql volatile security definer set search_path = '' as $$
  with parties as (
    delete from public.portion_gesture g where g.created_at < p_now - interval '24 hours' returning 1
  )
  select count(*)::integer from parties;
$$;

-- Planification gardée comme 0181 : sans `pg_cron`, la migration passe et un avertissement le dit.
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('gestes-purge', '17 * * * *', 'select private.purge_des_gestes(now())')$q$;
    exception when others then
      raise warning 'LA PURGE DES GESTES N''EST PAS PLANIFIÉE : % (job « gestes-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DES GESTES N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > Extensions), '
      'puis : select cron.schedule(''gestes-purge'', ''17 * * * *'', ''select private.purge_des_gestes(now())'').';
  end if;
end $$;

-- ── 7. L'export de la personne : ses gestes et ce qu'ils ont changé, sans l'empreinte ─────────────────────────
-- `export_my_data` est `security definer` : les droits des tables ne comptent pas ici. Son dernier `jsonb_build_object`
-- est plein (100 arguments au plus, une fois les réponses de 0211 greffées) : la clé ouvre un objet concaténé, où les
-- greffes suivantes, qui visent la même fin, s'ajoutent.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text := $ajout$  ) || jsonb_build_object(
    'portion_gestures', (select coalesce(jsonb_agg(jsonb_build_object(
                                  'id', g.id, 'kind', g.kind, 'created_at', g.created_at, 'undone_at', g.undone_at,
                                  'portions', (select jsonb_agg(jsonb_build_object(
                                                        'portion_id', i.portion_id, 'before', i.before,
                                                        'version_after', i.version_after, 'restored', i.restored)
                                                      order by i.portion_id)
                                                 from public.portion_gesture_item i where i.gesture_id = g.id))
                                order by g.created_at, g.id), '[]'::jsonb)
                            from public.portion_gesture g where g.person_id = auth.uid())
$ajout$;
begin
  if v_corps not like '%portion_gestures%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%portion_gestures%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

revoke all on function private.fenetre_annuler_un_geste(), private.parts_du_geste(jsonb),
  private.identifiants_du_geste(jsonb), private.ouvre_un_geste(uuid, uuid, uuid, text, bytea, timestamptz),
  private.verrouille_les_parts(uuid, uuid[]), private.avant_des_parts(uuid[]), private.note_les_parts(uuid, uuid[], jsonb),
  private.lache_les_cases(uuid, uuid[]),
  private.jette_les_parts(uuid, uuid, uuid, uuid, jsonb, timestamptz), private.annule_un_geste_core(uuid, uuid, timestamptz),
  private.purge_des_gestes(timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.jette_des_parts(uuid, uuid, jsonb), public.annule_un_geste(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.jette_des_parts(uuid, uuid, jsonb), public.annule_un_geste(uuid) to authenticated;
