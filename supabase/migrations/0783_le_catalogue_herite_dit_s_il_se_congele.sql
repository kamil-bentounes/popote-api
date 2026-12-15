-- Le catalogue recopié de l'ancienne appli dit s'il se congèle (vu au second passage, P2C-5).
--
-- `recipe.freezable` ne se déduisait qu'à l'ingestion (`seCongele`, worker/src/ingere.ts) : aucune recette recopiée
-- n'y était passée, et le filtre « Se congèle », la raison « Se congèle bien » du menu et le rangement au
-- congélateur ne trouvaient rien. `private.deduit_se_congele` est la même règle, sur le titre et les lignes ;
-- `private.repare_les_recettes_heritees()` l'applique en plus de 0722 aux recettes du catalogue qui n'en disent rien
-- (tests/db/recettes-heritees.test.ts compare les deux règles).
--
-- Retour arrière : rejouer la fonction de 0722 (`create or replace`), puis
-- `drop function private.deduit_se_congele(text, text[]);`. Les « se congèle » écrits restent (irréversible : un nul
-- d'origine ne se distingue plus ; corriger en avant).

set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- `\b` de JavaScript s'écrit `\y` ; seule différence : une lettre accentuée y compte comme une lettre (« ésalade »
-- ne dit pas « salade » ici), ce qu'aucun titre ni aucune ligne ne fait.
create function private.deduit_se_congele(p_title text, p_lines text[])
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
    from (select lower(coalesce(p_title, '') || ' ' || array_to_string(p_lines, ' ')) as t) said
$$;
revoke all on function private.deduit_se_congele(text, text[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/**
 * Répare les recettes héritées ; rend le nombre de lignes changées (0 quand tout est déjà propre).
 *
 * La garde de la classe B (`tg_class_b_guard`, 0502) refuse de réécrire une ligne du catalogue à confiance élevée,
 * et ne cède qu'à la connexion de l'API interne : la réparation la suspend, le temps de sa transaction seulement
 * (l'`alter table` y prend un verrou exclusif, personne d'autre n'écrit sans elle). Les lignes réparées ne sont pas
 * marquées « corrigées par un foyer ».
 */
create or replace function private.repare_les_recettes_heritees()
returns int
language plpgsql
security definer
set search_path = ''
as $$
declare
  -- Un mot suivi de lui-même, sauf ceux qui se doublent pour de vrai.
  c_doubled constant text := '\m(?!(?:agar|si|tap|oui|nous|vous)\M)(\w{2,}) \1\M';
  c_doubled_you constant text := '\m([Vv])ous vous pouvez\M';
  c_lost_comma constant text := '^(\d+) 5 ';
  v_changed int;
  v_total int := 0;
begin
  alter table public.recipe disable trigger class_b_guard;
  alter table public.recipe_step disable trigger class_b_guard;
  alter table public.recipe_ingredient disable trigger class_b_guard;

  update public.recipe_step
     set text = btrim(regexp_replace(
                  replace(replace(replace(text, '&#39;', ''''), '&#x27;', ''''), '&#039;', ''''),
                  '\s*<br\s*/?>\s*', ' ', 'gi'))
   where text ~* '&#(39|x27|039);|<br\s*/?>';
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  update public.recipe_step
     set text = regexp_replace(regexp_replace(text, c_doubled, '\1', 'g'), c_doubled_you, '\1ous pouvez', 'g')
   where text ~ c_doubled or text ~ c_doubled_you;
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  update public.recipe_ingredient
     set raw_text = replace(replace(replace(raw_text, '&#39;', ''''), '&#x27;', ''''), '&#039;', '''')
   where raw_text ~* '&#(39|x27|039);';
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  -- `qty` et `grams_reference` à droite sont ceux d'avant : le poids suit la quantité dans la même proportion.
  update public.recipe_ingredient i
     set raw_text = regexp_replace(i.raw_text, c_lost_comma, '\1,5 '),
         qty = l.written,
         grams_reference = case when i.qty > 0 then i.grams_reference * l.written / i.qty else i.grams_reference end
    from (select id, (regexp_match(raw_text, c_lost_comma))[1]::numeric + 0.5 as written
            from public.recipe_ingredient
           where raw_text ~ c_lost_comma) l
   where i.id = l.id;
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  update public.recipe_ingredient
     set raw_text = regexp_replace(raw_text, '\mgou\. ail\M',
                      case when raw_text ~ '^([2-9]|[1-9]\d+) ' then 'gousses d''ail' else 'gousse d''ail' end, 'i')
   where raw_text ~* '\mgou\. ail\M';
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  update public.recipe_ingredient
     set raw_text = regexp_replace(regexp_replace(
                      raw_text, '^quelque (\w*[^sx[:space:]]) (?=[aeiouyhéèêàâîôû])', 'quelques \1s d'''),
                      '^quelque (\w*[^sx[:space:]]) ', 'quelques \1s de ')
   where raw_text ~ '^quelque \w*[^sx[:space:]] ';
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  update public.recipe_ingredient
     set raw_text = regexp_replace(regexp_replace(
                      regexp_replace(raw_text, '\mc à c\M', 'c. à café', 'gi'), '\mc à s\M', 'c. à soupe', 'gi'),
                      c_doubled, '\1', 'g')
   where raw_text ~* '\mc à [cs]\M' or raw_text ~ c_doubled;
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  with titled as (
    select id, regexp_replace(regexp_replace(regexp_replace(regexp_replace(regexp_replace(regexp_replace(regexp_replace(
             regexp_replace(regexp_replace(regexp_replace(
               case when title ~ '[[:upper:]]' and title !~ '[[:lower:]]'
                    then upper(left(lower(title), 1)) || substr(lower(title), 2)
                    else title end,
               '\m([BbCcSs]?)oe(ufs?|urs?)\M', '\1œ\2', 'g'),
               '\mOe(ufs?|urs?)\M', 'Œ\1', 'g'),
               '\mTiramitsu\M', 'Tiramisu', 'gi'),
               '\m([Bb])uche\M', '\1ûche', 'g'),
               '\m([Pp])oel(ée?s?)\M', '\1oêl\2', 'g'),
               '\m([Gg])ateau', '\1âteau', 'g'),
               '\mmontee\M', 'montée', 'g'),
               '\mquand l'' grand-frère\M', 'quand le grand-frère', 'g'),
               '\(\s+', '(', 'g'),
               '\s+\)', ')', 'g') as written
      from public.recipe
     where owner_household_id is null
  )
  update public.recipe r
     set title = t.written
    from titled t
   where r.id = t.id and r.title is distinct from t.written;
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  -- La règle de l'ingestion ne dit que « oui » ou « non » sûrs : ce qu'elle laisse nul ne s'écrit pas, et ce qui
  -- est déjà dit, par l'ingestion ou un foyer, reste.
  with deduced as (
    select r.id,
           private.deduit_se_congele(r.title, array(select i.raw_text from public.recipe_ingredient i
                                              where i.recipe_id = r.id order by i.ordinal)) as freezable
      from public.recipe r
     where r.owner_household_id is null and r.freezable is null
  )
  update public.recipe r
     set freezable = d.freezable
    from deduced d
   where r.id = d.id and d.freezable is not null;
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  update public.recipe r
     set active_time_min = null, plannable = false
   where not exists (select 1 from public.recipe_step s where s.recipe_id = r.id)
     and (r.plannable or r.active_time_min is not null);
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  update public.recipe set active_time_min = null where active_time_min = 0;
  get diagnostics v_changed = row_count;

  alter table public.recipe enable trigger class_b_guard;
  alter table public.recipe_step enable trigger class_b_guard;
  alter table public.recipe_ingredient enable trigger class_b_guard;
  return v_total + v_changed;
end;
$$;
revoke all on function private.repare_les_recettes_heritees()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

select private.repare_les_recettes_heritees();
