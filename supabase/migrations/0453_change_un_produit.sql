-- ═══════════════════════════════════════════════════════════════════════════
-- 0453 · LA FEUILLE D'UN PRODUIT : LE CHANGER, « FINI », « ANNULER » (plan Semaine et Frigo, W16b, MS12b ; spec § 4.7,
-- § 11.4 ; S12)
--
-- `public.produit_detail(p_product)` : la feuille d'un produit du foyer (sinon null) ; `freezable` est faux une fois le
-- produit sorti du congélateur : la pastille « Congélateur » ne lui est plus offerte.
--
-- `public.change_un_produit(p_product, p_version, p_changes)` change, à la version lue (`If-Match`), la quantité, l'unité,
-- le lieu ou la date (`due_on`, le jour où il devient « à vérifier », comme on la lit) ; une clé absente garde la valeur,
-- une clé nulle l'efface (sauf le lieu). Sous le verrou de la ligne : un produit d'un autre foyer ou inconnu,
-- `produit_introuvable` ; une autre version, `version_perimee` avec le produit à jour ; une unité sans quantité,
-- `donnees_invalides`. Les lieux :
--  - vers le congélateur : congelé maintenant, bon 90 jours ; refusé (`recongelation_interdite`) s'il en est déjà sorti ;
--  - hors du congélateur : `thawed_on` = aujourd'hui, et à manger le lendemain au plus tard, sans jamais reculer une
--    date plus proche ;
--  - une date donnée avec le lieu l'emporte : c'est celle qu'on lit sur l'emballage.
-- Un produit dont la date est passée est « à vérifier » (`to_check`), jamais « à jeter ».
--
-- `public.fini_un_produit(p_finish, p_product)` retire le produit : sa ligne part entière dans `product_finish`, gardée
-- 24 h (l'ancienne appli ne voit donc plus un produit fini), et la réponse porte la proposition de la liste de courses.
-- Le « Fini » se rejoue par son identifiant (créé par le client) : le même produit, de la même personne, `already_done` ;
-- sinon `identifiant_deja_utilise`.
-- `public.annule_un_fini(p_finish)` rend la ligne avec son identifiant, dans les 30 s des gestes
-- (`private.fenetre_annuler_un_geste`, 0283), à une version de plus que celle d'avant : un client qui l'avait lue avant ne
-- l'écrit pas sans la relire. Rejouée, la même réponse ; plus tard, `annulation_trop_tard` ; un « Fini » d'un autre foyer
-- ou inconnu, `reglement_introuvable` ; l'identifiant repris entre-temps par un autre produit,
-- `identifiant_deja_utilise`. Une course ou un aliment de référence supprimé entre-temps ne revient pas avec le produit.
--
-- Verrous : la ligne du produit (« Changer », « Fini »), le « Fini » (« Annuler ») ; aucune fonction ne prend les deux.
-- Données : un « Fini » est à la personne qui l'a dit (`export_my_data`, clé `product_finishes`) ; il part avec son
-- profil et se purge 24 h après (`fins-purge`, chaque heure). La table est fermée au client.
--
-- COMPATIBLE avec l'appli en ligne : table et fonctions neuves que rien n'appelle encore ; le déclencheur de la version
-- ne change rien hors de l'annulation d'un « Fini ».
--
-- Retour arrière :
--   select cron.unschedule('fins-purge');
--   drop function public.annule_un_fini(uuid), public.fini_un_produit(uuid, uuid),
--     public.change_un_produit(uuid, integer, jsonb), public.produit_detail(uuid),
--     private.purge_des_fins(timestamptz), private.fini_deja_la(uuid, uuid, uuid, uuid, timestamptz),
--     private.changement_de_produit(jsonb), private.fiche_du_produit(uuid, uuid, date);
--   `create or replace private.tg_stock_item_zz_version()` avec la définition de 0452 ;
--   `create or replace public.export_my_data()` avec la définition d'avant (sans la clé `product_finishes`) ;
--   drop table public.product_finish;
--   les produits finis restent partis.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Les « Fini », fermés au client : seules les fonctions les lisent et les écrivent ───────────────────────
create table public.product_finish (
  id           uuid primary key,
  household_id uuid not null references public.household (id) on delete cascade,
  person_id    uuid not null references public.user_profile (id) on delete cascade,
  product_id   uuid not null,
  product      jsonb not null,
  created_at   timestamptz not null,
  undone_at    timestamptz
);
create index product_finish_purge on public.product_finish (created_at);
comment on table public.product_finish is
  'S12 : un produit fini, rejouable par son identifiant (créé par le client), annulable 30 s, purgé à 24 h.';
comment on column public.product_finish.product_id is 'Sans clé étrangère : la ligne du produit est supprimée.';
comment on column public.product_finish.product is 'La ligne `stock_item` entière : ce que l''annulation rend.';
comment on column public.product_finish.created_at is
  'L''heure de la base (`public.maintenant()`) : la fenêtre d''annulation en part.';

alter table public.product_finish enable row level security;
alter table public.product_finish force row level security;

revoke all on table public.product_finish
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. La version d'une ligne rendue ────────────────────────────────────────
-- La définition de 0452, sauf l'insertion sous le drapeau transactionnel `popote.produit = rendu`, que seule
-- `annule_un_fini` pose : la ligne rendue garde la version que l'annulation lui donne.
create or replace function private.tg_stock_item_zz_version() returns trigger
language plpgsql set search_path = pg_catalog as $$
begin
  if tg_op = 'INSERT' then
    if current_setting('popote.produit', true) is distinct from 'rendu' then
      new.version := 1;
    end if;
  elsif (to_jsonb(new) - 'version' - 'updated_at' - 'aliment_id')
        is distinct from (to_jsonb(old) - 'version' - 'updated_at' - 'aliment_id') then
    new.version := old.version + 1;
  else
    new.version := old.version;
  end if;
  return new;
end $$;

-- ── 3. La feuille ───────────────────────────────────────────────────────────
-- La date se lit comme dans les lieux du frigo (0452) : `due_on` est le jour où le produit n'est plus bon.
create function private.fiche_du_produit(p_household uuid, p_product uuid, p_today date) returns jsonb
language sql stable set search_path = public, pg_temp as $$
  select jsonb_build_object(
           'product_id', s.id, 'version', s.version, 'label', s.label,
           'place', case s.location when 'frigo' then 'fridge' when 'congelateur' then 'freezer' else 'pantry' end,
           'quantity', s.quantity, 'unit', s.unit, 'due_on', d.due_on,
           'to_check', coalesce(d.due_on <= p_today, false), 'freezable', s.thawed_on is null)
    from public.stock_item s
   cross join lateral (select private.jour_de_paris(s.expires_at - interval '1 second') + 1 as due_on) d
   where s.id = p_product and s.household_id = p_household
$$;

create function public.produit_detail(p_product uuid) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_household constant uuid := public.current_household();
begin
  if auth.uid() is null or v_household is null then
    return null;
  end if;
  return private.fiche_du_produit(v_household, p_product, private.jour_de_paris(public.maintenant()));
end $$;
comment on function public.produit_detail(uuid) is 'La feuille d''un produit du foyer ; null sinon.';

-- ── 4. Changer un produit ───────────────────────────────────────────────────
-- Rend les changements lus, aux clés données (une au moins), le lieu traduit et l'unité nettoyée ; null sinon.
create function private.changement_de_produit(p_changes jsonb) returns jsonb
language plpgsql immutable set search_path = pg_catalog as $$
declare
  v_result jsonb := '{}';
  v_number numeric;
  v_unit text;
begin
  if jsonb_typeof(p_changes) is distinct from 'object' or p_changes = '{}'
     or exists (select 1 from jsonb_object_keys(p_changes) k where k not in ('quantity', 'unit', 'place', 'due_on')) then
    return null;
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

create function public.change_un_produit(p_product uuid, p_version integer, p_changes jsonb) returns jsonb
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
     set quantity = v_quantity, unit = v_unit, location = v_location, frozen_at = v_frozen_at,
         thawed_on = v_thawed_on, expires_at = v_expires_at
   where s.id = p_product;

  return jsonb_build_object('status', 'ok', 'product', private.fiche_du_produit(v_household, p_product, v_today),
                            'places', private.lieux_du_frigo(v_household, v_now),
                            'door', private.etat_du_frigo(v_household, v_now));
end $$;
comment on function public.change_un_produit(uuid, integer, jsonb) is
  'Change la quantité, l''unité, le lieu ou la date d''un produit, à la version lue.';

-- ── 5. « Fini » ─────────────────────────────────────────────────────────────
-- Le « Fini » déjà là : du même foyer, de la même personne et du même produit, la réponse `already_done` ; sinon
-- `identifiant_deja_utilise`. Absent : null.
create function private.fini_deja_la(p_finish uuid, p_household uuid, p_person uuid, p_product uuid,
                                     p_now timestamptz) returns jsonb
language plpgsql stable set search_path = public, pg_temp as $$
declare
  v_existing public.product_finish;
begin
  select * into v_existing from public.product_finish f where f.id = p_finish;
  if not found then
    return null;
  end if;
  if v_existing.household_id <> p_household or v_existing.person_id <> p_person
     or v_existing.product_id <> p_product then
    return jsonb_build_object('status', 'identifiant_deja_utilise');
  end if;
  return jsonb_build_object(
    'status', 'ok', 'outcome', 'already_done', 'finish_id', p_finish,
    'undo_until', v_existing.created_at + private.fenetre_annuler_un_geste(),
    'shopping_offer', jsonb_build_object('product_id', p_product, 'label', v_existing.product ->> 'label',
                                         'food_id', v_existing.product -> 'food_id'),
    'places', private.lieux_du_frigo(p_household, p_now), 'door', private.etat_du_frigo(p_household, p_now));
end $$;

create function public.fini_un_produit(p_finish uuid, p_product uuid) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_product public.stock_item;
  v_replay jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_finish is null or p_product is null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  v_replay := private.fini_deja_la(p_finish, v_household, v_me, p_product, v_now);
  if v_replay is not null then
    return v_replay;
  end if;

  select * into v_product from public.stock_item s
   where s.id = p_product and s.household_id = v_household
     for update;
  if not found then
    -- le même « Fini », envoyé deux fois en même temps : le second a attendu le verrou du premier
    return coalesce(private.fini_deja_la(p_finish, v_household, v_me, p_product, v_now),
                    jsonb_build_object('status', 'produit_introuvable'));
  end if;
  insert into public.product_finish (id, household_id, person_id, product_id, product, created_at)
  values (p_finish, v_household, v_me, p_product, to_jsonb(v_product), v_now)
  on conflict (id) do nothing;
  if not found then
    -- l'identifiant, pris en même temps pour un autre produit
    return private.fini_deja_la(p_finish, v_household, v_me, p_product, v_now);
  end if;
  delete from public.stock_item s where s.id = p_product;

  return jsonb_build_object(
    'status', 'ok', 'outcome', 'done', 'finish_id', p_finish,
    'undo_until', v_now + private.fenetre_annuler_un_geste(),
    'shopping_offer', jsonb_build_object('product_id', p_product, 'label', v_product.label,
                                         'food_id', v_product.food_id),
    'places', private.lieux_du_frigo(v_household, v_now), 'door', private.etat_du_frigo(v_household, v_now));
end $$;
comment on function public.fini_un_produit(uuid, uuid) is
  '« Fini » : le produit quitte le stock, gardé 24 h pour l''annulation ; la liste de courses est proposée.';

-- ── 6. Annuler un « Fini » ──────────────────────────────────────────────────
create function public.annule_un_fini(p_finish uuid) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_finish public.product_finish;
  v_row jsonb;
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  -- Le verrou du « Fini » sérialise deux annulations : la seconde relit `undone_at` posé par la première.
  select * into v_finish from public.product_finish f
   where f.id = p_finish and f.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'reglement_introuvable');
  end if;

  if v_finish.undone_at is null then
    if v_now > v_finish.created_at + private.fenetre_annuler_un_geste() then
      return jsonb_build_object('status', 'annulation_trop_tard');
    end if;
    -- une course ou un aliment de référence supprimé entre-temps ne revient pas avec le produit
    v_row := v_finish.product || jsonb_build_object(
      'version', (v_finish.product ->> 'version')::int + 1,
      'shopping_item_id', (select to_jsonb(i.id) from public.shopping_item i
                            where i.id = (v_finish.product ->> 'shopping_item_id')::uuid),
      'food_id', (select to_jsonb(f.id) from public.food f where f.id = (v_finish.product ->> 'food_id')::uuid),
      'updated_at', v_now);
    begin
      perform set_config('popote.produit', 'rendu', true);
      insert into public.stock_item select * from jsonb_populate_record(null::public.stock_item, v_row);
      perform set_config('popote.produit', '', true);
    exception when unique_violation then
      -- le bloc annulé rend aussi le drapeau
      return jsonb_build_object('status', 'identifiant_deja_utilise');
    end;
    update public.product_finish f set undone_at = v_now where f.id = p_finish;
  end if;

  return jsonb_build_object(
    'status', 'ok',
    'product', private.fiche_du_produit(v_household, v_finish.product_id, private.jour_de_paris(v_now)),
    'places', private.lieux_du_frigo(v_household, v_now), 'door', private.etat_du_frigo(v_household, v_now));
end $$;
comment on function public.annule_un_fini(uuid) is
  'Annule un « Fini » dans les 30 s : le produit revient avec son identifiant ; rejouée, même réponse.';

-- ── 7. La purge, 24 h après le « Fini » ─────────────────────────────────────
create function private.purge_des_fins(p_now timestamptz) returns integer
language sql volatile security definer set search_path = '' as $$
  with parties as (
    delete from public.product_finish f where f.created_at < p_now - interval '24 hours' returning 1
  )
  select count(*)::integer from parties;
$$;

-- Planification gardée comme 0181 : sans `pg_cron`, la migration passe et un avertissement le dit.
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('fins-purge', '19 * * * *', 'select private.purge_des_fins(now())')$q$;
    exception when others then
      raise warning 'LA PURGE DES « FINI » N''EST PAS PLANIFIÉE : % (job « fins-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DES « FINI » N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > Extensions), '
      'puis : select cron.schedule(''fins-purge'', ''19 * * * *'', ''select private.purge_des_fins(now())'').';
  end if;
end $$;

-- ── 8. L'export de la personne : ses « Fini » et le produit retiré ──────────────────────────────────────────────
-- `export_my_data` est `security definer` : les droits des tables ne comptent pas ici. La clé s'ajoute dans un objet de
-- plus : un appel de fonction prend au plus 100 arguments.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text := $ajout$  ) || jsonb_build_object(
    'product_finishes', (select coalesce(jsonb_agg(jsonb_build_object(
                                  'id', f.id, 'product_id', f.product_id, 'product', f.product,
                                  'created_at', f.created_at, 'undone_at', f.undone_at)
                                order by f.created_at, f.id), '[]'::jsonb)
                            from public.product_finish f where f.person_id = auth.uid())
$ajout$;
begin
  if v_corps not like '%product_finishes%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%product_finishes%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

revoke all on function private.fiche_du_produit(uuid, uuid, date), private.changement_de_produit(jsonb),
  private.fini_deja_la(uuid, uuid, uuid, uuid, timestamptz), private.purge_des_fins(timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.produit_detail(uuid), public.change_un_produit(uuid, integer, jsonb),
  public.fini_un_produit(uuid, uuid), public.annule_un_fini(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.produit_detail(uuid), public.change_un_produit(uuid, integer, jsonb),
  public.fini_un_produit(uuid, uuid), public.annule_un_fini(uuid) to authenticated;
