-- ════════════════════════════════════════════════════════════════════════════════════════════════════════════
-- 0304 · CORRIGER ET SUPPRIMER UNE HABITUDE (plan Foyer et réglages, G10b, migration GM5b ; amendement A-A4)
--
-- « Ce que Popote a retenu » montre les habitudes de la personne : elle les corrige (nom, lignes) et les supprime.
-- `habit.version` porte la précondition (`If-Match`). Le déclencheur générique de 0293 la monte d'un pas, et ne la
-- suit jamais : il ne se déclenche que si l'écriture nomme `name` ou `version`. Un repas qui reprend l'habitude
-- (`note_un_repas`, 0241) n'écrit que `times_used` et `last_used_at` : il ne change pas sa version, sinon chaque
-- correction après un repas noté serait refusée. Les lignes sont dans `habit_item` : la correction monte la version
-- elle-même quand elles changent.
--
-- `public.corrige_une_habitude` : un nom ou des lignes nuls ne changent pas ; des lignes envoyées remplacent toutes
-- celles d'avant, jugées comme à l'enregistrement (`private.juge_les_lignes_d_une_habitude`, que
-- `enregistre_une_habitude` appelle désormais aussi) et recopiées de l'aliment tel qu'il est. Ce qui ne change rien
-- garde la version. Un nom pris par une autre de mes habitudes : `habitude_existe` avec elle ; l'index unique fait
-- attendre la correction derrière un enregistrement en cours du même nom, puis la refuse de même.
-- `public.supprime_une_habitude` : ses lignes partent avec elle (cascade). Les saisies qui l'ont reprise gardent son
-- identifiant (`meal_entry.habit_id`, sans clé étrangère, 0241), qui ne désigne plus rien : une saisie rejouée sous
-- son identifiant après la suppression est refusée (`donnees_invalides`) au lieu d'être rejouée.
-- Les deux fonctions sont à la personne : l'habitude d'une autre (du foyer ou non) est introuvable, comme une
-- inconnue. Verrous : la personne (`private.verrouille_la_personne`), puis l'habitude, puis les aliments (partagés),
-- puis les lignes. Les statuts suivent l'ordre des réponses : la ressource (`habitude_introuvable`), la précondition
-- (`version_perimee`, avec la version courante), puis le contenu. Rien n'est écrit avant le dernier contrôle.
--
-- DROITS : les deux fonctions publiques, `authenticated` seul ; la fonction de `private`, à personne ;
-- `enregistre_une_habitude` garde les siens, redits ici.
-- COMPATIBLE avec l'appli en ligne : une colonne avec une valeur par défaut constante (pas de réécriture), deux
-- fonctions neuves ; `enregistre_une_habitude` garde sa signature, ses statuts et son comportement.
-- RETOUR ARRIÈRE :
--   rejouer la définition de `public.enregistre_une_habitude` de 0241, avec ses droits ;
--   drop function public.corrige_une_habitude(uuid, integer, text, uuid[], numeric[]),
--     public.supprime_une_habitude(uuid, integer), private.juge_les_lignes_d_une_habitude(uuid, uuid[], numeric[]);
--   drop trigger habit_version on public.habit;
--   alter table public.habit drop column version;
-- Les habitudes supprimées entre-temps ne reviennent pas.
-- ════════════════════════════════════════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. La version ───────────────────────────────────────────────────────────────────────────────────────────
alter table public.habit add column version integer not null default 1;
create trigger habit_version before insert or update of name, version on public.habit
  for each row execute function private.tg_monte_la_version('1');

-- ── 2. Juger des lignes ─────────────────────────────────────────────────────────────────────────────────────
-- Les aliments sont de mon foyer, gardés (`for key share`) jusqu'à leur copie ; la première ligne fautive est
-- désignée par son rang ; le total habituel tient en 10 000 kcal, arrondi par ligne comme la journée l'additionne.
-- Rend `{status: ok, lines}` (chaque ligne : son rang, l'aliment, la quantité et l'instantané à copier) ou le refus.
create function private.juge_les_lignes_d_une_habitude(p_household uuid, p_food_ids uuid[], p_quantities numeric[])
returns jsonb
language plpgsql volatile set search_path = '' as $$
declare
  v_lines jsonb;
  v_fault jsonb;
begin
  if array_ndims(p_food_ids) is distinct from 1 or array_ndims(p_quantities) is distinct from 1
     or cardinality(p_food_ids) not between 1 and 6 or cardinality(p_quantities) <> cardinality(p_food_ids)
     or array_position(p_food_ids, null) is not null or array_position(p_quantities, null) is not null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;

  -- Gardés jusqu'à leur copie : un aliment retiré entre la lecture et l'écriture casserait la clé étrangère.
  perform 1 from public.aliment a
    where a.household_id = p_household and a.id = any(p_food_ids)
    order by a.id
      for key share;

  select jsonb_agg(jsonb_build_object(
           'index', l.n - 1, 'food_id', l.food_id, 'quantity', l.quantity, 'known', a.id is not null,
           'name', btrim(a.label), 'mode', m.mode, 'unit_label', a.unite, 'unit_g', a.unite_g,
           'grams', case m.mode when 'gram' then l.quantity else l.quantity * a.unite_g end,
           'kcal', round(a.kcal_100g * case m.mode when 'gram' then l.quantity else l.quantity * a.unite_g end / 100))
         order by l.n)
    into v_lines
    from unnest(p_food_ids, p_quantities) with ordinality as l (food_id, quantity, n)
    left join public.aliment a on a.id = l.food_id and a.household_id = p_household
    cross join lateral (select case when lower(btrim(a.unite)) = 'g' then 'gram' else 'unit' end as mode) m;

  select jsonb_build_object(
           'status', case when not (x ->> 'known')::boolean then 'aliment_inconnu' else 'quantite_hors_domaine' end,
           'index', (x ->> 'index')::int)
    into v_fault
    from jsonb_array_elements(v_lines) x
   where not (x ->> 'known')::boolean
      or not case x ->> 'mode'
               when 'gram' then (x ->> 'quantity')::numeric between 5 and 200 and (x ->> 'quantity')::numeric % 5 = 0
               else (x ->> 'quantity')::numeric between 1 and 20 and (x ->> 'quantity')::numeric % 1 = 0
                    and (x ->> 'grams')::numeric <= 5000
             end
   order by (x ->> 'index')::int
   limit 1;
  if v_fault is not null then
    return v_fault;
  end if;
  if (select sum((x ->> 'kcal')::numeric) from jsonb_array_elements(v_lines) x) > 10000 then
    return jsonb_build_object('status', 'energie_hors_domaine');
  end if;
  return jsonb_build_object('status', 'ok', 'lines', v_lines);
end $$;

-- ── 3. Enregistrer une habitude : la définition de 0241, ses lignes jugées par la fonction commune ──────────
create or replace function public.enregistre_une_habitude(p_id uuid, p_name text, p_food_ids uuid[], p_quantities numeric[])
 returns jsonb
 language plpgsql
 volatile
 security definer
 set search_path = public, pg_temp
as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_name constant text := btrim(p_name);
  v_judged jsonb;
  v_lines jsonb;
  v_habit public.habit;
  v_created boolean;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or v_name is null or char_length(v_name) not between 1 and 80 or v_name ~ '[[:cntrl:]]'
     or public.nom_comparable(v_name) = '' then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  v_judged := private.juge_les_lignes_d_une_habitude(v_household, p_food_ids, p_quantities);
  if v_judged ->> 'status' <> 'ok' then
    return v_judged;
  end if;
  v_lines := v_judged -> 'lines';

  insert into public.habit (id, household_id, person_id, name, created_at)
  values (p_id, v_household, v_person, v_name, public.maintenant())
  on conflict do nothing
  returning * into v_habit;
  v_created := v_habit.id is not null;

  if v_created then
    insert into public.habit_item (habit_id, position, food_id, name, mode, unit_label, unit_g, usual_quantity)
    select p_id, (x ->> 'index')::smallint, (x ->> 'food_id')::uuid, x ->> 'name', x ->> 'mode', x ->> 'unit_label',
           (x ->> 'unit_g')::numeric, (x ->> 'quantity')::numeric
      from jsonb_array_elements(v_lines) x;
  else
    select * into v_habit from public.habit h where h.id = p_id;
    if not found then
      select * into v_habit from public.habit h
       where h.person_id = v_person and public.nom_comparable(h.name) = public.nom_comparable(v_name);
      if not found then
        -- L'habitude qui a fait buter l'`insert` a disparu depuis : la requête se rejoue.
        raise exception 'habitude disparue pendant l''enregistrement' using errcode = '40001';
      end if;
    elsif v_habit.person_id <> v_person then
      return jsonb_build_object('status', 'identifiant_deja_utilise');
    end if;

    -- `jsonb` compare les nombres par leur valeur : 40 et 40.0 sont la même quantité.
    if (public.nom_comparable(v_habit.name),
        (select jsonb_agg(jsonb_build_array(i.food_id, i.usual_quantity) order by i.position)
           from public.habit_item i where i.habit_id = v_habit.id))
       is distinct from
       (public.nom_comparable(v_name),
        (select jsonb_agg(jsonb_build_array(x -> 'food_id', x -> 'quantity') order by (x ->> 'index')::int)
           from jsonb_array_elements(v_lines) x)) then
      if v_habit.id = p_id then
        return jsonb_build_object('status', 'identifiant_deja_utilise');
      end if;
      return jsonb_build_object('status', 'habitude_existe', 'habit_id', v_habit.id);
    end if;
  end if;

  return jsonb_build_object('status', 'ok', 'created', v_created, 'habit_id', v_habit.id);
end;
$$;

-- ── 4. Corriger une habitude ────────────────────────────────────────────────────────────────────────────────
create function public.corrige_une_habitude(
  p_id uuid, p_version integer, p_name text, p_food_ids uuid[], p_quantities numeric[]
) returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_name constant text := btrim(p_name);
  v_habit public.habit;
  v_judged jsonb;
  v_lines jsonb;
  v_taken uuid;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or p_version is null or (p_food_ids is null) <> (p_quantities is null)
     or (p_name is not null and (char_length(v_name) not between 1 and 80 or v_name ~ '[[:cntrl:]]'
                                 or public.nom_comparable(v_name) = '')) then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;

  perform private.verrouille_la_personne(v_person);
  select * into v_habit from public.habit h where h.id = p_id and h.person_id = v_person for update;
  if not found then
    return jsonb_build_object('status', 'habitude_introuvable');
  end if;
  if v_habit.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_habit.version);
  end if;
  if p_food_ids is not null then
    v_judged := private.juge_les_lignes_d_une_habitude(v_household, p_food_ids, p_quantities);
    if v_judged ->> 'status' <> 'ok' then
      return v_judged;
    end if;
    v_lines := v_judged -> 'lines';
  end if;

  -- Rien ne change : ni le nom tel qu'il s'écrit, ni aucun instantané de ligne. La version reste.
  if coalesce(v_name, v_habit.name) = v_habit.name
     and (v_lines is null
          or (select jsonb_agg(jsonb_build_array(i.food_id, i.name, i.mode, i.unit_label, i.unit_g, i.usual_quantity)
                               order by i.position)
                from public.habit_item i where i.habit_id = p_id)
             = (select jsonb_agg(jsonb_build_array(x -> 'food_id', x -> 'name', x -> 'mode', x -> 'unit_label',
                                                   x -> 'unit_g', x -> 'quantity')
                                 order by (x ->> 'index')::int)
                  from jsonb_array_elements(v_lines) x)) then
    return jsonb_build_object('status', 'ok', 'version', v_habit.version);
  end if;

  begin
    update public.habit h set name = coalesce(v_name, h.name), version = h.version + 1
     where h.id = p_id
    returning h.version into v_habit.version;
  exception when unique_violation then
    -- Validée avant que l'index ne refuse : la relecture (un instantané neuf) la voit.
    select h.id into v_taken from public.habit h
     where h.person_id = v_person and public.nom_comparable(h.name) = public.nom_comparable(v_name);
    if not found then
      raise exception 'habitude disparue pendant la correction' using errcode = '40001';
    end if;
    return jsonb_build_object('status', 'habitude_existe', 'habit_id', v_taken);
  end;

  if v_lines is not null then
    delete from public.habit_item i where i.habit_id = p_id;
    insert into public.habit_item (habit_id, position, food_id, name, mode, unit_label, unit_g, usual_quantity)
    select p_id, (x ->> 'index')::smallint, (x ->> 'food_id')::uuid, x ->> 'name', x ->> 'mode', x ->> 'unit_label',
           (x ->> 'unit_g')::numeric, (x ->> 'quantity')::numeric
      from jsonb_array_elements(v_lines) x;
  end if;
  return jsonb_build_object('status', 'ok', 'version', v_habit.version);
end $$;

-- ── 5. Supprimer une habitude ───────────────────────────────────────────────────────────────────────────────
create function public.supprime_une_habitude(p_id uuid, p_version integer)
returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_version integer;
begin
  if v_person is null or public.current_household() is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or p_version is null then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;

  perform private.verrouille_la_personne(v_person);
  select h.version into v_version from public.habit h where h.id = p_id and h.person_id = v_person for update;
  if not found then
    return jsonb_build_object('status', 'habitude_introuvable');
  end if;
  if v_version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_version);
  end if;
  delete from public.habit h where h.id = p_id;
  return jsonb_build_object('status', 'ok');
end $$;

-- ── 6. Les droits ───────────────────────────────────────────────────────────────────────────────────────────
revoke all on function private.juge_les_lignes_d_une_habitude(uuid, uuid[], numeric[]),
  public.enregistre_une_habitude(uuid, text, uuid[], numeric[]),
  public.corrige_une_habitude(uuid, integer, text, uuid[], numeric[]), public.supprime_une_habitude(uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.enregistre_une_habitude(uuid, text, uuid[], numeric[]),
  public.corrige_une_habitude(uuid, integer, text, uuid[], numeric[]), public.supprime_une_habitude(uuid, integer)
  to authenticated;
