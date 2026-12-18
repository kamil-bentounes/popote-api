-- ═══════════════════════════════════════════════════════════════════════════
-- 1153 · LE MOIS EN LETTRES QUITTE LE MOTIF RETENU (spec Budget § 8 « Ce que j'ai retenu » ; défaut verif-monde-budget,
--        « À ranger, virement du joint rangé à la main »)
--
-- Le motif d'une règle retirait les dates en chiffres, pas le mois en lettres : « VIR SEPA MME LEA VIREMENT AVRIL » laissait
-- « … virement avril », qui ne rangeait jamais le virement de mai, et « Ce que j'ai retenu » gagnait une règle par mois.
-- `private.budget_motif` retire maintenant, après la coupe à 60 caractères, les mois en lettres qui finissent le motif, tant
-- qu'un mot qui compte (`private.budget_mots_utiles`) reste devant : « VIR SEPA AVRIL » nomme peut-être une personne, et
-- « vir sepa » rangerait tout virement. Les mots du libellé (`private.budget_normalise`) gardent le mois : un prénom s'y lit.
-- Même règle que `motif` de `domain/budget/classement.py`.
--
-- Reprise : chaque règle prend le motif d'aujourd'hui. Une règle ne se réécrit pas (garde de 0170) : la nouvelle est posée,
-- copie de l'ancienne (cible, source, auteur, date), et l'ancienne retirée. Quand plusieurs règles d'un même titulaire
-- (ou du foyer) tombent sur le même motif, la plus récente reste, comme quand on retient à nouveau un motif. Les opérations
-- rangées par la règle gardée suivent la nouvelle ; celles des autres perdent leur règle (`on delete set null`, comme un
-- oubli).
--
-- Redéfinie en entier, à signature égale : `private.budget_motif(text)` (0210).
--
-- NUMÉRO : tranche 1150-1159.
-- DROITS : `create or replace` garde ceux de la fonction (aucun rôle de l'appli).
-- COMPATIBLE avec l'appli en ligne : le motif d'une règle n'est jamais plus long qu'avant ; il range ce qu'il rangeait.
-- RETOUR ARRIÈRE : remettre la fonction de 0210. Les règles reprises gardent leur motif sans le mois.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Le motif à retenir (0210) : sans les mois en lettres qui le finissent ──────────────────────────────
create or replace function private.budget_motif(p_libelle text) returns text
language sql immutable parallel safe set search_path = '' as $$
  with coupe as (
    select m.mot, m.rang
      from (select u.mot, u.rang, sum(char_length(u.mot) + 1) over (order by u.rang) - 1 as longueur
              from unnest(string_to_array(private.budget_normalise(p_libelle), ' ')) with ordinality as u (mot, rang)) m
     where m.longueur <= 60),
  fins as (
    -- Un mot peut finir le motif s'il n'est pas un mois, ou si aucun mot qui compte ne le précède.
    select c.mot, c.rang,
           c.mot <> all (array['janvier', 'fevrier', 'mars', 'avril', 'mai', 'juin', 'juillet', 'aout', 'septembre',
                               'octobre', 'novembre', 'decembre'])
           or not coalesce(bool_or(cardinality(private.budget_mots_utiles(c.mot)) > 0)
                             over (order by c.rang rows between unbounded preceding and 1 preceding), false) as finit
      from coupe c)
  select coalesce(string_agg(f.mot, ' ' order by f.rang), '')
    from fins f
   where f.rang <= (select max(d.rang) from fins d where d.finit) $$;

-- ── Reprise : chaque règle prend le motif d'aujourd'hui ────────────────────────────────────────────────
create temporary table budget_regle_reprise on commit drop as
select r.id, private.budget_motif(r.pattern) as motif,
       row_number() over (partition by r.household_id, r.owner_person_id, private.budget_motif(r.pattern)
                          order by r.created_at desc, r.id desc) as rang
  from public.budget_label_rule r;

delete from public.budget_label_rule r using budget_regle_reprise g where g.id = r.id and g.rang > 1;

insert into public.budget_label_rule (household_id, owner_person_id, pattern, target_kind, charge_id, seat_id, source, created_by,
                                      created_at)
select r.household_id, r.owner_person_id, g.motif, r.target_kind, r.charge_id, r.seat_id, r.source, r.created_by, r.created_at
  from public.budget_label_rule r
  join budget_regle_reprise g on g.id = r.id
 where r.pattern <> g.motif;

update public.budget_operation o
   set rule_id = n.id
  from budget_regle_reprise g
  join public.budget_label_rule a on a.id = g.id
  join public.budget_label_rule n on n.household_id = a.household_id and n.owner_person_id is not distinct from a.owner_person_id
                                 and n.pattern = g.motif
 where o.rule_id = g.id and a.pattern <> g.motif;

delete from public.budget_label_rule r using budget_regle_reprise g where g.id = r.id and r.pattern <> g.motif;
