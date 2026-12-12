-- ═══════════════════════════════════════════════════════════════════════════
-- 0375 · DÉCOCHER UNE LIGNE DE LA LISTE (plan Cuisiner, voie courses, C3b ; spec § 9.2 ; critère 46)
--
-- `public.cuisiner_decoche(ligne, version)` défait ce que la coche (0374) a écrit, et pose un état :
--  - une ligne qui n'est pas cochée (jamais écrite, déjà décochée, ou dont la coche ne compte plus) rend
--    `already_done` ; une version périmée, ou une ligne qui n'est plus sur la liste, rend `ligne_changee` ;
--  - sinon la ligne perd sa quantité prise et retient qui l'a décochée (`checked_by`) ; chaque quantité prise
--    sort du placard, sans jamais en retirer plus qu'il n'en reste : d'abord l'entrée de la ligne, puis les
--    autres du même aliment, des plus récentes aux plus anciennes ; ce qui reste de l'entrée de la ligne
--    n'est plus la sienne. La réponse dit ce qui est sorti (`removed`) et ce que le placard n'avait plus
--    (`kept`, « Le riz est déjà utilisé ») ; l'entretien et l'hygiène, jamais entrés, ne rendent rien ;
--  - l'état des sessions qui demandent la ligne est recalculé : une session prête redevient `shopping`.
--
-- Le placard comparable : le même aliment (une ligne sans aliment : son entrée seule), ramené à l'unité de la
-- ligne par la table des mesures (`cuisiner_en_unite_de_liste`) ; ni le poids d'une pièce, ni une entrée sans
-- quantité : en retirer moins ne fausse que dans le sens sûr.
--
-- Écarts au plan (issue #589) : pas de `p_op` (le `DELETE` n'a pas de clé d'idempotence ; le rejeu rend
-- `already_done`), la version de la ligne vient de `If-Match`.
--
-- VERROUS (A4) : les sessions actives du foyer par identifiant, puis la ligne, puis les `stock_item` qu'elle
-- peut vider, par identifiant ; le recalcul de l'état s'appelle sous le verrou des sessions.
-- COMPATIBLE avec l'appli en ligne : une fonction neuve.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_decoche(text, int);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.cuisiner_decoche(p_line text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_version int;
  v_quantity record;
  v_item record;
  v_left numeric;
  v_out numeric;
  v_removed jsonb := '[]';
  v_kept jsonb := '[]';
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
  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;

  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  if v_line.taken is null then
    return jsonb_build_object('status', 'already_done', 'version', v_line.version);
  end if;
  if v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;

  update public.shopping_line l set taken = null, checked_by = auth.uid(), checked_at = null
   where l.household_id = v_household and l.line_key = p_line
  returning l.version into v_version;

  perform 1 from public.stock_item i
   where i.household_id = v_household and (i.shopping_line_id = p_line or i.food_id = v_line.food_id)
   order by i.id
     for update;
  if coalesce(v_line.aisle, 'other') not in ('cleaning', 'hygiene') then
    for v_quantity in select (q ->> 'amount')::numeric as amount, q ->> 'unit' as unit
                        from jsonb_array_elements(v_line.taken) q loop
      v_left := v_quantity.amount;
      for v_item in select i.id, i.quantity, m.amount as listed
                      from public.stock_item i
                     cross join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m
                     where i.household_id = v_household and (i.shopping_line_id = p_line or i.food_id = v_line.food_id)
                       and m.unit = v_quantity.unit and m.amount > 0
                     order by i.shopping_line_id is not distinct from p_line desc, i.created_at desc, i.id loop
        exit when v_left = 0;
        v_out := least(v_left, v_item.listed);
        if v_out = v_item.listed then
          delete from public.stock_item i where i.id = v_item.id;
        else
          update public.stock_item i
             set quantity = trim_scale(v_item.quantity * (v_item.listed - v_out) / v_item.listed)
           where i.id = v_item.id;
        end if;
        v_left := v_left - v_out;
      end loop;
      if v_left < v_quantity.amount then
        v_removed := v_removed || jsonb_build_object('amount', v_quantity.amount - v_left, 'unit', v_quantity.unit);
      end if;
      if v_left > 0 then
        v_kept := v_kept || jsonb_build_object('amount', v_left, 'unit', v_quantity.unit);
      end if;
    end loop;
  end if;
  update public.stock_item i set shopping_line_id = null
   where i.household_id = v_household and i.shopping_line_id = p_line;

  foreach v_session in array v_line.sessions loop
    perform private.cuisiner_recalcule_l_etat(v_session);
  end loop;
  return jsonb_build_object('status', 'ok', 'version', v_version, 'removed', v_removed, 'kept', v_kept);
end $$;

revoke all on function public.cuisiner_decoche(text, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_decoche(text, int) to authenticated;
