-- ═══════════════════════════════════════════════════════════════════════════
-- 1280 · LES PÂTES CUITES NE SONT PLUS SÈCHES, ET SE CHERCHENT AU FRAIS
--        (vérification finale, verif-banc tour 4, T4-40 : « Pâtes sèches » › Pas trouvé › Remplacer › D'accord
--        disait « Pas de pâtes sèches ? Pâtes sèches cuites, 700 g : ça marche pareil. », puis rangeait la ligne
--        « Pâtes sèches cuites » à l'épicerie salée, à côté des pâtes qu'on venait de ne pas trouver)
--
-- 1. `private.cuisiner_nom_d_un_aliment` : un aliment cuit perd le « sèche(s) » de son nom (« Pâtes sèches
--    standard, cuites » → « Pâtes cuites »). « Sec » reste quand il fait partie du nom (« Légume sec, cuit » →
--    « Légume sec cuit »). Mesuré sur le référentiel : seules les quatre pâtes sèches cuites changent de nom.
-- 2. `private.cuisiner_rayon` : les pâtes cuites du référentiel vont au frais, où se vendent les pâtes prêtes à
--    manger ; le riz cuit (en sachet) et les lentilles cuites (en boîte) restent à l'épicerie (0893, 1140).
--    Mesuré : les huit pâtes cuites de « produits céréaliers » changent de rayon, aucun autre aliment. Le rayon se
--    calcule à la lecture : un rayon gardé sur la ligne (choisi par le foyer) prime toujours.
-- Les deux fonctions sont retouchées en place, passage par passage (comme 1221) : 1221 a déjà modifié la première
-- et 1211 redéfinit la seconde ; les passages retouchés ici sont les mêmes dans tous leurs corps, et le schéma est
-- donc le même quel que soit l'ordre d'arrivée de ces migrations.
--
-- NUMÉRO : tranche 1280-1289 (libre ; au-dessus de 1140, 1211 et 1221, qui retouchent ces fonctions).
-- DROITS : inchangés (la fonction est remplacée par sa propre définition, qui garde ses droits).
-- VERROUS : aucun, des lectures.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; des pâtes cuites sous un nom plus court, au rayon frais.
-- RETOUR ARRIÈRE : le même appel, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1221).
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

select pg_temp.reecrit('private.cuisiner_nom_d_un_aliment(text)', array[
  [$p$  select coalesce(nullif(btrim(regexp_replace(regexp_replace(p.name,
           '\m([BbCc]?)oe(u[fr]s?)\M', '\1œ\2', 'g'), '\mOe(u[fr]s?)\M', 'Œ\1', 'g')), ''), p_name)
         || coalesce(b.said, '')
    from plain p, bought b
$p$,
   $p$  select coalesce(nullif(btrim(regexp_replace(regexp_replace(cooked.name,
           '\m([BbCc]?)oe(u[fr]s?)\M', '\1œ\2', 'g'), '\mOe(u[fr]s?)\M', 'Œ\1', 'g')), ''), p_name)
         || coalesce(b.said, '')
    from plain p, bought b
         -- Cuites, les pâtes ne sont plus sèches.
         cross join lateral (
           select case when b.said ~* '\mcuite?s?$' then regexp_replace(p.name, '\s+sèches?\M', '', 'gi')
                       else p.name end as name
         ) cooked
$p$]]);

select pg_temp.reecrit('private.cuisiner_rayon(text, text, text)', array[
  [$p$    when p_group in ('produits céréaliers', 'aides culinaires et ingrédients divers', 'matières grasses')
$p$,
   $p$    when p_group = 'produits céréaliers' and p_name ~* '^pâtes\M' and p_name ~* ',\s*cuites\M' then 'chilled'
    when p_group in ('produits céréaliers', 'aides culinaires et ingrédients divers', 'matières grasses')
$p$]]);
