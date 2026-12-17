-- ═══════════════════════════════════════════════════════════════════════════
-- 0990 · LE PLAT DU STOCK PREND LA PART PRÉVUE AU REPAS LE PLUS LOINTAIN
-- (spec Semaine, cas 58 ; spec Aujourd'hui § 5.5 ; vu à la vérification du monde Semaine, tour 3 : « Autre chose ? »
-- n'offrait pas un plat du frigo dont toutes les parts sont placées sur la semaine)
--
-- Quand toutes les parts d'un plat du stock sont prévues ailleurs, `ecrit_un_repas` en prend une (0989), mais la plus
-- pressée : celle de demain soir partait, et laissait vide le repas le plus proche. Le cas 58 veut la part du repas
-- le plus lointain, comme « En manger » (`selection_de_parts('eat')` : `planned_until desc`, puis le repas de celui
-- qui mange d'abord) ; l'écran peut alors dire avant de noter quel repas se videra.
--
-- Parmi les parts prévues ailleurs, l'ordre suit donc la fin du premier repas qui les porte, du plus lointain au plus
-- proche, puis, à repas égal, celui du membre qui mange d'abord. Une part libre passe toujours avant (0989).
--
-- La fonction change en place, comme en 0989 : un passage pas reconnu, ou trouvé deux fois, lève.
--
-- NUMÉRO : au-dessus de 0989, qui a retouché `private.ecrit_un_repas` ; tranche 0990-0999.
-- DROITS : ceux de la fonction redéfinie sont redits.
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes statuts, mêmes champs ; seule la part choisie parmi celles
--   qu'un autre repas prévu porte change.
-- RETOUR ARRIÈRE : le même bloc, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_fonction constant regprocedure := 'private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)';
  -- Chaque ligne : le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    [$a$        -- dans les plats offerts (`plats_pour_un_repas`). Celle qu'un autre repas prévu porte se prend en tout dernier
        -- recours : ce repas la perd (D14, D21).
$a$,
     $r$        -- dans les plats offerts (`plats_pour_un_repas`). Celle qu'un autre repas prévu porte se prend en tout dernier
        -- recours : ce repas la perd (D14, D21) ; celle du repas le plus lointain d'abord, et à repas égal celle du mien,
        -- comme « En manger » (`selection_de_parts`, cas 58).
$r$],
    [$a$                  exists (select 1 from public.meal_slot s
                           where s.portion_id = p.id and s.state = 'prevu' and s.id is distinct from v_slot_id),
$a$,
     $r$                  exists (select 1 from public.meal_slot s
                           where s.portion_id = p.id and s.state = 'prevu' and s.id is distinct from v_slot_id),
                  (select min(private.fin_du_repas(s.day, s.meal)) from public.meal_slot s
                    where s.portion_id = p.id and s.state = 'prevu' and s.id is distinct from v_slot_id) desc,
                  (select s.user_profile_id <> p_for from public.meal_slot s
                    where s.portion_id = p.id and s.state = 'prevu' and s.id is distinct from v_slot_id
                    order by private.fin_du_repas(s.day, s.meal), s.user_profile_id <> p_for
                    limit 1),
$r$]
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

revoke all on function private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
