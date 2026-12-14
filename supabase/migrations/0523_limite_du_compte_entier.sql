-- ═══════════════════════════════════════════════════════════════════════════
-- 0523 · LE COMPTE ENTIER COMPTE CHAQUE COUPLE INCONNU ET SON BLOCAGE MONTE (revue adverse de 0.4bis S17)
--
-- Avant (0151, 0152) : un couple (compte, IP) déjà bloqué ne comptait plus sur le compte entier, et le blocage du
-- compte entier durait 60 min fixes puis remettait le compteur à zéro. Une attaque répartie sur des IP neuves n'était
-- donc bornée que par la demande de code (6 codes par heure × 5 essais, environ 720 essais par jour, soit près d'un
-- code de six chiffres sur cinq deviné en un an), loin du risque 5 du plan 0.4bis (≈ 0,2 % par an).
--
--  - `private.prend_un_creneau_du_compte_entier` : `p_limit` refus par fenêtre ; le suivant bloque `p_block_s`, puis le
--    double à chaque récidive jusqu'à `p_max_block_s` (24 h) ; les crans retombent 24 h après la FIN du dernier blocage
--    (comme `prend_un_creneau`, 0149). Elle remplace `private.prend_un_creneau_fixe`, qui part.
--  - `private.prend_les_creneaux_de_connexion` (même signature) : tout couple inconnu compte sur le compte entier,
--    même après son propre blocage ; un couple connu (B5, 0152) ne le lit ni ne le compte, comme avant.
--  - `public.libere_le_couple` (même signature) : le succès rend son essai au compte entier dès que le couple n'était
--    pas connu.
--  - `public.ferme_les_autres_appareils` (même signature) : ferme aussi les sessions Supabase Auth de la personne,
--    comme toute autre fermeture (B9) ; elles ne servaient plus à rien, mais survivaient à la fermeture.
--
-- Avec 20 refus par 24 h, un attaquant qui insiste toute l'année fait au plus environ 7 200 essais (20 par jour,
-- après une montée de quelques jours) : ≈ 0,7 % par an de deviner un code. Un couple connu passe toujours.
--
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes réponses ; seuls les compteurs sont plus stricts.
--
-- DROITS : la fonction créée naît sans droits et le reste (`revoke` ci-dessous) ; les fonctions redéfinies gardent les
-- leurs, que les `revoke` et `grant` ci-dessous réécrivent.
--
-- RETOUR ARRIÈRE (sans perte : les compteurs se reconstituent) : rejouer `private.prend_un_creneau_fixe` de 0151 avec
-- son `revoke`, `private.prend_les_creneaux_de_connexion` et `public.libere_le_couple` de 0152,
-- `public.ferme_les_autres_appareils` de 0148, puis
--   drop function private.prend_un_creneau_du_compte_entier(bytea, integer, integer, integer, integer, timestamptz);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

/* Bloqué : l'attente, sans compter (le préfiltre sans verrou peut avoir lu « libre » pendant qu'un essai concurrent
   posait le blocage). Le blocage remet le compteur à zéro : c'est la durée qui monte, pas le nombre d'essais. */
create function private.prend_un_creneau_du_compte_entier(
  p_key bytea, p_limit integer, p_window_s integer, p_block_s integer, p_max_block_s integer, p_now timestamptz
) returns table (attente_s integer, nouveau_blocage boolean)
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  v_ligne public.login_throttle%rowtype;
  v_attempts integer;
  v_strikes integer;
  v_duree integer;
begin
  if p_key is null or pg_catalog.length(p_key) <> 32 then
    raise exception 'La clé de limite doit faire 32 octets.' using errcode = 'invalid_parameter_value';
  end if;
  if p_limit is null or p_window_s is null or p_block_s is null or p_max_block_s is null or p_now is null
     or p_limit not between 1 and 10000
     or p_window_s not between 1 and 86400
     or p_max_block_s not between 1 and 86400
     or p_block_s not between 1 and p_max_block_s then
    raise exception 'Limite, fenêtre ou blocage invalide.' using errcode = 'invalid_parameter_value';
  end if;

  insert into public.login_throttle as t (scope, key, window_start) values ('compte_entier', p_key, p_now)
  on conflict (scope, key) do update set window_start = t.window_start
  returning t.* into v_ligne;

  if v_ligne.blocked_until is not null and v_ligne.blocked_until > p_now then
    return query select pg_catalog.ceil(extract(epoch from v_ligne.blocked_until - p_now))::integer, false;
    return;
  end if;

  v_attempts := v_ligne.attempts;
  v_strikes := v_ligne.strikes;
  if v_ligne.last_block_at is not null
     and greatest(v_ligne.last_block_at, v_ligne.blocked_until) <= p_now - interval '24 hours' then
    v_strikes := 0;
  end if;
  if v_ligne.window_start <= p_now - pg_catalog.make_interval(secs => p_window_s) then
    v_attempts := 0;
    v_ligne.window_start := p_now;
  end if;

  if v_attempts < p_limit then
    update public.login_throttle
       set attempts = v_attempts + 1, strikes = v_strikes, window_start = v_ligne.window_start
     where scope = 'compte_entier' and key = p_key;
    return query select 0, false;
    return;
  end if;

  v_strikes := v_strikes + 1;
  v_duree := least(p_max_block_s::bigint, p_block_s::bigint * (1::bigint << least(v_strikes - 1, 30)))::integer;
  update public.login_throttle
     set attempts = 0, strikes = v_strikes, window_start = p_now, last_block_at = p_now,
         blocked_until = p_now + pg_catalog.make_interval(secs => v_duree)
   where scope = 'compte_entier' and key = p_key;
  return query select v_duree, true;
end;
$$;
revoke all on function private.prend_un_creneau_du_compte_entier(bytea, integer, integer, integer, integer, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
comment on function private.prend_un_creneau_du_compte_entier(bytea, integer, integer, integer, integer, timestamptz) is
  'Le créneau du compte entier : p_limit refus par fenêtre, puis un blocage qui double de p_block_s à p_max_block_s.';

/* Ordre des verrous : IP, puis couple, puis compte entier, toujours (aucun cercle d'attente). `nouveau_blocage` : `ip`,
   `couple` ou `account` (le compte entier), une seule fois par blocage (B21). */
create or replace function private.prend_les_creneaux_de_connexion(
  p_couple bytea, p_account bytea, p_ip bytea,
  p_limit_couple integer, p_limit_account integer, p_limit_ip integer,
  p_window_s integer, p_max_block_s integer, p_account_window_s integer, p_account_block_s integer,
  p_now timestamptz
) returns table (attente_s integer, nouveau_blocage text)
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  v_attente integer;
  v_nouveau boolean;
  v_connu constant boolean := exists (
    select 1 from public.login_throttle t
     where t.scope = 'couple' and t.key = p_couple and t.last_success_at > p_now - interval '30 days');
begin
  if p_account is null or pg_catalog.length(p_account) <> 32 or p_couple is null or pg_catalog.length(p_couple) <> 32 then
    raise exception 'La clé de limite doit faire 32 octets.' using errcode = 'invalid_parameter_value';
  end if;
  select t.attente_s, t.nouveau_blocage into v_attente, v_nouveau
    from private.prend_un_creneau('ip', p_ip, p_limit_ip, p_window_s, p_max_block_s, true, p_now) t;
  if v_attente > 0 then
    return query select v_attente, case when v_nouveau then 'ip' end;
    return;
  end if;
  -- Le compte entier est déjà bloqué : on le dit, sans user le créneau du couple, sauf pour un couple connu.
  if not v_connu then
    select pg_catalog.ceil(extract(epoch from t.blocked_until - p_now))::integer into v_attente
      from public.login_throttle t
     where t.scope = 'compte_entier' and t.key = p_account and t.blocked_until > p_now;
    if v_attente > 0 then
      return query select v_attente, null::text;
      return;
    end if;
  end if;
  select t.attente_s, t.nouveau_blocage into v_attente, v_nouveau
    from private.prend_un_creneau('couple', p_couple, p_limit_couple, p_window_s, p_max_block_s, true, p_now) t;
  if v_attente > 0 then
    return query select v_attente, case when v_nouveau then 'couple' end;
    return;
  end if;
  if v_connu then
    return query select 0, null::text;
    return;
  end if;
  select t.attente_s, t.nouveau_blocage into v_attente, v_nouveau
    from private.prend_un_creneau_du_compte_entier(
      p_account, p_limit_account, p_account_window_s, p_account_block_s, p_max_block_s, p_now) t;
  return query select v_attente, case when v_nouveau then 'account' end;
end;
$$;
revoke all on function private.prend_les_creneaux_de_connexion(bytea, bytea, bytea, integer, integer, integer, integer, integer, integer, integer, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.prend_les_creneaux_de_connexion(bytea, bytea, bytea, integer, integer, integer, integer, integer, integer, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.prend_les_creneaux_de_connexion(bytea, bytea, bytea, integer, integer, integer, integer, integer, integer, integer)
  to popote_api, service_role;

drop function private.prend_un_creneau_fixe(text, bytea, integer, integer, integer, timestamptz);

create or replace function public.libere_le_couple(p_couple bytea, p_account bytea) returns void
language sql
volatile
security definer
set search_path = ''
as $$
  -- L'essai de ce succès a compté sur le compte entier si le couple n'était pas connu.
  update public.login_throttle set attempts = case when attempts > 0 then attempts - 1 else 0 end
   where scope = 'compte_entier' and key = p_account
     and not exists (select 1 from public.login_throttle c where c.scope = 'couple' and c.key = p_couple
                       and c.last_success_at > pg_catalog.now() - interval '30 days');
  update public.login_throttle
     set attempts = 0, strikes = 0, last_block_at = null, blocked_until = null, last_success_at = pg_catalog.now()
   where scope = 'couple' and key = p_couple;
$$;
revoke all on function public.libere_le_couple(bytea, bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.libere_le_couple(bytea, bytea) to popote_api, service_role;

/* `ferme_les_autres_appareils` (0148) : le verrou en premier, les codes en attente révoqués, les sessions Auth fermées. */
create or replace function public.ferme_les_autres_appareils(p_courante uuid)
returns integer
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
  v_nombre integer;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_courante is null then
    raise exception 'La session à garder est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  perform private.verrouille_la_personne(v_person);
  with fermees as (
    update public.login_session s
       set revoked_at = pg_catalog.now()
     where s.person_id = v_person
       and s.id <> p_courante
       and s.revoked_at is null
       and s.expires_at > pg_catalog.now()
       and s.absolute_expires_at > pg_catalog.now()
    returning s.id
  ), evenements as (
    select private.ecrit_evenement('session_fermee', v_person, f.id) from fermees f
  )
  select pg_catalog.count(*) into v_nombre from evenements;
  update public.login_code c
     set revoked_at = pg_catalog.now()
   where c.person_id = v_person and c.used_at is null and c.revoked_at is null;
  perform private.ferme_les_sessions_auth(v_person);
  return v_nombre;
end;
$$;
revoke all on function public.ferme_les_autres_appareils(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ferme_les_autres_appareils(uuid) to authenticated;
