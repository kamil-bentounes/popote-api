-- ═══════════════════════════════════════════════════════════════════════════
-- 0864 · « UN AUTRE PLAT » DONNE D'ABORD LA PART À CELUI À QUI ELLE EST DESTINÉE
-- (verif-banc T3-42 : un repas partagé de Sam et Léa, « Un autre plat » › un riz poulet à une seule part, marquée
-- « pour Léa » : Sam, trié avant elle, prenait sa part, et le refus disait à Léa « Il n'y a plus de riz poulet pour
-- toi. » alors que la part libre était à son nom)
--
-- `public.change_un_repas` sert les convives dans l'ordre de leurs identifiants (après ceux dont la part est donnée) ;
-- chacun prend d'abord une part à son nom, puis une part sans nom, puis celle d'un autre. Un convive trié avant celui à
-- qui la seule part est destinée la lui prenait. Les convives à qui une part encore libre du plat est destinée passent
-- maintenant d'abord : chacun a la sienne, et le refus `plus_de_part` nomme ceux qui n'en ont pas.
--
-- La fonction est reprise de sa définition en place, son passage remplacé, reconnu une fois (0709) : aucune
-- migration plus haute ne la reprend.
-- DROITS : ceux de la fonction redéfinie sont redits.
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes statuts, mêmes champs de réponse.
-- RETOUR ARRIÈRE : remettre le passage d'avant (inverser le remplacement ci-dessous).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_fonction constant regprocedure := 'public.change_un_repas(uuid, date, text, jsonb)'::regprocedure;
  v_avant constant text := $a$       order by c.portion_id is null, c.person_id
    loop
$a$;
  v_apres constant text := $r$       order by c.portion_id is null,
                not exists (select 1 from public.portion p
                             where p.household_id = v_household and p.dish_id = c.dish_id
                               and p.for_user_id = c.person_id
                               and p.state in ('au_frais', 'decongelee') and p.due_on > p_day
                               and not exists (select 1 from private.parts_reservees(v_household, v_now) v
                                                where v.portion_id = p.id
                                                  and (v.slot_id is null or v.slot_id <> all (v_slots)))),
                c.person_id
    loop
$r$;
  v_corps text := pg_get_functiondef(v_fonction);
begin
  if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
    raise exception '% : le passage n''a pas été reconnu', v_fonction;
  end if;
  execute replace(v_corps, v_avant, v_apres);
end $migration$;

revoke all on function public.change_un_repas(uuid, date, text, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.change_un_repas(uuid, date, text, jsonb) to authenticated;
