-- ═══════════════════════════════════════════════════════════════════════════
-- 0243 · LA COPIE DE DÉPART CONNAÎT LES SAISIES (parcours « Aujourd'hui », A3 ; garde-fou de 0184)
--
-- Une personne qui quitte le foyer perd son profil, et ses saisies (`meal_entry`, 0230) partent avec lui (cascade) :
-- `private.export_de_la_personne` (0184) doit donc les copier, comme ses cases et ses extras. Section `meal_entry`, une
-- ligne par saisie, ses lignes dedans : les mêmes champs que la clé `meal_entries` de `export_my_data` (0230). Le
-- contenu (une empreinte) n'apprend rien de plus.
-- La section est GREFFÉE sur la définition en place, comme 0230 l'a fait pour `export_my_data` : une autre migration
-- qui ajoute sa section garde la sienne. Rejouée, elle ne change rien ; une fin de définition non reconnue l'arrête.
--
-- DROITS : inchangés (`create or replace` garde ceux de 0184 : personne).
--
-- COMPATIBLE avec l'appli en ligne : la copie gagne une section ; aucune autre ne change.
--
-- RETOUR ARRIÈRE : redéfinir private.export_de_la_personne(uuid) avec sa définition en place moins la branche
-- `'meal_entry'` (celle de 0184 si rien d'autre n'y a été greffé). Les copies déjà rangées gardent leur section.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_corps text := pg_get_functiondef('private.export_de_la_personne(uuid)'::regprocedure);
  v_fin constant text := E'\n  )\n  select l.section, l.seq, l.payload from lignes l order by l.section, l.seq;';
  v_ajout constant text :=
    E'\n    union all\n'
    || E'    -- Ses saisies partent avec son profil ; leurs lignes sont dedans, comme dans `export_my_data`.\n'
    || E'    select \'meal_entry\', row_number() over (order by e.created_at, e.id),\n'
    || E'           jsonb_build_object(\'id\', e.id, \'day\', e.day, \'meal\', e.meal, \'kind\', e.kind,\n'
    || E'                              \'version\', e.version, \'portion_id\', e.portion_id,\n'
    || E'                              \'slot_created\', e.slot_created, \'prev_portion_id\', e.prev_portion_id,\n'
    || E'                              \'prev_state\', e.prev_state, \'habit_id\', e.habit_id,\n'
    || E'                              \'created_at\', e.created_at, \'cancelled_at\', e.cancelled_at,\n'
    || E'                              \'lines\', (select coalesce(jsonb_agg(jsonb_build_object(\n'
    || E'                                                   \'extra_id\', li.extra_id, \'estimated\', li.estimated)\n'
    || E'                                                 order by li.extra_id), \'[]\'::jsonb)\n'
    || E'                                          from public.meal_entry_line li where li.entry_id = e.id))\n'
    || E'      from public.meal_entry e where e.person_id = p_person';
begin
  if v_corps not like '%''meal_entry''%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%''meal_entry''%' then
      raise exception 'export_de_la_personne : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
