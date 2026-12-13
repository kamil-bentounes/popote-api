-- ═══════════════════════════════════════════════════════════════════════════
-- 0313 · CE QUE LE ROUTEUR DE L'ASSISTANT LIT ET RÉTABLIT (plan socle 0.5 IA, I17b)
--
-- Avant chaque appel, le routeur lit d'un coup (`private.ia_route_etat`) ce que `popote_api` ne peut pas lire
-- lui-même : l'état de chaque maillon de la chaîne et sa marge (le reste de sa limite la plus proche, rapporté à
-- son plafond, pour répartir entre maillons équivalents), la fin de son jour chez le fournisseur (un quota du jour
-- épuisé), les paliers ou maillons coupés par `ia_paliers_coupes`, relus à chaque appel, et les lignes datées
-- posées par le propriétaire (`ia_gemini_gratuit_accepte_le`, `ia_groq_zdr_confirme_le`…), qui ouvrent un palier
-- ou une classe de données.
--
-- Après un succès, `private.ia_maillon_retablit` remet `ok` un maillon dont le repos ou l'épuisement est échu :
-- le disjoncteur repart de 60 s. Il ne lève jamais un retrait, ni une indisponibilité encore en cours (`marque`
-- avec `ok` lèverait tout). Sur un `402` du palier payant, `private.ia_solde_nul` remet à zéro le solde prépayé
-- déclaré : le payant reste fermé jusqu'à ce que le propriétaire déclare sa recharge.
--
-- Formats lus dans `instance_setting` :
--   ia_paliers_coupes   {"tiers": ["gemini_gratuit", "groq/openai/gpt-oss-120b"]} (0310) : des paliers ou des
--                       maillons ;
--                       une valeur illisible lève (échec fermé : aucun appel ne part tant qu'elle l'est).
--   ia_…_le             {"date": "2026-11-14"} : posée à partir de ce jour (Paris) ; illisible, elle n'ouvre rien.
--
-- Aucune donnée de personne ni de foyer. COMPATIBLE avec l'appli en ligne : fonctions neuves, que rien n'appelle.
--
-- Retour arrière :
--   drop function private.ia_route_etat(text[], text[]), private.ia_maillon_retablit(text), private.ia_solde_nul();
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create function private.ia_route_etat(p_maillons text[], p_lignes text[])
returns table (maillon text, etat text, jusqu_a timestamptz, depuis timestamptz, motif text, marge numeric,
               fin_du_jour timestamptz, maintenant timestamptz, coupes text[], lignes_posees text[])
language plpgsql stable security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_coupes jsonb;
  v_lignes_posees text[];
begin
  if p_maillons is null or pg_catalog.cardinality(p_maillons) not between 1 and 100
     or exists (select from pg_catalog.unnest(p_maillons) m(cle)
                 where m.cle is null or m.cle !~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$')
     or p_lignes is null or pg_catalog.cardinality(p_lignes) > 20
     or exists (select from pg_catalog.unnest(p_lignes) l(cle)
                 where l.cle is null or l.cle !~ '^ia_[a-z0-9_]{1,60}_le$') then
    raise exception 'état de route invalide' using errcode = 'invalid_parameter_value';
  end if;

  select s.value -> 'tiers' into v_coupes from public.instance_setting s where s.key = 'ia_paliers_coupes';
  if found and (pg_catalog.jsonb_typeof(v_coupes) is distinct from 'array'
                or exists (select from pg_catalog.jsonb_array_elements(v_coupes) c(valeur)
                            where pg_catalog.jsonb_typeof(c.valeur) <> 'string'
                               or c.valeur #>> '{}' !~ '^[a-z_]{1,40}(/@?[a-z0-9][a-z0-9./_-]{0,99})?$')) then
    raise exception 'ia_paliers_coupes illisible : {"tiers": [palier ou maillon, …]} attendu'
      using errcode = 'data_exception';
  end if;

  -- `pg_input_is_valid` : une date mal écrite n'ouvre rien, sans lever.
  select coalesce(pg_catalog.array_agg(s.key order by s.key), '{}') into v_lignes_posees
    from public.instance_setting s
   where s.key = any(p_lignes)
     and pg_catalog.jsonb_typeof(s.value -> 'date') = 'string'
     and pg_catalog.pg_input_is_valid(s.value ->> 'date', 'date')
     and (s.value ->> 'date')::date <= (v_maintenant at time zone 'Europe/Paris')::date;

  return query
  select m.cle,
         coalesce(e.etat, 'ok'), e.jusqu_a, e.depuis, e.motif,
         (select pg_catalog.min(greatest(0, l.plafond - coalesce(c.consomme, 0) - coalesce(c.reserve, 0))
                                ::numeric / l.plafond)
            from public.ia_maillon_limite l
                 cross join lateral private.ia_maillon_fenetre(l.maillon, l.fenetre, v_maintenant) f
                 left join public.ia_maillon_conso c
                   on (c.maillon, c.unite, c.fenetre, c.debut) = (l.maillon, l.unite, l.fenetre, f.debut)
           where l.maillon in (m.cle, pg_catalog.split_part(m.cle, '/', 1))),
         (select j.fin from private.ia_maillon_fenetre(m.cle, 'day', v_maintenant) j),
         v_maintenant,
         coalesce(array(select c.valeur from pg_catalog.jsonb_array_elements_text(v_coupes) c(valeur)), '{}'),
         v_lignes_posees
    from pg_catalog.unnest(p_maillons) with ordinality m(cle, rang)
    left join public.ia_maillon_etat e on e.maillon = m.cle
   order by m.rang;
end $$;

-- Vrai : le maillon était au repos ou épuisé, jusqu'à un instant passé, et il est `ok`. Un retrait reste.
create function private.ia_maillon_retablit(p_maillon text)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
begin
  if p_maillon is null or p_maillon !~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$' then
    raise exception 'maillon invalide' using errcode = 'invalid_parameter_value';
  end if;
  update public.ia_maillon_etat
     set etat = 'ok', jusqu_a = null, motif = null, depuis = public.maintenant()
   where maillon = p_maillon and etat in ('repos', 'epuise') and jusqu_a <= public.maintenant();
  return found;
end $$;

-- Un `402` : le solde déclaré n'existe plus chez le fournisseur. Ne fait que baisser le solde, jamais le monter.
create function private.ia_solde_nul()
returns void language sql volatile security definer set search_path = '' as $$
  update public.instance_setting set value = pg_catalog.jsonb_build_object('amount', 0)
   where key = 'ia_solde_prepaye_microusd'
$$;

revoke all on function private.ia_route_etat(text[], text[]), private.ia_maillon_retablit(text),
  private.ia_solde_nul()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_route_etat(text[], text[]), private.ia_maillon_retablit(text),
  private.ia_solde_nul()
  to popote_api;
