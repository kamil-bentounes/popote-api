-- ═══════════════════════════════════════════════════════════════════════════
-- 0991 · LA PART REVENUE DIT SI ELLE EST SORTIE, ET JUSQU'À QUAND
-- (spec Semaine § 6.1 ; vu à la vérification du monde Semaine, tour 3 : une part du congélateur mangée en plus, puis
-- retirée, faisait dire « La part revient où elle était. », alors qu'elle reste sortie au frigo, à manger d'ici demain)
--
-- `retire_une_ligne` rend la part revenue (`restored_portion`) sans dire où elle est : l'écran ne pouvait que supposer
-- son état d'avant. Une part du congélateur revient pourtant sortie (`decongelee`), jamais au congélateur (§ 6.1). La
-- réponse dit donc si la part est sortie (`taken_out`) et sa date (`due_on`) : l'écran écrit « La part reste sortie,
-- à manger d'ici demain. ».
--
-- La fonction change en place, comme en 0953 : un passage pas reconnu, ou trouvé deux fois, lève.
--
-- NUMÉRO : au-dessus de 0989, qui a retouché `public.retire_une_ligne` ; tranche 0990-0999.
-- DROITS : ceux de la fonction redéfinie sont redits.
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes statuts ; `restored_portion` gagne deux champs.
-- RETOUR ARRIÈRE : le même bloc, passage inversé.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_fonction constant regprocedure := 'public.retire_une_ligne(uuid, integer, date, text)';
  v_avant constant text := $a$    'restored_portion', case when v_back.id is not null then jsonb_build_object(
                          'portion_id', v_back.id, 'dish_id', v_back.dish_id, 'version', v_back.version) end,
$a$;
  v_apres constant text := $r$    'restored_portion', case when v_back.id is not null then jsonb_build_object(
                          'portion_id', v_back.id, 'dish_id', v_back.dish_id, 'version', v_back.version,
                          'taken_out', v_back.state = 'decongelee', 'due_on', v_back.due_on) end,
$r$;
  v_corps text := pg_get_functiondef(v_fonction);
begin
  if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
    raise exception '% : le passage n''a pas été reconnu', v_fonction;
  end if;
  execute replace(v_corps, v_avant, v_apres);
end $migration$;

revoke all on function public.retire_une_ligne(uuid, integer, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.retire_une_ligne(uuid, integer, date, text) to authenticated;
