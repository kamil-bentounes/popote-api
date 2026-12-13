-- ═══════════════════════════════════════════════════════════════════════════
-- 0405 · ARRÊTER LA SESSION (plan Cuisiner, voie session, S12a2 ; spec § 11.6 et § 12.4 ; critères 22 et 33)
--
-- « Arrêter la session », en cuisine ou en pause : pour chaque recette pas finie, « il est cuit ? ». Les cuites
-- vont au rangement avec les recettes finies ; les autres ne sont pas dressées. Une recette commencée et pas cuite
-- montre la carte du placard de ce qu'elle a pris, retiré à l'arrêt ; une recette pas commencée laisse ses
-- ingrédients au placard. Sans recette cuite, la session est arrêtée (`stopped`), ce qui libère
-- `cook_session_une_active`, donc « Nouvelle session ».
--  - `private.cuisiner_recettes_a_demander(p_session, p_now)` : les recettes encore au menu qu'une étape gardée
--    pas finie touche, dans l'ordre du menu, et si chacune est commencée : une de ses étapes est finie (faite, ou
--    un repos que son minuteur a fini), est la carte en cours d'un cuisinier, ou a son minuteur qui tourne.
--  - `public.cuisiner_avant_l_arret(p_session)` : ces recettes, pour tout membre du foyer, comme lire la cuisine.
--  - `public.cuisiner_arrete_la_session(p_person, p_session, p_cooked, p_debited, p_debits)`, réservée à
--    `popote_api` : la route calcule la carte du placard des recettes commencées et pas cuites (`p_debited`) et
--    ses retraits (`p_debits`) ; la fonction revérifie sous verrou les recettes à demander et celles à débiter,
--    puis ferme la pause ouverte, débite (`private.cuisiner_debite_le_placard`, 0412), clôt la cuisine
--    (`private.cuisiner_clot_la_cuisine`, 0391) et arrête les minuteurs qui tournent encore. Dans `public` :
--    `popote_api` n'a pas l'usage de `private` (comme 0412).
--
-- Choix pris seuls, écrits :
--  - Une carte donnée à un cuisinier compte comme commencée : rien d'autre ne dit qu'il s'y est mis, et la carte
--    du placard qui s'affiche alors se corrige (« Il reste… ») ou se laisse (« Ne touche pas au placard »).
--  - Une recette laissée tomber (« Raté », S11) n'est ni demandée ni débitée.
--  - Les cuites ne sont pas débitées ici : « Tout ranger » (0412) les retire avec les barquettes.
--  - Deux téléphones qui arrêtent ensemble : le second trouve la session hors de la cuisine
--    (`session_etat_incompatible`), comme pour « Terminer quand même ».
--
-- VERROUS (A4) : le foyer, la personne (`private.verrouille_la_personne`), la session (`for update`), ses étapes
-- par `step_id`, puis les lignes du placard par identifiant (0412), comme « Tout ranger ».
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves ; rien de ce qui existe ne change.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_arrete_la_session(uuid, uuid, jsonb, uuid[], jsonb),
--   public.cuisiner_avant_l_arret(uuid), private.cuisiner_recettes_a_demander(uuid, timestamptz);` (une session
--   déjà arrêtée le reste, et ce qu'elle a retiré du placard aussi).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_recettes_a_demander(p_session uuid, p_now timestamptz)
returns table (recipe_id uuid, started boolean)
language sql stable set search_path = '' as $$
  with finished as (
    select f.step_id from private.cuisiner_etapes_finies(p_session, p_now) f
  ), begun as (
    select f.step_id from finished f
    union
    select c.step_id from private.cuisiner_cartes_en_cours(p_session, p_now) c
    union
    select t.step_id from public.cook_timer t
     where t.session_id = p_session and t.state = 'running' and t.step_id is not null
  )
  select r.recipe_id,
         exists (select 1 from public.cook_step_state st join begun b on b.step_id = st.step_id
                  where st.session_id = p_session and r.recipe_id = any (st.recipe_ids))
    from public.cook_session_recipe r
   where r.session_id = p_session
     and r.dropped_at is null
     and exists (select 1 from public.cook_step_state st
                  where st.session_id = p_session and st.state <> 'dropped' and r.recipe_id = any (st.recipe_ids)
                    and st.step_id not in (select f.step_id from finished f))
   order by r.position;
$$;

create function public.cuisiner_avant_l_arret(p_session uuid)
returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_state text;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select s.state into v_state from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state not in ('cooking', 'paused') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  return jsonb_build_object(
    'status', 'ok',
    'recipes', (select coalesce(jsonb_agg(jsonb_build_object('recipe_id', a.recipe_id, 'started', a.started)), '[]')
                  from private.cuisiner_recettes_a_demander(p_session, public.maintenant()) a));
end $$;

/* `p_cooked` : `{recipe_id: boolean}`, une réponse par recette à demander, ni plus ni moins. `p_debited` : les
   recettes commencées et pas cuites dont la route a calculé la carte ; `p_debits` : ses retraits, sous la forme
   de 0412 (vide pour « Ne touche pas au placard »). Statuts : `ok` (avec `state` et `finished`, le bilan d'une
   session cuite), `recettes_a_revoir`, `session_etat_incompatible` (avec `state`), `session_introuvable`,
   `aucun_foyer`. Des paramètres mal formés lèvent : seul le code de l'API l'appelle. */
create function public.cuisiner_arrete_la_session(
  p_person uuid, p_session uuid, p_cooked jsonb, p_debited uuid[], p_debits jsonb
)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_now constant timestamptz := public.maintenant();
  v_household uuid;
  v_state text;
  v_asked uuid[];
  v_to_debit uuid[];
  v_finished jsonb;
begin
  if p_person is null or p_session is null or p_debited is null or jsonb_typeof(p_cooked) is distinct from 'object'
     or jsonb_typeof(p_debits) is distinct from 'array' then
    raise exception 'arrêt mal formé' using errcode = 'invalid_parameter_value';
  end if;
  -- `jsonb_each` refuse ce qui n'est pas un objet : ce contrôle vient après le précédent, jamais dans le même `or`.
  if exists (select 1 from jsonb_each(p_cooked) a where jsonb_typeof(a.value) <> 'boolean') then
    raise exception 'arrêt mal formé' using errcode = 'invalid_parameter_value';
  end if;
  select p.household_id into v_household from public.user_profile p where p.id = p_person;
  if v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_household);
  perform private.verrouille_la_personne(p_person);
  -- Relu sous les verrous : un départ du foyer, commencé avant, est fini.
  if not exists (select 1 from public.user_profile p where p.id = p_person and p.household_id = v_household) then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state not in ('cooking', 'paused') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  select coalesce(array_agg(a.recipe_id order by a.recipe_id), '{}'),
         coalesce(array_agg(a.recipe_id order by a.recipe_id)
                    filter (where a.started and not (p_cooked ->> a.recipe_id::text)::boolean), '{}')
    into v_asked, v_to_debit
    from private.cuisiner_recettes_a_demander(p_session, v_now) a;
  -- Une réponse en trop ou en moins, ou une carte du placard qui n'est plus celle des recettes commencées et pas
  -- cuites (un « Fait » entre la lecture et le verrou) : l'écran posait la question sur une autre cuisine.
  if (select coalesce(array_agg(k::uuid order by k::uuid), '{}') from jsonb_object_keys(p_cooked) k)
       is distinct from v_asked
     or (select coalesce(array_agg(d order by d), '{}') from unnest(p_debited) d) is distinct from v_to_debit then
    return jsonb_build_object('status', 'recettes_a_revoir');
  end if;

  update public.cook_pause pause set to_at = v_now where pause.session_id = p_session and pause.to_at is null;
  perform private.cuisiner_debite_le_placard(v_household, p_session, p_debits);
  v_finished := private.cuisiner_clot_la_cuisine(p_session, v_now, v_now, p_cooked);
  update public.cook_timer t set state = 'cancelled' where t.session_id = p_session and t.state = 'running';
  return jsonb_build_object('status', 'ok',
                            'state', (select s.state from public.cook_session s where s.id = p_session),
                            'finished', v_finished);
end $$;

revoke all on function private.cuisiner_recettes_a_demander(uuid, timestamptz),
                       public.cuisiner_avant_l_arret(uuid),
                       public.cuisiner_arrete_la_session(uuid, uuid, jsonb, uuid[], jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_avant_l_arret(uuid) to authenticated;
grant execute on function public.cuisiner_arrete_la_session(uuid, uuid, jsonb, uuid[], jsonb) to popote_api;
