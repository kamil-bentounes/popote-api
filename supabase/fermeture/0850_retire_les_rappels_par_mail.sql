-- Fermeture (J+2, docs/exploitation.md § 11) : l'ancienne appli n'envoie plus ses rappels. Son job `pg_cron`
-- `rappels-par-mail` (0126) appellerait chaque heure l'Edge Function `rappels`, supprimée le même jour.
-- Ne crée aucun objet : aucun droit à poser.
--
-- Retour arrière, tant que la fonction `rappels` existe encore :
--   select cron.schedule('rappels-par-mail', '5 * * * *', 'select public.appelle_les_rappels()');
-- Après sa suppression : irréversible, corriger en avant (le job n'aurait plus rien à appeler).

do $$
begin
  -- Sans pg_cron (pile locale sans l'extension), 0126 n'a rien planifié.
  if to_regclass('cron.job') is not null then
    perform cron.unschedule(jobid) from cron.job where jobname = 'rappels-par-mail';
  end if;
end $$;
