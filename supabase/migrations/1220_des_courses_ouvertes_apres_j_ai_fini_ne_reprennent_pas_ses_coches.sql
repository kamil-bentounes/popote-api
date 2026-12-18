-- ═══════════════════════════════════════════════════════════════════════════
-- 1220 · DES COURSES OUVERTES APRÈS « J'AI FINI » NE REPRENNENT PAS LES COCHES DE LA SESSION PRÊTE (vérification
--        finale, verif-monde-cuisine : spec Cuisiner § 9.2, suite de 1193)
--
-- Une coche reste prise tant qu'une session née avant elle demande la ligne. Quand cette session a fini ses courses
-- (prête, en cuisine) et que d'autres courses s'ouvrent ensuite sur le même aliment, la coche passait aux nouvelles :
-- Léa ouvrait sa session sur « 1 / 9 », « Sam est à l'épicerie sucrée » et des cases « coché par Sam » qu'elle
-- n'avait jamais vues. Comme dans 1193, les courses en cours sont celles des sessions au menu ou aux courses : une
-- coche qu'aucune d'elles n'a vue naître ne vaut plus pour la ligne qu'elles demandent, ce que Sam a rapporté compte
-- au placard (« déjà chez toi » s'il suffit). Une ligne que seule la session prête demande reste cochée, en bas.
--
-- NUMÉRO : tranche 1220-1229 (celle de corr-final-2, 0980-0989, est sous 1193 qui redéfinit la fonction).
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : aucun, une lecture.
-- COMPATIBLE avec l'appli en ligne : même forme de réponse ; une telle ligne revient « à acheter » ou « déjà chez
--   toi », sans `taken` ni `checked_by`.
-- RETOUR ARRIÈRE : le même appel, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1193).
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

select pg_temp.reecrit('private.cuisiner_liste(uuid)', array[
  [$p$                or not exists (select 1 from need n join public.cook_session s on s.id = n.session_id
                                where n.line_key = l.line_key and s.created_at > l.checked_at)) as alive
$p$,
   $p$                or not exists (select 1 from need n join public.cook_session s on s.id = n.session_id
                                where n.line_key = l.line_key and s.created_at > l.checked_at))
           -- Ni la session aux courses finies qui l'a vue naître : les courses en cours la redemandent.
           and not (exists (select 1 from need n join public.cook_session s on s.id = n.session_id
                             where n.line_key = l.line_key and s.state in ('menu', 'shopping'))
                    and not exists (select 1 from public.cook_session s
                                     where s.household_id = p_household and s.state in ('menu', 'shopping')
                                       and s.created_at <= l.checked_at)) as alive
$p$]]);
