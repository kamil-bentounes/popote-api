-- « c. à soupe » ne fait pas une soupe (vu par verif-monde-recettes).
--
-- `private.deduit_se_congele` (0783) et sa jumelle `seCongele` (worker/src/ingere.ts) lisaient « soupe » dans la mesure
-- « c. à soupe » : un spritz ou une crème au chocolat se disaient « se congèle » pour une cuillère de sucre. Les deux
-- règles ôtent maintenant la mesure avant de lire le texte (tests/db/recettes-heritees.test.ts les compare).
--
-- Rattrapage : un « se congèle » que l'ancienne règle donnait, sur le titre et les lignes de sa recette, et que la
-- nouvelle ne donne plus, est réécrit par la nouvelle. Aucun foyer ne choisit `freezable` : il vient de l'ingestion ou
-- de 0783, et une recette du foyer le recopie de celle qu'elle corrige ; elles se réparent donc aussi. Un « se congèle »
-- que l'ancienne règle n'explique pas reste.
--
-- Retour arrière : rejouer la fonction de 0783 (`create or replace`). Les « se congèle » effacés ne reviennent pas
-- (irréversible : ils étaient faux ; corriger en avant).

set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Une recette qui se dit « se congèle », et ce qu'en disait la règle de 0783.
create temp table freezable_by_0783 on commit drop as
select r.id,
       private.deduit_se_congele(r.title, array(select i.raw_text from public.recipe_ingredient i
                                          where i.recipe_id = r.id order by i.ordinal)) as deduced
  from public.recipe r
 where r.freezable;

-- La mesure s'ôte où qu'elle soit écrite : « c. à soupe », « c à soupe », « cuil. à soupe », « cuillère », « cuiller »,
-- « cuillerée », avec ou sans accent, collée au nombre ou non. `(?<![a-z])` plutôt que `\m` : le même sens qu'en
-- JavaScript, où le `\b` de la jumelle ne voit pas une lettre accentuée.
create or replace function private.deduit_se_congele(p_title text, p_lines text[])
returns boolean
language sql
immutable
set search_path = ''
as $$
  select case
           when t ~ '\ysalade|crudit|carpaccio|tartare|mayonnaise|vinaigrette|fritur|frites\y' then false
           when t ~ '\ycrème fraîche|fromage blanc|yaourt\y' and t ~ '\ysalade|sauce froide' then false
           when t ~ '\ysoupe|velouté|potage|gratin|lasagne|dahl|curry|chili|ragoût|blanquette' then true
           when t ~ '\ymijot|compote|purée|bolognaise|hachis|tajine|boulettes?\y' then true
         end
    from (select regexp_replace(lower(coalesce(p_title, '') || ' ' || array_to_string(p_lines, ' ')),
                                '(?<![a-z])(?:c|cuill?(?:[eè]r(?:e|ée)?s?)?)\.?\s*[àa]\s*soupe', ' ', 'g') as t) said
$$;
revoke all on function private.deduit_se_congele(text, text[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- La garde de la classe B refuse de réécrire une recette du catalogue à confiance élevée : suspendue le temps de la
-- transaction, comme dans `private.repare_les_recettes_heritees()`.
alter table public.recipe disable trigger class_b_guard;

with rededuced as (
  select b.id,
         private.deduit_se_congele(r.title, array(select i.raw_text from public.recipe_ingredient i
                                            where i.recipe_id = r.id order by i.ordinal)) as deduced
    from freezable_by_0783 b
    join public.recipe r on r.id = b.id
   where b.deduced
)
update public.recipe r
   set freezable = d.deduced
  from rededuced d
 where r.id = d.id and d.deduced is not true;

alter table public.recipe enable trigger class_b_guard;
