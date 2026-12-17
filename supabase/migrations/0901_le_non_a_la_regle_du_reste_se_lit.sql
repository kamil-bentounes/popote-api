-- ═══════════════════════════════════════════════════════════════════════════
-- 0901 · « SAM A DIT NON » POUR LA RÈGLE DU RESTE (spec Budget § 10, § 12.1 ; défaut verif-monde-budget, « Le reste du mois,
--        proposition refusée »)
--
-- § 10 : la règle du reste « se change dans les réglages du budget […] comme une proposition (§ 12.1) » ; § 12.1 : « "Non" la
-- retire, et celui qui l'a faite le lit dans sa bulle ». 0704 ne lisait que le refus d'une proposition de budget (genres `plan`
-- et `review`) : refusée, une proposition de règle (`leftover_rule`) ne se disait nulle part.
--  - `private.budget_refus_a_lire_parmi(foyer, personne, emplacement, genres)` : le corps de 0704, pour un emplacement de
--    propositions (0166 : `plan` et `review`, ou `leftover` et `leftover_rule`). La dernière répondue ou retirée de
--    l'emplacement est un refus, d'un des genres lus, de la proposition de l'appelant, pas encore lu, et aucune de
--    l'emplacement n'est ouverte. Une nouvelle proposition de l'emplacement, de l'un ou de l'autre, le rend caduc.
--  - `private.budget_refus_a_lire` : le refus d'une proposition de budget, sinon celui d'une règle du reste. La bulle
--    (`proposal_refused`, 0704) et « Compris » (`POST /budget/proposals/{id}/acknowledgements`, qui ne regarde pas le
--    genre) valent pour les deux. Le refus du reste d'un mois ne s'y lit toujours pas : la question revient pour les deux,
--    avec `last_refusal`.
--  - `public.budget_reste_courant` gagne `rule_refusal` (`id`, `rule`) : ce refus, pour la ligne « Le reste du mois » des
--    réglages et pour la phrase de la bulle.
--
-- NUMÉRO : tranche 0900-0909.
-- DROITS : les fonctions neuves à personne ; les autres gardent les leurs (`create or replace`, et 0223 pour la lecture,
--   redite en place).
-- COMPATIBLE avec l'appli en ligne : la bulle peut dire `proposal_refused` pour une proposition de règle, que l'ancienne
--   appli ne retrouve pas dans `last_answered` : elle dit alors seulement « Léa a dit non », avec « Compris » ; la lecture
--   du reste gagne une clé.
-- RETOUR ARRIÈRE : rejouer `private.budget_refus_a_lire` de 0704, ôter `'rule_refusal', private.budget_refus_de_la_regle(v_foyer,
--   v_moi), ` du corps de `public.budget_reste_courant`, puis `drop function private.budget_refus_de_la_regle(uuid, uuid),
--   private.budget_refus_a_lire_parmi(uuid, uuid, text[], text[]);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- 0704, pour un emplacement : `p_emplacement` ordonne et dit ce qui est ouvert, `p_genres` ce qui se lit.
create function private.budget_refus_a_lire_parmi(p_foyer uuid, p_personne uuid, p_emplacement text[], p_genres text[])
returns uuid
language sql stable set search_path = '' as $$
  select d.id
    from (select p.id, p.kind, p.state, p.author_seat_id, p.answer_seen_at
            from public.budget_proposal p
           where p.household_id = p_foyer and p.kind = any (p_emplacement) and p.state <> 'open'
             and exists (select 1 from public.budget_plan b where b.household_id = p_foyer and b.state = 'posed')
             and p.answered_at >= coalesce((select min(s.share_accepted_at) from public.budget_seat s
                                             where s.household_id = p_foyer), '-infinity')
           order by p.answered_at desc, p.created_at desc
           limit 1) as d
   where d.state = 'refused' and d.answer_seen_at is null and d.kind = any (p_genres)
     and d.author_seat_id = private.budget_ma_place(p_foyer, p_personne)
     and not exists (select 1 from public.budget_proposal o
                      where o.household_id = p_foyer and o.kind = any (p_emplacement) and o.state = 'open') $$;

create or replace function private.budget_refus_a_lire(p_foyer uuid, p_personne uuid) returns uuid
language sql stable set search_path = '' as $$
  select coalesce(
    private.budget_refus_a_lire_parmi(p_foyer, p_personne, array['plan', 'review'], array['plan', 'review']),
    private.budget_refus_a_lire_parmi(p_foyer, p_personne, array['leftover', 'leftover_rule'], array['leftover_rule'])) $$;

create function private.budget_refus_de_la_regle(p_foyer uuid, p_personne uuid) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('id', p.id, 'rule', p.changes -> 0 ->> 'after')
    from public.budget_proposal p
   where p.id = private.budget_refus_a_lire_parmi(p_foyer, p_personne, array['leftover', 'leftover_rule'], array['leftover_rule']) $$;

do $migration$
declare
  v_corps text := pg_get_functiondef('public.budget_reste_courant()'::regprocedure);
  v_fait constant text := '''untaken_to_cushion'', (';
  v_ajout constant text := '''rule_refusal'', private.budget_refus_de_la_regle(v_foyer, v_moi),' || chr(10) || '    ';
begin
  if (length(v_corps) - length(replace(v_corps, v_fait, ''))) / length(v_fait) <> 1 then
    raise exception 'budget_reste_courant : la lecture du reste n''a pas été reconnue';
  end if;
  execute replace(v_corps, v_fait, v_ajout || v_fait);
end $migration$;

revoke all on function private.budget_refus_a_lire_parmi(uuid, uuid, text[], text[]), private.budget_refus_de_la_regle(uuid, uuid),
  private.budget_refus_a_lire(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
