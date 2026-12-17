-- ═══════════════════════════════════════════════════════════════════════════
-- 0863 · ANNULER UNE SAISIE NE REND À SA CASE QU'UNE PART RESTÉE OÙ ELLE ÉTAIT
-- (D20, D21 ; verif-monde-semaine : Léa note une quiche du frigo à la place de sa soupe prévue mercredi soir, met la
-- soupe « Au congélateur », puis retire la quiche du détail du jour : la soupe, congelée, revient en douce sur le soir)
--
-- `public.annule_une_saisie` (que `retire_une_ligne` appelle quand on retire la part d'un repas) rendait à la case la
-- part prévue d'avant dès qu'elle était encore bonne (`au_frais` ou `decongelee`) et libre. Son devenir a pu la
-- déplacer depuis : « Au congélateur » à la saisie ou en réponse à la question (0288), « Congeler » au frigo. Une part
-- congelée depuis ne se mange pas ce soir-là : elle reste libre où elle est, et le repas redevient prévu sans plat
-- (`restored_planned: false`).
--
--  1. La saisie garde où était la part prévue qu'elle a quittée (`meal_entry.prev_portion_location`). Un déclencheur
--     la lit quand `prev_portion_id` est posé, avant que son devenir ne la déplace, quel que soit l'écrivain
--     (`private.ecrit_un_repas`, le « Rien » de `public.rattrape_un_repas`) ; la garde la fige avec la saisie finale.
--  2. `public.annule_une_saisie` ne rend la part que si elle est toujours à cet endroit. Manger la part prévue ne la
--     déplace pas (le déclencheur de la case ne change que son état) : « Mangé » s'annule comme avant. Une saisie
--     écrite avant 0863 n'a pas d'endroit noté : sa part revient comme avant.
--
-- Chaque fonction est reprise de sa définition en place, ses passages remplacés, chacun reconnu une fois (0709) : les
-- passages ne recoupent ceux d'aucune migration plus haute (0880, 0953, 0989), le schéma est le même dans les deux
-- ordres.
-- DROITS : ceux des fonctions redéfinies sont redits ; le déclencheur n'en a aucun.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes statuts, mêmes champs de réponse.
-- RETOUR ARRIÈRE : remettre les passages d'avant (inverser les remplacements ci-dessous) ;
--   drop trigger meal_entry_lieu_de_la_part_prevue on public.meal_entry;
--   drop function private.tg_meal_entry_lieu_de_la_part_prevue();
--   alter table public.meal_entry drop column prev_portion_location;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.meal_entry add column prev_portion_location text
  check (prev_portion_location in ('frigo', 'congelateur'));
comment on column public.meal_entry.prev_portion_location is
  'Où était la part prévue (prev_portion_id) quand la saisie l''a quittée : l''annulation ne la rend à sa case que si '
  'elle y est toujours (0863). Nul pour une saisie d''avant 0863.';

-- ── 1. L'endroit de la part prévue, lu à la saisie ─────────────────────────
create function private.tg_meal_entry_lieu_de_la_part_prevue()
returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.prev_portion_id is not null
     and (tg_op = 'INSERT' or new.prev_portion_id is distinct from old.prev_portion_id) then
    select p.location into new.prev_portion_location from public.portion p where p.id = new.prev_portion_id;
  end if;
  return new;
end $$;
revoke all on function private.tg_meal_entry_lieu_de_la_part_prevue()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create trigger meal_entry_lieu_de_la_part_prevue
  before insert or update of prev_portion_id on public.meal_entry
  for each row execute function private.tg_meal_entry_lieu_de_la_part_prevue();

-- ── 2. La garde le fige, l'annulation le relit ─────────────────────────────
do $migration$
declare
  -- Chaque ligne : la fonction, le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    -- private.garde_la_saisie
    ['private.garde_la_saisie()',
     $a$       or (new.kind, new.slot_created, new.prev_state, new.habit_id, new.tombstone)
          is distinct from (old.kind, old.slot_created, old.prev_state, old.habit_id, old.tombstone) then
$a$,
     $r$       or (new.kind, new.slot_created, new.prev_state, new.prev_portion_location, new.habit_id, new.tombstone)
          is distinct from (old.kind, old.slot_created, old.prev_state, old.prev_portion_location, old.habit_id,
                            old.tombstone) then
$r$],
    -- public.annule_une_saisie : le « Rien » annulé
    ['public.annule_une_saisie(uuid, integer, date, text)',
     $a$        if v_slot.state = 'saute' and v_slot.portion_id is null then
          v_restored := exists (select 1 from public.portion p
                                 where p.id = v_entry.prev_portion_id and p.state in ('au_frais', 'decongelee')
$a$,
     $r$        if v_slot.state = 'saute' and v_slot.portion_id is null then
          v_restored := exists (select 1 from public.portion p
                                 where p.id = v_entry.prev_portion_id and p.state in ('au_frais', 'decongelee')
                                   and p.location = coalesce(v_entry.prev_portion_location, p.location)
$r$],
    -- public.annule_une_saisie : le repas annulé
    ['public.annule_une_saisie(uuid, integer, date, text)',
     $a$        perform private.rend_le_repas_mange(v_slot.id);
        v_restored := exists (select 1 from public.portion p
                               where p.id = v_entry.prev_portion_id and p.state in ('au_frais', 'decongelee')
$a$,
     $r$        perform private.rend_le_repas_mange(v_slot.id);
        -- Déplacée depuis la saisie (congelée par son devenir), la part reste libre où elle est.
        v_restored := exists (select 1 from public.portion p
                               where p.id = v_entry.prev_portion_id and p.state in ('au_frais', 'decongelee')
                                 and p.location = coalesce(v_entry.prev_portion_location, p.location)
$r$]
  ];
  v_fonction text;
  v_corps text;
  v_avant text;
begin
  foreach v_fonction in array array['private.garde_la_saisie()',
                                    'public.annule_une_saisie(uuid, integer, date, text)'] loop
    v_corps := pg_get_functiondef(v_fonction::regprocedure);
    for i in 1 .. array_length(v_remplacements, 1) loop
      continue when v_remplacements[i][1] <> v_fonction;
      v_avant := v_remplacements[i][2];
      if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
        raise exception '% : le passage % n''a pas été reconnu', v_fonction, i;
      end if;
      v_corps := replace(v_corps, v_avant, v_remplacements[i][3]);
    end loop;
    execute v_corps;
  end loop;
end $migration$;

revoke all on function private.garde_la_saisie()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.annule_une_saisie(uuid, int, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.annule_une_saisie(uuid, int, date, text) to authenticated;
