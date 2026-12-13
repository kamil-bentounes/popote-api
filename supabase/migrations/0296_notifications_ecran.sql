-- ═══════════════════════════════════════════════════════════════════════════
-- 0296 · L'ÉCRAN NOTIFICATIONS : CET APPAREIL ET LES DERNIERS ENVOIS (plan Foyer et réglages, G11, migration GM7c ;
--        amendements P-A5 et P-A6)
--
-- `push_subscription`, `push_outbox` et `login_session` n'ont aucun droit pour `authenticated` : l'écran les lit
-- par deux fonctions `security definer` cadrées sur `auth.uid()`, qui ne rendent ni adresse, ni clé, ni texte.
--
-- `mon_etat_d_appareil(p_session)` : combien d'appareils de la personne reçoivent (abonnement d'une session
-- active : une session échue garde son abonnement jusqu'à la purge, sans plus rien recevoir) et l'abonnement de la
-- session donnée. La session vient de la requête (`PersonneDeLaSession.session`) : sans elle, l'écran ne saurait
-- pas dire « cet appareil ».
--
-- `mes_derniers_envois(p_subscription)` : les envois réussis (`sent`) des trois derniers jours de cet abonnement,
-- le plus récent d'abord, cinquante au plus : la date et le type, que le code traduit en sujet. Trois jours, c'est
-- la garde des lignes `sent` (`private.purge_push_outbox`, 0191). `null` quand l'abonnement n'est pas à la
-- personne (ou n'existe pas) : la route rend `404` sans rien dire de plus.
--
-- DROITS : les deux fonctions, `authenticated` seul.
-- COMPATIBLE avec l'appli en ligne : deux fonctions neuves, rien d'autre ne change.
-- RETOUR ARRIÈRE :
--   drop function public.mon_etat_d_appareil(uuid), public.mes_derniers_envois(uuid);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create function public.mon_etat_d_appareil(p_session uuid)
returns table (activated integer, subscription_id uuid)
language plpgsql stable security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_session is null then
    raise exception 'La session est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  return query
    select pg_catalog.count(*)::integer,
           (pg_catalog.array_agg(ps.id) filter (where ps.session_id = p_session))[1]
      from public.push_subscription ps
      join public.login_session s on s.id = ps.session_id and s.person_id = v_person
     where ps.person_id = v_person
       and s.revoked_at is null
       and s.expires_at > pg_catalog.now()
       and s.absolute_expires_at > pg_catalog.now();
end $$;

create function public.mes_derniers_envois(p_subscription uuid)
returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if not exists (select from public.push_subscription ps where ps.id = p_subscription and ps.person_id = v_person) then
    return null;
  end if;
  return (
    select coalesce(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('sent_at', e.sent_at, 'kind', e.kind)
                                         order by e.sent_at desc, e.id desc), '[]'::jsonb)
      from (select o.id, o.sent_at, o.kind
              from public.push_outbox o
             where o.subscription_id = p_subscription
               and o.person_id = v_person
               and o.state = 'sent'
               and o.sent_at > pg_catalog.now() - interval '3 days'
             order by o.sent_at desc, o.id desc
             limit 50) e
  );
end $$;

revoke all on function public.mon_etat_d_appareil(uuid), public.mes_derniers_envois(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.mon_etat_d_appareil(uuid), public.mes_derniers_envois(uuid) to authenticated;
