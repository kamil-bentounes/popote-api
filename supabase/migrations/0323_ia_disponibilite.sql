-- ═══════════════════════════════════════════════════════════════════════════
-- 0323 · LA DISPONIBILITÉ DE POPOTE ET LA LIMITE DE L'ASSISTANT (plan socle 0.5 IA, I4b, X1, § 10)
--
-- Une seule vérité, `private.ia_etat_de_popote(foyer, instant)`, lue par X1 (`private.disponibilite_de_popote`,
-- l'écran d'accueil et le dosage) et par `public.ia_limite()` (P9, et le refus d'un tour avant qu'il parte). Elle juge
-- la chaîne de `repondre_directe`, la plus large des deux réponses, maillon par maillon, comme le routeur le ferait
-- avant un appel :
--   - `normal` : un maillon de son niveau couvre le pire cas d'un appel ; `reduced` : seuls des maillons réduits le
--     couvrent ; `rest` : aucun (Popote se repose) ;
--   - un maillon ne sert pas s'il attend une ligne datée non posée (un palier ou une classe de données à ouvrir), si
--     le foyer a une allergie et que le maillon ne reçoit pas la santé (D5), s'il est coupé (`ia_paliers_coupes`),
--     retiré, au repos ou épuisé, si une de ses fenêtres (ou celle de son palier) ne tient plus son pire cas, ou,
--     payant, si le solde, le plafond global, le mois ou le jour du foyer le refusent, dans l'ordre d'`ia_reserve` ;
--   - `cause` : ce qui bloque le premier maillon payant bloqué (`off` coupé, `removed` retiré, `balance`, `global`,
--     `month`, `day`, `outage` : le maillon lui-même, en panne ou à sa limite chez le fournisseur) ; nulle en
--     `normal` ; `off` aussi quand l'assistant est éteint ;
--   - `back_at` : quand `normal` revient (`reduced`) ou quand Popote revient (`rest`) : le plus proche retour d'un
--     maillon dont le retour a une heure ; nul si aucun n'en a (coupure, retrait, solde, ligne à poser).
-- Le garde-fou par personne n'en est pas : c'est un `429 trop_de_requetes`, pas une limite du foyer.
--
-- Ce que la base ne voit pas, et que le routeur seul sait : la clé d'un fournisseur absente du processus, et la
-- configuration chargée si elle diffère du miroir publié (le dernier processus démarré publie le sien).
--
-- Le jugement de chaque maillon vient du miroir (0322). Une ligne publiée avant 0322 (sans jugement) est jugée par
-- son niveau, une requête, sans ligne à poser, et sans la santé.
--
-- X1 et `ia_limite()` ne lèvent jamais : une panne rend « indisponible », jamais « disponible » ni `normal`, avec un
-- avertissement qui ne porte que le code d'erreur. Lecture seule : aucune écriture, aucun verrou de ligne.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves ; X1 garde sa signature, `security invoker` et fermée à
-- tout rôle.
--
-- Retour arrière :
--   drop function public.ia_limite(), private.ia_etat_de_popote(uuid, timestamptz),
--     private.ia_reste_en_pourcentage(bigint, bigint);
--   create or replace function private.disponibilite_de_popote(p_household uuid, p_now timestamptz)
--   returns table (available boolean, back_at timestamptz)
--   language sql stable security invoker set search_path = public, pg_temp as $$
--     select true, null::timestamptz
--   $$;
--   revoke all on function private.disponibilite_de_popote(uuid, timestamptz)
--     from public, anon, authenticated, service_role, popote_api, popote_internal;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. L'état de Popote pour un foyer ───────────────────────────────────────
-- Le reste d'un plafond, en pourcentage entier arrondi vers le bas : 100 % tant que rien n'est pris, 0 % plein.
create function private.ia_reste_en_pourcentage(p_plafond bigint, p_tenu bigint)
returns integer language sql immutable security invoker set search_path = '' as $$
  select case when p_plafond <= 0 then 0
              else greatest(0, pg_catalog.floor(100 * (p_plafond - p_tenu)::numeric / p_plafond))::integer end
$$;

-- Les plafonds et le solde se lisent comme dans `ia_reserve`, sans rien créer ni verrouiller : un réglage manquant
-- ou aucun taux valable lève, comme là-bas (l'appelant en fait une indisponibilité).
create function private.ia_etat_de_popote(p_household uuid, p_now timestamptz)
returns table (mode text, cause text, back_at timestamptz, remaining_day_pct integer, remaining_month_pct integer,
               day_back_at timestamptz, month_back_at timestamptz, warn_below_pct integer)
language plpgsql stable security definer set search_path = '' as $$
declare
  v_fenetre record;
  v_taux numeric;
  v_maximum_foyer numeric;
  v_plafond_jour bigint;
  v_plafond_mois bigint;
  v_plafond_global bigint;
  v_solde bigint;
  v_tenu_global bigint;
  v_tenu_mois bigint;
  v_tenu_jour bigint;
  v_seuil integer;
  v_coupes jsonb;
  v_lignes_posees text[];
  v_allergie boolean;
begin
  if p_household is null or p_now is null then
    raise exception 'état de Popote invalide' using errcode = 'invalid_parameter_value';
  end if;
  select * into strict v_fenetre from private.ia_fenetres(p_now);
  v_seuil := (select (s.value ->> 'percent')::integer from public.instance_setting s
               where s.key = 'ia_seuil_jaune_pct');

  v_plafond_jour := (select (s.value ->> 'amount')::bigint from public.instance_setting s
                      where s.key = 'ia_plafond_jour_microusd');
  v_maximum_foyer := (select (s.value ->> 'amount')::numeric from public.instance_setting s
                       where s.key = 'ia_plafond_foyer_max_eur');
  v_taux := (select t.usd_par_eur from private.ia_taux_courant(p_now) t);
  if v_plafond_jour is null or v_maximum_foyer is null or v_taux is null then
    raise exception 'plafonds de l''assistant incomplets' using errcode = 'object_not_in_prerequisite_state';
  end if;
  v_plafond_mois := pg_catalog.floor(
    least((select h.llm_monthly_cap_eur from public.household h where h.id = p_household), v_maximum_foyer)
    * v_taux * 1000000);
  v_plafond_global := pg_catalog.floor(coalesce((select (s.value ->> 'amount')::numeric from public.instance_setting s
                                                  where s.key = 'llm_global_monthly_cap_eur'), 0)
                                       * v_taux * 1000000);
  v_solde := coalesce((select (s.value ->> 'amount')::bigint from public.instance_setting s
                        where s.key = 'ia_solde_prepaye_microusd'), 0)
             - (select coalesce(pg_catalog.sum(r.montant_microusd), 0) from public.ia_reservation r
                 where r.regle_le is null);
  v_tenu_global := coalesce((select q.consomme_microusd + q.reserve_microusd from public.ia_quota q
                              where q.portee = 'global_mois' and q.household_id is null
                                and q.debut = v_fenetre.debut_mois), 0);
  v_tenu_mois := coalesce((select q.consomme_microusd + q.reserve_microusd from public.ia_quota q
                            where q.portee = 'foyer_mois' and q.household_id = p_household
                              and q.debut = v_fenetre.debut_mois), 0);
  v_tenu_jour := coalesce((select q.consomme_microusd + q.reserve_microusd from public.ia_quota q
                            where q.portee = 'foyer_jour' and q.household_id = p_household
                              and q.debut = v_fenetre.debut_jour), 0);
  remaining_day_pct := private.ia_reste_en_pourcentage(v_plafond_jour, v_tenu_jour);
  remaining_month_pct := private.ia_reste_en_pourcentage(v_plafond_mois, v_tenu_mois);
  day_back_at := v_fenetre.fin_jour;
  month_back_at := v_fenetre.fin_mois;
  warn_below_pct := v_seuil;

  if not coalesce((select (s.value ->> 'enabled')::boolean from public.instance_setting s
                    where s.key = 'assistant_actif'), false) then
    mode := 'rest';
    cause := 'off';
    return next;
    return;
  end if;

  -- Une valeur illisible lève, comme pour le routeur : aucun appel ne partirait tant qu'elle l'est.
  select s.value -> 'tiers' into v_coupes from public.instance_setting s where s.key = 'ia_paliers_coupes';
  if found and (pg_catalog.jsonb_typeof(v_coupes) is distinct from 'array'
                or exists (select from pg_catalog.jsonb_array_elements(v_coupes) c(valeur)
                            where pg_catalog.jsonb_typeof(c.valeur) <> 'string'
                               or c.valeur #>> '{}' !~ '^[a-z_]{1,40}(/@?[a-z0-9][a-z0-9./_-]{0,99})?$')) then
    raise exception 'ia_paliers_coupes illisible' using errcode = 'data_exception';
  end if;
  select coalesce(pg_catalog.array_agg(s.key), '{}') into v_lignes_posees
    from public.instance_setting s
   where s.key ~ '^ia_[a-z0-9_]{1,60}_le$'
     and pg_catalog.jsonb_typeof(s.value -> 'date') = 'string'
     and pg_catalog.pg_input_is_valid(s.value ->> 'date', 'date')
     and (s.value ->> 'date')::date <= (p_now at time zone 'Europe/Paris')::date;
  v_allergie := exists (select from private.allergies_du_foyer(p_household));

  with maillons as (
    select c.rang, c.maillon, c.pire_cas_microusd > 0 as payant,
           coalesce(c.reduit, c.niveau = 'reduit') as reduit,
           coalesce(c.pire_cas_unites, '{"requests": 1}') as unites,
           (c.lignes_requises is not null and not c.lignes_requises <@ v_lignes_posees)
             or (v_allergie and (c.lignes_sante is null or not c.lignes_sante <@ v_lignes_posees)) as ferme,
           pg_catalog.split_part(c.maillon, '/', 1) in (select pg_catalog.jsonb_array_elements_text(v_coupes))
             or c.maillon in (select pg_catalog.jsonb_array_elements_text(v_coupes)) as coupe,
           coalesce(e.etat = 'retire', false) as retire,
           case when e.etat in ('repos', 'epuise') and e.jusqu_a > p_now then e.jusqu_a end as indisponible_jusqu_a,
           (select pg_catalog.max(f.fin)
              from public.ia_maillon_limite l
                   cross join lateral private.ia_maillon_fenetre(l.maillon, l.fenetre, p_now) f
                   left join public.ia_maillon_conso k
                     on (k.maillon, k.unite, k.fenetre, k.debut) = (l.maillon, l.unite, l.fenetre, f.debut)
             where l.maillon in (c.maillon, pg_catalog.split_part(c.maillon, '/', 1))
               and coalesce(k.consomme, 0) + coalesce(k.reserve, 0)
                   + coalesce((coalesce(c.pire_cas_unites, '{"requests": 1}') ->> l.unite)::bigint, 0) > l.plafond)
             as plein_jusqu_a,
           case when c.pire_cas_microusd = 0 then null
                when v_solde < c.pire_cas_microusd then 'balance'
                when v_tenu_global + c.pire_cas_microusd > v_plafond_global then 'global'
                when v_tenu_mois + c.pire_cas_microusd > v_plafond_mois then 'month'
                when v_tenu_jour + c.pire_cas_microusd > v_plafond_jour then 'day'
           end as plafond
      from public.ia_chaine_maillon c
      left join public.ia_maillon_etat e on e.maillon = c.maillon
     where c.tache = 'repondre_directe' and coalesce(c.selectionnable, c.niveau is not null)
  ), juges as (
    select m.rang, m.payant, m.reduit,
           m.ferme or m.coupe or m.retire or m.indisponible_jusqu_a is not null or m.plein_jusqu_a is not null
             or m.plafond is not null as bloque,
           -- Nul : rien ne le rouvre à heure connue ; sinon le dernier des obstacles levé.
           case when not (m.ferme or m.coupe or m.retire or m.plafond is not distinct from 'balance')
                then greatest(m.indisponible_jusqu_a, m.plein_jusqu_a,
                              case m.plafond when 'day' then v_fenetre.fin_jour
                                             when 'month' then v_fenetre.fin_mois
                                             when 'global' then v_fenetre.fin_mois end)
           end as retour,
           case when m.coupe then 'off'
                when m.retire then 'removed'
                when m.plafond is not null then m.plafond
                when m.indisponible_jusqu_a is not null or m.plein_jusqu_a is not null then 'outage'
           end as obstacle
      from maillons m
  ), verdict as (
    select case when bool_or(not j.bloque and not j.reduit) then 'normal'
                when bool_or(not j.bloque) then 'reduced'
                else 'rest' end as mode
      from juges j
  )
  select v.mode,
         case when v.mode <> 'normal' then
           (select j.obstacle from juges j where j.obstacle is not null order by not j.payant, j.rang limit 1) end,
         case v.mode when 'reduced' then (select pg_catalog.min(j.retour) from juges j where j.bloque and not j.reduit)
                     when 'rest' then (select pg_catalog.min(j.retour) from juges j where j.bloque) end
    into mode, cause, back_at
    from verdict v;
  return next;
end $$;

-- ── 2. X1 : la disponibilité que lit l'écran d'accueil ──────────────────────
-- Seul le foyer de la personne connectée se lit ; un autre, ou personne, rend « indisponible ». `security invoker`
-- et ouverte à aucun rôle, comme le stub : ses seuls appelants, `aujourdhui_etat` (0233) et le dosage (0242), sont
-- `security definer` ; ouverte à `authenticated`, elle laisserait une personne choisir son instant (B19).
create or replace function private.disponibilite_de_popote(p_household uuid, p_now timestamptz)
returns table (available boolean, back_at timestamptz)
language plpgsql stable security invoker set search_path = '' as $$
declare
  v_mode text;
  v_retour timestamptz;
begin
  begin
    if p_household is null or p_household is distinct from public.current_household() then
      return query select false, null::timestamptz;
      return;
    end if;
    select e.mode, e.back_at into strict v_mode, v_retour from private.ia_etat_de_popote(p_household, p_now) e;
  -- `others` n'attrape ni un délai dépassé (le délai global tient) ni un `assert`, qu'il faut nommer.
  exception when others or assert_failure then
    raise warning 'popote : l''état de l''assistant a échoué (%).', sqlstate;
    return query select false, null::timestamptz;
    return;
  end;
  return query select v_mode <> 'rest', case when v_mode = 'rest' then v_retour end;
end $$;

-- ── 3. P9 : la limite, lue par la personne connectée ────────────────────────
create function public.ia_limite()
returns table (available boolean, mode text, cause text, back_at timestamptz, remaining_day_pct integer,
               remaining_month_pct integer, day_back_at timestamptz, month_back_at timestamptz,
               warn_below_pct integer)
language plpgsql stable security definer set search_path = '' as $$
declare
  v_foyer uuid;
  v_etat record;
begin
  begin
    v_foyer := public.current_household();
    if auth.uid() is null or v_foyer is null then
      return query select false, 'rest'::text, null::text, null::timestamptz, null::integer, null::integer,
                          null::timestamptz, null::timestamptz, null::integer;
      return;
    end if;
    select * into strict v_etat from private.ia_etat_de_popote(v_foyer, public.maintenant());
  exception when others or assert_failure then
    raise warning 'popote : la limite de l''assistant a échoué (%).', sqlstate;
    return query select false, 'rest'::text, null::text, null::timestamptz, null::integer, null::integer,
                        null::timestamptz, null::timestamptz, null::integer;
    return;
  end;
  return query select v_etat.mode <> 'rest', v_etat.mode, v_etat.cause, v_etat.back_at, v_etat.remaining_day_pct,
                      v_etat.remaining_month_pct, v_etat.day_back_at, v_etat.month_back_at, v_etat.warn_below_pct;
end $$;

-- ── 4. Les droits ───────────────────────────────────────────────────────────
revoke all on function private.ia_etat_de_popote(uuid, timestamptz), private.ia_reste_en_pourcentage(bigint, bigint),
  private.disponibilite_de_popote(uuid, timestamptz), public.ia_limite()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_limite() to authenticated;
