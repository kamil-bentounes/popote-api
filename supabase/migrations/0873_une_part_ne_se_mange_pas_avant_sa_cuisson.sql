-- ═══════════════════════════════════════════════════════════════════════════
-- 0873 · UNE PART NE SE MANGE PAS AVANT D'ÊTRE CUISINÉE ; LE PLAT DU STOCK PREND LA PART DE L'AUTRE EN DERNIER
-- (spec Semaine, « + Manger autre chose en plus » ; spec Aujourd'hui § 5.5 ; vus à la vérification finale)
--
-- `ecrit_un_repas` change en place, passage par passage, comme en 0709 : rejouer le corps de 0671 effacerait le
-- reste de la journée (0709). Une passe qui ne reconnaît pas son passage, ou le trouve deux fois, lève.
--
-- 1. Léa note, dimanche soir, son dîner du dimanche : « + Manger autre chose en plus » propose le croque cuisiné le
--    mardi suivant, et `ecrit_un_repas` l'accepte. La part passe « mangée » sur un repas d'avant sa cuisson : elle
--    quitte le frigo, et le bilan du dimanche compte un plat qui n'existait pas. Une part dont le jour de cuisson
--    (`cooked_on`, corrigeable) suit le jour du repas est désormais, choisie (`chosen_portion`), refusée par
--    `part_non_eligible`, raison `cooked_after` ; d'un plat du stock (`stock_dish`), jamais prise : s'il ne reste
--    qu'elle, le plat est parti (`part_plus_disponible`). Sans jour de cuisson, rien ne change : la date d'écriture
--    de la part n'est pas celle de sa cuisson.
-- 2. « Autre chose ? » d'Aujourd'hui offre les plats de `plats_pour_un_repas` (0280), qui comptent, comme le
--    placement, la part dressée pour l'autre membre en dernier recours ; `ecrit_un_repas` ne prenait pour un plat du
--    stock que la sienne ou celle de personne, et refusait (`part_plus_disponible`) à chaque essai le plat offert
--    dont il ne restait que les parts de l'autre. Il la prend désormais en dernier : la sienne, celle de personne,
--    puis celle de l'autre. Une part prévue à un repas reste exclue, comme avant.
--
-- COMPATIBLE : même signature, mêmes statuts ; une raison de plus dans `parts`, que l'API annonce.
--
-- RETOUR ARRIÈRE : rendre chaque passage remplacé à son texte d'avant (le même bloc, colonnes inversées).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  v_fonction constant regprocedure :=
    'private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)'::regprocedure;
  -- Chaque ligne : le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    [$p$    -- Les parts choisies, relues sous verrou : jamais celle que porte le repas, sauf quand elles le remplacent ; du
    -- foyer, à la version lue, puis bonnes à manger ; une part à jeter ne l'est que reconnue mangée (`expired_ok`) sur un
    -- repas passé (A-1). Chacune devient l'extra de sa ligne, à ses valeurs.$p$,
     $p$    -- Les parts choisies, relues sous verrou : jamais celle que porte le repas, sauf quand elles le remplacent ; du
    -- foyer, à la version lue, puis bonnes à manger et cuisinées au plus tard le jour du repas ; une part à jeter ne
    -- l'est que reconnue mangée (`expired_ok`) sur un repas passé (A-1). Chacune devient l'extra de sa ligne, à ses
    -- valeurs.$p$],
    [$p$'reason', case p.state when 'mangee' then 'eaten' when 'jetee' then 'discarded' else 'to_discard' end)$p$,
     $p$'reason', case when p.state = 'mangee' then 'eaten' when p.state = 'jetee' then 'discarded'
                                when p.cooked_on > p_day then 'cooked_after' else 'to_discard' end)$p$],
    [$p$           and (p.state not in ('au_frais', 'decongelee')
                or (p.due_on <= v_today$p$,
     $p$           and (p.state not in ('au_frais', 'decongelee')
                or p.cooked_on > p_day
                or (p.due_on <= v_today$p$],
    [$p$        -- Les parts du plat que je peux prendre, bonnes d'abord : une part à jeter n'est jamais prise (A-1), mais si
        -- elle seule reste, le refus le dit (`part_non_eligible`) plutôt que de dire le plat parti.$p$,
     $p$        -- Les parts du plat que je peux prendre, bonnes d'abord : une part à jeter n'est jamais prise (A-1), mais si
        -- elle seule reste, le refus le dit (`part_non_eligible`) plutôt que de dire le plat parti. Une part cuisinée
        -- après le jour du repas n'y était pas. La part dressée pour l'autre se prend en dernier, comme au placement et
        -- dans les plats offerts (`plats_pour_un_repas`).$p$],
    [$p$and (p.id = v_slot_portion or p.for_user_id = p_for or p.for_user_id is null)$p$,
     $p$and not coalesce(p.cooked_on > p_day, false)$p$],
    [$p$case when p.id = v_slot_portion then 0 when p.for_user_id = p_for then 1 else 2 end,$p$,
     $p$case when p.id = v_slot_portion then 0 when p.for_user_id = p_for then 1
                       when p.for_user_id is null then 2 else 3 end,$p$]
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
