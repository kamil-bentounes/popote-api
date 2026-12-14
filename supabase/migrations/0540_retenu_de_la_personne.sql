-- ════════════════════════════════════════════════════════════════════════════════════════════════════════════
-- 0540 · CE QUE POPOTE A RETENU DE LA PERSONNE : SES FAITS, SES HABITUDES, ET « TOUT OUBLIER DE MOI »
--        (plan Foyer et réglages, G9b, migration GM5c ; R5, spec § 7 ; demande de popote-web #456)
--
-- « Ce que j'ai retenu » (0294) gagne trois genres, posés sur son registre :
--   - `household_fact` : les faits de portée `foyer` de l'assistant (`ia_fait`, 0324, sans personne). Tout le foyer
--     les lit et les oublie, un à un : un « tout oublier » effacerait ce que l'autre a dit.
--   - `fact` : les faits de portée `moi` de la personne. Le plan voulait un seul genre `fact` (`materiel` au foyer,
--     le reste à la personne) ; 0324 a laissé la portée libre pour chaque fait : le genre suit donc la portée.
--   - `habit` : les habitudes d'« Aujourd'hui » (`habit`, 0241, avec leurs lignes `habit_item`).
-- `fact` et `habit` sont à la personne (`retenu_genre.portee = 'personne'`) : leurs fonctions ne lisent et
-- n'oublient que ce qui est à `p_person`, que le registre reçoit déjà ; l'autre membre ne les voit jamais. Un genre
-- de la personne se permet toujours « tout oublier » (contrainte) : c'est ce que fait « Tout oublier de moi ».
--
-- `public.retenu_oublie_tout_de_moi(p_id)` oublie d'un coup tous les genres de la personne, dans l'ordre de la page,
-- et n'écrit qu'un oubli (`genre` nul, `payload` : `[{genre, items}]`, un élément par genre non vide). Il se rejoue
-- et s'annule comme un oubli de genre, par `public.retenu_annule_l_oubli`, qui remet alors tout ou rien : un genre
-- qui rend `deja_reappris` ou `source_disparue` défait ce que les genres d'avant avaient remis.
--
-- Une chose revient telle qu'elle était : le fait avec sa version et ses dates ; l'habitude avec sa version (l'écran
-- garde son `If-Match` ; recommencer à 1 rendrait valable une précondition périmée), ses usages et ses lignes, sans
-- le produit retiré entre-temps (comme la suppression du produit l'aurait fait, `set null`). Un fait dont l'aliment
-- de référence a disparu : `source_disparue`. Ce qui a été réappris entre-temps (le même fait, une habitude du même
-- nom, ou la place d'un fait reprise sous le plafond de 60) : `deja_reappris`.
--
-- Les verrous, comme 0294 : le foyer, puis la personne, puis les lignes, triées.
--
-- DROITS : `retenu_oublie_tout_de_moi`, `security definer`, `authenticated` seul ; les fonctions de `private`, à
-- personne ; `retenu_annule_l_oubli` garde les siens, redits ici.
-- COMPATIBLE avec l'appli en ligne : une colonne avec une valeur par défaut constante, un `not null` levé, des
-- fonctions neuves ; `retenu_annule_l_oubli` garde sa signature et ses statuts. L'API d'avant ne rend que les genres
-- qu'elle décrit : elle ignore les trois nouveaux.
-- RETOUR ARRIÈRE (les instantanés en cours partent avec ; rien d'autre n'est perdu) :
--   delete from private.retenu_oubli where genre is null or genre in ('household_fact', 'fact', 'habit');
--   delete from private.retenu_genre where genre in ('household_fact', 'fact', 'habit');
--   rejouer `public.retenu_annule_l_oubli` et `private.declare_un_genre_retenu` de 0294, avec leurs droits, après
--     drop function private.declare_un_genre_retenu(text, boolean, integer, text);
--   drop function public.retenu_oublie_tout_de_moi(uuid), private.retenu_restaure_tout_de_moi(uuid, uuid, jsonb),
--     private.retenu_compte_tout_de_moi(jsonb),
--     private.retenu_lit_les_faits(uuid, uuid, text, integer), private.retenu_oublie_les_faits(uuid, uuid, uuid),
--     private.retenu_restaure_les_faits(uuid, uuid, jsonb),
--     private.retenu_lit_household_fact(uuid, uuid, text, integer),
--     private.retenu_oublie_household_fact(uuid, uuid, uuid), private.retenu_restaure_household_fact(uuid, uuid, jsonb),
--     private.retenu_lit_fact(uuid, uuid, text, integer), private.retenu_oublie_fact(uuid, uuid, uuid),
--     private.retenu_restaure_fact(uuid, uuid, jsonb),
--     private.retenu_lit_habit(uuid, uuid, text, integer), private.retenu_oublie_habit(uuid, uuid, uuid),
--     private.retenu_restaure_habit(uuid, uuid, jsonb);
--   alter table private.retenu_oubli alter column genre set not null;
--   alter table private.retenu_genre drop constraint retenu_genre_personne_tout_oublier, drop column portee;
-- ════════════════════════════════════════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. La portée d'un genre ─────────────────────────────────────────────────────────────────────────────────
alter table private.retenu_genre
  add column portee text not null default 'foyer' check (portee in ('foyer', 'personne')),
  add constraint retenu_genre_personne_tout_oublier check (portee = 'foyer' or can_forget_all);
comment on column private.retenu_genre.portee is
  '`personne` : le genre ne lit et n''oublie que ce qui est à la personne ; « Tout oublier de moi » l''emporte.';

alter table private.retenu_oubli alter column genre drop not null;
comment on column private.retenu_oubli.genre is
  'Null : « Tout oublier de moi » ; `payload` porte alors `[{genre, items}]`, un élément par genre de la personne.';

drop function private.declare_un_genre_retenu(text, boolean, integer);
create function private.declare_un_genre_retenu(
  p_genre text, p_can_forget_all boolean, p_rang integer, p_portee text default 'foyer'
)
returns void
language plpgsql volatile set search_path = '' as $$
declare
  v_signature text;
begin
  if p_genre is null or p_genre !~ '^[a-z][a-z_]{0,39}$' or p_can_forget_all is null or p_rang is null
     or p_portee is null then
    raise exception 'Un genre en minuscules, son « tout oublier », son rang et sa portée sont obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  foreach v_signature in array array[
    pg_catalog.format('private.retenu_lit_%s(uuid, uuid, text, integer)', p_genre),
    pg_catalog.format('private.retenu_oublie_%s(uuid, uuid, uuid)', p_genre),
    pg_catalog.format('private.retenu_restaure_%s(uuid, uuid, jsonb)', p_genre)
  ] loop
    if pg_catalog.to_regprocedure(v_signature) is null then
      raise exception 'Le genre % n''a pas sa fonction %.', p_genre, v_signature using errcode = 'undefined_function';
    end if;
  end loop;
  insert into private.retenu_genre (genre, can_forget_all, rang, portee)
  values (p_genre, p_can_forget_all, p_rang, p_portee)
  on conflict (genre) do update
    set can_forget_all = excluded.can_forget_all, rang = excluded.rang, portee = excluded.portee;
end $$;

-- ── 2. Les faits de l'assistant : ceux du foyer (`p_person` nul) ou ceux de la personne ──────────────────────
create function private.retenu_lit_les_faits(p_household uuid, p_person uuid, p_after text, p_limit integer)
returns table (id uuid, sort_key text, item jsonb)
language sql stable set search_path = '' as $$
  select l.id, l.sort_key, l.item
  from (
    select f.id,
           f.categorie || '/' || pg_catalog.left(pg_catalog.lower(coalesce(d.name, f.valeur)), 120) || '/'
             || f.id::text as sort_key,
           pg_catalog.jsonb_build_object(
             'category', f.categorie, 'food_id', f.food_id, 'food_name', d.name, 'value', f.valeur,
             'version', f.version, 'review_at', f.revoir_le) as item
    from public.ia_fait f
    left join public.food d on d.id = f.food_id
    where f.household_id = p_household and f.person_id is not distinct from p_person
  ) l
  where p_after is null or l.sort_key > p_after
  order by l.sort_key
  limit p_limit
$$;

create function private.retenu_oublie_les_faits(p_household uuid, p_person uuid, p_item uuid)
returns jsonb
language sql volatile set search_path = '' as $$
  with cibles as (
    select f.id from public.ia_fait f
    where f.household_id = p_household and f.person_id is not distinct from p_person
      and (p_item is null or f.id = p_item)
    order by f.id
    for update
  ), oublies as (
    delete from public.ia_fait f using cibles c where f.id = c.id returning f.*
  )
  select pg_catalog.jsonb_agg(pg_catalog.to_jsonb(o) order by o.id) from oublies o
$$;

create function private.retenu_restaure_les_faits(p_household uuid, p_person uuid, p_payload jsonb)
returns text
language plpgsql volatile set search_path = '' as $$
begin
  if exists (select from pg_catalog.jsonb_populate_recordset(null::public.ia_fait, p_payload) r
              where r.food_id is not null and not exists (select from public.food d where d.id = r.food_id)) then
    return 'source_disparue';
  end if;
  begin
    insert into public.ia_fait (id, household_id, person_id, portee, categorie, food_id, valeur, version, revoir_le,
                                cree_le, modifie_le)
    select r.id, p_household, p_person, r.portee, r.categorie, r.food_id, r.valeur, r.version, r.revoir_le,
           r.cree_le, r.modifie_le
    from pg_catalog.jsonb_populate_recordset(null::public.ia_fait, p_payload) r;
  exception
    when unique_violation then
      return 'deja_reappris';
    -- L'aliment retiré entre le contrôle ci-dessus et l'écriture.
    when foreign_key_violation then
      return 'source_disparue';
    -- Le plafond de 60 faits (0324) : d'autres faits ont pris la place pendant les 10 s.
    when invalid_parameter_value then
      if sqlerrm <> 'ia_fait_plafond' then
        raise;
      end if;
      return 'deja_reappris';
  end;
  return 'ok';
end $$;

create function private.retenu_lit_household_fact(p_person uuid, p_household uuid, p_after text, p_limit integer)
returns table (id uuid, sort_key text, item jsonb)
language sql stable set search_path = '' as $$
  select * from private.retenu_lit_les_faits(p_household, null, p_after, p_limit)
$$;

create function private.retenu_oublie_household_fact(p_person uuid, p_household uuid, p_item uuid)
returns jsonb
language sql volatile set search_path = '' as $$
  select private.retenu_oublie_les_faits(p_household, null, p_item)
$$;

create function private.retenu_restaure_household_fact(p_person uuid, p_household uuid, p_payload jsonb)
returns text
language sql volatile set search_path = '' as $$
  select private.retenu_restaure_les_faits(p_household, null, p_payload)
$$;

create function private.retenu_lit_fact(p_person uuid, p_household uuid, p_after text, p_limit integer)
returns table (id uuid, sort_key text, item jsonb)
language sql stable set search_path = '' as $$
  select * from private.retenu_lit_les_faits(p_household, p_person, p_after, p_limit)
$$;

create function private.retenu_oublie_fact(p_person uuid, p_household uuid, p_item uuid)
returns jsonb
language sql volatile set search_path = '' as $$
  select private.retenu_oublie_les_faits(p_household, p_person, p_item)
$$;

create function private.retenu_restaure_fact(p_person uuid, p_household uuid, p_payload jsonb)
returns text
language sql volatile set search_path = '' as $$
  select private.retenu_restaure_les_faits(p_household, p_person, p_payload)
$$;

-- ── 3. Les habitudes (`habit`) ──────────────────────────────────────────────────────────────────────────────
create function private.retenu_lit_habit(p_person uuid, p_household uuid, p_after text, p_limit integer)
returns table (id uuid, sort_key text, item jsonb)
language sql stable set search_path = '' as $$
  select l.id, l.sort_key, l.item
  from (
    select h.id,
           public.nom_comparable(h.name) || '/' || h.id::text as sort_key,
           pg_catalog.jsonb_build_object(
             'name', h.name, 'version', h.version,
             'foods', coalesce((select pg_catalog.jsonb_agg(i.name order by i.position)
                                from public.habit_item i where i.habit_id = h.id), '[]'::jsonb)) as item
    from public.habit h
    where h.person_id = p_person and h.household_id = p_household
  ) l
  where p_after is null or l.sort_key > p_after
  order by l.sort_key
  limit p_limit
$$;

-- Les lignes se lisent dans l'instantané d'avant la suppression, qui les emporte (cascade).
create function private.retenu_oublie_habit(p_person uuid, p_household uuid, p_item uuid)
returns jsonb
language sql volatile set search_path = '' as $$
  with cibles as (
    select h.id from public.habit h
    where h.person_id = p_person and h.household_id = p_household and (p_item is null or h.id = p_item)
    order by h.id
    for update
  ), lignes as (
    select i.habit_id, pg_catalog.jsonb_agg(pg_catalog.to_jsonb(i) order by i.position) as items
    from public.habit_item i
    join cibles c on c.id = i.habit_id
    group by i.habit_id
  ), oubliees as (
    delete from public.habit h using cibles c where h.id = c.id returning h.*
  )
  select pg_catalog.jsonb_agg(
           pg_catalog.jsonb_build_object('habit', pg_catalog.to_jsonb(o), 'items', coalesce(l.items, '[]'::jsonb))
           order by o.id)
  from oubliees o
  left join lignes l on l.habit_id = o.id
$$;

create function private.retenu_restaure_habit(p_person uuid, p_household uuid, p_payload jsonb)
returns text
language plpgsql volatile set search_path = '' as $$
declare
  v_element jsonb;
  v_habit public.habit;
begin
  begin
    for v_element in select e.value from pg_catalog.jsonb_array_elements(p_payload) e loop
      v_habit := pg_catalog.jsonb_populate_record(null::public.habit, v_element -> 'habit');
      insert into public.habit (id, household_id, person_id, name, times_used, last_used_at, created_at)
      values (v_habit.id, p_household, p_person, v_habit.name, v_habit.times_used, v_habit.last_used_at,
              v_habit.created_at);
      -- Le déclencheur de 0304 pose 1 à l'insertion et ne monte la version que d'un pas par écriture.
      for v_pas in 2 .. v_habit.version loop
        update public.habit h set version = h.version + 1 where h.id = v_habit.id;
      end loop;
      -- Le produit est gardé (`for key share`) jusqu'à la copie ; retiré entre-temps, la ligne revient sans lui.
      insert into public.habit_item (habit_id, position, food_id, name, mode, unit_label, unit_g, usual_quantity)
      select v_habit.id, i.position,
             (select a.id from public.aliment a where a.id = i.food_id for key share),
             i.name, i.mode, i.unit_label, i.unit_g, i.usual_quantity
      from pg_catalog.jsonb_populate_recordset(null::public.habit_item, v_element -> 'items') i;
    end loop;
  exception when unique_violation then
    -- Le même identifiant, ou une habitude du même nom (`habit_nom_unique`) : le sous-bloc défait tout.
    return 'deja_reappris';
  end;
  return 'ok';
end $$;

-- ── 4. Les genres déclarés ──────────────────────────────────────────────────────────────────────────────────
select private.declare_un_genre_retenu('household_fact', false, 70, 'foyer');
select private.declare_un_genre_retenu('fact', true, 110, 'personne');
select private.declare_un_genre_retenu('habit', true, 120, 'personne');

-- ── 5. Tout oublier de moi ──────────────────────────────────────────────────────────────────────────────────
create function private.retenu_compte_tout_de_moi(p_payload jsonb)
returns integer
language sql immutable set search_path = '' as $$
  select coalesce(pg_catalog.sum(pg_catalog.jsonb_array_length(e.value -> 'items')), 0)::integer
  from pg_catalog.jsonb_array_elements(p_payload) e
$$;

-- Tout ou rien : le premier genre qui ne rend pas `ok` défait les genres remis avant lui.
create function private.retenu_restaure_tout_de_moi(p_person uuid, p_household uuid, p_payload jsonb)
returns text
language plpgsql volatile set search_path = '' as $$
declare
  v_genre jsonb;
  v_etat text := 'ok';
begin
  begin
    for v_genre in select e.value from pg_catalog.jsonb_array_elements(p_payload) e loop
      execute pg_catalog.format('select private.%I($1, $2, $3)', 'retenu_restaure_' || (v_genre ->> 'genre'))
        into v_etat using p_person, p_household, v_genre -> 'items';
      if v_etat <> 'ok' then
        raise exception using errcode = 'PR540', message = 'retenu_restauration_partielle';
      end if;
    end loop;
  exception when sqlstate 'PR540' then
    -- Une variable PL/pgSQL survit au retour arrière du sous-bloc : `v_etat` garde le refus.
    null;
  end;
  return v_etat;
end $$;

-- `etat` : `ok` (avec le nombre de choses oubliées et la fin de la fenêtre d'annulation), `aucun_foyer` ou
-- `identifiant_pris` (l'identifiant d'un autre oubli, d'un genre ou d'une autre personne).
create function public.retenu_oublie_tout_de_moi(p_id uuid)
returns table (etat text, count integer, undo_until timestamptz)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
  v_household uuid;
  v_prior private.retenu_oubli;
  v_genre text;
  v_items jsonb;
  v_payload jsonb := '[]'::jsonb;
  v_created timestamptz;
begin
  if p_id is null then
    raise exception 'L''identifiant de l''oubli est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  v_household := private.verrouille_mon_foyer();
  if v_household is null then
    return query select 'aucun_foyer'::text, null::integer, null::timestamptz;
    return;
  end if;
  perform private.verrouille_la_personne(v_person);
  perform private.purge_les_oublis_de(v_person);

  select * into v_prior from private.retenu_oubli o where o.id = p_id;
  if v_prior.id is not null then
    if v_prior.person_id = v_person and v_prior.household_id = v_household and v_prior.genre is null then
      return query select 'ok'::text, private.retenu_compte_tout_de_moi(v_prior.payload),
                          v_prior.created_at + interval '10 seconds';
    else
      return query select 'identifiant_pris'::text, null::integer, null::timestamptz;
    end if;
    return;
  end if;

  for v_genre in select g.genre from private.retenu_genre g where g.portee = 'personne' order by g.rang loop
    execute pg_catalog.format('select private.%I($1, $2, null)', 'retenu_oublie_' || v_genre)
      into v_items using v_person, v_household;
    if v_items is not null then
      v_payload := v_payload || pg_catalog.jsonb_build_array(
        pg_catalog.jsonb_build_object('genre', v_genre, 'items', v_items));
    end if;
  end loop;
  insert into private.retenu_oubli (id, person_id, household_id, genre, item_id, payload, created_at)
  values (p_id, v_person, v_household, null, null, v_payload, public.maintenant())
  returning created_at into v_created;
  return query select 'ok'::text, private.retenu_compte_tout_de_moi(v_payload), v_created + interval '10 seconds';
end $$;

-- La définition de 0294, qui remet aussi « Tout oublier de moi » (`genre` nul).
create or replace function public.retenu_annule_l_oubli(p_id uuid)
returns text
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
  v_household uuid;
  v_oubli private.retenu_oubli;
  v_etat text;
begin
  if p_id is null then
    raise exception 'L''identifiant de l''oubli est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  v_household := private.verrouille_mon_foyer();
  if v_household is null then
    return 'aucun_foyer';
  end if;
  perform private.verrouille_la_personne(v_person);

  select * into v_oubli from private.retenu_oubli o
  where o.id = p_id and o.person_id = v_person and o.household_id = v_household
  for update;
  v_etat := case
    when v_oubli.id is null then 'oubli_introuvable'
    when v_oubli.undone_at is not null then 'ok'
    when public.maintenant() > v_oubli.created_at + interval '10 seconds' then 'annulation_expiree'
  end;
  if v_etat is null then
    if v_oubli.genre is null then
      v_etat := private.retenu_restaure_tout_de_moi(v_person, v_household, v_oubli.payload);
    else
      execute pg_catalog.format('select private.%I($1, $2, $3)', 'retenu_restaure_' || v_oubli.genre)
        into v_etat using v_person, v_household, v_oubli.payload;
    end if;
    if v_etat = 'ok' then
      update private.retenu_oubli o set undone_at = public.maintenant() where o.id = p_id;
    end if;
  end if;
  perform private.purge_les_oublis_de(v_person);
  return v_etat;
end $$;

-- ── 6. Les droits ───────────────────────────────────────────────────────────────────────────────────────────
revoke all on function private.declare_un_genre_retenu(text, boolean, integer, text),
  private.retenu_lit_les_faits(uuid, uuid, text, integer), private.retenu_oublie_les_faits(uuid, uuid, uuid),
  private.retenu_restaure_les_faits(uuid, uuid, jsonb),
  private.retenu_lit_household_fact(uuid, uuid, text, integer),
  private.retenu_oublie_household_fact(uuid, uuid, uuid), private.retenu_restaure_household_fact(uuid, uuid, jsonb),
  private.retenu_lit_fact(uuid, uuid, text, integer), private.retenu_oublie_fact(uuid, uuid, uuid),
  private.retenu_restaure_fact(uuid, uuid, jsonb),
  private.retenu_lit_habit(uuid, uuid, text, integer), private.retenu_oublie_habit(uuid, uuid, uuid),
  private.retenu_restaure_habit(uuid, uuid, jsonb),
  private.retenu_compte_tout_de_moi(jsonb), private.retenu_restaure_tout_de_moi(uuid, uuid, jsonb),
  public.retenu_oublie_tout_de_moi(uuid), public.retenu_annule_l_oubli(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.retenu_oublie_tout_de_moi(uuid), public.retenu_annule_l_oubli(uuid)
  to authenticated;
