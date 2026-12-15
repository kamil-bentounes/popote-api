-- ═══════════════════════════════════════════════════════════════════════════
-- 0834 · UN ARTICLE AJOUTÉ À LA MAIN, REDIT AU PLURIEL OU AU SINGULIER, EST SA LIGNE
--        (défaut de la passe 3 : « courses.pluriel » ; décision du superviseur, 15/12 15:52)
--
-- `public.cuisiner_ajoute_un_article` (corps de 0830) rapprochait un nom de la ligne encore à acheter de même forme
-- (`private.cuisiner_forme_d_un_nom` : casse, accents, s ou x final) pour les seules lignes du menu (`not l.manual`).
-- « Singe poireau » puis « Singe poireaux », ajoutés à la main, donnaient deux lignes (`label:singe-poireau`,
-- `label:singe-poireaux`). Le rapprochement vaut désormais aussi pour un article ajouté à la main : le second rend
-- la ligne du premier, `already_done` (l'API : `200 already_on_list`). Une ligne cochée, même en partie
-- (`checked`), ou retirée n'est plus sur la liste à acheter : elle ne retient pas l'article, qui s'ajoute.
-- Deux noms d'une même forme ajoutés à la fois prenaient deux clés et ne se voyaient pas : un verrou consultatif
-- par foyer et par forme les fait passer l'un après l'autre.
--
-- NUMÉRO : tranche 0830-0839 ; après 0830 (le corps repris).
-- DROITS : la fonction, `authenticated` seul, redit ici.
-- VERROUS : le verrou de l'identifiant (0830), puis celui de la forme, puis la ligne ; jamais dans l'autre ordre.
-- Aucun foyer ni aucune personne n'est verrouillé ici.
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes statuts ; `already_done` plus souvent.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_ajoute_un_article` de 0830 (`create or replace`, avec ses `revoke` et
--   `grant`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.cuisiner_ajoute_un_article(p_op uuid, p_label text, p_quantity jsonb) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_name constant text := btrim(regexp_replace(p_label, '\s+', ' ', 'g'));
  v_quantity jsonb := nullif(p_quantity, 'null');
  v_request jsonb;
  v_article record;
  v_listed record;
  v_key text;
  v_line public.shopping_line;
  v_version int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if v_quantity is not null then
    v_quantity := private.cuisiner_quantite_prise(jsonb_build_array(v_quantity)) -> 0;
  end if;
  if p_op is null or coalesce(v_name, '') = '' or char_length(v_name) > 80
     or v_name ~ '[\u0001-\u001f\u007f-\u009f\u00ad\u061c\u2060\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]'
     or (v_quantity is null and nullif(p_quantity, 'null') is not null) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  v_request := jsonb_build_object('name', v_name, 'quantity', v_quantity);

  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('cuisiner_ajoute_un_article'),
                                           pg_catalog.hashtext(p_op::text));
  select * into v_line from public.shopping_line l where l.household_id = v_household and l.operation_id = p_op;
  if found then
    if v_line.operation_request is distinct from v_request and v_line.operation_request is not null then
      return jsonb_build_object('status', 'identifiant_deja_utilise');
    end if;
    return jsonb_build_object('status', 'replay', 'line_key', v_line.line_key, 'version', v_line.version);
  end if;
  -- Deux noms d'une même forme ajoutés à la fois (« poireau », « poireaux ») : le second relit la ligne du premier.
  perform pg_catalog.pg_advisory_xact_lock(
    pg_catalog.hashtext('cuisiner_ajoute_un_article:forme'),
    pg_catalog.hashtext(v_household::text || private.cuisiner_forme_d_un_nom(v_name)));

  -- Ce qui est encore à acheter sous la même forme (« courgettes » quand le menu demande « Courgette »,
  -- « poireaux » après « poireau » ajouté à la main) est sa ligne, pas une de plus. Cochée, elle ne retient rien.
  select l.line_key, l.version into v_listed
    from private.cuisiner_liste(v_household) l
    left join public.food f on f.id = l.food_id
   where l.state in ('to_buy', 'to_resume', 'partly')
     and private.cuisiner_forme_d_un_nom(v_name)
         in (private.cuisiner_forme_d_un_nom(l.label),
             private.cuisiner_forme_d_un_nom(private.cuisiner_nom_d_un_aliment(f.name)))
   order by l.line_key
   limit 1;
  if found then
    return jsonb_build_object('status', 'already_done', 'line_key', v_listed.line_key, 'version', v_listed.version);
  end if;

  select * into v_article from private.cuisiner_devine_l_article(v_name);
  v_key := private.cuisiner_cle_d_un_libelle(v_article.label);
  -- Une création concurrente de la même ligne : l'insertion attend la sienne, puis la ligne se relit verrouillée.
  -- Elle vient d'un autre identifiant : le verrou fait attendre le même.
  loop
    insert into public.shopping_line (household_id, line_key, label, aisle, detached, detached_amount, detached_unit,
                                      operation_id, operation_request, added_by)
    values (v_household, v_key, v_article.label, v_article.aisle, true, (v_quantity ->> 'amount')::numeric,
            v_quantity ->> 'unit', p_op, v_request, auth.uid())
    on conflict (household_id, line_key) do nothing
    returning version into v_version;
    if v_version is not null then
      return jsonb_build_object('status', 'ok', 'line_key', v_key, 'version', v_version);
    end if;
    select * into v_line from public.shopping_line l
     where l.household_id = v_household and l.line_key = v_key
       for update;
    exit when found;
  end loop;

  if v_line.removed_at is null and v_line.checked_at is null then
    return jsonb_build_object('status', 'already_done', 'line_key', v_key, 'version', v_line.version);
  end if;

  perform 1 from public.stock_item i
   where i.household_id = v_household and i.shopping_line_id = v_key
   order by i.id
     for update;
  update public.stock_item i set shopping_line_id = null
   where i.household_id = v_household and i.shopping_line_id = v_key;
  update public.shopping_line l
     set detached_amount = (v_quantity ->> 'amount')::numeric, detached_unit = v_quantity ->> 'unit', taken = null,
         checked_by = null, checked_at = null, resume_later = false, removed_at = null, operation_id = p_op,
         operation_request = v_request, added_by = auth.uid()
   where l.household_id = v_household and l.line_key = v_key
  returning l.version into v_version;
  return jsonb_build_object('status', 'ok', 'line_key', v_key, 'version', v_version);
end $$;

revoke all on function public.cuisiner_ajoute_un_article(uuid, text, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_ajoute_un_article(uuid, text, jsonb) to authenticated;
