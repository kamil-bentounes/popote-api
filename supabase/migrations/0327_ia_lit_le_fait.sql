-- ═══════════════════════════════════════════════════════════════════════════
-- 0327 · CE QUE L'ASSISTANT RETIENT DÉJÀ, AVANT D'EN PROPOSER PLUS (plan socle 0.5 IA, I11d)
--
-- `public.ia_lit_le_fait(categorie, portee, food_id, valeur)` : dans la portée donnée (`moi` : la personne ;
-- `foyer` : son foyer), combien de faits sont retenus (`held`) et si celui-ci l'est déjà (`known`). L'outil
-- `proposer_fait` ne propose ni un fait déjà retenu, ni un fait de plus quand la portée en tient 60 (le plafond de
-- `private.ia_fait_plafond`, 0324) : la validation buterait sur ce plafond. La route qui corrige un fait (I11d) la
-- lit pour la même raison avant de changer sa portée ou son objet.
--
-- `security invoker`, comme les autres lectures de l'assistant (0320, 0321) : la RLS de `ia_fait` borne déjà la
-- lecture aux faits `moi` de la personne et à ceux de son foyer, et le foyer courant est filtré en plus. Rien n'en
-- sort que deux nombres : ni identifiant, ni aliment, ni prénom. Une portée inconnue ne compte rien.
--
-- DROITS : `authenticated` seul exécute.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, que rien n'appelle encore.
--
-- RETOUR ARRIÈRE : retirer d'abord `proposer_fait` et la correction d'un fait de l'API, puis :
--   drop function public.ia_lit_le_fait(text, text, uuid, text);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create function public.ia_lit_le_fait(p_categorie text, p_portee text, p_food uuid, p_valeur text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  select jsonb_build_object(
           'held', count(*)::int,
           'known', coalesce(bool_or(f.categorie = p_categorie and f.food_id is not distinct from p_food
                                     and f.valeur is not distinct from p_valeur), false))
    from public.ia_fait f
   where f.household_id = public.current_household()
     and case p_portee when 'moi' then f.person_id = auth.uid() when 'foyer' then f.person_id is null end
$$;

revoke all on function public.ia_lit_le_fait(text, text, uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_lit_le_fait(text, text, uuid, text) to authenticated;
