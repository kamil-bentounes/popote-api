-- ═══════════════════════════════════════════════════════════════════════════
-- 0244 · LA COPIE DE DÉPART CONNAÎT LES HABITUDES (parcours « Aujourd'hui », A10b ; garde-fou de 0184)
--
-- Une personne qui quitte le foyer perd son profil, et ses habitudes (`habit`, 0241) partent avec lui (cascade) :
-- `private.export_de_la_personne` (0184) doit donc les copier. Section `habit`, une ligne par habitude, ses lignes
-- dedans dans l'ordre : les mêmes champs que la clé `habits` de `export_my_data` (0241).
-- La section est GREFFÉE sur la définition en place, comme 0243 l'a fait pour les saisies : rejouée, elle ne change
-- rien ; une fin de définition non reconnue l'arrête.
--
-- DROITS : inchangés (`create or replace` garde ceux de 0184 : personne).
--
-- COMPATIBLE avec l'appli en ligne : la copie gagne une section ; aucune autre ne change.
--
-- RETOUR ARRIÈRE : redéfinir private.export_de_la_personne(uuid) avec sa définition en place moins la branche
-- `'habit'`. Les copies déjà rangées gardent leur section.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_corps text := pg_get_functiondef('private.export_de_la_personne(uuid)'::regprocedure);
  v_fin constant text := E'\n  )\n  select l.section, l.seq, l.payload from lignes l order by l.section, l.seq;';
  v_ajout constant text :=
    E'\n    union all\n'
    || E'    -- Ses habitudes partent avec son profil ; leurs lignes sont dedans, comme dans `export_my_data`.\n'
    || E'    select \'habit\', row_number() over (order by h.created_at, h.id),\n'
    || E'           jsonb_build_object(\'id\', h.id, \'name\', h.name, \'times_used\', h.times_used,\n'
    || E'                              \'last_used_at\', h.last_used_at, \'created_at\', h.created_at,\n'
    || E'                              \'items\', (select coalesce(jsonb_agg(jsonb_build_object(\n'
    || E'                                                   \'position\', i.position, \'food_id\', i.food_id,\n'
    || E'                                                   \'name\', i.name, \'mode\', i.mode,\n'
    || E'                                                   \'unit_label\', i.unit_label, \'unit_g\', i.unit_g,\n'
    || E'                                                   \'usual_quantity\', i.usual_quantity)\n'
    || E'                                                 order by i.position), \'[]\'::jsonb)\n'
    || E'                                          from public.habit_item i where i.habit_id = h.id))\n'
    || E'      from public.habit h where h.person_id = p_person';
begin
  if v_corps not like '%''habit''%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%''habit''%' then
      raise exception 'export_de_la_personne : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
