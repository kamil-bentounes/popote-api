-- ═══════════════════════════════════════════════════════════════════════════
-- 1271 · UNE SESSION ANNULÉE N'A PLUS RIEN « À REPRENDRE » (vérification finale, verif-banc T4-42 : spec Cuisiner
--        § 9.2, § 9.5)
--
-- « J'ai fini » › « Je repasserai » (0700) détache un ingrédient mineur, qui reste sur la liste « à reprendre » même
-- quand la session est annulée (§ 9.5). Un ingrédient qui compte, ou une ligne prise en partie, ne reçoit que la
-- marque `resume_later` : la ligne dérive encore de la session. Annulée, la session emporte la ligne, mais la marque
-- restait : la session suivante qui demandait l'aliment s'ouvrait sur « Œuf 2 à reprendre ».
-- 1. `private.cuisiner_libere_les_besoins` (0334), qu'appelle `public.cuisiner_annule_la_session` avant d'annuler,
--    ôte la marque des lignes non détachées qu'aucune autre session ne demande, celles de la session comme celles
--    qu'une annulation d'avant a laissées. Une ligne qu'une autre session demande la garde : on n'a pas trouvé
--    l'article pour elle non plus.
-- 2. `public.cuisiner_lit_la_liste` (1230) : une ligne détachée cochée compte, et dit où est l'autre, comme une coche
--    d'aliment (1160, 1193) : si les courses en cours l'ont vue naître, ou s'il n'y en a pas. Les courses de Léa
--    s'ouvraient sur « 1 / 6 » et « Sam est aux fruits et légumes », de l'ail que Sam avait coché avant.
--
-- NUMÉRO : tranche 1270-1279 (la tranche 0900-0909 est pleine ; `cuisiner_lit_la_liste` est réécrite par 1230).
-- DROITS : inchangés (`create or replace` les garde) ; `cuisiner_libere_les_besoins` reste à aucun rôle.
-- VERROUS (A4) : l'annulation tient sa session, puis prend les lignes par clé, comme « J'ai fini ».
-- COMPATIBLE avec l'appli en ligne : mêmes signatures et même forme de réponse.
-- RETOUR ARRIÈRE : remettre le corps de `private.cuisiner_libere_les_besoins` de 0372, puis le même appel sur
--   `public.cuisiner_lit_la_liste`, passage inversé.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_libere_les_besoins(p_session uuid) returns void
language plpgsql set search_path = '' as $$
declare
  v_household constant uuid := (select s.household_id from public.cook_session s where s.id = p_session);
  v_stale text[];
begin
  -- La liste se dérive des sessions actives : une session annulée la quitte d'elle-même, ses lignes cochées restent.
  -- La marque « à reprendre » d'une ligne non détachée ne vaut que tant qu'une autre session la demande.
  v_stale := array(
    with needed as materialized (
      select d.line_key from private.cuisiner_liste(v_household) d
       where exists (select 1 from unnest(d.sessions) s where s <> p_session)
    )
    select l.line_key from public.shopping_line l
     where l.household_id = v_household and l.resume_later and not l.detached
       and not exists (select 1 from needed n where n.line_key = l.line_key));
  perform 1 from public.shopping_line l
   where l.household_id = v_household and l.line_key = any(v_stale)
   order by l.line_key
     for update;
  update public.shopping_line l set resume_later = false
   where l.household_id = v_household and l.line_key = any(v_stale);
end $$;

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1230).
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

select pg_temp.reecrit('public.cuisiner_lit_la_liste()', array[
  [$p$           coalesce(s.detached, false)
             or exists$p$,
   $p$           (coalesce(s.detached, false)
              and (l.checked_at is null or not exists (select 1 from shopping_round)))
             or exists$p$]]);
