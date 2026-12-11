-- ═══════════════════════════════════════════════════════════════════════════
-- 0175 · LA BANQUE : DÉBRANCHER (voie Banque K3c, migration K-M1 ; spec Budget § 11.4, § 11.6 ; décisions D29, D44)
--
-- Deux fonctions pour `authenticated`, une par usage, car elles n'effacent pas la même chose :
--   `budget_debranche`          le compte joint : coupe l'accès chez la banque, efface les données brutes lues (opérations non validées, soldes,
--                               lectures, numéro masqué) ; les opérations VALIDÉES et les totaux des mois restent, personne ne les efface seul ;
--   `budget_debranche_un_perso` le compte d'une personne : coupe l'accès, efface TOUT ce qui en a été lu, tout de suite, et ses règles apprises.
-- Le donneur seul débranche : un autre membre reçoit `compte_d_un_autre` (il lit l'état du consentement, ce statut ne lui apprend rien) ;
-- un donneur parti ne laisse personne pouvant débrancher, sa connexion se reprend (`take_over`). Débrancher vaut même plan en pause,
-- consentement échu ou en cours de choix : c'est un geste de protection. Rejouer un débranchement fini rend `replay` sans rien changer.
--
-- La session part en file de fermeture avec son contexte d'origine (SQL ne rechiffre pas) ; les demandes d'accord vivantes qui visaient la
-- connexion expirent ; les comptes de la connexion sont supprimés (leur numéro masqué avec eux).
--
-- `private.budget_efface_les_donnees_lues` est le crochet de K5 : les opérations, les soldes et les lectures n'existent pas encore, K5 en
-- redéfinit le corps (à signature égale). Les règles apprises d'un perso attendent la même migration : `budget_label_rule` n'a pas encore
-- de portée personnelle.
--
-- DROITS : `authenticated` seul pour les deux fonctions ; `private.*` à personne ; `public`, `anon`, `service_role`, `popote_api`,
-- `popote_internal` : rien. COMPATIBLE avec l'appli en ligne : des fonctions neuves que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function public.budget_debranche(uuid, int), public.budget_debranche_un_perso(uuid, int),
-- private.budget_efface_les_donnees_lues(uuid, boolean), private.budget_debranche_la_connexion(uuid, boolean);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Crochet de K5 : efface ce qui a été lu pour cette connexion. `p_tout` : un perso (toutes les opérations) plutôt que le joint (les non validées).
create function private.budget_efface_les_donnees_lues(p_connection uuid, p_tout boolean) returns void
language plpgsql set search_path = '' as $$
begin
  null;
end $$;

-- Le geste commun : demandes qui visaient la connexion expirées, données lues effacées, session en fermeture, comptes supprimés, révocation.
create function private.budget_debranche_la_connexion(p_connection uuid, p_tout boolean) returns int
language plpgsql set search_path = '' as $$
declare
  v_version int;
begin
  update public.budget_bank_authorization set state = 'expired', lease_until = null
   where supersedes_id = p_connection and state in ('pending', 'exchanging');
  perform private.budget_efface_les_donnees_lues(p_connection, p_tout);
  perform private.budget_ferme_la_session(p_connection);
  delete from public.budget_bank_account where connection_id = p_connection;
  update public.budget_bank_connection
     set state = 'revoked', revoked_at = public.maintenant(), version = version + 1
   where id = p_connection
  returning version into v_version;
  return v_version;
end $$;

create function public.budget_debranche(p_connection uuid, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_c public.budget_bank_connection;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_connection is null or p_version is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_c from public.budget_bank_connection where id = p_connection and household_id = v_foyer for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_c.account_use <> 'joint' then
    return jsonb_build_object('status', 'mauvais_usage');
  end if;
  if v_c.granted_by is distinct from v_personne then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  if v_c.state = 'revoked' then
    return jsonb_build_object('status', 'ok', 'replay', true, 'version', v_c.version);
  end if;
  if v_c.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_c.version);
  end if;
  return jsonb_build_object('status', 'ok', 'replay', false,
                            'version', private.budget_debranche_la_connexion(p_connection, false));
end $$;

create function public.budget_debranche_un_perso(p_connection uuid, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_c public.budget_bank_connection;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_connection is null or p_version is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_c from public.budget_bank_connection where id = p_connection and household_id = v_foyer for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_c.account_use <> 'personal' then
    return jsonb_build_object('status', 'mauvais_usage');
  end if;
  if v_c.granted_by is distinct from v_personne then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  if v_c.state = 'revoked' then
    return jsonb_build_object('status', 'ok', 'replay', true, 'version', v_c.version);
  end if;
  if v_c.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_c.version);
  end if;
  return jsonb_build_object('status', 'ok', 'replay', false,
                            'version', private.budget_debranche_la_connexion(p_connection, true));
end $$;

revoke all on function private.budget_efface_les_donnees_lues(uuid, boolean), private.budget_debranche_la_connexion(uuid, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_debranche(uuid, int), public.budget_debranche_un_perso(uuid, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_debranche(uuid, int), public.budget_debranche_un_perso(uuid, int) to authenticated;
