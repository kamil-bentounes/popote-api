-- ═══════════════════════════════════════════════════════════════════════════
-- 0930 · L'EXPORT PORTE LA COULEUR DE LA PERSONNE
--        (vérification monde-foyer : « À toi : ton profil (prénom, adresse mail, couleur) », et le fichier
--        n'avait pas la couleur)
--
-- `private.export_de_la_personne` (0184) écrit la section `user_profile` sans `color_slot` (0303), que l'écran
-- « Mes données » promet. La section gagne `color_slot` ; `public.mon_export_donnees` (0253) et la copie du
-- départ (0185, 0250) la lisent de là. Une copie de départ déjà écrite garde ce qu'elle avait.
--
-- La fonction change en place, comme en 0456 : une passe qui ne reconnaît pas son passage lève.
--
-- NUMÉRO : tranche 0930-0939.
-- COMPATIBLE avec l'appli en ligne : un champ de plus dans une ligne de l'export, que rien ne lit.
-- RETOUR ARRIÈRE : le même bloc, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  v_corps text := pg_get_functiondef('private.export_de_la_personne(uuid)'::regprocedure);
  v_avant constant text := $a$jsonb_build_object('display_name', p.display_name, 'entre_le', p.entre_le, 'created_at', p.created_at)$a$;
  v_apres constant text := $a$jsonb_build_object('display_name', p.display_name, 'color_slot', p.color_slot,
                              'entre_le', p.entre_le, 'created_at', p.created_at)$a$;
begin
  if strpos(v_corps, 'p.color_slot') = 0 then
    if strpos(v_corps, v_avant) = 0 then
      raise exception 'export_de_la_personne : la ligne du profil n''a pas été reconnue';
    end if;
    execute replace(v_corps, v_avant, v_apres);
  end if;
end $migration$;
