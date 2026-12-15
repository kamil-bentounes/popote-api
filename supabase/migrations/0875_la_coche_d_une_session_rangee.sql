-- ═══════════════════════════════════════════════════════════════════════════
-- 0875 · LA COCHE D'UNE SESSION RANGÉE NE COUVRE PAS LA SESSION OUVERTE APRÈS
--        (spec Cuisiner § 9.2 ; vu à la vérification finale)
--
-- Sam coche « Tomate 400 g » pour le chili ; la session est cuisinée, rangée, le placard débité. Deux heures plus
-- tard, Léa ouvre une session qui demande 300 g de tomates : `private.cuisiner_liste` (0751) gardait la coche de
-- moins de 24 h vivante, et la ligne disait « Tomate 300 g · coché par Sam » alors que rien n'était pris. La cocher
-- ajoutait la prise neuve à l'ancienne (`partly`, `public.cuisiner_coche` de 0780) : « Tomate 700 g pris ».
-- Une coche ne vaut que pour les sessions qui existaient quand elle a été faite : quand l'aliment n'est plus demandé
-- que par des sessions ouvertes après elle, elle ne compte plus. Ce qu'elle a fait entrer au placard s'y lit
-- encore ; la ligne est à acheter pour le reste, et se coche à neuf. Une session ouverte avant la coche qui
-- demande encore l'aliment la garde, comme avant (critère 46).
--
-- `private.cuisiner_liste` change en place, comme `ecrit_un_repas` en 0709 : un seul passage, qui lève s'il n'est
-- pas reconnu une seule fois.
--
-- COMPATIBLE : même signature, mêmes colonnes ; une ligne cochée moins souvent.
-- RETOUR ARRIÈRE : rendre le passage remplacé à son texte d'avant (le même bloc, colonnes inversées).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  v_fonction constant regprocedure := 'private.cuisiner_liste(uuid)'::regprocedure;
  -- Chaque ligne : le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    [$p$                                or exists (select 1 from public.cook_substitution x
                                            where x.session_id = s.id and x.to_food_id = l.food_id))))))
           ) as alive$p$,
     $p$                                or exists (select 1 from public.cook_substitution x
                                            where x.session_id = s.id and x.to_food_id = l.food_id))))))
           )
           -- Une session ouverte après la coche ne la reprend pas : seules celles qui existaient la gardent.
           and (exists (select 1 from need n join public.cook_session s on s.id = n.session_id
                         where n.line_key = l.line_key and s.created_at <= l.checked_at)
                or not exists (select 1 from need n join public.cook_session s on s.id = n.session_id
                                where n.line_key = l.line_key and s.created_at > l.checked_at)) as alive$p$]
  ];
  v_corps text := pg_get_functiondef(v_fonction);
  v_avant text;
begin
  for i in 1 .. array_length(v_remplacements, 1) loop
    v_avant := v_remplacements[i][1];
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception '% : le passage % n''a pas été reconnu', v_fonction, i;
    end if;
    v_corps := replace(v_corps, v_avant, v_remplacements[i][2]);
  end loop;
  execute v_corps;
end $migration$;
