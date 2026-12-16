-- ═══════════════════════════════════════════════════════════════════════════
-- 0891 · UNE PART DIT QUE SES VALEURS SONT INCONNUES
--        (vérification finale, singe-pc : « 503 g, 0 kcal, 0 g de protéines » sur la fiche d'un plat)
--
-- Une recette aux lignes « à confirmer » se dresse à poids égaux, sans valeurs (spec Cuisiner § 12.1) ; ses
-- barquettes se rangeaient pourtant avec des zéros (`public.portion.kcal` est `not null`, 0016), que la fiche du
-- plat montrait comme des valeurs. `values_unknown` le dit désormais : `public.cuisiner_range_la_session` (0412)
-- l'écrit d'après chaque barquette (absent, il vaut faux : l'API d'avant n'envoie que des valeurs connues), et
-- `public.plat_detail` (0276, 0876) le rend pour chaque part.
--
-- Les deux fonctions changent en place, passage par passage, comme en 0876 : une passe qui ne reconnaît pas son
-- passage, ou le trouve deux fois, lève.
--
-- RATTRAPAGE : une part de session aux cinq valeurs nulles vient de ce chemin ; une recette cuisinée ne pèse pas
-- 0 kcal et 0 g de tout. Sa version monte (portion_zz_version) : un écran ouvert relit la part au geste suivant.
--
-- NUMÉRO : tranche 0890-0899.
-- COMPATIBLE avec l'appli en ligne : colonne ajoutée avec une valeur par défaut, un champ de plus dans
--   `GET /dishes/{id}`, que le schéma de la réponse annonce dans la même livraison ; même signature de rangement.
-- RETOUR ARRIÈRE : le même bloc, colonnes inversées, puis `alter table public.portion drop column values_unknown;`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

alter table public.portion add column values_unknown boolean not null default false;
comment on column public.portion.values_unknown is
  'Vrai : la recette n''avait pas de valeurs au dressage ; kcal et le reste valent 0 sans rien dire.';

update public.portion
   set values_unknown = true
 where source = 'session' and kcal = 0 and protein_g = 0 and fiber_g = 0 and carb_g = 0 and fat_g = 0;

do $migration$
declare
  -- Chaque ligne : la fonction, le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    ['public.cuisiner_range_la_session(uuid, uuid, uuid, integer, date, jsonb, jsonb)',
     $p$kcal_margin, protein_g_margin, for_user_id, location, prepared_at, frozen_at, source)$p$,
     $p$kcal_margin, protein_g_margin, for_user_id, location, prepared_at, frozen_at, source, values_unknown)$p$],
    ['public.cuisiner_range_la_session(uuid, uuid, uuid, integer, date, jsonb, jsonb)',
     $p$case when l.location = 'congelateur' then v_prepared end, 'session'$p$,
     $p$case when l.location = 'congelateur' then v_prepared end, 'session', coalesce(l.values_unknown, false)$p$],
    ['public.cuisiner_range_la_session(uuid, uuid, uuid, integer, date, jsonb, jsonb)',
     $p$fiber_g numeric, carb_g numeric, fat_g numeric, kcal_margin numeric, protein_g_margin numeric)$p$,
     $p$fiber_g numeric, carb_g numeric, fat_g numeric, kcal_margin numeric, protein_g_margin numeric,
             values_unknown boolean)$p$],
    ['public.plat_detail(uuid)',
     $p$'allowed', d.allowed, 'cooked_on', c.cooked_on)$p$,
     $p$'allowed', d.allowed, 'cooked_on', c.cooked_on, 'values_unknown', c.values_unknown)$p$]
  ];
  v_fonction regprocedure;
  v_corps text;
  v_avant text;
begin
  foreach v_fonction in array
    array['public.cuisiner_range_la_session(uuid, uuid, uuid, integer, date, jsonb, jsonb)',
          'public.plat_detail(uuid)']::regprocedure[] loop
    v_corps := pg_get_functiondef(v_fonction);
    for i in 1 .. array_length(v_remplacements, 1) loop
      continue when v_remplacements[i][1]::regprocedure <> v_fonction;
      v_avant := v_remplacements[i][2];
      if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
        raise exception '% : le passage % n''a pas été reconnu', v_fonction, i;
      end if;
      v_corps := replace(v_corps, v_avant, v_remplacements[i][3]);
    end loop;
    execute v_corps;
  end loop;
end $migration$;
