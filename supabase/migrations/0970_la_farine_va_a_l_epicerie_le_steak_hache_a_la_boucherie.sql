-- ═══════════════════════════════════════════════════════════════════════════
-- 0970 · LA FARINE VA À L'ÉPICERIE, LE STEAK HACHÉ À LA BOUCHERIE
--        (vérification finale, verif-banc tour 3 : « Farine de blé tendre ou froment 400 g » et « steak haché » tapé
--        à la main au rayon « Autre » ; le steak haché coché entrait au placard)
--
-- 45 aliments n'ont ni groupe ni sous-groupe dans CIQUAL (`seed/ciqual.json`) : les farines, la fécule et les
-- amidons, les flocons d'avoine, les pâtes à tarte et à pizza, la feuille de brick. `private.cuisiner_rayon` (0893)
-- les rangeait dans « Autre », et ce qui en est coché entrait au placard. Un aliment sans groupe se range désormais
-- par son nom : farine, fécule, amidon ou flocon à l'épicerie salée ; une pâte crue ou une feuille de brick au frais.
-- Le surgelé passe toujours en premier.
--
-- `private.cuisiner_devine_l_article` (0883) ne cherchait que les aliments que le nom dit commence ; CIQUAL écrit
-- l'animal d'abord (« Boeuf, steak haché 5% MG, cru ») : « steak haché » tombait dans « Autre », et le steak coché
-- entrait au placard. Quand rien ne commence par le nom, il se lit aussi après une virgule du nom CIQUAL.
--
-- Le rayon se calcule à la lecture (`coalesce(l.aisle, private.cuisiner_rayon(…))`) : les lignes à venir changent de
-- rayon sans rattrapage ; un rayon choisi par le foyer, gardé sur la ligne, prime toujours. Un article déjà ajouté à
-- la main garde le rayon deviné à son ajout.
--
-- NUMÉRO : tranche 0970-0979 (règle du superviseur : au-dessus de 0893, qui redéfinit `cuisiner_rayon` en dernier).
-- DROITS : inchangés (`create or replace` garde ceux de 0372 et 0376 : aucun rôle ne peut les appeler).
-- VERROUS : aucun (lecture seule).
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, même ensemble de rayons.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_rayon` de 0893 et `private.cuisiner_devine_l_article` de 0883.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_rayon(p_name text, p_group text, p_subgroup text) returns text
language sql immutable set search_path = '' as $$
  select case
    when p_name ilike '%surgel%' or p_group = 'glaces et sorbets' then 'frozen'
    when p_name ilike '%appertis%' and p_name not ilike '%rayon frais%' then
      case when p_subgroup = 'fruits' or p_group = 'produits laitiers et assimilés' then 'dry_sweet'
           else 'dry_savory' end
    when p_group is null and p_name ~* '^(farine|fécule|amidon|flocon)' then 'dry_savory'
    when p_group is null and p_name ~* '^(pâte|feuille de brick|khatfa)' then 'chilled'
    when p_subgroup = 'herbes' and p_name ilike '%séch%' then 'dry_savory'
    when p_subgroup in ('fruits', 'légumes', 'pommes de terre et autres tubercules', 'herbes') then 'produce'
    when p_subgroup in ('viandes crues', 'poissons crus', 'mollusques et crustacés crus') then 'butcher_fish'
    when p_subgroup in ('légumineuses', 'fruits à coque et graines oléagineuses') then 'dry_savory'
    when p_group in ('viandes, œufs, poissons et assimilés', 'produits laitiers et assimilés',
                     'entrées et plats composés')
      or p_subgroup in ('beurres', 'margarines') then 'chilled'
    when p_group in ('produits céréaliers', 'aides culinaires et ingrédients divers', 'matières grasses')
      then 'dry_savory'
    when p_group = 'produits sucrés' then 'dry_sweet'
    when p_group = 'eaux et autres boissons' then 'drinks'
    else 'other'
  end
$$;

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
  leading_food as (
    select x.rank, private.cuisiner_rayon(f.name, f.ciqual_group, f.ciqual_subgroup) as aisle,
           public.nom_comparable(f.name) = x.form as exact
      from form x
      join public.food f on public.nom_comparable(f.name) ~>=~ x.form
                        and public.nom_comparable(f.name) ~<~ (x.form || '-')
  ),
  -- CIQUAL écrit l'animal d'abord (« Boeuf, steak haché 5% MG, cru ») : quand ni un article ni un aliment ne
  -- commence par aucune forme du nom, chaque partie après une virgule se lit comme un nom d'aliment, en mots
  -- entiers. Seulement alors : la lecture parcourt tous les aliments.
  inner_food as (
    select x.rank, private.cuisiner_rayon(f.name, f.ciqual_group, f.ciqual_subgroup) as aisle, false as exact
      from form x
      join public.food f on true
     cross join lateral unnest((string_to_array(public.nom_comparable(f.name), ', '))[2:]) as part (said)
     where (part.said = x.form or starts_with(part.said, x.form || ' '))
       and not exists (select from suggested)
       and not exists (select from leading_food)
  ),
  food as (
    select rank, aisle, exact from leading_food
     union all
    select rank, aisle, exact from inner_food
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
