-- ═══════════════════════════════════════════════════════════════════════════
-- 0957 · LA DERNIÈRE SAISIE DIT LES PARTS DU FRIGO QU'ELLE A NOTÉES
--        (verif-monde-semaine : Sam mange en plus une part de poêlée depuis la Semaine ; sur l'accueil, le lien
--        qui l'annule se nomme « Annuler le dessert »)
--
-- `last_entry` de `public.aujourdhui_etat` (0752, puis 0950) dit le genre de la saisie : une part mangée en plus
-- (`chosen_portion`) et un dessert sont tous deux une `addition`, et l'écran ne peut pas nommer ce que « Annuler »
-- retire. `portions` compte les lignes de la saisie qui portent une part du frigo : seule « + Manger autre chose en
-- plus » en écrit.
--
-- La fonction change en place, comme en 0950 : une passe qui ne reconnaît pas son passage, ou le trouve deux fois,
-- lève.
--
-- NUMÉRO : tranche 0950-0959.
-- COMPATIBLE avec l'appli en ligne : même signature ; `last_entry` gagne une clé, que l'ancienne appli ignore.
-- RETOUR ARRIÈRE : le même bloc, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  v_passages constant text[][] := array[
    array[
      $p$select e.id, e.version, e.kind,$p$,
      $p$select e.id, e.version, e.kind,
             (select count(*)::integer from public.meal_entry_line l
               where l.entry_id = e.id and l.portion_id is not null) as portions,$p$
    ],
    array[
      $p$'estimated', d.estimated)$p$,
      $p$'estimated', d.estimated, 'portions', d.portions)$p$
    ]
  ];
  v_corps text := pg_get_functiondef('public.aujourdhui_etat(date, text)'::regprocedure);
  v_avant text;
begin
  for i in 1 .. array_length(v_passages, 1) loop
    v_avant := v_passages[i][1];
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception 'public.aujourdhui_etat : le passage % de la dernière saisie n''a pas été reconnu', i;
    end if;
    v_corps := replace(v_corps, v_avant, v_passages[i][2]);
  end loop;
  execute v_corps;
end $migration$;
