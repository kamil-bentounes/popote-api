-- ═══════════════════════════════════════════════════════════════════════════
-- 1171 · UNE BOÎTE SE COMPTE EN BOÎTES (vérification finale, verif-monde-cuisine : spec Cuisiner § 9.1, § 9.2, § 12.4)
--
-- « 2 boîtes de pois chiches » sans poids connu passait sur la liste en pièces : « Pois chiche 4 », sans dire quatre
-- quoi ; cocher rangeait « 4 u » au placard, que le rangement ne rapprochait plus des boîtes de la recette, et des
-- boîtes déjà au placard ne couvraient rien. Un contenant que lit une recette (`_CONTAINER_WORDS` de
-- `domain/recipes/quantity.py`) devient une unité de la liste : compté tel quel, acheté à l'unité, comparé à lui
-- seul, coché, rangé et décoché dans son contenant. Un contenant pesé (`grams_reference`) reste en grammes, et une
-- ligne à confirmer reste en pièces, son nom disant déjà le contenant.
--
-- NUMÉRO : tranche 1170-1179.
-- DROITS : `private.cuisiner_contenants()` fermée comme les autres fonctions privées ; les autres inchangés
--   (`create or replace` les garde).
-- VERROUS : `access exclusive` sur `public.shopping_line` et `public.cook_substitution`, le temps de refaire une
--   contrainte qui s'élargit (petites tables, `lock_timeout` de 3 s).
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; la liste peut rendre une unité de plus (`boîte`…), que l'API
--   déclare dans le même envoi.
-- RETOUR ARRIÈRE : rejouer chaque `pg_temp.reecrit` en échangeant ses deux passages, redire
--   `private.cuisiner_en_unite_de_liste` d'après 0920, remettre les contraintes à ('g', 'cl', 'piece') après avoir
--   passé en pièces les lignes et remplacements en contenant, puis `drop function private.cuisiner_contenants()`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction un passage qui doit s'y trouver `p_count` fois.
create function pg_temp.reecrit(p_function regprocedure, p_from text, p_to text, p_count int default 1) returns void
language plpgsql as $$
declare
  v_body text := pg_get_functiondef(p_function);
begin
  if (length(v_body) - length(replace(v_body, p_from, ''))) / length(p_from) <> p_count then
    raise exception '% : le passage « % » n''a pas été reconnu % fois', p_function, p_from, p_count;
  end if;
  execute replace(v_body, p_from, p_to);
end $$;

-- ── 1. Les contenants de la liste ─────────────────────────────────────────────
-- Écrits comme les lit une recette, avec leurs accents (`ListUnit` de `schemas/shopping_list.py` en est le miroir).
-- `private.contenants()` (0294), sans accents et plus large, dit ceux dont le foyer retient un poids.
create function private.cuisiner_contenants() returns text[]
language sql immutable set search_path = '' as $$
  select array['pot', 'boîte', 'conserve', 'sachet', 'paquet', 'bouteille', 'bocal']
$$;

revoke all on function private.cuisiner_contenants()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- « 3 boites » et « 2 bocaux », écrits au Frigo, sont des boîtes et des bocaux (`comparable_unit` de
-- `domain/rangement.py` les lit de même).
select pg_temp.reecrit('private.cuisiner_unite_comparable(text)',
  $p$('litre', 'l'))$p$,
  $p$('litre', 'l'), ('boite', 'boîte'), ('bocaux', 'bocal'))$p$);

create or replace function private.cuisiner_en_unite_de_liste(p_amount numeric, p_unit text)
returns table (amount numeric, unit text)
language sql immutable set search_path = '' as $$
  select p_amount * measure.factor, measure.unit
    from (values ('mg', 0.001, 'g'), ('g', 1, 'g'), ('kg', 1000, 'g'),
                 ('ml', 0.1, 'cl'), ('cl', 1, 'cl'), ('dl', 10, 'cl'), ('l', 100, 'cl'),
                 ('u', 1, 'piece')
          union all
          -- Un contenant sans poids se compte tel quel : quatre boîtes ne sont pas quatre pièces.
          select container, 1, container from unnest(private.cuisiner_contenants()) container)
           as measure (label, factor, unit)
   -- Une unité déjà comparable (celles des recettes, presque tout le placard) ne passe pas par l'écriture
   -- comparable : appelée d'ici, à chaque ligne, elle coûte la milliseconde qui ferait sortir la liste de son
   -- temps (p95 sous 100 ms, tests/db/courses-liste.test.ts).
   where measure.label = case when p_unit is null then 'u'
                              when p_unit in ('mg', 'g', 'kg', 'ml', 'cl', 'dl', 'l', 'u')
                                   or p_unit = any (private.cuisiner_contenants()) then p_unit
                              else private.cuisiner_unite_comparable(p_unit) end
$$;

-- ── 2. Les besoins : un contenant sans poids, dans son contenant ──────────────
-- La mesure ne lit que les grammes, les centilitres et les pièces : un contenant pesé garde ses grammes de
-- référence. Le compte d'une ligne sûre est dans son contenant ; une ligne pas sûre écrit le sien dans son nom.
select pg_temp.reecrit('private.cuisiner_besoins_par_recette(uuid, jsonb)',
  $p$(values (1, measure.amount, measure.unit),$p$,
  $p$(values (1, case when measure.unit in ('g', 'cl', 'piece') then measure.amount end, measure.unit),$p$);
select pg_temp.reecrit('private.cuisiner_besoins_par_recette(uuid, jsonb)',
  $p$(case when counting.count_first then 2 else 3 end, i.qty, 'piece'))$p$,
  $p$(case when counting.count_first then 2 else 3 end, i.qty,
                       case when reading.sure and measure.unit not in ('g', 'cl', 'piece') then measure.unit
                            else 'piece' end))$p$);

-- Le nom d'une ligne à confirmer garde son contenant (« 2 boîtes de pois chiches ») : elle se compte en pièces.
select pg_temp.reecrit('private.cuisiner_liste(uuid)',
  $p$not exists (select from private.cuisiner_en_unite_de_liste(doubtful.qty, doubtful.unit)))$p$,
  $p$not exists (select from private.cuisiner_en_unite_de_liste(doubtful.qty, doubtful.unit) measure
                                    where measure.unit in ('g', 'cl', 'piece')))$p$);

-- ── 3. La répartition : un contenant est sa propre dimension, acheté à l'unité ─
select pg_temp.reecrit('private.cuisiner_repartit(jsonb, jsonb, jsonb, jsonb, jsonb, jsonb)',
  $p$-- Chaque unité ramenée à la base de sa dimension : une pièce de poids connu pèse ses grammes.$p$,
  $p$-- Chaque unité ramenée à la base de sa dimension : une pièce de poids connu pèse ses grammes ; un
  -- contenant sans poids ne se compare qu'à lui-même.$p$);
select pg_temp.reecrit('private.cuisiner_repartit(jsonb, jsonb, jsonb, jsonb, jsonb, jsonb)',
  $p$when u.unit = 'piece' and w.grams is null then 'piece'
                else 'mass' end as dimension,$p$,
  $p$when u.unit = 'piece' and w.grams is null then 'piece'
                when u.unit in ('g', 'piece') then 'mass' else u.unit end as dimension,$p$);
select pg_temp.reecrit('private.cuisiner_repartit(jsonb, jsonb, jsonb, jsonb, jsonb, jsonb)',
  $p$cross join (values ('g'), ('cl'), ('piece')) as u (unit)$p$,
  $p$cross join unnest(array['g', 'cl', 'piece'] || private.cuisiner_contenants()) as u (unit)$p$);
select pg_temp.reecrit('private.cuisiner_repartit(jsonb, jsonb, jsonb, jsonb, jsonb, jsonb)',
  $p$join (values ('g', 50), ('cl', 10), ('piece', 1)) as step (unit, size) on step.unit = d.unit$p$,
  $p$cross join lateral (select case d.unit when 'g' then 50 when 'cl' then 10 else 1 end as size) step$p$);

select pg_temp.reecrit('public.cuisiner_pas_trouve(text, text, integer)',
  $p$join (values ('g', 50), ('cl', 10), ('piece', 1)) as step (unit, size)
                                on step.unit = q.unit))$p$,
  $p$cross join lateral (select case q.unit when 'g' then 50 when 'cl' then 10 else 1 end as size) step))$p$);

-- « Avec ce qui reste » compare des boîtes à des boîtes, jamais au poids d'une pièce.
select pg_temp.reecrit('private.cuisiner_reste_au_placard(uuid, uuid)',
  $p$when q.unit = 'piece' and w.grams is null then 'piece'
                else 'mass' end as dimension,$p$,
  $p$when q.unit = 'piece' and w.grams is null then 'piece'
                when q.unit = any (private.cuisiner_contenants()) then q.unit
                else 'mass' end as dimension,$p$);

-- Une boîte se paie au prix d'une unité achetée, jamais au kilo.
select pg_temp.reecrit('private.cuisiner_estimation(uuid, jsonb)',
  $p$when q.unit = 'piece' and p.unit = 'u' then q.amount$p$,
  $p$when q.unit = 'piece' and p.unit = 'u' then q.amount
                      when q.unit = any (private.cuisiner_contenants()) and p.unit = 'u' then q.amount$p$);

-- ── 4. Cocher, ajouter, décocher : un contenant se prend comme une pièce ─────
select pg_temp.reecrit('private.cuisiner_quantite_prise(jsonb)',
  $p$case quantity ->> 'unit'
                                                     when 'g' then 100000 when 'cl' then 10000 when 'piece' then 1000
                                                   end$p$,
  $p$case when quantity ->> 'unit' = 'g' then 100000
                                                        when quantity ->> 'unit' = 'cl' then 10000
                                                        when quantity ->> 'unit' = 'piece'
                                                             or quantity ->> 'unit' = any (private.cuisiner_contenants())
                                                          then 1000
                                                   end$p$);

select pg_temp.reecrit('private.cuisiner_garde_une_ligne()',
  $p$-- Une unité une fois parmi trois : le tableau a au plus trois quantités.$p$,
  $p$-- Une unité une fois : le tableau en a au plus une par unité de la liste.$p$);
select pg_temp.reecrit('private.cuisiner_garde_une_ligne()',
  $p$or coalesce(quantity ->> 'unit', '') not in ('g', 'cl', 'piece')$p$,
  $p$or coalesce(quantity ->> 'unit', '') <> all (array['g', 'cl', 'piece'] || private.cuisiner_contenants())$p$);
select pg_temp.reecrit('private.cuisiner_garde_une_ligne()',
  $p$unit en g, cl ou piece}$p$,
  $p$unit en g, cl, piece ou un contenant de la liste}$p$);

-- Les quantités se rendent en g, cl, pièces puis contenants, toujours dans le même ordre.
select pg_temp.reecrit('public.cuisiner_coche(text, jsonb, integer)',
  $p$array_position(array['g', 'cl', 'piece'], $p$,
  $p$array_position(array['g', 'cl', 'piece'] || private.cuisiner_contenants(), $p$);
select pg_temp.reecrit('public.cuisiner_lit_la_liste()',
  $p$array_position(array['g', 'cl', 'piece'], $p$,
  $p$array_position(array['g', 'cl', 'piece'] || private.cuisiner_contenants(), $p$, 3);
select pg_temp.reecrit('public.cuisiner_pas_trouve(text, text, integer)',
  $p$array_position(array['g', 'cl', 'piece'], $p$,
  $p$array_position(array['g', 'cl', 'piece'] || private.cuisiner_contenants(), $p$);
select pg_temp.reecrit('private.cuisiner_quantite_prise(jsonb)',
  $p$array_position(array['g', 'cl', 'piece'], $p$,
  $p$array_position(array['g', 'cl', 'piece'] || private.cuisiner_contenants(), $p$);
select pg_temp.reecrit('public.cuisiner_signale_un_manque(uuid, uuid, text, uuid, text, uuid)',
  $p$array_position(array['g', 'cl', 'piece'], $p$,
  $p$array_position(array['g', 'cl', 'piece'] || private.cuisiner_contenants(), $p$);

-- ── 5. Les tables : les mêmes contenants, écrits en toutes lettres ────────────
-- Une contrainte n'appelle pas de fonction privée : la liste est recopiée, et tests/db/courses-liste-tables.test.ts
-- vérifie qu'elle suit `private.cuisiner_contenants()`.
alter table public.shopping_line
  drop constraint shopping_line_detached_unit_check,
  add constraint shopping_line_detached_unit_check check (detached_unit in (
    'g', 'cl', 'piece', 'pot', 'boîte', 'conserve', 'sachet', 'paquet', 'bouteille', 'bocal'));
alter table public.cook_substitution
  drop constraint cook_substitution_to_unit_check,
  add constraint cook_substitution_to_unit_check check (to_unit in (
    'g', 'cl', 'piece', 'pot', 'boîte', 'conserve', 'sachet', 'paquet', 'bouteille', 'bocal'));
