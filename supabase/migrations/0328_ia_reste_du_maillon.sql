-- ═══════════════════════════════════════════════════════════════════════════
-- 0328 · CE QU'IL RESTE AU MAILLON QUI RÉPOND EN MODE RÉDUIT (plan socle 0.5 IA, I17e, § 7 du routeur)
--
-- En mode réduit, Popote dit le nom du modèle qui répond, combien de réponses il lui reste et jusqu'à quand :
-- « il me reste 12 réponses d'ici demain à 9 h ». Le reste vient des compteurs, jamais d'une devinette :
-- `public.ia_reste_du_maillon(tâche, maillon)` rend le nombre de pires cas de la tâche que les fenêtres d'un jour
-- du maillon et de son palier tiennent encore, et la fin de la fenêtre qui en tient le moins (à l'heure du
-- fournisseur, comme `private.ia_maillon_fenetre`). Aucune ligne quand aucune fenêtre d'un jour ne borne le
-- maillon, ou quand la chaîne de la tâche ne le porte pas.
--
-- Les compteurs d'un maillon sont communs à l'instance, sans rien d'un foyer ; seule une personne d'un foyer les
-- lit, sous sa session (`authenticated`). Lecture seule : aucune écriture, aucun verrou.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, que l'appli d'avant n'appelle pas.
--
-- Retour arrière :
--   drop function public.ia_reste_du_maillon(text, text);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create function public.ia_reste_du_maillon(p_tache text, p_maillon text)
returns table (reste bigint, jusqu_a timestamptz)
language sql stable security definer set search_path = '' as $$
  with fenetres as (
    -- Plusieurs variantes d'un même maillon : le pire cas le plus lourd compte.
    select l.unite, l.plafond, f.fin,
           coalesce(k.consomme, 0) + coalesce(k.reserve, 0) as tenu,
           pg_catalog.max((coalesce(c.pire_cas_unites, '{"requests": 1}') ->> l.unite)::bigint) as par_reponse
      from public.ia_chaine_maillon c
      join public.ia_maillon_limite l
        on l.maillon in (c.maillon, pg_catalog.split_part(c.maillon, '/', 1)) and l.fenetre = 'day'
      cross join lateral private.ia_maillon_fenetre(l.maillon, l.fenetre, public.maintenant()) f
      left join public.ia_maillon_conso k
        on (k.maillon, k.unite, k.fenetre, k.debut) = (l.maillon, l.unite, l.fenetre, f.debut)
     where c.tache = p_tache and c.maillon = p_maillon
       and auth.uid() is not null and public.current_household() is not null
     group by l.maillon, l.unite, l.plafond, f.fin, k.consomme, k.reserve
  )
  select greatest(0, (w.plafond - w.tenu) / w.par_reponse), w.fin
    from fenetres w
   where w.par_reponse > 0
   order by greatest(0, (w.plafond - w.tenu) / w.par_reponse), w.fin
   limit 1
$$;

revoke all on function public.ia_reste_du_maillon(text, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_reste_du_maillon(text, text) to authenticated;
