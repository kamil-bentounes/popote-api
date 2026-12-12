-- ═══════════════════════════════════════════════════════════════════════════
-- 0319 · LES FILS DE LA PERSONNE : 50 AU PLUS, ET L'EFFACEMENT D'UN SEUL (plan socle 0.5 IA, I9a)
--
-- 1. `private.ia_cree_le_fil` (0317) rend `null` quand la personne a déjà 50 fils non échus : la route rend alors
--    `409 trop_de_fils`. Deux créations de la même personne au même instant compteraient chacune 49 : la fonction
--    prend le verrou de la personne (`private.verrouille_la_personne`, après le foyer, dans l'ordre de 0148) avant
--    de compter, et la seconde compte après l'insertion de la première.
-- 2. `private.ia_efface_le_fil(foyer, personne, fil)` : `DELETE /threads/{id}`. Le fil n'est effacé que s'il est
--    à la personne, de son foyer et non échu (`private.ia_fil_du_membre`, qui prend le foyer, la personne puis le
--    fil) ; ses tours et ses blocs partent en cascade, ses points de contrôle de toutes les générations avec lui
--    (`private.ia_efface_les_fils`, 0318). C'est un effacement demandé : il entre au journal `ia_effacement`, que
--    `private.ia_reefface()` rejoue après une restauration. Un tour qui écrivait encore sur ce fil perd son bail
--    (son jeton ne désigne plus rien) ; ce qu'il aurait écrit dans le checkpointer est un orphelin, que
--    `private.ia_purge()` efface la nuit suivante.
--
-- Les deux fonctions sont réservées à `popote_api` (`ia/fil.py`, par `base.connexion()`), avec la personne et le
-- foyer de la session.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, et `ia_cree_le_fil` redéfinie à signature égale, que
-- rien de ce qui tourne n'appelle encore.
--
-- Retour arrière :
--   drop function private.ia_efface_le_fil(uuid, uuid, uuid);
--   puis recréer `private.ia_cree_le_fil(uuid, uuid)` avec le corps de 0317 (sans le verrou de la personne ni la
--   borne de 50) ; ses droits restent ceux posés ici.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create or replace function private.ia_cree_le_fil(p_foyer uuid, p_personne uuid)
returns uuid language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_id uuid;
begin
  perform from public.household where id = p_foyer for key share;
  perform private.verrouille_la_personne(p_personne);
  perform from public.user_profile where id = p_personne and household_id = p_foyer for key share;
  if not found then
    raise exception 'la personne n''est pas du foyer' using errcode = 'invalid_parameter_value';
  end if;
  if (select count(*) from public.ia_fil where person_id = p_personne and expire_a > v_maintenant) >= 50 then
    return null;
  end if;
  insert into public.ia_fil (person_id, household_id, cree_le, derniere_activite, expire_a)
  values (p_personne, p_foyer, v_maintenant, v_maintenant, v_maintenant + interval '30 days')
  returning id into v_id;
  return v_id;
end $$;

create function private.ia_efface_le_fil(p_foyer uuid, p_personne uuid, p_fil uuid)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare
  v_fil uuid;
begin
  select f.id into v_fil from private.ia_fil_du_membre(p_foyer, p_personne, p_fil) f;
  if v_fil is null then
    return false;
  end if;
  insert into public.ia_effacement (fil_id, efface_le) values (v_fil, public.maintenant())
  on conflict (fil_id) do update set efface_le = excluded.efface_le;
  perform private.ia_efface_les_fils(array[v_fil]);
  return true;
end $$;

revoke all on function private.ia_cree_le_fil(uuid, uuid), private.ia_efface_le_fil(uuid, uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_cree_le_fil(uuid, uuid), private.ia_efface_le_fil(uuid, uuid, uuid)
  to popote_api;
