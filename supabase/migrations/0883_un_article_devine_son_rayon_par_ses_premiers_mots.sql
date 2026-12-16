-- ═══════════════════════════════════════════════════════════════════════════
-- 0883 · UN ARTICLE AJOUTÉ À LA MAIN DEVINE SON RAYON PAR SES PREMIERS MOTS, ET PREND UNE MAJUSCULE
--        (défaut de la passe 3, verif-monde-cuisine, « Courses › Ajouter un article (rayon deviné) » ; spec Cuisiner
--        § 9.3)
--
-- `private.cuisiner_devine_l_article` (0376) ne cherchait que le nom entier, tel qu'il est dit et sans son s ou x
-- final, ensemble : « beurre doux », « eau gazeuse », « sel fin », « yaourts nature », qu'aucun article du catalogue
-- ni aucun aliment ne commence, tombaient dans « Autre » ; « pâtes » comptait avec « pâte » les pâtés et la pâte
-- feuilletée, plus nombreux, et partait au frais. Le nom se cherche désormais forme après forme, de la plus précise à
-- la moins précise : le nom entier, puis ses premiers mots, le plus long d'abord (« sel fin », puis « sel ») ; chacun
-- tel qu'il est dit, puis sans son s ou x final. La première forme que reconnaît un article du catalogue ou un
-- aliment décide, avec les règles de 0376 (catégorie d'entretien ou d'hygiène, puis rayon des aliments, puis
-- catégorie du catalogue). Des premiers mots de moins de trois lettres ne disent plus l'article (« Un truc » n'est
-- pas « Un »).
-- Le libellé du catalogue (« Dentifrice ») ne remplace que le nom entier : « beurre doux » ne devient pas « Beurre ».
-- Un nom écrit tout en minuscules prend une majuscule (« Beurre doux », comme « Sel » reconnu) ; un nom qui porte
-- déjà une majuscule reste tel qu'il est dit (« iPhone »).
--
-- NUMÉRO : tranche 0880-0889.
-- DROITS : inchangés (`create or replace` garde ceux de 0376 : aucun rôle ne peut l'appeler).
-- VERROUS : aucun (lecture seule).
-- COMPATIBLE avec l'appli en ligne : même signature ; une ligne déjà sur la liste garde son nom et son rayon. Le nom
--   d'un article ajouté ensuite peut prendre une majuscule, donc une clé inchangée (la clé ignore la casse).
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_devine_l_article` de 0376 (`create or replace`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_devine_l_article(p_name text, out label text, out aisle text)
language sql stable set search_path = '' as $$
  with asked as (
    select coalesce(alias.label, p_name) as name
      from (select public.nom_comparable(p_name) as said) s
      left join (values ('sopalin', 'Essuie-tout'), ('kleenex', 'Mouchoirs'), ('pq', 'Papier toilette'),
                        ('papier wc', 'Papier toilette')) as alias (said, label) on alias.said = s.said
  ),
  -- Rang 0 : le nom entier tel qu'il est dit ; 1 : sans son s ou x final ; 2 et 3 : sans son dernier mot ; etc.
  form as (
    select f.form, (w.total - p.kept) * 2 + f.singular as rank, p.kept = w.total as whole
      from asked a
     cross join lateral (select string_to_array(public.nom_comparable(a.name), ' ') as words) s
     cross join lateral (select cardinality(s.words) as total) w
     cross join lateral generate_series(w.total, 1, -1) as p (kept)
     cross join lateral (select array_to_string(s.words[1:p.kept], ' ') as said) x
     cross join lateral (values (x.said, 0),
                                (case when char_length(x.said) > 3 and x.said ~ '[sx]$'
                                      then regexp_replace(x.said, '[sx]$', '') end, 1)) as f (form, singular)
     where f.form is not null
       and (p.kept = w.total or char_length(x.said) >= 3)
  ),
  suggested as (
    select x.rank, x.whole, s.label, s.category, s.position
      from form x
      join public.suggested_item s on public.nom_comparable(s.label) = x.form
  ),
  -- Les aliments du même nom, ou qu'il commence (« Riz blanc, cru »). L'intervalle [forme, forme-) se lit dans
  -- l'index : il tient la forme seule ou suivie d'une espace, d'une virgule ou d'une parenthèse, pas d'une lettre
  -- (« Rizotto ») ni d'un trait d'union.
  food as (
    select x.rank, private.cuisiner_rayon(f.name, f.ciqual_group, f.ciqual_subgroup) as aisle,
           public.nom_comparable(f.name) = x.form as exact
      from form x
      join public.food f on public.nom_comparable(f.name) ~>=~ x.form
                        and public.nom_comparable(f.name) ~<~ (x.form || '-')
  ),
  found as (
    select min(r.rank) as rank from (select s.rank from suggested s union all select f.rank from food f) r
  ),
  found_suggested as (
    select s.whole, s.label, s.category
      from suggested s
      join found on found.rank = s.rank
     order by s.position, s.category
     limit 1
  ),
  -- Un aliment du nom exact l'emporte ; sinon le rayon du plus grand nombre (« Riz cantonais » ne fait pas le riz).
  found_food as (
    select f.aisle
      from food f
      join found on found.rank = f.rank
     group by f.aisle
     order by bool_or(f.exact) desc, count(*) desc, f.aisle
     limit 1
  )
  select coalesce(case when s.whole then s.label end,
                  case when a.name = lower(a.name) then upper(left(a.name, 1)) || substr(a.name, 2) else a.name end),
         case when s.category in ('Entretien', 'Maison') then 'cleaning'
              when s.category = 'Hygiène' then 'hygiene'
              else coalesce(f.aisle, case s.category when 'Boissons' then 'drinks'
                                                     when 'Frais du quotidien' then 'chilled'
                                                     when 'Épicerie' then 'dry_savory' end, 'other')
         end
    from asked a
    left join found_suggested s on true
    left join found_food f on true
$$;
