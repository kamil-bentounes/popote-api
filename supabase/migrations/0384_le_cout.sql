-- ═══════════════════════════════════════════════════════════════════════════
-- 0384 · LE COÛT D'UNE SESSION, PAR LA BANQUE (plan Cuisiner, voie courses, C8a et C8b ; spec § 13 ; K15, critère 23)
--
-- Après les courses, la liste demande pour chaque opération rangée « Courses » par le Budget (trois au plus) :
-- « 61,80 € au Supermarché du Port hier : c'était ces courses ? ». « Oui » rattache l'opération à une session,
-- « Non » la sort de la question de cette session seulement ; la carte de fin dit alors les courses par part.
--  - `cook_cost_link` : une opération (`operation_id`, clé) n'est rattachée qu'à une session. Le montant et
--    « environ » y sont figés au rattachement : les coches de la liste, d'où « environ » se déduit, sont reprises à
--    la sortie suivante. `cook_cost_refusal` : les « Non », par session.
--  - `private.operations_de_courses_candidates` et `private.operation_de_courses_existe` : l'interface que le plan
--    Budget remplace (plan Cuisiner § 8, signatures figées), écrite ici sans corps : tant que le Budget ne la livre
--    pas, aucune opération n'est proposée ni rattachée. Le montant est ce qui a été payé, en centimes, positif.
--  - `public.cuisiner_candidats_au_cout(session)` : les trois opérations les plus récentes depuis le menu validé de
--    la session (sa création, s'il ne l'est pas), sans celles déjà rattachées ni celles qu'elle a refusées.
--  - `public.cuisiner_rattache_une_operation(session, opération, choix)` : « Oui ». L'opération doit être proposée à
--    la session qui pose la question. Si d'autres sessions du foyer couraient le jour de l'achat (menu validé, pas
--    close avant, ni annulée, ni ayant refusé l'opération), la réponse les liste avec elle (`session_a_preciser`) et
--    le choix revient (« C'était pour dimanche, ou pour ce soir ? »). « Environ » : la sortie payée (les coches du
--    foyer du jour de l'achat, à Paris) portait une ligne à la main, ou un aliment que la session ne demande pas ou
--    qu'une autre session en cours ce jour-là demande aussi. Rend le coût par part de la session retenue.
--  - `public.cuisiner_refuse_une_operation(session, opération)` : « Non ».
--  - `public.cuisiner_cout_de_la_session(session)` : les courses par part = payé ÷ parts retenues des recettes
--    gardées, arrondi au centime ; sans opération rattachée, rien (`cents_per_part` nul).
-- Rien n'écrit le poste « Courses » du Budget. Le montant n'est lu par aucune notification ni aucune lecture de
-- l'assistant (`ia_lit_*`) : `tests/db/cout.test.ts` le vérifie.
--
-- Écarts au plan (issue #809), défauts révisables : la question part du menu validé, pas du premier cochage (une
-- coche n'est pas gardée par session : la ligne est au foyer et la sortie suivante la reprend) ; une session « court »
-- un jour de son menu validé à sa fin ; le choix de la session vient dans le même appel (`p_chosen`) ; le Budget ne
-- lit pas une opération par son identifiant : `rattache` la cherche parmi les 50 plus récentes proposées.
--
-- VERROUS : aucun pris à la main. Deux « Oui » concurrents sur la même opération : la clé de `cook_cost_link`
-- départage, le second lit le rattachement du premier (`operation_deja_rattachee`, ou le rejeu s'il visait la même
-- session). Une opération rattachée dans un autre foyer est `operation_introuvable`, jamais « déjà rattachée ».
-- COMPATIBLE avec l'appli en ligne : deux tables et des fonctions neuves, que seules les routes neuves appellent.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_candidats_au_cout(uuid),
--   public.cuisiner_rattache_une_operation(uuid, uuid, uuid), public.cuisiner_refuse_une_operation(uuid, uuid),
--   public.cuisiner_cout_de_la_session(uuid), private.cuisiner_cout(uuid), private.cuisiner_sessions_du_jour(uuid,
--   date), private.cuisiner_aliments_de_la_session(uuid), private.operations_de_courses_candidates(uuid,
--   timestamptz, int), private.operation_de_courses_existe(uuid, uuid); drop table public.cook_cost_link,
--   public.cook_cost_refusal;` (les rattachements sont perdus : à exporter avant si besoin).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.cook_cost_link (
  operation_id uuid primary key,
  session_id   uuid not null references public.cook_session (id) on delete cascade,
  linked_by    uuid references public.user_profile (id) on delete set null,
  linked_at    timestamptz not null default now(),
  amount_cents int not null check (amount_cents > 0),
  approximate  boolean not null
);
create index cook_cost_link_par_session on public.cook_cost_link (session_id);

create table public.cook_cost_refusal (
  session_id   uuid not null references public.cook_session (id) on delete cascade,
  operation_id uuid not null,
  refused_by   uuid references public.user_profile (id) on delete set null,
  refused_at   timestamptz not null default now(),
  primary key (session_id, operation_id)
);

alter table public.cook_cost_link enable row level security;
alter table public.cook_cost_link force row level security;
alter table public.cook_cost_refusal enable row level security;
alter table public.cook_cost_refusal force row level security;

create policy cook_cost_link_lecture on public.cook_cost_link for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));
create policy cook_cost_refusal_lecture on public.cook_cost_refusal for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));

revoke all on table public.cook_cost_link, public.cook_cost_refusal
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.cook_cost_link, public.cook_cost_refusal to authenticated;

-- ── L'interface du Budget, sans corps ───────────────────────────────────────
create function private.operations_de_courses_candidates(p_household uuid, p_since timestamptz, p_limit int)
returns table (operation_id uuid, day date, merchant_code text, amount_cents int)
language sql stable set search_path = '' as $$
  select null::uuid, null::date, null::text, null::int where false
$$;

create function private.operation_de_courses_existe(p_household uuid, p_operation uuid) returns boolean
language sql stable set search_path = '' as $$
  select false
$$;

-- ── Les sessions et leurs aliments ──────────────────────────────────────────
create function private.cuisiner_aliments_de_la_session(p_session uuid) returns setof uuid
language sql stable set search_path = '' as $$
  select i.food_id
    from public.cook_session_recipe r
    join public.recipe_ingredient i on i.recipe_id = r.recipe_id
   where r.session_id = p_session and r.dropped_at is null and i.food_id is not null
  union
  select x.to_food_id from public.cook_substitution x where x.session_id = p_session
$$;

-- Les autres sessions du foyer qui couraient ce jour-là (de Paris) : menu validé, pas encore close, pas annulée.
create function private.cuisiner_sessions_du_jour(p_session uuid, p_day date) returns setof uuid
language sql stable set search_path = '' as $$
  select o.id
    from public.cook_session s
    join public.cook_session o on o.household_id = s.household_id and o.id <> s.id
   where s.id = p_session and o.state <> 'cancelled'
     and private.jour_de_paris(coalesce(o.menu_validated_at, o.created_at)) <= p_day
     and p_day <= private.jour_de_paris(coalesce(o.ended_at, public.maintenant()))
$$;

create function private.cuisiner_cout(p_session uuid) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
           'cents_per_part', case when paid.cents is not null and kept.parts > 0
                                  then round(paid.cents::numeric / kept.parts)::int end,
           'approximate', coalesce(paid.approximate, false))
    from (select sum(k.amount_cents) as cents, bool_or(k.approximate) as approximate
            from public.cook_cost_link k where k.session_id = p_session) paid
   cross join (select coalesce(sum(r.servings), 0) as parts
                 from public.cook_session_recipe r where r.session_id = p_session and r.dropped_at is null) kept
$$;

-- ── Ce que l'écran appelle ──────────────────────────────────────────────────
create function public.cuisiner_candidats_au_cout(p_session uuid) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_session public.cook_session;
  v_refused int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select * into v_session from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.state = 'cancelled' then
    return jsonb_build_object('status', 'ok', 'items', '[]'::jsonb);
  end if;
  -- Le Budget écarte les opérations rattachées, pas celles que la session a refusées : il en lit d'autant plus.
  select count(*) into v_refused from public.cook_cost_refusal r where r.session_id = p_session;
  return jsonb_build_object('status', 'ok', 'items', (
    select coalesce(jsonb_agg(jsonb_build_object('operation_id', c.operation_id, 'day', c.day,
                                                 'merchant_code', c.merchant_code, 'amount_cents', c.amount_cents)
                              order by c.day desc, c.operation_id), '[]')
      from (select c.*
              from private.operations_de_courses_candidates(
                     v_household, coalesce(v_session.menu_validated_at, v_session.created_at), 3 + v_refused) c
             where not exists (select 1 from public.cook_cost_refusal r
                                where r.session_id = p_session and r.operation_id = c.operation_id)
               and not exists (select 1 from public.cook_cost_link k where k.operation_id = c.operation_id)
             order by c.day desc, c.operation_id
             limit 3) c));
end $$;

create function public.cuisiner_rattache_une_operation(p_session uuid, p_operation uuid, p_chosen uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_session public.cook_session;
  v_target uuid;
  v_linked_to uuid;
  v_paid record;
  v_running uuid[];
  v_approximate boolean;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_operation is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select * into v_session from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found or (p_chosen is not null and not exists (
       select 1 from public.cook_session s where s.id = p_chosen and s.household_id = v_household)) then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.state = 'cancelled' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  v_target := coalesce(p_chosen, p_session);

  -- Le rattachement d'un autre foyer ne se dit pas : son opération n'est pas proposée ici (`introuvable` plus bas).
  select k.session_id into v_linked_to
    from public.cook_cost_link k join public.cook_session s on s.id = k.session_id
   where k.operation_id = p_operation and s.household_id = v_household;
  if found then
    return case when v_linked_to = v_target
                then jsonb_build_object('status', 'ok', 'session_id', v_target) || private.cuisiner_cout(v_target)
                else jsonb_build_object('status', 'operation_deja_rattachee') end;
  end if;

  select c.day, c.amount_cents into v_paid
    from private.operations_de_courses_candidates(
           v_household, coalesce(v_session.menu_validated_at, v_session.created_at), 50) c
   where c.operation_id = p_operation;
  if not found then
    return jsonb_build_object('status', 'operation_introuvable');
  end if;

  v_running := array(select o from private.cuisiner_sessions_du_jour(p_session, v_paid.day) o
                      where not exists (select 1 from public.cook_cost_refusal r
                                         where r.session_id = o and r.operation_id = p_operation));
  if (p_chosen is null and v_running <> '{}') or (v_target <> p_session and not v_target = any(v_running)) then
    return jsonb_build_object('status', 'session_a_preciser', 'sessions', (
      select jsonb_agg(jsonb_build_object('id', s.id, 'day', coalesce(s.day, s.created_on))
                       order by coalesce(s.day, s.created_on), s.created_at, s.id)
        from public.cook_session s
       where s.id = p_session or s.id = any(v_running)));
  end if;

  select exists (
           select 1
             from public.shopping_line l
            where l.household_id = v_household and private.jour_de_paris(l.checked_at) = v_paid.day
              and (l.detached or l.food_id is null
                   or l.food_id not in (select private.cuisiner_aliments_de_la_session(v_target))
                   or l.food_id in (select private.cuisiner_aliments_de_la_session(o)
                                      from private.cuisiner_sessions_du_jour(v_target, v_paid.day) o)))
    into v_approximate;

  insert into public.cook_cost_link (operation_id, session_id, linked_by, amount_cents, approximate)
  values (p_operation, v_target, auth.uid(), v_paid.amount_cents, v_approximate)
  on conflict (operation_id) do nothing;
  if not found then
    select k.session_id into v_linked_to from public.cook_cost_link k where k.operation_id = p_operation;
    if v_linked_to <> v_target then
      return jsonb_build_object('status', 'operation_deja_rattachee');
    end if;
  end if;
  return jsonb_build_object('status', 'ok', 'session_id', v_target) || private.cuisiner_cout(v_target);
end $$;

create function public.cuisiner_refuse_une_operation(p_session uuid, p_operation uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_operation is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  if not exists (select 1 from public.cook_session s where s.id = p_session and s.household_id = v_household) then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if not private.operation_de_courses_existe(v_household, p_operation) then
    return jsonb_build_object('status', 'operation_introuvable');
  end if;
  insert into public.cook_cost_refusal (session_id, operation_id, refused_by)
  values (p_session, p_operation, auth.uid())
  on conflict (session_id, operation_id) do nothing;
  return jsonb_build_object('status', 'ok');
end $$;

create function public.cuisiner_cout_de_la_session(p_session uuid) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if not exists (select 1 from public.cook_session s where s.id = p_session and s.household_id = v_household) then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  return jsonb_build_object('status', 'ok') || private.cuisiner_cout(p_session);
end $$;

revoke all on function private.operations_de_courses_candidates(uuid, timestamptz, int),
  private.operation_de_courses_existe(uuid, uuid), private.cuisiner_aliments_de_la_session(uuid),
  private.cuisiner_sessions_du_jour(uuid, date), private.cuisiner_cout(uuid),
  public.cuisiner_candidats_au_cout(uuid), public.cuisiner_rattache_une_operation(uuid, uuid, uuid),
  public.cuisiner_refuse_une_operation(uuid, uuid), public.cuisiner_cout_de_la_session(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_candidats_au_cout(uuid),
  public.cuisiner_rattache_une_operation(uuid, uuid, uuid), public.cuisiner_refuse_une_operation(uuid, uuid),
  public.cuisiner_cout_de_la_session(uuid) to authenticated;
