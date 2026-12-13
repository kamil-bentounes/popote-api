-- ═══════════════════════════════════════════════════════════════════════════
-- 0464 · « RANGER » EN UNE PHRASE : CE QUE LE SERVEUR SAIT MIEUX QUE LE MODÈLE (plan Semaine et Frigo, W18b ;
-- spec S10)
--
-- `POST /stock-recaps` lit une phrase par le modèle, hors de toute transaction, et n'écrit rien. Il tient la base
-- deux fois, brièvement :
--  - avant le modèle, `public.popote_disponible_pour_moi()` : `aucun_foyer` sans personne ou sans foyer ;
--    `popote_au_repos` et `back_at` quand Popote se repose (`private.popote_disponible`, 0233, comme le dosage
--    d'une habitude, 0242) ; sinon `ok` et le foyer, que la trace du modèle porte ;
--  - après, `public.rapproche_un_rangement(p_names)` : les noms du brouillon (30 au plus, la coupe du
--    récapitulatif) rapprochés, par `public.nom_comparable`, de « Nos produits » (`aliment`, un au plus par nom :
--    `aliment_label_unique`) et du stock du foyer. Chaque nom revient tel que le brouillon l'a écrit. Un aliment
--    donne les valeurs d'une unité, arrondies comme une part ; un produit du stock, le premier de son lieu dans
--    l'ordre de l'écran (`private.lieux_du_frigo` : le plus pressé, puis le nom), avec sa version. Rien n'est
--    lu hors du foyer de `auth.uid()` : sans foyer, rien n'est rapproché.
--
-- `security definer` : la disponibilité est dans `private`, fermé aux clients ; le rapprochement borne lui-même
-- chaque lecture au foyer, comme `public.ia_lit_frigo` (0462). Ni l'une ni l'autre n'écrit.
--
-- DROITS : les deux à `authenticated` seul.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves que rien n'appelle encore.
-- RETOUR ARRIÈRE :
--   drop function public.popote_disponible_pour_moi(), public.rapproche_un_rangement(text[]);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.popote_disponible_pour_moi() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_available boolean;
  v_back_at timestamptz;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select d.available, d.back_at into v_available, v_back_at
    from private.popote_disponible(v_household, public.maintenant()) d;
  if not v_available then
    return jsonb_build_object('status', 'popote_au_repos', 'back_at', v_back_at);
  end if;
  return jsonb_build_object('status', 'ok', 'household_id', v_household);
end $$;

create function public.rapproche_un_rangement(p_names text[]) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
begin
  if p_names is null or cardinality(p_names) > 30 then
    raise exception 'noms_invalides' using errcode = '22023';
  end if;
  return jsonb_build_object(
    'products', coalesce((
      select jsonb_agg(jsonb_build_object(
               'name', n.name,
               'kcal', round(a.kcal_100g * a.unite_g / 100)::integer,
               'protein', round(a.protein_100g * a.unite_g / 100, 1)) order by n.name)
        from (select distinct unnest(p_names) as name) n
        join public.aliment a
          on a.household_id = v_household and public.nom_comparable(a.label) = public.nom_comparable(n.name)),
      '[]'),
    'stock', coalesce((
      select jsonb_agg(jsonb_build_object(
               'name', s.name, 'place', s.place, 'product_id', s.id, 'version', s.version,
               'quantity', s.quantity, 'unit', s.unit) order by s.name, s.place)
        from (select distinct on (n.name, l.place) n.name, l.place, i.id, i.version, i.quantity, i.unit
                from (select distinct unnest(p_names) as name) n
                join public.stock_item i
                  on i.household_id = v_household
                 and public.nom_comparable(i.label) = public.nom_comparable(n.name)
               cross join lateral (
                 select case i.location when 'frigo' then 'fridge' when 'congelateur' then 'freezer'
                                        else 'pantry' end as place) l
               cross join lateral (
                 select private.jour_de_paris(i.expires_at - interval '1 second') + 1 as due_on) d
               order by n.name, l.place, d.due_on nulls last, i.label, i.id) s),
      '[]'));
end $$;

comment on function public.popote_disponible_pour_moi() is
  'Avant de lire une phrase : aucun_foyer, popote_au_repos (back_at), ou ok et le foyer.';
comment on function public.rapproche_un_rangement(text[]) is
  'Les noms d''un brouillon de rangement rapprochés de Nos produits et du stock du foyer ; n''écrit rien.';

revoke all on function public.popote_disponible_pour_moi(), public.rapproche_un_rangement(text[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.popote_disponible_pour_moi(), public.rapproche_un_rangement(text[])
  to authenticated;
