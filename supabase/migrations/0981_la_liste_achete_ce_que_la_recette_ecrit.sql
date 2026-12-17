-- ═══════════════════════════════════════════════════════════════════════════
-- 0981 · LA LISTE ACHÈTE CE QUE LA RECETTE ÉCRIT (vérification monde-cuisine du 17/12, Courses)
--
-- 1. Un ingrédient pas reconnu (sans aliment) ne faisait aucune ligne : « 50 cl de béchamel » manquait à la liste,
--    et « J'ai fini » disait « Tout est là ! » sans elle. Il devient une ligne à confirmer (0700), comme un aliment
--    pas sûr : sous le nom que la recette écrit (« Béchamel »), au rayon « Autre », 50 cl. Sans aliment, une ligne
--    n'est jamais sûre, même sans état ni confiance (une ligne d'avant les états). Une session qui en a une n'a
--    plus d'estimation de prix, comme avec une ligne à confirmer (0700, 0921).
-- 2. Une pincée ne s'achète jamais, que l'aliment soit sûr ou non : comme `domain/recipes/quantity.py`, qui en fait
--    un assaisonnement. « 1 pincée de muscade », à confirmer, faisait « Muscade 1 ».
-- 3. Une ligne pas sûre comptait les grammes de référence avant ce que la recette écrit : « 12 feuilles de
--    lasagnes », lues comme un plat de lasagnes, pesaient 6 g (une feuille d'herbe, 0,5 g) et la liste disait
--    « Lasagnes 50 g ». Ces grammes valent pour l'aliment deviné : sans aliment sûr, le compte écrit passe avant,
--    sauf pour une mesure de cuisine (cuillère, verre, tasse, bol, louche), qui ne s'achète pas et dont les grammes
--    ne tiennent qu'à la densité. Une ligne comptée dans une unité que la liste ne mesure pas garde cette unité dans
--    son nom : « Feuilles de lasagnes », 12.
-- 4. Le nom de tous les jours (`private.cuisiner_nom_d_un_aliment`, corps de 0900) ôte le « standard » final de la
--    table (« Pâtes sèches standard, crues » → « Pâtes sèches ») et dit « Crème » pour « Crème de lait ». Il se lit
--    sur la liste, dans « Déjà chez toi » et dans « Avec ce qui reste » (0894).
--
-- Les fonctions des besoins et de la liste changent en place, passage par passage, comme en 0960 : une passe qui
-- ne reconnaît pas son passage, ou le trouve deux fois, lève. Le nom d'une ligne prend un second paramètre : la
-- fonction à un paramètre s'en va (seule la liste l'appelait), pour qu'aucun appel ne se lise de deux façons.
--
-- NUMÉRO : tranche 0980-0989.
-- DROITS : la fonction neuve à personne, comme celle qu'elle remplace (0751) ; les autres gardent les leurs.
-- VERROUS : aucun (des fonctions remplacées).
-- COMPATIBLE avec l'appli en ligne : mêmes signatures publiques, mêmes clés ; des lignes à confirmer de plus, des
--   noms plus courts, une ligne de moins par pincée.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_besoins_par_recette` et `private.cuisiner_nom_d_une_ligne(text)` de
--   0751, `private.cuisiner_liste` de 0751 puis le passage de 0875, `private.cuisiner_nom_d_un_aliment` de 0900 ;
--   puis `drop function private.cuisiner_nom_d_une_ligne(text, boolean);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 3. Le nom d'une ligne ────────────────────────────────────────────────────
-- Le corps de 0751. `p_with_unit` n'ôte que la quantité en tête : l'unité, et le « de » qui la suit, restent.
create function private.cuisiner_nom_d_une_ligne(p_raw text, p_with_unit boolean) returns text
language sql immutable parallel safe set search_path = '' as $$
  with written as (
    select btrim(regexp_replace(p_raw, '\s+', ' ', 'g')) as text
  ),
  named as (
    select w.text,
           btrim(regexp_replace(regexp_replace(regexp_replace(regexp_replace(regexp_replace(regexp_replace(
             w.text,
             '^([0-9]+ [0-9]+/[0-9]+|[0-9]+ ?[½⅓⅔¼¾⅛]|[0-9]+/[0-9]+|[½⅓⅔¼¾⅛]'
             '|[0-9]+([.,][0-9]+)? ?(à|-) ?[0-9]+([.,][0-9]+)?|[0-9]+([.,][0-9]+)?) ?'
             || case when p_with_unit then '' else
             '((g|gr|gramm?es?|kg|kilos?|kilogramm?es?|mg|ml|cl|dl|l|litres?|centilitres?|millilitres?'
             '|c\.? ?[àa]\.? ?(s|c|soupe|caf[ée])\.?|cuill?[eè]?re?s?( [àa] (soupe|caf[ée]))?|c[àa][sc]'
             '|pinc[ée]es?|poign[ée]es?|verres?|bols?|tasses?|sachets?|gousses?|brins?|bouquets?|feuilles?'
             '|filets?|traits?|noix|noisettes?|tranches?|rondelles?|louches?|pots?|bo[îi]tes?|conserves?'
             '|paquets?|bouteilles?|bocal|bocaux)(?=[ ,;]|$)[,;]?)?' end || ' *', '', 'i'),
             '^(de |du |des |d[''’] ?)', '', 'i'),
             '\([^()]*\)', '', 'g'),
             '\([^()]*\)', '', 'g'),
             '[()]', '', 'g'),
             ' *[,;].*$', '')) as name
      from written w
  ),
  spaced as (
    select n.text, btrim(regexp_replace(n.name, ' {2,}', ' ', 'g')) as name from named n
  )
  select left(coalesce(nullif(upper(left(s.name, 1)) || substr(s.name, 2), ''), nullif(s.text, ''),
                       'Ingrédient à confirmer'), 80)
    from spaced s
$$;

revoke all on function private.cuisiner_nom_d_une_ligne(text, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

drop function private.cuisiner_nom_d_une_ligne(text);

-- ── 1, 2, 3. Les besoins ; 3. la liste ; 4. le nom de tous les jours ─────────
do $migration$
declare
  v_fonction regprocedure;
  v_corps text;
  v_avant text;
  -- Chaque ligne : la fonction, le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    ['private.cuisiner_besoins_par_recette(uuid, jsonb)',
     $p$           case when private.aliment_sur(i.state, i.confidence) then i.food_id else i.id end as food_id,$p$,
     $p$           case when reading.sure then i.food_id else i.id end as food_id,$p$],
    ['private.cuisiner_besoins_par_recette(uuid, jsonb)',
     $p$      join public.food f on f.id = i.food_id
      left join lateral private.cuisiner_en_unite_de_liste(i.qty, i.unit) measure on true
     cross join lateral (
       -- La première lecture qui donne une quantité : la mesure ou la pièce, les grammes de référence, le compte.
       select candidate.amount * m.servings / coalesce(r.yield_servings, m.servings) as amount, candidate.unit
         from (values (1, measure.amount, measure.unit),
                      (2, i.grams_reference, 'g'),
                      (3, i.qty, 'piece')) as candidate (priority, amount, unit)$p$,
     $p$      left join public.food f on f.id = i.food_id
      left join lateral private.cuisiner_en_unite_de_liste(i.qty, i.unit) measure on true
     cross join lateral (
       select i.food_id is not null and private.aliment_sur(i.state, i.confidence) as sure
     ) reading
     cross join lateral (
       select not reading.sure
              and coalesce(i.unit, '') not in ('c. à soupe', 'c. à café', 'verre', 'tasse', 'bol', 'louche')
              as count_first
     ) counting
     cross join lateral (
       -- La première lecture qui donne une quantité : la mesure ou la pièce, les grammes de référence, le compte.
       -- Les grammes d'une ligne pas sûre tiennent à l'aliment deviné : le compte écrit passe avant, sauf celui
       -- d'une mesure de cuisine (`_KITCHEN_MEASURES` de `domain/recipes/quantity.py`), qui ne s'achète pas.
       select candidate.amount * m.servings / coalesce(r.yield_servings, m.servings) as amount, candidate.unit
         from (values (1, measure.amount, measure.unit),
                      (case when counting.count_first then 3 else 2 end, i.grams_reference, 'g'),
                      (case when counting.count_first then 2 else 3 end, i.qty, 'piece'))
                as candidate (priority, amount, unit)$p$],
    ['private.cuisiner_besoins_par_recette(uuid, jsonb)',
     $p$     where case when i.state is not null then i.state not in ('seasoning', 'no_quantity', 'not_recognized')
                else i.unit is distinct from 'pincée'
                     and (i.grams_reference is not null
                          or coalesce(f.ciqual_subgroup, '') not in ('sels', 'épices', 'herbes')) end
       and (f.source, f.source_code) <> ('ciqual', '18066')  -- l'eau du robinet ne s'achète pas$p$,
     $p$     where i.unit is distinct from 'pincée'
       and case when i.state is not null then i.state not in ('seasoning', 'no_quantity')
                else i.grams_reference is not null
                     or coalesce(f.ciqual_subgroup, '') not in ('sels', 'épices', 'herbes') end
       and (f.source, f.source_code) is distinct from ('ciqual', '18066')  -- l'eau du robinet ne s'achète pas$p$],
    ['private.cuisiner_liste(uuid)',
     $p$           case when doubtful.id is not null then private.cuisiner_nom_d_une_ligne(doubtful.raw_text) end as label,$p$,
     $p$           case when doubtful.id is not null then private.cuisiner_nom_d_une_ligne(
                    doubtful.raw_text,
                    b.unit = 'piece' and doubtful.unit is not null
                    and not exists (select from private.cuisiner_en_unite_de_liste(doubtful.qty, doubtful.unit)))
           end as label,$p$],
    ['private.cuisiner_liste(uuid)',
     $p$                                           and l.line_key = case when private.aliment_sur(i.state, i.confidence)$p$,
     $p$                                           and l.line_key = case when i.food_id is not null
                                                                      and private.aliment_sur(i.state, i.confidence)$p$],
    ['private.cuisiner_nom_d_un_aliment(text)',
     $p$  select coalesce(nullif(btrim(regexp_replace(regexp_replace(c.name,$p$,
     $p$  select coalesce(nullif(btrim(regexp_replace(regexp_replace(
           -- Des mots de la table que le magasin ne dit pas.
           regexp_replace(regexp_replace(c.name, '\s+standard$', ''), '^Crème de lait$', 'Crème'),$p$]
  ];
begin
  -- Les passages d'une même fonction se suivent : elle se remplace une fois, tous ses passages changés.
  for i in 1 .. array_length(v_remplacements, 1) loop
    if v_fonction is distinct from v_remplacements[i][1]::regprocedure then
      v_fonction := v_remplacements[i][1]::regprocedure;
      v_corps := pg_get_functiondef(v_fonction);
    end if;
    v_avant := v_remplacements[i][2];
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception '% : le passage % n''a pas été reconnu', v_fonction, i;
    end if;
    v_corps := replace(v_corps, v_avant, v_remplacements[i][3]);
    if i = array_length(v_remplacements, 1) or v_remplacements[i + 1][1]::regprocedure <> v_fonction then
      execute v_corps;
    end if;
  end loop;
end $migration$;
