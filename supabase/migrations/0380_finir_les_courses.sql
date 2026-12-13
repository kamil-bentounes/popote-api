-- ═══════════════════════════════════════════════════════════════════════════
-- 0380 · « J'AI FINI », « NON, J'EN AI » (plan Cuisiner, voie courses, C4c ; spec § 9.3, § 9.5 ; K8 ; critère 11)
--
-- `public.cuisiner_finit_les_courses(session, choix)` : « J'ai fini », toujours permis à une session qui n'est pas
-- encore en cuisine (`menu`, `shopping`, `ready`). Le choix vaut pour les articles qui restent à la session : les
-- lignes à acheter qui la nomment sans la couvrir. Un article ajouté à la main n'est à aucune session : il reste.
--  - `have_them` (« Je les ai déjà ») : un `cook_need_override 'have'` par article, rien au placard ; la session est
--    prête. Un ingrédient qui compte ne bloque pas : on l'a.
--  - `keep_them` (« Je repasserai ») : un ingrédient mineur (0379) devient une ligne détachée « à reprendre », de ce
--    qu'il restait à en acheter (la baisse de la ligne quand la session ne le demande plus ; sans quantité si cette
--    baisse tient en deux unités ou se perd dans l'arrondi), ajouté à ce que la ligne gardait déjà de la même unité ;
--    la session le dit gardé (`kept`), et la ligne reste après elle. Une vieille coche de la ligne s'efface, avec son
--    lien au placard, comme une ligne remise à acheter (0376). Un ingrédient qui compte, et une ligne déjà prise en
--    partie, sont marqués « à reprendre » et bloquent : une ligne cochée ne compte pas sa part détachée (0372).
--  - `remove` (« Enlève-les ») : un ingrédient mineur, `cook_need_override 'without'` (la recette le note) ; un
--    ingrédient qui compte bloque, rien n'est écrit pour lui.
--  La réponse rend l'état de la session et `blocking`, les lignes qui la retiennent : l'écran pose pour chacune la
--  question de « Pas trouvé » (§ 9.4). Redit, le choix ne trouve plus que ces lignes, déjà écrites : aucun effet.
-- `public.cuisiner_en_ai(ligne, version)` : « Non, j'en ai », au lieu de retirer une recette (§ 9.3) : un
--   `cook_need_override 'have'` pour chaque session que la ligne ne couvre pas, rien au placard ; elle passe dans
--   « Déjà chez toi ». Redit : `already_done`, quelle que soit la version. Un article qu'aucune recette ne demande :
--   `pas_une_recette`. Une ligne qui n'est plus à acheter, absente ou de version périmée : `ligne_changee`.
--
-- Écarts au plan (issue #752) : `have_them` ne demande rien pour un ingrédient qui compte (le spec le dit « dans les
-- trois cas », mais on l'a) ; `remove` ne retire pas les articles ajoutés à la main (ils ne sont à aucune session).
--
-- VERROUS (A4) : les sessions actives du foyer par identifiant, puis les lignes écrites par clé, puis leurs
-- `stock_item` par identifiant. Les gestes qui changent ce qu'une ligne doit acheter prennent d'abord les sessions :
-- la liste lue sous leur verrou ne change pas avant l'écriture.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_finit_les_courses(uuid, text), public.cuisiner_en_ai(text, int);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.cuisiner_finit_les_courses(p_session uuid, p_mode text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_state text;
  v_left jsonb;
  v_blocking text[];
  v_kept text[];
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_mode is null or p_mode not in ('have_them', 'keep_them', 'remove') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.cook_session s
   where s.household_id = v_household and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
   order by s.id
     for update;
  select s.state into v_state from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;

  select coalesce(jsonb_agg(jsonb_build_object(
           'key', l.line_key, 'food', l.food_id, 'label', left(l.label, 80), 'to_buy', l.to_buy,
           'blocks', (l.state = 'partly' and p_mode = 'keep_them') or (p_mode <> 'have_them' and exists (
             select 1 from private.cuisiner_a_remplacer(v_household, l.food_id, array[p_session]) t
              where not private.cuisiner_ingredient_mineur(t.recipe_id, t.from_food_id))))
         order by l.line_key), '[]')
    into v_left
    from private.cuisiner_liste(v_household) l
   where p_session = any(l.sessions) and not p_session = any(l.covered)
     and l.state in ('to_buy', 'to_resume', 'partly');
  v_blocking := array(select r.key from jsonb_to_recordset(v_left) r (key text, blocks boolean) where r.blocks);
  v_kept := array(select r.key from jsonb_to_recordset(v_left) r (key text, blocks boolean) where not r.blocks);

  insert into public.cook_need_override (session_id, food_id, mode)
  select p_session, r.food, case p_mode when 'have_them' then 'have' when 'keep_them' then 'kept' else 'without' end
    from jsonb_to_recordset(v_left) r (food uuid, blocks boolean)
   where not r.blocks
  on conflict (session_id, food_id) do update set mode = excluded.mode;

  if p_mode = 'keep_them' then
    perform 1 from public.shopping_line l
     where l.household_id = v_household and l.line_key in (select r.key from jsonb_to_recordset(v_left) r (key text))
     order by l.line_key
       for update;
    -- Une ligne à acheter n'est pas prise : une coche qu'elle porte encore est vieille, son lien au placard aussi.
    perform 1 from public.stock_item i
     where i.household_id = v_household and i.shopping_line_id = any(v_kept)
     order by i.id
       for update;
    update public.stock_item i set shopping_line_id = null
     where i.household_id = v_household and i.shopping_line_id = any(v_kept);

    with left_over as (
      select r.key, r.food, r.label,
             (select case when count(*) = 1 then jsonb_build_object('amount', min(d.amount), 'unit', min(d.unit)) end
                from (select b.key as unit, b.value::numeric - coalesce((a.to_buy ->> b.key)::numeric, 0) as amount
                        from jsonb_each_text(r.to_buy) b) d
               where d.amount > 0) as quantity
        from jsonb_to_recordset(v_left) r (key text, food uuid, label text, to_buy jsonb, blocks boolean)
        left join private.cuisiner_liste(v_household) a on a.line_key = r.key
       where not r.blocks
    )
    insert into public.shopping_line (household_id, line_key, food_id, label, detached, detached_amount,
                                      detached_unit, resume_later)
    select v_household, o.key, o.food, o.label, true, (o.quantity ->> 'amount')::numeric, o.quantity ->> 'unit', true
      from left_over o
    on conflict (household_id, line_key) do update
       set detached = true, resume_later = true, taken = null, checked_by = null, checked_at = null,
           detached_amount = case when not shopping_line.detached or shopping_line.checked_at is not null
                                    then excluded.detached_amount
                                  when shopping_line.detached_unit = excluded.detached_unit
                                    then shopping_line.detached_amount + excluded.detached_amount end,
           detached_unit = case when not shopping_line.detached or shopping_line.checked_at is not null
                                  then excluded.detached_unit
                                when shopping_line.detached_unit = excluded.detached_unit
                                  then shopping_line.detached_unit end;

    insert into public.shopping_line (household_id, line_key, food_id, label, resume_later)
    select v_household, r.key, r.food, r.label, true
      from jsonb_to_recordset(v_left) r (key text, food uuid, label text, blocks boolean)
     where r.blocks
    on conflict (household_id, line_key) do update set resume_later = true where not shopping_line.resume_later;
  end if;

  if p_mode = 'remove' and cardinality(v_kept) > 0 then
    perform private.cuisiner_menu_change(p_session);
  else
    perform private.cuisiner_recalcule_l_etat(p_session);
  end if;
  return jsonb_build_object('status', 'ok', 'blocking', to_jsonb(v_blocking),
                            'state', (select s.state from public.cook_session s where s.id = p_session));
end $$;
comment on function public.cuisiner_finit_les_courses(uuid, text) is
  '« J''ai fini » : les articles qui restent à la session sont déjà là, à reprendre plus tard, ou enlevés.';

create function public.cuisiner_en_ai(p_line text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_open uuid[];
  v_waiting uuid[];
  v_session uuid;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.cook_session s
   where s.household_id = v_household and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
   order by s.id
     for update;

  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if found and v_line.state = 'at_home' then
    return jsonb_build_object('status', 'already_done', 'version', v_line.version);
  end if;
  if not found or v_line.state not in ('to_buy', 'to_resume', 'partly') or v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  v_open := array(select s from unnest(v_line.sessions) s except select c from unnest(v_line.covered) c);
  if cardinality(v_open) = 0 then
    return jsonb_build_object('status', 'pas_une_recette');
  end if;

  v_waiting := array(select s.id from public.cook_session s where s.id = any(v_open) and s.state <> 'ready');
  insert into public.cook_need_override (session_id, food_id, mode)
  select s, v_line.food_id, 'have' from unnest(v_open) s
  on conflict (session_id, food_id) do update set mode = 'have';
  foreach v_session in array v_open loop
    perform private.cuisiner_recalcule_l_etat(v_session);
  end loop;
  return jsonb_build_object('status', 'ok', 'version', v_line.version,
    'ready', to_jsonb(array(select s.id from public.cook_session s
                             where s.id = any(v_waiting) and s.state = 'ready' order by s.id)));
end $$;
comment on function public.cuisiner_en_ai(text, int) is
  '« Non, j''en ai » : la ligne passe dans « Déjà chez toi » pour les sessions qu''elle ne couvre pas.';

revoke all on function public.cuisiner_finit_les_courses(uuid, text), public.cuisiner_en_ai(text, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_finit_les_courses(uuid, text), public.cuisiner_en_ai(text, int)
  to authenticated;
