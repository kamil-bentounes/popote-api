-- ═══════════════════════════════════════════════════════════════════════════
-- 1330 · « ON FAIT SANS » UNE LIGNE À CONFIRMER, LA CUISINE ET LE RANGEMENT LE FONT SANS AUSSI
--        (vérification finale, verif-monde-cuisine : spec Cuisiner § 9.4)
--
-- Une ligne de recette dont l'aliment est à confirmer est un besoin à elle (0700) : « Pas trouvé › On fait sans »
-- écrit son override sous l'id de la ligne de recette, pas sous l'aliment deviné. Les deux copies que 0985 filtre,
-- le dos de la carte (`public.cuisiner_lance_la_session`) et le dressage (`private.cuisiner_prepare_le_dressage`),
-- comparaient l'override au seul `food_id` de la ligne :
-- 1. la ligne dont on fait sans restait : la carte la demandait, et le rangement la retirait du placard (1200),
--    emportant le riz arborio acheté pour la session suivante ;
-- 2. faire sans l'aliment sûr d'une autre recette écartait aussi la ligne à confirmer qu'on avait cru être lui.
-- Les deux copies reconnaissent désormais le besoin comme les courses le nomment (0751) : l'aliment s'il est sûr,
-- sinon la ligne. Les sessions déjà lancées ou déjà à ranger gardent leurs copies, comme en 0985.
--
-- NUMÉRO : tranche 1330-1339.
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : aucun sur les tables ; les fonctions se remplacent.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes formes.
-- RETOUR ARRIÈRE : rejouer chaque `pg_temp.reecrit` en échangeant ses deux passages.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1200).
create or replace function pg_temp.reecrit(p_function regprocedure, p_replacements text[][]) returns void
language plpgsql as $$
declare
  v_body text := pg_get_functiondef(p_function);
  v_pair text[];
begin
  foreach v_pair slice 1 in array p_replacements loop
    if (length(v_body) - length(replace(v_body, v_pair[1], ''))) / length(v_pair[1]) <> 1 then
      raise exception '% : le passage « % » n''a pas été reconnu', p_function, v_pair[1];
    end if;
    v_body := replace(v_body, v_pair[1], v_pair[2]);
  end loop;
  execute v_body;
end $$;

-- ── 1. Le dos de la carte ───────────────────────────────────────────────────
select pg_temp.reecrit('public.cuisiner_lance_la_session(uuid, text, text)', array[
  [$p$o.food_id = ri.food_id and o.mode = 'without'$p$,
   $p$o.food_id = case when private.aliment_sur(ri.state, ri.confidence) then ri.food_id else ri.id end
                                   and o.mode = 'without'$p$]]);

-- ── 2. Le dressage ──────────────────────────────────────────────────────────
select pg_temp.reecrit('private.cuisiner_prepare_le_dressage(uuid)', array[
  [$p$o.food_id = i.food_id and o.mode = 'without'$p$,
   $p$o.food_id = case when private.aliment_sur(i.state, i.confidence) then i.food_id else i.id end
                                   and o.mode = 'without'$p$]]);
