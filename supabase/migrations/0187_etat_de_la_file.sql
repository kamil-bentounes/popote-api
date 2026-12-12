-- ═══════════════════════════════════════════════════════════════════════════
-- 0187 · L'ÉTAT DE LA FILE D'ENVOI, POUR LA PASSE DES DÉPARTS (0.4ter F8b)
--
-- La passe quotidienne (`POST /internal/departures/processing`) rend, en plus de l'état des départs (0186), le
-- nombre de mails de la file abandonnés et écartés :
--  - `abandoned` : l'échéance est passée sans envoi (0181) ; ils se remettent en file à la main
--    (`remet_en_file`, docs/exploitation.md) et font échouer le workflow `departs.yml` tant qu'il en reste ;
--  - `dropped` : l'avis de départ d'une suppression de compte, sans personne à prévenir ; il ne revient jamais
--    (0181) et ne fait rien échouer.
-- Des nombres, jamais une ligne : la fonction ne rend ni personne ni paramètre.
--
-- DROITS : `execute` à `service_role` seul (le rôle de la passe, `base.service()`).
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, que rien n'appelle encore.
--
-- RETOUR ARRIÈRE, après avoir retiré la route de F8b :
--   drop function public.etat_de_la_file();
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create or replace function public.etat_de_la_file()
returns table (abandonnes integer, ecartes integer)
language sql
stable
security definer
set search_path = ''
as $$
  select (count(*) filter (where m.state = 'abandoned'))::integer,
         (count(*) filter (where m.state = 'dropped'))::integer
    from public.mail_outbox m
   where m.state in ('abandoned', 'dropped');
$$;
comment on function public.etat_de_la_file() is
  'Les nombres de mails abandonnés (remisables) et écartés de la file d''envoi. Exécutable par service_role seul.';
revoke all on function public.etat_de_la_file()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.etat_de_la_file() to service_role;
