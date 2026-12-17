-- ═══════════════════════════════════════════════════════════════════════════
-- 0985 · CE QU'ON FAIT SANS AUX COURSES, LA CUISINE ET LE RANGEMENT LE FONT SANS AUSSI
--        (vérification finale, verif-parcours : spec Cuisiner § 9.4)
--
-- « Pas trouvé › On fait sans » (`cook_need_override`, mode `without`) : la ligne quitte la liste et « chaque
-- recette le note ». Seules les fonctions des courses lisaient ce choix. Le yaourt dont on s'est passé restait :
-- 1. au dos de la carte, que `public.cuisiner_lance_la_session` (corps de 0710) copie depuis la fiche entière à
--    « C'est parti ! » : la carte demandait 109 g d'un yaourt qu'on n'a pas ;
-- 2. dans le dressage que `private.cuisiner_prepare_le_dressage` (corps de 0874) gèle à la fin de la cuisine : le
--    poids estimé des parts, leurs valeurs et ce que le rangement retire du placard le comptaient encore.
-- Les deux copies laissent désormais de côté les aliments dont la session fait sans. Les sessions déjà lancées ou
-- déjà à ranger gardent leurs copies : on ne réécrit pas une carte ni un poids qu'un membre a peut-être lus.
--
-- NUMÉRO : tranche 0980-0989.
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : inchangés ; chaque copie lit une table de plus, déjà lue par les courses.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes formes ; moins de lignes au dos d'une carte.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_lance_la_session` de 0710 (avec son `revoke` et son `grant`), puis
--   `private.cuisiner_prepare_le_dressage` de 0874.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois. `or replace` : la
-- pile locale joue toutes les migrations dans une seule session, où celle de 0982 existe déjà.
create or replace function pg_temp.reecrit(p_function regprocedure, p_replacements text[][]) returns void
language plpgsql as $$
declare
  v_body text := pg_get_functiondef(p_function);
  v_pair text[];
begin
  foreach v_pair slice 1 in array p_replacements loop
    if (length(v_body) - length(replace(v_body, v_pair[1], ''))) / length(v_pair[1]) <> 1 then
      raise exception '% : le passage « % » n''a pas été reconnu', p_function, v_pair[1];
    end if;
    v_body := replace(v_body, v_pair[1], v_pair[2]);
  end loop;
  execute v_body;
end $$;

-- ── 1. Le dos de la carte ───────────────────────────────────────────────────
select pg_temp.reecrit('public.cuisiner_lance_la_session(uuid, text, text)', array[
  [$p$               join public.cook_session_recipe sr on sr.session_id = p_session and sr.recipe_id = ri.recipe_id)
$p$,
   $p$               join public.cook_session_recipe sr on sr.session_id = p_session and sr.recipe_id = ri.recipe_id
              where not exists (select 1 from public.cook_need_override o
                                 where o.session_id = p_session and o.food_id = ri.food_id and o.mode = 'without'))
$p$]]);

-- ── 2. Le dressage ──────────────────────────────────────────────────────────
select pg_temp.reecrit('private.cuisiner_prepare_le_dressage(uuid)', array[
  [$p$              where i.recipe_id = r.recipe_id), '[]'::jsonb))
$p$,
   $p$              where i.recipe_id = r.recipe_id
                and not exists (select 1 from public.cook_need_override o
                                 where o.session_id = r.session_id and o.food_id = i.food_id and o.mode = 'without')
             ), '[]'::jsonb))
$p$]]);
