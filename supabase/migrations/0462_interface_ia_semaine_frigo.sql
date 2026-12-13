-- ═══════════════════════════════════════════════════════════════════════════
-- 0462 · POPOTE DANS LA SEMAINE ET LE FRIGO : SES LECTURES, SES ÉCRITURES DE BLOC (plan Semaine et Frigo, W19,
-- MS13 ; spec § 14, S13 ; plan IA X2, X3 ; critère 55)
--
-- Les outils de Popote n'appellent que ces fonctions. Aucune ne prend un identifiant de personne ni de foyer :
-- `auth.uid()` et `public.current_household()` bornent tout ; sans foyer, `aucun_foyer`. Elles rendent les codes et les
-- nombres des écrans, jamais une phrase ; un nom de plat ou de produit sort tel quel, comme une donnée, que la couche
-- de Popote délimite (plan IA). Les identifiants restent : un bloc les renvoie, et le code les remplace par ses alias
-- avant le modèle.
--
-- Les lectures (`security definer` : la projection est dans `private`, fermé aux clients) :
--  - `public.ia_lit_semaine()` : `public.semaine_etat()` projetée par `private.semaine_pour_popote`. Moi : mes repas en
--    entier, mes jours marqués, ma bulle. L'autre membre : « l'autre », sans prénom (`people` ne porte plus que
--    `person_id`, `is_me` et `color_slot`), et seulement ses repas PRÉVUS à venir, sans `needs_noting` ni `skipped` :
--    un repas qu'il a mangé, sauté ou pas encore noté n'est pas rendu (un repas passé encore prévu dirait qu'il ne l'a
--    pas noté ; critère 55). Les cartes de l'écran (qui regroupent les convives d'un plat, mangé compris) ne sont pas
--    rendues ; la bulle perd le prénom de celui qui a pris une part (`taker_first_name`). Aucun objectif ni jauge : la
--    semaine n'en porte pas ;
--  - `public.ia_lit_frigo(p_place)` : un lieu du frigo du foyer (`fridge`, `freezer`, `pantry`), comme l'écran le lit
--    (`private.lieux_du_frigo`, le corps de `frigo_etat`) : plats, parts, urgences en codes, produits ; sans la porte
--    ni la bulle, qui disent quoi faire, pas ce qu'il y a ;
--  - `public.ia_lit_jour(p_day)` : `public.jour_detail(auth.uid(), jour)` pour moi (valeurs, jauges) ; l'autre ne se
--    lit jamais ici. Le jour suit `private.ia_jour_lisible` (0320) : aujourd'hui sans jour donné, un an de part et
--    d'autre.
--
-- Les écritures de bloc (`private`, fermées à tout rôle : seule la validation d'un bloc, `security definer`, les
-- appelle ; plan IA I13). L'identifiant du bloc est la clé de rejeu : un bloc validé deux fois n'agit qu'une fois.
--  - `private.ia_ecrit_un_repas(p_bloc, p_day, p_meal, p_persons)` : `public.change_un_repas` avec `p_op` = le bloc ;
--    `p_persons` porte la version de chaque case. Ses statuts passent tels quels (`ok` et son `outcome`,
--    `semaine_changee`, `repas_note`, `plus_de_part`, `trop_tard`, `repas_passe`…) ; la semaine relue qu'ils portent
--    (`week`) est projetée comme `ia_lit_semaine`.
--  - `private.ia_ecrit_un_rangement(p_bloc, p_items)` : `public.range_des_produits` avec `p_batch` = le bloc.
--
-- DROITS : les trois lectures à `authenticated` seul ; `private.*` à personne.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves que rien n'appelle encore.
-- RETOUR ARRIÈRE :
--   drop function public.ia_lit_semaine(), public.ia_lit_frigo(text), public.ia_lit_jour(date),
--     private.ia_ecrit_un_repas(uuid, date, text, jsonb), private.ia_ecrit_un_rangement(uuid, jsonb),
--     private.semaine_pour_popote(jsonb);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Ce que Popote reçoit de la semaine. Les champs se choisissent un à un : un champ que l'écran gagnera ne passera
-- pas sans qu'on le décide ici. Seule la bulle se recopie (elle ne parle que de moi), moins le prénom.
create function private.semaine_pour_popote(p_week jsonb) returns jsonb
language sql immutable set search_path = pg_catalog as $$
  select jsonb_build_object(
    'today', p_week -> 'today',
    'server_now', p_week -> 'server_now',
    'me', p_week -> 'me',
    'people', (select jsonb_agg(jsonb_build_object('person_id', p.value -> 'person_id',
                                                   'is_me', p.value -> 'person_id' = p_week -> 'me',
                                                   'color_slot', p.value -> 'color_slot') order by p.rang)
                 from jsonb_array_elements(p_week -> 'people') with ordinality as p (value, rang)),
    'days', (select jsonb_agg(jsonb_build_object(
                      'day', d.value -> 'day', 'editable', d.value -> 'editable', 'marked', d.value -> 'marked',
                      'meals', (select jsonb_agg(jsonb_build_object(
                                         'meal', m.value -> 'meal', 'passed', m.value -> 'passed',
                                         'slots', (select coalesce(jsonb_agg(
                                                            case when s.value -> 'person_id' = p_week -> 'me' then
                                                                   jsonb_build_object(
                                                                     'person_id', s.value -> 'person_id',
                                                                     'version', s.value -> 'version',
                                                                     'state', s.value -> 'state',
                                                                     'needs_noting', s.value -> 'needs_noting',
                                                                     'plan', s.value -> 'plan',
                                                                     'set_by', s.value -> 'set_by',
                                                                     'skipped', s.value -> 'skipped')
                                                                 else jsonb_build_object(
                                                                     'person_id', s.value -> 'person_id',
                                                                     'version', s.value -> 'version',
                                                                     'state', s.value -> 'state',
                                                                     'plan', s.value -> 'plan',
                                                                     'set_by', s.value -> 'set_by')
                                                            end order by s.rang), '[]')
                                                     from jsonb_array_elements(m.value -> 'slots')
                                                          with ordinality as s (value, rang)
                                                    where s.value -> 'person_id' = p_week -> 'me'
                                                       or (s.value ->> 'state' = 'planned'
                                                           and not (m.value ->> 'passed')::boolean)))
                                       order by m.rang)
                                  from jsonb_array_elements(d.value -> 'meals') with ordinality as m (value, rang)))
                    order by d.rang)
               from jsonb_array_elements(p_week -> 'days') with ordinality as d (value, rang)),
    'bubble', (p_week -> 'bubble') - 'taker_first_name',
    'fresh', p_week -> 'fresh')
$$;

create function public.ia_lit_semaine() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_week constant jsonb := public.semaine_etat();
begin
  -- `semaine_etat` ne rend rien sans personne ni foyer
  if v_week is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  return jsonb_build_object('status', 'ok', 'week', private.semaine_pour_popote(v_week));
end $$;

create function public.ia_lit_frigo(p_place text) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_place is null or p_place not in ('fridge', 'freezer', 'pantry') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  return jsonb_build_object('status', 'ok', 'place', p_place)
         || (private.lieux_du_frigo(v_household, public.maintenant()) -> p_place);
end $$;

create function public.ia_lit_jour(p_day date) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
begin
  if auth.uid() is null or public.current_household() is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  return jsonb_build_object('status', 'ok', 'day', public.jour_detail(auth.uid(), private.ia_jour_lisible(p_day)));
end $$;

create function private.ia_ecrit_un_repas(p_bloc uuid, p_day date, p_meal text, p_persons jsonb) returns jsonb
language plpgsql volatile set search_path = '' as $$
declare
  v_result jsonb := public.change_un_repas(p_bloc, p_day, p_meal, p_persons);
begin
  if jsonb_typeof(v_result -> 'week') = 'object' then
    v_result := jsonb_set(v_result, '{week}', private.semaine_pour_popote(v_result -> 'week'));
  end if;
  return v_result;
end $$;

create function private.ia_ecrit_un_rangement(p_bloc uuid, p_items jsonb) returns jsonb
language sql volatile set search_path = '' as $$
  select public.range_des_produits(p_bloc, p_items)
$$;

comment on function public.ia_lit_semaine() is
  'La semaine que Popote lit : mes repas en entier ; de l''autre, sans prénom, ses repas prévus seulement.';
comment on function public.ia_lit_frigo(text) is 'Un lieu du frigo du foyer, tel que l''écran le lit, pour Popote.';
comment on function public.ia_lit_jour(date) is 'Le détail d''un de mes jours, pour Popote ; jamais celui de l''autre.';
comment on function private.ia_ecrit_un_repas(uuid, date, text, jsonb) is
  'Un bloc « repas » validé : change_un_repas, le bloc pour clé de rejeu ; la semaine relue projetée pour Popote.';
comment on function private.ia_ecrit_un_rangement(uuid, jsonb) is
  'Un bloc « rangement » validé : range_des_produits, le bloc pour clé de rejeu.';

revoke all on function
  private.semaine_pour_popote(jsonb),
  public.ia_lit_semaine(),
  public.ia_lit_frigo(text),
  public.ia_lit_jour(date),
  private.ia_ecrit_un_repas(uuid, date, text, jsonb),
  private.ia_ecrit_un_rangement(uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function
  public.ia_lit_semaine(),
  public.ia_lit_frigo(text),
  public.ia_lit_jour(date)
  to authenticated;
