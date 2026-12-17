-- ═══════════════════════════════════════════════════════════════════════════
-- 1173 · LE RESTE NON REPRIS EST AU COUSSIN DÈS L'OUVERTURE DU POINT, ET SANS L'ACCORD LE COUSSIN COUVRE LE MANQUE
--        (spec Budget § 10, « Le reprendre » et « Il a manqué de l'argent » ; vérification du monde Budget, tour 5)
--
-- Janvier « Le reprendre » 1 536 € accepté, jamais repris ; février finit avec 401,51 € de manque :
--   * le point de février disait « Dans le coussin : 2,06 € » et n'offrait que « Verser plus » : les parts non reprises
--     n'entraient au coussin qu'à la validation (`private.budget_ouvre_le_reste`, 0223). Le point les compte désormais
--     dès son ouverture (`cushion`), les retire du « mis de côté » et dit combien (`untaken_to_cushion`) ; la
--     validation les verse au coussin avant d'y prendre le manque, que la garde du coussin refuserait sinon ;
--   * « Verser plus » refusé après la validation laissait le manque couvert par rien (« la décision reste, sans effet »,
--     0215). § 10 : « Sans l'accord rien ne change : un manque est pris sur le coussin s'il le couvre. » Le refus prend
--     désormais le manque au centime sur le coussin qui couvre le manque affiché, et la décision devient « Prendre sur
--     le coussin », sans auteur ; sinon, rien ne change.
--
-- `private.budget_parts_non_reprises` dit les parts en cause, pour le point comme pour `budget_ouvre_le_reste`. Les
-- autres fonctions, longues, sont reprises de leur définition en place, comme en 0915 et 0917.
--
-- NUMÉRO : tranche 1170-1179.
-- DROITS : `public.budget_lit_le_point` et `public.budget_valide_le_point` à `authenticated` seul ; `private.*` à
--   personne. Redits ci-dessous.
-- COMPATIBLE avec l'appli en ligne : même signatures ; le point gagne une clé (`untaken_to_cushion`), son coussin et
--   son « mis de côté » ne diffèrent qu'avant la validation d'un point qui suit un « Le reprendre » pas repris.
-- RETOUR ARRIÈRE : remettre dans chaque fonction le texte d'avant ci-dessous, puis
--   `drop function private.budget_parts_non_reprises(uuid, date)`. Ce qui a été pris au coussin y reste (registre sans
--   réécriture) : corriger en avant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Les parts d'un « Le reprendre » accepté avant la fin du mois du point et pas reprises : ce point les verse au coussin.
create function private.budget_parts_non_reprises(p_foyer uuid, p_mois date) returns setof public.budget_leftover_share
language sql stable set search_path = '' as $$
  select p.*
    from public.budget_leftover_share p join public.budget_leftover l on l.id = p.leftover_id
   where l.household_id = p_foyer and l.status = 'decided' and l.choice = 'take' and p.taken_cents = 0
     and l.accepted_at < ((p_mois + interval '1 month')::timestamp at time zone 'Europe/Paris')
$$;

do $migration$
declare
  v_remplacement text[];
  -- Chaque remplacement : la fonction, le texte en place, sa forme nouvelle ; appliqués dans l'ordre.
  v_remplacements constant text[][] := array[
    array['private.budget_ouvre_le_reste(uuid, date, bigint, timestamptz)',
          $a$  select p_household, p_month, 'leftover', p.share_cents, p.id
    from public.budget_leftover_share p join public.budget_leftover l on l.id = p.leftover_id
   where l.household_id = p_household and l.status = 'decided' and l.choice = 'take' and l.accepted_at < v_fin_du_mois and p.taken_cents = 0;$a$,
          $a$  select p_household, p_month, 'leftover', p.share_cents, p.id from private.budget_parts_non_reprises(p_household, p_month) as p;$a$],
    array['public.budget_lit_le_point(date)',
          $a$  v_coussin bigint;
$a$,
          $a$  v_coussin bigint;
  v_non_repris bigint;
$a$],
    array['public.budget_lit_le_point(date)',
          $a$  v_coussin := coalesce((select sum(delta_cents) from public.budget_cushion where household_id = v_foyer), 0);
$a$,
          $a$  v_coussin := coalesce((select sum(delta_cents) from public.budget_cushion where household_id = v_foyer), 0);
  -- Ce qu'un « Le reprendre » n'a pas repris va au coussin à ce point : avant la validation, il y compte déjà.
  if v_revue.validated_at is null then
    v_non_repris := coalesce((select sum(share_cents) from private.budget_parts_non_reprises(v_foyer, p_month)), 0);
    v_coussin := v_coussin + v_non_repris;
  else
    v_non_repris := coalesce((select sum(c.delta_cents) from public.budget_cushion c
                                join public.budget_leftover_share p on p.id = c.ref
                               where c.household_id = v_foyer and c.kind = 'leftover' and c.month = p_month), 0);
  end if;
$a$],
    array['public.budget_lit_le_point(date)',
          $a$    'set_aside', private.budget_montant(coalesce((private.budget_etat_du_reste(v_foyer, v_moi, v_now) -> 'set_aside' ->> 'total_cents')::bigint, 0)),
$a$,
          $a$    'set_aside', private.budget_montant(coalesce((private.budget_etat_du_reste(v_foyer, v_moi, v_now) -> 'set_aside' ->> 'total_cents')::bigint, 0)
                                        - case when v_revue.validated_at is null then v_non_repris else 0 end),
    'untaken_to_cushion', private.budget_montant(v_non_repris),
$a$],
    array['public.budget_valide_le_point(date, integer)',
          $a$  perform private.budget_ouvre_le_reste(v_foyer, p_month, (v_point -> 'leftover' ->> 'amount_cents')::bigint, v_now);
  select * into v_joint$a$,
          $a$  select * into v_joint$a$],
    array['public.budget_valide_le_point(date, integer)',
          $a$  if v_revue.decision = 'cover_from_cushion' then
$a$,
          $a$  -- D'abord ce qui n'a pas été repris : le coussin que le point a lu le comptait déjà.
  perform private.budget_ouvre_le_reste(v_foyer, p_month, (v_point -> 'leftover' ->> 'amount_cents')::bigint, v_now);
  if v_revue.decision = 'cover_from_cushion' then
$a$],
    array['private.budget_reponse_du_point(uuid, text, uuid)',
          $a$  if p_reponse = 'refuse' and v_revue.validated_at is null then
    perform private.budget_leve_la_decision(v_revue.id, p_place, v_now);
  end if;$a$,
          $a$  if p_reponse = 'refuse' and v_revue.validated_at is null then
    perform private.budget_leve_la_decision(v_revue.id, p_place, v_now);
  elsif p_reponse = 'refuse'
        and coalesce((select sum(delta_cents) from public.budget_cushion where household_id = v_revue.household_id), 0)
            >= v_revue.decision_cents then
    -- Le point est validé : sans l'accord, le manque est pris sur le coussin qui le couvre (§ 10), au centime (0905).
    insert into public.budget_cushion (household_id, month, kind, delta_cents, ref)
    values (v_revue.household_id, v_revue.month, 'drawn', -coalesce(v_revue.shortfall_cents, v_revue.decision_cents), v_revue.id);
    update public.budget_review
       set decision = 'cover_from_cushion', decided_by_seat_id = null, proposal_id = null, version = version + 1
     where id = v_revue.id;
  end if;$a$]];
  v_corps text;
begin
  foreach v_remplacement slice 1 in array v_remplacements loop
    v_corps := pg_get_functiondef(v_remplacement[1]::regprocedure);
    if (length(v_corps) - length(replace(v_corps, v_remplacement[2], ''))) / length(v_remplacement[2]) <> 1 then
      raise exception '% : texte non reconnu : %', v_remplacement[1], left(v_remplacement[2], 60);
    end if;
    execute replace(v_corps, v_remplacement[2], v_remplacement[3]);
  end loop;
end $migration$;

revoke all on function public.budget_lit_le_point(date), public.budget_valide_le_point(date, integer)
  from public, anon, service_role, popote_api, popote_internal;
grant execute on function public.budget_lit_le_point(date), public.budget_valide_le_point(date, integer) to authenticated;
revoke all on function private.budget_parts_non_reprises(uuid, date), private.budget_ouvre_le_reste(uuid, date, bigint, timestamptz),
  private.budget_reponse_du_point(uuid, text, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
