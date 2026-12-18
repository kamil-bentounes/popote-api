-- ═══════════════════════════════════════════════════════════════════════════
-- 1152 · UN OUBLI POSÉ DEPUIS SA CARTE Y RESTE (vérification finale, verif-monde-budget : spec Budget § 5.3,
--        carte « On oublie souvent » rouverte après avoir posé Cadeaux et Eau)
--
-- La carte rend les oublis fréquents moins les charges déjà posées : un oubli posé depuis elle la quittait, et la carte
-- rouverte ne cochait plus rien (« Rien de tout ça » alors que Cadeaux et Eau sont posés). Rien ne disait d'où venait une
-- charge : Eau, Taxe foncière, Entretien et Vacances sont aussi des pastilles de thème, et une charge posée dans son
-- thème ne doit pas paraître dans la carte. La charge le retient désormais (`from_forgotten`), posé une fois pour toutes
-- par `budget_pose_une_charge` ; la carte garde les oublis venus d'elle.
--
-- `budget_pose_une_charge` (0166) prend un dernier paramètre, `p_from_forgotten`, faux par défaut : les appels à dix
-- arguments (l'IA, la reprise de l'ancien budget, les suggestions) ne changent pas. Le corps est celui de 0166 ; seule
-- l'insertion pose la colonne. L'ancienne signature est retirée : deux surcharges rendraient ces appels ambigus.
--
-- NUMÉRO : tranche 1150-1159 (0910-0919 pleine).
-- DROITS : la colonne se lit comme la table (`select` à `authenticated`, sous la RLS) ; la fonction, à `authenticated`
--   seul, comme avant.
-- VERROUS : `access exclusive` sur `budget_charge`, un instant : une colonne avec une valeur par défaut constante ne
--   réécrit pas la table.
-- COMPATIBLE avec l'appli en ligne : une colonne en plus ; l'appel à dix arguments de l'API en ligne reste valable.
-- RETOUR ARRIÈRE : `drop function public.budget_pose_une_charge(uuid, text, uuid, text, text, smallint, bigint, text,
--   smallint, text, boolean)`, la définition de 0166 et ses droits, puis `alter table public.budget_charge drop column
--   from_forgotten`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.budget_charge add column from_forgotten boolean not null default false;

drop function public.budget_pose_une_charge(uuid, text, uuid, text, text, smallint, bigint, text, smallint, text);

create function public.budget_pose_une_charge(p_id uuid, p_scope text, p_owner_seat uuid, p_label text, p_code text, p_theme smallint,
                                               p_amount_cents bigint, p_period text, p_due_month smallint, p_nature text,
                                               p_from_forgotten boolean default false) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_libelle constant text := btrim(p_label);
  v_nom constant text := public.nom_comparable(btrim(p_label));
  v_refus text;
  v_existante public.budget_charge;
  v_cle text;
  v_creee public.budget_charge;
  v_moi uuid;
  v_suite jsonb := '{}'::jsonb;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if p_scope is null or p_scope not in ('shared', 'seat') or (p_scope = 'shared') <> (p_owner_seat is null) then
    return jsonb_build_object('status', 'portee_invalide');
  end if;
  if p_scope = 'seat' and not exists (select 1 from public.budget_seat where id = p_owner_seat and household_id = v_foyer) then
    return jsonb_build_object('status', 'place_inconnue');
  end if;
  if p_id is null then
    return jsonb_build_object('status', 'id_invalide');
  end if;
  v_refus := private.budget_refus_de_charge(v_libelle, p_code, p_theme, p_amount_cents, p_period, p_due_month, p_nature);
  if v_refus is not null then
    return jsonb_build_object('status', v_refus);
  end if;
  if exists (select 1 from public.budget_charge where id = p_id and household_id <> v_foyer) then
    return jsonb_build_object('status', 'conflit_de_cle');
  end if;
  select * into v_existante from public.budget_charge where id = p_id;
  if not found then
    select * into v_existante from public.budget_charge
     where household_id = v_foyer and scope = p_scope and coalesce(owner_seat_id, '00000000-0000-0000-0000-000000000000'::uuid)
           = coalesce(p_owner_seat, '00000000-0000-0000-0000-000000000000'::uuid) and public.nom_comparable(label) = v_nom
       and (code is null or p_code is null or code = p_code)
     order by created_at, id limit 1;
  end if;
  if found then
    if v_existante.amount_cents = p_amount_cents and v_existante.period = p_period
       and v_existante.due_month is not distinct from p_due_month then
      return jsonb_build_object('status', 'ok', 'outcome', 'already_exists', 'charge', private.budget_charge_en_json(v_existante));
    end if;
    return jsonb_build_object('status', 'charge_existe', 'outcome', 'exists_other_amount', 'charge', private.budget_charge_en_json(v_existante));
  end if;
  if v_plan.state = 'paused' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  if p_scope = 'shared' and v_plan.state = 'posed' then
    v_moi := private.budget_ma_place(v_foyer, v_personne);
    if v_moi is null then
      return jsonb_build_object('status', 'sans_place');
    end if;
    if private.budget_a_une_proposition(v_foyer) then
      return jsonb_build_object('status', 'proposition_en_cours');
    end if;
  end if;
  v_cle := case when p_code is null then 'l:' || v_nom else 'c:' || p_code end;
  if p_code is not null and exists (
       select 1 from public.budget_charge
        where household_id = v_foyer and scope = p_scope and code = p_code
          and coalesce(owner_seat_id, '00000000-0000-0000-0000-000000000000'::uuid) = coalesce(p_owner_seat, '00000000-0000-0000-0000-000000000000'::uuid)) then
    v_cle := 'c:' || p_code || ':' || v_nom;
  end if;
  begin
    insert into public.budget_charge (id, household_id, scope, owner_seat_id, label, code, theme, amount_cents, period, due_month, nature, natural_key,
                                      from_forgotten)
    values (p_id, v_foyer, p_scope, p_owner_seat, v_libelle, p_code, p_theme, p_amount_cents, p_period, p_due_month, p_nature, v_cle,
            coalesce(p_from_forgotten, false))
    returning * into v_creee;
  exception when unique_violation then
    return jsonb_build_object('status', 'conflit_de_cle');
  end;
  if p_scope = 'shared' and v_plan.state = 'posed' then
    v_suite := private.budget_pose_un_changement(v_foyer, v_moi, jsonb_build_array(jsonb_build_object(
      'type', 'charge_added', 'charge', private.budget_charge_en_json(v_creee))));
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', 'created', 'charge', private.budget_charge_en_json(v_creee)) || v_suite;
end $$;


revoke all on function public.budget_pose_une_charge(uuid, text, uuid, text, text, smallint, bigint, text, smallint, text, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_pose_une_charge(uuid, text, uuid, text, text, smallint, bigint, text, smallint, text, boolean)
  to authenticated;
