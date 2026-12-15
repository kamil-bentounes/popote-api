-- ═══════════════════════════════════════════════════════════════════════════
-- 0708 · LE RÉCAPITULATIF NOTE LE REPAS DE L'AUTRE MEMBRE DU FOYER (spec Semaine, « Rattraper pour Léa »)
--
-- Depuis le jour de Léa, Sam dit ce qu'elle a mangé : l'API compose le récapitulatif avec la part prévue de Léa et
-- met Léa dans sa charge (`person_id`). La validation (`public.ia_valide_le_bloc`, 0604) note alors le repas pour ce
-- membre par `public.note_un_repas_pour` (0451), qui vérifie qu'il est du foyer ; une charge sans `person_id` (ou
-- nulle) reste le repas de la personne qui parle, comme avant.
--  - Un membre parti du foyer pendant que le bloc attendait (`introuvable`) rend le bloc à recomposer
--    (`moment_change`) au lieu d'une erreur du serveur ; rien n'est écrit.
--  - Le résultat du bloc dit pour qui (`person_id`) : la conclusion ne dit « Il te reste… » que pour son propre repas.
--
-- `public.ia_valide_le_bloc` est reprise de sa définition en place, trois passages remplacés, chacun reconnu une fois.
--
-- DROITS : ceux de la fonction redéfinie sont redits.
-- COMPATIBLE avec l'appli en ligne : même signature ; elle n'écrit jamais `person_id` dans une charge, et une charge
-- sans `person_id` se valide comme avant ; seule une clé s'ajoute au résultat d'un récapitulatif validé.
-- RETOUR ARRIÈRE : remettre `public.ia_valide_le_bloc` de 0604 (les blocs en attente pour l'autre se noteraient alors
--   pour la personne qui parle : les abandonner avant, `update public.ia_bloc set etat = 'abandonne' where genre =
--   'recapitulatif' and etat = 'attente' and charge ->> 'person_id' is not null`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_corps text := pg_get_functiondef('public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text)'::regprocedure);
  v_mangeur constant text := 'coalesce((bloc.charge ->> ''person_id'')::uuid, v_personne)';
  v_remplacements constant text[][] := array[
    [E'v_ecrit := public.note_un_repas(\n          p_bloc,',
     E'v_ecrit := public.note_un_repas_pour(\n          ' || v_mangeur || ', p_bloc,'],
    [E'when ''cible_impossible'' then ''moment_change''\n',
     E'when ''cible_impossible'' then ''moment_change''\n                     when ''introuvable'' then ''moment_change''\n'],
    [E'raise exception ''ia_recapitulatif_refuse: %'', v_ecrit ->> ''status'' using errcode = ''P0001'';\n        end if;\n',
     E'raise exception ''ia_recapitulatif_refuse: %'', v_ecrit ->> ''status'' using errcode = ''P0001'';\n        end if;\n'
     || E'        v_ecrit := v_ecrit || pg_catalog.jsonb_build_object(''person_id'', ' || v_mangeur || E');\n']
  ];
  v_avant text;
begin
  for i in 1 .. array_length(v_remplacements, 1) loop
    v_avant := v_remplacements[i][1];
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception 'ia_valide_le_bloc : le passage % n''a pas été reconnu', i;
    end if;
    v_corps := replace(v_corps, v_avant, v_remplacements[i][2]);
  end loop;
  execute v_corps;
end $migration$;

revoke all on function public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text) to authenticated;
