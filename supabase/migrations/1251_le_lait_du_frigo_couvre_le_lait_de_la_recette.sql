-- ═══════════════════════════════════════════════════════════════════════════
-- 1251 · LE LAIT DU FRIGO COUVRE LE LAIT DE LA RECETTE (vérification finale, verif-banc T4-33 : spec Cuisiner
--        K-C11, ce que le frigo couvre n'est pas à acheter)
--
-- « 50 cl de lait » se lit « Lait entier, UHT » ; le frigo tient « Lait demi-écrémé, UHT ». Le placard ne couvrait
-- une ligne que sous le même aliment : la liste faisait racheter du lait avec 1,5 l au frigo. Même chose pour le
-- beurre et la farine, que la reconnaissance lit sous une variante parmi d'autres.
-- `private.cuisiner_aliment_tenu` dit ce que couvre un aliment rangé : lui-même s'il est demandé, sinon la
-- variante demandée la plus proche de la même famille. La table des familles est à part de
-- `private.cuisiner_voisins()` : y ajouter le lait ferait décider la table seule de ses remplaçants (0623), sans
-- les propositions de Popote (une boisson végétale). La crème n'y est pas : épaisse, liquide ou légère, une
-- recette ne les prend pas l'une pour l'autre.
-- La liste, l'estimation du menu et « Je n'en ai plus » s'en servent ; la carte du placard aussi, côté API, qui
-- nomme l'aliment rangé pour que le débit (inchangé) le retire.
--
-- NUMÉRO : tranche 1250-1259, au-dessus de 1221, qui a retouché `private.cuisiner_liste` en dernier (règle du
--   superviseur : une migration qui remplace une fonction retouchée par un numéro plus haut prend un numéro
--   au-dessus du plus haut).
-- DROITS : `private.cuisiner_aliment_tenu` est exécutable par `authenticated` seul (la carte du placard la lit
--   sous la personne) ; le reste est inchangé (`create or replace` et la réécriture les gardent).
-- VERROUS : aucun sur les tables ; « Je n'en ai plus » verrouille les articles qu'il retire, comme avant.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures et mêmes réponses ; l'API d'avant compte la carte du
--   placard sous le même aliment seul.
-- RETOUR ARRIÈRE : rejouer chaque `pg_temp.reecrit` en échangeant ses deux passages, redire
--   `public.cuisiner_sort_du_placard` d'après 0378, puis `drop function private.cuisiner_aliment_tenu(uuid, uuid[])`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1221).
create or replace function pg_temp.reecrit(p_function regprocedure, p_replacements text[][]) returns void
language plpgsql as $$
declare
  v_body text := pg_get_functiondef(p_function);
  v_pair text[];
begin
  foreach v_pair slice 1 in array p_replacements loop
    if (length(v_body) - length(replace(v_body, v_pair[1], ''))) / length(v_pair[1]) <> 1 then
      raise exception '% : le passage « % » n''a pas été reconnu', p_function, v_pair[1];
    end if;
    v_body := replace(v_body, v_pair[1], v_pair[2]);
  end loop;
  execute v_body;
end $$;

-- ── 1. Ce que couvre un aliment rangé ───────────────────────────────────────
create function private.cuisiner_aliment_tenu(p_held uuid, p_listed uuid[]) returns uuid
language sql stable set search_path = '' as $$
  -- Par code CIQUAL, chaque famille dans l'ordre de ses variantes : du plus gras au plus maigre, de la farine
  -- la plus blanche à la moins blanche. Ni le lait sans lactose, ni le beurre allégé, ni la farine bise.
  with variant (family, source_code, rank) as (
    values
      ('lait de vache', '19023', 1), ('lait de vache', '19024', 1),
      ('lait de vache', '19037', 2), ('lait de vache', '19041', 2), ('lait de vache', '19042', 2),
      ('lait de vache', '19038', 3),
      ('lait de vache', '19050', 4), ('lait de vache', '19051', 4),
      ('beurre doux', '16400', 1), ('beurre doux', '16404', 1), ('beurre doux', '16414', 1),
      ('beurre demi-sel', '16402', 1), ('beurre demi-sel', '16413', 1),
      ('farine de blé blanche', '9440', 1), ('farine de blé blanche', '9436', 2), ('farine de blé blanche', '9435', 3)
  )
  select coalesce(
    (select p_held where p_held = any(p_listed)),
    (select listed.id
       from public.food held
       join variant own on own.source_code = held.source_code
       join variant other on other.family = own.family
       join public.food listed on listed.source = 'ciqual' and listed.source_code = other.source_code
      where held.id = p_held and held.source = 'ciqual' and listed.id = any(p_listed)
      order by abs(other.rank - own.rank), other.rank, listed.id
      limit 1))
$$;
comment on function private.cuisiner_aliment_tenu(uuid, uuid[]) is
  'L''aliment de p_listed que couvre l''aliment rangé p_held : lui-même, sinon la variante la plus proche de sa famille ; nul sans tel aliment. Interne.';
revoke all on function private.cuisiner_aliment_tenu(uuid, uuid[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.cuisiner_aliment_tenu(uuid, uuid[]) to authenticated;

-- ── 2. La liste : le placard couvre aussi sous une variante ─────────────────
select pg_temp.reecrit('private.cuisiner_liste(uuid)', array[
  [$p$jsonb_build_object('key', coalesce('food:' || i.food_id, i.shopping_line_id),$p$,
   $p$jsonb_build_object('key', coalesce('food:' || private.cuisiner_aliment_tenu(
                                                                    i.food_id, array(select f.food_id from food f)),
                                                                  i.shopping_line_id),$p$],
  [$p$                 and (i.food_id in (select f.food_id from food f)$p$,
   $p$                 and (private.cuisiner_aliment_tenu(i.food_id, array(select f.food_id from food f)) is not null$p$]]);

-- ── 3. L'estimation du menu, de même ────────────────────────────────────────
select pg_temp.reecrit('private.cuisiner_estimation_du_menu(uuid, uuid, jsonb)', array[
  [$p$    select coalesce(jsonb_agg(jsonb_build_object('key', 'food:' || i.food_id, 'amount', m.amount,
                                                 'unit', m.unit)), '[]') as items
      from public.stock_item i
      left join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m on true
     where i.household_id = p_household and i.food_id in (select f.food_id from food f)$p$,
   $p$    select coalesce(jsonb_agg(jsonb_build_object('key', 'food:' || held.food_id, 'amount', m.amount,
                                                 'unit', m.unit)), '[]') as items
      from public.stock_item i
     cross join lateral (select private.cuisiner_aliment_tenu(i.food_id, array(select f.food_id from food f))
                                  as food_id) held
      left join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m on true
     where i.household_id = p_household and held.food_id is not null$p$]]);

-- ── 4. « Je n'en ai plus » retire ce que la liste a compté ──────────────────
create or replace function public.cuisiner_sort_du_placard(p_line text, p_version integer)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_session uuid;
  v_listed uuid[];
  v_held uuid[];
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
  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;

  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  -- Les aliments de la liste, comme `food` dans `private.cuisiner_liste` : un id de ligne de recette à confirmer
  -- n'est l'id d'aucun aliment, il ne couvre rien.
  v_listed := array(select b.food_id from private.cuisiner_besoins(v_household) b
                    union
                    select l.food_id from public.shopping_line l
                     where l.household_id = v_household and l.removed_at is null and l.food_id is not null);
  v_held := array(select i.id from public.stock_item i
                   where i.household_id = v_household
                     and private.cuisiner_aliment_tenu(i.food_id, v_listed) = v_line.food_id
                   order by i.id
                     for update);
  if v_held = '{}'
     and not exists (select 1 from public.cook_need_override o
                      where o.session_id = any(v_line.sessions) and o.food_id = v_line.need_id and o.mode in ('have', 'kept')) then
    return jsonb_build_object('status', 'already_done', 'version', v_line.version);
  end if;
  if v_line.state <> 'at_home' or v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;

  delete from public.stock_item i where i.id = any(v_held);
  delete from public.cook_need_override o
   where o.session_id = any(v_line.sessions) and o.food_id = v_line.need_id and o.mode in ('have', 'kept');

  foreach v_session in array v_line.sessions loop
    perform private.cuisiner_recalcule_l_etat(v_session);
  end loop;
  return jsonb_build_object('status', 'ok', 'version', v_line.version);
end $$;
