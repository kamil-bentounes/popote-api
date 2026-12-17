-- ═══════════════════════════════════════════════════════════════════════════
-- 1180 · TÉLÉCHARGER SES DONNÉES : LE FOYER NOMME SES MEMBRES (Foyer et réglages § 11 ; vérification des parcours)
--
-- Les sections du foyer portent les repas et les objectifs de l'autre membre (`meal_slot`, `meal_extra`,
-- `nutrition_target`) sous son seul identifiant : le fichier ne disait pas à qui ils sont, alors que l'appli montre
-- son prénom et sa couleur. La ligne de `foyer.household` gagne `members` : l'identifiant, le prénom et la couleur
-- de chaque membre, dans l'ordre de leur arrivée. Rien d'autre de son profil (son rôle, sa date d'arrivée, s'il a
-- un mot de passe) ; son adresse est dans `auth.users`, qui ne sort jamais pour l'autre.
-- La section se lit sous la RLS de la personne (`public.mon_export_table` est `security invoker`) : `user_profile`
-- n'y rend que les membres de son foyer courant.
--
-- Les saisies de l'autre (`meal_entry`, `meal_entry_line`) ne sortent pas : l'unité d'annulation, technique, que sa
-- RLS réserve à sa personne ; ses repas sortent par `meal_slot` et `meal_extra` (amendement E-A2).
--
-- NUMÉRO : tranche 1180-1189.
-- DROITS : aucun objet neuf ; une ligne de `private.export_tables` changée.
-- COMPATIBLE avec l'appli en ligne : un champ de plus dans une ligne de l'export, que seule l'API sert.
-- RETOUR ARRIÈRE : select private.inscrit_a_export('public.household', 't.id = (select public.current_household())');
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

select private.inscrit_a_export(
  'public.household',
  't.id = (select public.current_household())',
  p_extra_fields => $e$pg_catalog.jsonb_build_object('members', (
    select pg_catalog.jsonb_agg(
             pg_catalog.jsonb_build_object('id', u.id, 'display_name', u.display_name, 'color_slot', u.color_slot)
             order by u.created_at, u.id
           )
      from public.user_profile u
     where u.household_id = t.id
  ))$e$
);
