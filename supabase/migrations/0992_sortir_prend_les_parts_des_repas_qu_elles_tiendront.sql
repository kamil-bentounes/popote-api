-- ═══════════════════════════════════════════════════════════════════════════
-- 0992 · « SORTIR » PREND LES PARTS DES REPAS QU'ELLES TIENDRONT, ET LA FICHE DIT CELLES QUI PERDRONT LE LEUR
-- (spec Semaine et Frigo § 4.6, § 9 ; vu à la vérification du monde Semaine, tour 6)
--
-- Neuf parts de gâteau au congélateur, deux prévues demain midi, d'autres lundi, mardi, mercredi. La bulle dit « Sors
-- 2 parts pour demain midi » ; « Sortir 2 » prenait pourtant celles de mercredi (0983 : le repas le plus lointain
-- d'abord, comme les gestes qui vident un repas). Une part sortie est à jeter deux jours plus tard
-- (`durees_de_garde().sortie`) : `sort_les_parts` lui retire les repas de ce jour-là et d'après. Le repas de mercredi
-- était vidé, sans que la fiche l'ait dit avant, et les parts de demain restaient au congélateur.
--
-- Sortir, c'est passer au frigo la part qu'on mangera bientôt (§ 4.6). À date égale, après les parts libres (0980),
-- `selection_de_parts` fait donc prendre à « Sortir » celles dont le repas tombe avant que la part sortie soit à
-- jeter, le repas le plus proche d'abord ; puis seulement celles qui perdraient leur repas, le plus lointain d'abord,
-- comme les autres gestes (0983).
--
-- Chaque part de `plat_detail` dit aussi `take_out_releases_meal` : « Sortir » lui retirerait son repas prévu.
-- L'écran le dit avant le geste (S8), pour les parts que le serveur choisit comme pour celles que l'on touche, sans
-- recopier la durée de garde. Les autres gestes vident tout repas prévu : la fiche connaît déjà le leur.
--
-- Les fonctions changent en place, comme en 0954, 0980 et 0983 : un passage pas reconnu, ou trouvé deux fois, lève.
--
-- NUMÉRO : au-dessus de 0983, qui a retouché `public.selection_de_parts` en dernier ; tranche 0990-0999.
-- COMPATIBLE : mêmes signatures ; chaque part de la fiche gagne un champ, l'appli en ligne l'ignore ; seul l'ordre
--   de « Sortir » change.
-- RETOUR ARRIÈRE : le même bloc, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  -- Chaque ligne : la fonction, le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    ['public.selection_de_parts(uuid, text, integer)',
     $p$  v_household constant uuid := public.current_household();
$p$,
     $p$  v_household constant uuid := public.current_household();
  -- Le jour où une part sortie maintenant sera à jeter : `sort_les_parts` lui retire ses repas de ce jour et d'après.
  v_thrown_on constant date := private.jour_de_paris(public.maintenant()) + (select g.sortie from private.durees_de_garde() g);
$p$],
    ['public.selection_de_parts(uuid, text, integer)',
     $p$select d.*, case when d.for_person_id = v_person then 0 when d.for_person_id is null then 1 else 2 end as a_qui
$p$,
     $p$select d.*, case when d.for_person_id = v_person then 0 when d.for_person_id is null then 1 else 2 end as a_qui,
             (d.planned_on ->> 'day')::date >= v_thrown_on as perd_son_repas_sortie
$p$],
    ['public.selection_de_parts(uuid, text, integer)',
     $p$case when p_gesture in ('discard', 'freeze', 'take_out', 'remove') then planned_on is not null end,
$p$,
     $p$case when p_gesture in ('discard', 'freeze', 'take_out', 'remove') then planned_on is not null end,
                        case when p_gesture = 'take_out' then perd_son_repas_sortie end,
                        case when p_gesture = 'take_out' and not perd_son_repas_sortie then planned_until end,
$p$],
    ['public.plat_detail(uuid)',
     $p$  v_household constant uuid := public.current_household();
$p$,
     $p$  v_household constant uuid := public.current_household();
  -- Le jour où une part sortie maintenant sera à jeter : `sort_les_parts` lui retire ses repas de ce jour et d'après.
  v_thrown_on constant date := private.jour_de_paris(public.maintenant()) + (select g.sortie from private.durees_de_garde() g);
$p$],
    ['public.plat_detail(uuid)',
     $p$'planned_on', d.planned_on, 'allowed', d.allowed,$p$,
     $p$'planned_on', d.planned_on, 'allowed', d.allowed,
                                   'take_out_releases_meal',
                                     coalesce((d.allowed ->> 'take_out')::boolean and (d.planned_on ->> 'day')::date >= v_thrown_on, false),$p$]
  ];
  v_fonction regprocedure;
  v_corps text;
  v_avant text;
begin
  foreach v_fonction in array array['public.selection_de_parts(uuid, text, integer)', 'public.plat_detail(uuid)']::regprocedure[] loop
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
