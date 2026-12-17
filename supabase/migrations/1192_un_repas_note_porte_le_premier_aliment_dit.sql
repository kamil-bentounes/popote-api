-- ═══════════════════════════════════════════════════════════════════════════
-- 1192 · UN REPAS NOTÉ « AUTRE CHOSE » PORTE LE PREMIER ALIMENT DIT
--        (verif-monde-semaine : un dîner noté [Omelette, Yaourt] d'un seul envoi s'affichait « Yaourt » dans la
--        semaine et le détail du jour, une fois sur deux)
--
-- La case d'un repas mangé « autre chose » prend le nom de son premier extra : `public.semaine_etat()` (0603) et
-- `public.jour_detail(uuid, date)` (0880, puis 0956) les rangent par `planifie`, `created_at`, puis `id`. Les extras
-- d'une même saisie naissent dans la même transaction, au même `created_at` : leur identifiant, un uuid au hasard,
-- décidait. La place de la ligne dans l'envoi (`meal_entry_line.item_index`, 0236) passe désormais avant lui ; un
-- extra de l'ancienne appli, sans ligne, vient après ceux d'une saisie de même instant.
--
-- Les deux fonctions changent en place, passage par passage, comme en 0956 : une passe qui ne reconnaît pas son
-- passage, ou le trouve deux fois, lève.
--
-- NUMÉRO : tranche 1190-1199.
-- VERROUS : `create or replace function` de deux lectures, sans toucher aux tables.
-- DROITS : inchangés (`create or replace` garde ceux de 0603 et 0880).
-- COMPATIBLE avec l'appli en ligne : même signature, même forme de réponse ; seul le nom choisi change.
-- RETOUR ARRIÈRE : le même bloc, colonnes inversées.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  -- Chaque ligne : la fonction, le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    ['public.semaine_etat()',
     $p$order by e.planifie, e.created_at, e.id$p$,
     $p$order by e.planifie, e.created_at,
                                     (select min(l.item_index) from public.meal_entry_line l where l.extra_id = e.id)
                                       nulls last,
                                     e.id$p$],
    ['public.jour_detail(uuid, date)',
     $p$order by x.planifie, x.created_at, x.id$p$,
     $p$order by x.planifie, x.created_at,
                                     (select min(l.item_index) from public.meal_entry_line l where l.extra_id = x.id)
                                       nulls last,
                                     x.id$p$]
  ];
  v_fonction regprocedure;
  v_corps text;
  v_avant text;
begin
  for i in 1 .. array_length(v_remplacements, 1) loop
    v_fonction := v_remplacements[i][1]::regprocedure;
    v_corps := pg_get_functiondef(v_fonction);
    v_avant := v_remplacements[i][2];
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception '% : le passage n''a pas été reconnu', v_fonction;
    end if;
    execute replace(v_corps, v_avant, v_remplacements[i][3]);
  end loop;
end $migration$;
