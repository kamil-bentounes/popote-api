-- ═══════════════════════════════════════════════════════════════════════════
-- 0467 · RENOMMER UN PRODUIT (plan Semaine et Frigo, W16b ; spec § 11.4 ; demande web #419)
--
-- La feuille d'un produit montre son nom : `public.change_un_produit` accepte la clé `label`, lue comme au rangement
-- (`public.range_des_produits`, 0452) : une chaîne de 1 à 80 caractères sans ses blancs du bord, sans caractère de
-- contrôle ; nulle ou autre, `donnees_invalides`. Le reste ne change pas : même verrou de ligne, même version lue.
-- Le lien à « Nos produits » suit le nouveau nom par le déclencheur `stock_item_aliment` (0452), et la version monte
-- seulement si le nom change (`stock_item_zz_version`).
--
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; l'API d'avant n'envoie jamais `label`.
--
-- Retour arrière : `create or replace` de `private.changement_de_produit(jsonb)` et de
-- `public.change_un_produit(uuid, integer, jsonb)` avec les définitions de 0453 ; un nom changé entre-temps reste.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Rend les changements lus, aux clés données (une au moins), le nom sans ses blancs du bord, le lieu traduit et
-- l'unité nettoyée ; null sinon.
create or replace function private.changement_de_produit(p_changes jsonb) returns jsonb
language plpgsql immutable set search_path = pg_catalog as $$
declare
  v_result jsonb := '{}';
  v_number numeric;
  v_unit text;
  v_label text;
begin
  if jsonb_typeof(p_changes) is distinct from 'object' or p_changes = '{}'
     or exists (select 1 from jsonb_object_keys(p_changes) k
                 where k not in ('label', 'quantity', 'unit', 'place', 'due_on')) then
    return null;
  end if;
  if p_changes ? 'label' then
    if jsonb_typeof(p_changes -> 'label') <> 'string' then
      return null;
    end if;
    v_label := btrim(p_changes ->> 'label');
    if char_length(v_label) not between 1 and 80 or v_label ~ '[[:cntrl:]]' then
      return null;
    end if;
    v_result := v_result || jsonb_build_object('label', v_label);
  end if;
  if p_changes ? 'quantity' then
    if jsonb_typeof(p_changes -> 'quantity') = 'number' then
      v_number := (p_changes ->> 'quantity')::numeric;
      if v_number <= 0 or v_number > 100000 or v_number <> round(v_number, 3) then
        return null;
      end if;
    elsif jsonb_typeof(p_changes -> 'quantity') <> 'null' then
      return null;
    end if;
    v_result := v_result || jsonb_build_object('quantity', v_number);
  end if;
  if p_changes ? 'unit' then
    if jsonb_typeof(p_changes -> 'unit') = 'string' then
      v_unit := btrim(p_changes ->> 'unit');
      if char_length(v_unit) not between 1 and 20 or v_unit ~ '[[:cntrl:]]' then
        return null;
      end if;
    elsif jsonb_typeof(p_changes -> 'unit') <> 'null' then
      return null;
    end if;
    v_result := v_result || jsonb_build_object('unit', v_unit);
  end if;
  if p_changes ? 'place' then
    if p_changes ->> 'place' not in ('fridge', 'freezer', 'pantry') or jsonb_typeof(p_changes -> 'place') <> 'string' then
      return null;
    end if;
    v_result := v_result || jsonb_build_object('location', case p_changes ->> 'place' when 'fridge' then 'frigo'
                                                             when 'freezer' then 'congelateur' else 'placard' end);
  end if;
  if p_changes ? 'due_on' then
    if not (jsonb_typeof(p_changes -> 'due_on') = 'null'
            or (jsonb_typeof(p_changes -> 'due_on') = 'string' and p_changes ->> 'due_on' ~ '^\d{4}-\d{2}-\d{2}$'
                and pg_input_is_valid(p_changes ->> 'due_on', 'date'))) then
      return null;
    end if;
    v_result := v_result || jsonb_build_object('due_on', p_changes -> 'due_on');
  end if;
  return v_result;
end $$;

create or replace function public.change_un_produit(p_product uuid, p_version integer, p_changes jsonb) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_changes constant jsonb := private.changement_de_produit(p_changes);
  v_product public.stock_item;
  v_location text;
  v_quantity numeric;
  v_unit text;
  v_frozen_at timestamptz;
  v_thawed_on date;
  v_expires_at timestamptz;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_product is null or p_version is null or p_version < 1 or v_changes is null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  select * into v_product from public.stock_item s
   where s.id = p_product and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'produit_introuvable');
  end if;
  if v_product.version <> p_version then
    return jsonb_build_object('status', 'version_perimee',
                              'product', private.fiche_du_produit(v_household, p_product, v_today));
  end if;

  v_location := coalesce(v_changes ->> 'location', v_product.location);
  v_quantity := case when v_changes ? 'quantity' then (v_changes ->> 'quantity')::numeric else v_product.quantity end;
  v_unit := case when v_changes ? 'unit' then v_changes ->> 'unit' else v_product.unit end;
  -- une unité dit de quoi est faite une quantité ; une ligne de l'ancienne appli qui n'en a pas change de lieu
  -- sans être corrigée
  if (v_changes ? 'quantity' or v_changes ? 'unit') and v_unit is not null and v_quantity is null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;

  v_frozen_at := v_product.frozen_at;
  v_thawed_on := v_product.thawed_on;
  v_expires_at := v_product.expires_at;
  if v_location = 'congelateur' and v_product.location <> 'congelateur' then
    if v_product.thawed_on is not null then
      return jsonb_build_object('status', 'recongelation_interdite');
    end if;
    v_frozen_at := v_now;
    v_expires_at := ((v_today + (select g.congelateur from private.durees_de_garde() g))::timestamp
                       at time zone 'Europe/Paris');
  elsif v_location <> 'congelateur' and v_product.location = 'congelateur' then
    -- à manger le lendemain au plus tard ; `least` ignore une date nulle
    v_frozen_at := null;
    v_thawed_on := v_today;
    v_expires_at := least(v_expires_at, (v_today + (select g.sortie from private.durees_de_garde() g))::timestamp
                                          at time zone 'Europe/Paris');
  end if;
  if v_changes ? 'due_on' then
    v_expires_at := (v_changes ->> 'due_on')::date::timestamp at time zone 'Europe/Paris';
  end if;

  update public.stock_item s
     set label = coalesce(v_changes ->> 'label', v_product.label), quantity = v_quantity, unit = v_unit,
         location = v_location, frozen_at = v_frozen_at, thawed_on = v_thawed_on, expires_at = v_expires_at
   where s.id = p_product;

  return jsonb_build_object('status', 'ok', 'product', private.fiche_du_produit(v_household, p_product, v_today),
                            'places', private.lieux_du_frigo(v_household, v_now),
                            'door', private.etat_du_frigo(v_household, v_now));
end $$;
comment on function public.change_un_produit(uuid, integer, jsonb) is
  'Change le nom, la quantité, l''unité, le lieu ou la date d''un produit, à la version lue.';

revoke all on function private.changement_de_produit(jsonb), public.change_un_produit(uuid, integer, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.change_un_produit(uuid, integer, jsonb) to authenticated;
