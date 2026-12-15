-- ═══════════════════════════════════════════════════════════════════════════
-- 0876 · LE FRIGO ET LA FICHE D'UN PLAT DISENT LE JOUR DE CUISSON DE SES PARTS
-- (spec Semaine, « + Manger autre chose en plus » ; vu à la vérification finale)
--
-- Une part cuisinée après le jour d'un repas ne se note pas sur ce repas (0873, `cooked_after`). Pour ne pas la
-- proposer, l'écran doit savoir quand elle a été cuisinée : la carte d'un plat (`private.lieux_du_frigo`, 0452) dit
-- le jour de la plus ancienne de ses parts dans ce lieu, et chaque part de la fiche (`public.plat_detail`, 0276) le
-- sien. Nul quand il n'est pas connu.
--
-- Les deux fonctions changent en place, passage par passage, comme en 0709 : une passe qui ne reconnaît pas son
-- passage, ou le trouve deux fois, lève.
--
-- COMPATIBLE : un champ de plus dans `GET /fridge` et `GET /dishes/{id}`, que le schéma de la réponse annonce dans la
-- même livraison ; l'appli en ligne l'ignore.
--
-- RETOUR ARRIÈRE : le même bloc, colonnes inversées.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  -- Chaque ligne : la fonction, le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    ['private.lieux_du_frigo(uuid, timestamptz)',
     $p$select p.id, p.dish_id, p.label, p.recipe_id, p.location, p.state, p.due_on, p.created_at,$p$,
     $p$select p.id, p.dish_id, p.label, p.recipe_id, p.location, p.state, p.due_on, p.created_at, p.cooked_on,$p$],
    ['private.lieux_du_frigo(uuid, timestamptz)',
     $p$             'take_out', case when v.place = 'freezer' then (select s.etiquette from a_sortir s
                                                               where s.dish_id = v.dish_id) end) as carte$p$,
     $p$             'take_out', case when v.place = 'freezer' then (select s.etiquette from a_sortir s
                                                               where s.dish_id = v.dish_id) end,
             'cooked_on', min(v.cooked_on)) as carte$p$],
    ['public.plat_detail(uuid)',
     $p$'planned_on', d.planned_on, 'allowed', d.allowed)$p$,
     $p$'planned_on', d.planned_on, 'allowed', d.allowed, 'cooked_on', c.cooked_on)$p$],
    ['public.plat_detail(uuid)',
     $p$from private.parts_du_plat(v_household, p_dish, public.maintenant()) d))$p$,
     $p$from private.parts_du_plat(v_household, p_dish, public.maintenant()) d
                            join public.portion c on c.id = d.portion_id))$p$]
  ];
  v_fonction regprocedure;
  v_corps text;
  v_avant text;
begin
  foreach v_fonction in array
    array['private.lieux_du_frigo(uuid, timestamptz)', 'public.plat_detail(uuid)']::regprocedure[] loop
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
