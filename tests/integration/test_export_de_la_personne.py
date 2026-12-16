"""0.4ter F3a : `private.export_de_la_personne`, la copie des seules données d'une personne, et son garde-fou.

Le garde-fou lit le catalogue : toute colonne de `public` qui désigne une personne (une clé étrangère vers un
profil, un compte Auth ou une ligne qui est à elle, ou un nom de la liste du plan) est soit exportée, soit une
exception écrite avec sa raison. Une table neuve qui porte une personne fait donc échouer ce test tant qu'on
ne l'a pas classée.
Données inventées.
"""

import json
import time
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID

import psycopg
import pytest
from _fabrique import Fabrique, Personne
from _suppression import seme_foyer

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]

NOMS_DE_PERSONNE = [
    "user_profile_id",
    "titulaire_id",
    "saisi_par",
    "for_user_id",
    "user_id",
    "assignee_id",
    "paye_par",
    "modifie_par",
    "cloture_par",
    "by_user_id",
    "person_id",
    "created_by",
    "accepted_by",
]

# Une ligne de ces tables peut être à une personne : une colonne qui y renvoie la désigne par elle (ses
# virements par sa place, ses extras par son repas).
RELAIS = ["public.budget_seat", "public.compte", "public.meal_slot"]

# Ce qui est à elle, et la section de l'export qui le porte.
EXPORTEES: dict[tuple[str, str], str] = {
    ("user_profile", "id"): "user_profile",
    ("nutrition_target", "user_profile_id"): "nutrition_target",
    ("revenu", "user_profile_id"): "revenu",
    ("budget_seat", "person_id"): "budget_seat",
    ("budget_charge", "owner_seat_id"): "budget_charge",
    ("budget_transfer", "seat_id"): "budget_transfer",
    ("budget_transfer_deduction", "seat_id"): "budget_transfer_deduction",
    ("budget_leftover_share", "seat_id"): "budget_leftover_share",
    ("budget_advance", "payer_seat_id"): "budget_advance",
    ("compte", "titulaire_id"): "compte",
    ("charge_participant", "user_profile_id"): "charge",
    ("depense_part", "user_profile_id"): "depense_part",
    ("saisie", "saisi_par"): "saisie",
    ("versement_epargne", "user_profile_id"): "versement_epargne",
    ("cloture_choix", "user_profile_id"): "cloture_choix",
    ("meal_slot", "user_profile_id"): "meal_slot",
    ("meal_extra", "meal_slot_id"): "meal_extra",
    ("meal_entry", "person_id"): "meal_entry",
    ("habit", "person_id"): "habit",
    ("rappel_reglage", "user_id"): "rappel_reglage",
    ("rappel_envoye", "user_id"): "rappel_envoye",
    ("aide_signalement", "user_profile_id"): "aide_signalement",
    ("recipe", "created_by"): "recipe",
    ("meal_fill_setting", "person_id"): "meal_fill_setting",
    ("day_not_noted", "person_id"): "day_not_noted",
    ("portion_taken_notice", "owner_id"): "portion_taken_notice",
    ("bug_report", "person_id"): "bug_report",
    ("bug_report_message", "person_id"): "bug_report_message",
    ("goal_change", "person_id"): "goal_change",
}

TRACE_DU_FOYER = (
    "trace d'un geste sur une donnée du foyer : la ligne est au foyer (exportée avec lui, F10), l'identifiant"
    " passe à null quand le profil part"
)
POINT_DU_FOYER = (
    "qui a décidé ou validé le point du mois : le point est au foyer (exporté avec lui, `budget_reviews`), sa"
    " place devient anonyme quand le profil part"
)
ACCES = "secret ou trace d'accès : rien de lisible pour la personne, effacé avec son compte"
EXCEPTIONS: dict[tuple[str, str], str] = {
    (
        "account_departure",
        "person_id",
    ): "la ligne de départ porte la copie, sans s'y copier ; lue par `GET /me/export` (section `sortie`)",
    ("account_departure", "other_member_id"): "la personne restée : une donnée de l'autre",
    ("account_departure", "removed_by"): "le responsable qui a retiré la personne : une donnée de l'autre",
    ("account_departure_archive", "person_id"): "la copie elle-même",
    ("budget_label_rule", "created_by"): TRACE_DU_FOYER,
    ("recipe_preference", "set_by"): TRACE_DU_FOYER,
    ("cook_session", "created_by"): TRACE_DU_FOYER,
    ("cook_session", "dressing_changed_by"): TRACE_DU_FOYER,
    ("cook_session_cook", "added_by"): TRACE_DU_FOYER,
    (
        "cook_session_cook",
        "person_id",
    ): "cuisinier d'une session du foyer : la ligne est à la session (exportée avec le foyer, F10) ; quand le"
    " profil part, la clé étrangère la coupe (nul) et le déclencheur pose le départ",
    (
        "recipe_draft",
        "person_id",
    ): "brouillon d'une lecture, purgé au bout de sept jours : l'archiver au départ le garderait plus"
    " longtemps ; effacé avec le profil, et la recette gardée est dans `recipe` (`created_by`)",
    (
        "receipt_draft",
        "person_id",
    ): "ticket lu à relire, purgé au bout de sept jours : l'archiver au départ le garderait plus longtemps ;"
    " effacé avec le profil, et le ticket enregistré est dans `receipt`",
    (
        "budget_label_rule",
        "seat_id",
    ): "règle du foyer qui range un libellé de virement sous une place : un réglage du foyer",
    (
        "budget_proposal",
        "author_seat_id",
    ): "proposition sur le plan du foyer : elle y reste, sa place devient anonyme quand le profil part",
    (
        "charge",
        "compte_id",
    ): "le compte qui paie la charge ; la charge est copiée dans `charge` quand elle la porte seule",
    ("depense", "compte_id"): "le compte qui a payé ; sa part de la dépense est dans `depense_part`",
    ("poche_epargne", "compte_id"): "la poche est au foyer ; ses versements sont dans `versement_epargne`",
    ("budget_plan", "author_id"): TRACE_DU_FOYER,
    ("charge", "modifie_par"): TRACE_DU_FOYER,
    ("cloture", "cloture_par"): TRACE_DU_FOYER,
    ("depense", "paye_par"): TRACE_DU_FOYER + " ; sa part de la dépense est dans `depense_part`",
    ("facture", "saisi_par"): TRACE_DU_FOYER,
    ("releve_annuel", "saisi_par"): TRACE_DU_FOYER,
    ("foyer_ami", "cree_par"): TRACE_DU_FOYER,
    (
        "portion",
        "for_user_id",
    ): "la barquette est au foyer, sans lien avec une personne une fois le profil parti",
    ("portion_event", "by_user_id"): TRACE_DU_FOYER,
    (
        "meal_entry",
        "noted_by",
    ): "qui a noté le repas d'un autre membre : la saisie est à la personne qui a mangé (exportée avec elle),"
    " l'identifiant passe à null quand le profil de qui l'a notée part",
    ("session_task", "assignee_id"): TRACE_DU_FOYER,
    ("cook_step_state", "done_by"): TRACE_DU_FOYER,
    ("cook_timer", "created_by"): TRACE_DU_FOYER,
    ("cook_gesture", "person_id"): TRACE_DU_FOYER,
    ("shopping_line", "checked_by"): TRACE_DU_FOYER,
    ("cook_extension_decision", "decided_by"): TRACE_DU_FOYER,
    ("cook_storage", "stored_by"): TRACE_DU_FOYER,
    ("shopping_line", "added_by"): TRACE_DU_FOYER,
    ("cook_cost_link", "linked_by"): TRACE_DU_FOYER,
    ("cook_cost_refusal", "refused_by"): TRACE_DU_FOYER,
    (
        "invitation",
        "created_by",
    ): "invitation du foyer : révoquée au départ, ses données sont celles de l'invité",
    ("invite_link", "created_by"): "lien d'invitation : révoqué et vidé au départ (S14), données de l'invité",
    ("invite_link", "accepted_by"): "lien d'invitation accepté : la trace de l'arrivée d'une autre personne",
    ("idempotency_key", "person_id"): "réponses gardées 24 h pour un rejeu, effacées au départ",
    ("compte_a_supprimer", "person_id"): "file technique de l'effacement du compte Auth",
    (
        "budget_bank_connection",
        "granted_by",
    ): "consentement donné à une banque : la ligne est au foyer, coupée quand le donneur part (nul)",
    (
        "budget_bank_account",
        "owner_person_id",
    ): "compte choisi sur une connexion : sans valeur hors d'elle, effacé avec le profil",
    (
        "budget_bank_authorization",
        "person_id",
    ): "demande d'accord à la banque, vivante quelques minutes : effacée avec le profil",
    (
        "budget_bank_read",
        "requested_by",
    ): "lecture chez la banque : des compteurs pour le quota, sans donnée de la personne",
    (
        "budget_operation",
        "owner_person_id",
    ): "opération lue sur un compte perso : effacée au départ (D44), donc jamais copiée",
    (
        "budget_operation",
        "transfer_seat_id",
    ): "opération du compte joint rangée comme le virement d'une place : la ligne est au foyer, le virement"
    " lui-même est dans `budget_transfer`",
    ("budget_operation", "validated_by"): TRACE_DU_FOYER,
    ("budget_review", "decided_by_seat_id"): POINT_DU_FOYER,
    ("budget_review", "validated_by_seat_id"): POINT_DU_FOYER,
    (
        "budget_label_rule",
        "owner_person_id",
    ): "règle perso qui range les opérations de son compte perso : effacée au départ (D44), jamais copiée",
    (
        "budget_personal_charge_suggestion",
        "owner_person_id",
    ): "suggestion de charge sur une opération de son perso : effacée au départ avec elle (D44), jamais"
    " copiée",
    ("budget_advance", "created_by"): TRACE_DU_FOYER,
    (
        "budget_transfer_claim",
        "seat_id",
    ): "réponse « c'est mon virement » sur une opération du joint : la ligne est au foyer, sa place devient"
    " anonyme quand le profil part ; le virement lui-même est dans `budget_transfer`",
    (
        "budget_transfer_claim",
        "author_seat_id",
    ): "la place qui a répondu sur une opération du joint : la ligne est au foyer, sa place devient anonyme"
    " quand le profil part",
    (
        "mail_outbox",
        "person_id",
    ): "courriel en attente d'envoi : file technique, effacée avec le compte Auth, lue par `GET /me/export`"
    " (section `mails`)",
    (
        "push_outbox",
        "person_id",
    ): "notification en attente d'envoi : file technique, effacée avec le compte Auth",
    ("push_essai", "person_id"): "quota des essais de notification : un compteur, effacé avec le compte Auth",
    (
        "ia_quota",
        "person_id",
    ): "dépense du jour de l'assistant : un compteur sans contenu, effacé au départ et avec le compte ; la"
    " somme des appels que la section `assistant_usage` de `GET /me/export` rend un par un",
    (
        "ia_reservation",
        "person_id",
    ): "réservation d'un appel de l'assistant : un montant sans contenu, détachée de la personne au départ et"
    " avec le compte ; l'appel qu'elle réserve est dans la section `assistant_usage` de `GET /me/export`",
    (
        "ia_appel",
        "person_id",
    ): "trace d'un appel de l'assistant : des identifiants et des nombres sans contenu, détachée au départ et"
    " avec le compte ; lue par `GET /me/export` (section `assistant_usage`)",
    (
        "ia_cache_resultat",
        "person_id",
    ): "lecture de l'assistant gardée 10 minutes ou 30 jours (une copie de ce que la personne a déjà dans ses"
    " recettes), effacée au départ et avec le compte : hors de l'export",
    (
        "ia_reglage_modele",
        "modifie_par",
    ): "qui a changé en dernier le réglage de modèle du foyer : un réglage du foyer, pas de la personne ; mis"
    " à null avec le compte",
    (
        "ia_reglage_journal",
        "person_id",
    ): "qui a changé le réglage de modèle du foyer, et quand : le journal du foyer, mis à null avec le"
    " compte ; une donnée du foyer, hors de l'export de la personne",
    (
        "ia_fil",
        "person_id",
    ): "fil de conversation avec l'assistant, effacé avec le profil ; lu par `GET /me/export` (section"
    " `assistant_fils`, ses messages lus dans les points de contrôle)",
    ("ia_tour", "person_id"): "tour d'un fil de l'assistant, effacé avec son fil ; exporté avec lui",
    (
        "ia_retour",
        "person_id",
    ): "« Ce n'est pas ça » sous une réponse de l'assistant : une cause, effacée au départ, avec le profil"
    " et à 90 jours ; lu par `GET /me/export` (section `assistant_retours`)",
    (
        "ia_phrase_sortie",
        "person_id",
    ): "phrase gardée sortie vers le jeu privé : le registre, sans texte, mis à null avec le profil et retiré"
    " au ménage suivant ; lu par `GET /me/export` (section `assistant_phrases`)",
    (
        "ia_fait",
        "person_id",
    ): "fait que l'assistant garde de la personne, effacé avec le profil ; lu par `GET /me/export` (section"
    " `assistant_faits`)",
    (
        "ia_bloc",
        "person_id",
    ): "proposition d'un fil de l'assistant, effacée avec son fil ; exportée avec lui",
    (
        "push_setting",
        "person_id",
    ): "réglage des notifications, lié au compte Auth et non au profil : il survit au départ, effacé avec le"
    " compte",
    (
        "person_setting",
        "person_id",
    ): "préférence de la voix, liée au compte Auth et non au profil : elle survit au départ, effacée avec le"
    " compte",
    (
        "person_food_preference",
        "person_id",
    ): "goûts de « Ce que je mange », liés au compte Auth : ils survivent au départ, effacés avec le compte,"
    " lus par l'export du foyer (section `reglages`)",
    (
        "person_allergy",
        "person_id",
    ): "allergies et leur accord, liés au compte Auth : ils survivent au départ, effacés avec le compte ou au"
    " retrait de l'accord, lus par l'export du foyer (section `reglages`)",
    ("push_subscription", "person_id"): ACCES,
    (
        "security_event",
        "person_id",
    ): "journal de sécurité : gardé pour l'enquête, lu par `GET /me/export` (section `evenements`)",
    ("login_code", "person_id"): ACCES,
    ("login_session", "person_id"): ACCES
    + " ; sans son jeton, lue par `GET /me/export` (section `sessions`)",
    ("webauthn_user", "person_id"): ACCES,
    (
        "webauthn_credential",
        "person_id",
    ): ACCES + " ; sans sa clé publique, lue par `GET /me/export` (section `cles`)",
    ("webauthn_challenge", "person_id"): ACCES,
    (
        "meal_slot",
        "set_by",
    ): "qui a rempli la case : souvent l'autre ; la case est copiée dans `meal_slot`, sans cet identifiant",
    ("portion_taken_notice", "taken_by"): "la personne qui a mangé la part : une donnée de l'autre",
    (
        "week_operation",
        "person_id",
    ): "unité du rejeu de la semaine : un type et une empreinte, rien de lisible ; effacée avec le profil",
    (
        "part_fate_pending",
        "person_id",
    ): "question en attente sur une part du foyer : la part y reste, la question part avec le profil",
    (
        "portion_gesture",
        "person_id",
    ): "geste annulable 30 s et purgé à 24 h : il ne survit pas au délai du départ ; effacé avec le profil",
    (
        "product_finish",
        "person_id",
    ): "« Fini » annulable 30 s, purgé à 24 h : il ne survit pas au délai du départ ; effacé avec le profil",
    (
        "meal_line_stock",
        "person_id",
    ): "ce qu'une ligne de repas a pris au stock, rendu à l'annulation et purgé à 8 jours : la ligne est dans"
    " `meal_extra` ; effacé avec le profil",
}


def colonnes_qui_designent_une_personne(admin: psycopg.Connection[Ligne]) -> set[tuple[str, str]]:
    lignes = admin.execute(
        """
        select c.relname, a.attname
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace and n.nspname = 'public'
          join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
         where c.relkind in ('r', 'p') and not c.relispartition
           and (a.attname = any(%s)
                or exists (select 1
                             from pg_constraint k
                            cross join lateral unnest(k.conkey, k.confkey) paire (colonne, visee)
                             join pg_attribute v on v.attrelid = k.confrelid and v.attnum = paire.visee
                            where k.conrelid = c.oid and k.contype = 'f' and paire.colonne = a.attnum
                              and v.attname = 'id' and k.confrelid = any(%s::regclass[])))
        """,
        (NOMS_DE_PERSONNE, ["public.user_profile", "auth.users", *RELAIS]),
    ).fetchall()
    return {(str(table), str(colonne)) for table, colonne in lignes}


def test_toute_colonne_qui_designe_une_personne_est_exportee_ou_une_exception_ecrite(
    fabrique: Fabrique,
) -> None:
    assert EXPORTEES.keys().isdisjoint(EXCEPTIONS.keys())
    assert {f"public.{table}" for table, _ in EXPORTEES} >= set(RELAIS), "un relais est une table exportée"
    assert all(raison.strip() for raison in EXCEPTIONS.values())
    trouvees = colonnes_qui_designent_une_personne(fabrique.admin)
    assert sorted(trouvees - EXPORTEES.keys() - EXCEPTIONS.keys()) == [], "colonne à classer"
    assert sorted((EXPORTEES.keys() | EXCEPTIONS.keys()) - trouvees) == [], (
        "classement d'une colonne disparue"
    )


@dataclass(frozen=True)
class Marques:
    """Des valeurs sentinelles propres à une personne, pour la reconnaître dans une copie."""

    revenu_cents: int
    kcal: int
    question: str
    recette: str
    compte: str
    charge: str
    place: str
    extra: str
    charge_perso: str
    virement_cents: int
    habitude: str
    signalement: str


MARQUES_A = Marques(
    412_301,
    2_111,
    "Question d'Alix",
    "Tarte d'Alix",
    "Livret d'Alix",
    "Club d'Alix",
    "Alix",
    "Noix d'Alix",
    "Salle d'Alix",
    71_301,
    "Goûter d'Alix",
    "L'écran d'Alix se fige",
)
MARQUES_B = Marques(
    398_702,
    1_877,
    "Question de Bao",
    "Soupe de Bao",
    "Livret de Bao",
    "Club de Bao",
    "Bao",
    "Datte de Bao",
    "Piscine de Bao",
    69_702,
    "Goûter de Bao",
    "L'écran de Bao se fige",
)


def seme_les_donnees_de(
    fabrique: Fabrique, foyer: UUID, personne: Personne, marques: Marques, place: int
) -> None:
    """Une ligne au moins dans chaque section, aux marques de la personne."""
    admin = fabrique.admin
    admin.execute(
        "insert into public.revenu (household_id, user_profile_id, net_mensuel_cents, valid_from)"
        " values (%s, %s, %s, '2026-06-01')",
        (foyer, personne.id, marques.revenu_cents),
    )
    admin.execute(
        "insert into public.nutrition_target (household_id, user_profile_id, kcal, protein_g, fiber_g,"
        " carb_g, fat_g, valid_from) values (%s, %s, %s, 90, 30, 250, 70, '2026-03-28 23:30:00+00')",
        (foyer, personne.id, marques.kcal),
    )
    admin.execute(
        "insert into public.goal_change (id, person_id, effective_on, energy_kcal, protein_g)"
        " values (gen_random_uuid(), %s, '2026-03-29', %s, 90)",
        (personne.id, marques.kcal),
    )
    siege = admin.execute(
        "insert into public.budget_seat (household_id, slot, person_id, display_name, income_cents)"
        " values (%s, %s, %s, %s, %s) returning id",
        (foyer, place, personne.id, marques.place, marques.revenu_cents),
    ).fetchone()
    assert siege is not None
    admin.execute(
        "insert into public.budget_charge (id, household_id, scope, owner_seat_id, label, code, theme,"
        " amount_cents, period, nature, natural_key)"
        " values (gen_random_uuid(), %s, 'seat', %s, %s, 'abonnement', 1, 1200, 'month', 'fixed', %s)",
        (foyer, siege[0], marques.charge_perso, marques.charge_perso),
    )
    seme_un_virement(admin, foyer, siege[0], marques.virement_cents)
    admin.execute(
        "insert into public.compte (household_id, nom, genre, titulaire_id) values (%s, %s, 'perso', %s)",
        (foyer, marques.compte, personne.id),
    )
    charge = admin.execute(
        "insert into public.charge (household_id, libelle, montant_cents, mode, periodicite, categorie,"
        " commun, debut) values (%s, %s, 990, 'fixe', 'mensuel', 'autre', false, '2026-01-01') returning id",
        (foyer, marques.charge),
    ).fetchone()
    assert charge is not None
    admin.execute(
        "insert into public.charge_participant (charge_id, user_profile_id, household_id)"
        " values (%s, %s, %s)",
        (charge[0], personne.id, foyer),
    )
    repas = admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state)"
        " values (%s, %s, '2026-10-02', 'diner', 'prevu') returning id",
        (foyer, personne.id),
    ).fetchone()
    assert repas is not None
    extra = admin.execute(
        "insert into public.meal_extra (household_id, meal_slot_id, label, grams, kcal, protein_g, fiber_g,"
        " carb_g, fat_g) values (%s, %s, %s, 30, %s, 1, 1, 1, 1) returning id",
        (foyer, repas[0], marques.extra, marques.kcal),
    ).fetchone()
    assert extra is not None
    saisie = admin.execute(
        "insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)"
        " values (gen_random_uuid(), %s, %s, '2026-10-02', 'diner', 'addition', true, %s) returning id",
        (foyer, personne.id, bytes(32)),
    ).fetchone()
    assert saisie is not None
    admin.execute(
        "insert into public.meal_entry_line (entry_id, extra_id, item_index, estimated)"
        " values (%s, %s, 0, true)",
        (saisie[0], extra[0]),
    )
    habitude = admin.execute(
        "insert into public.habit (id, household_id, person_id, name) values (gen_random_uuid(), %s, %s, %s)"
        " returning id",
        (foyer, personne.id, marques.habitude),
    ).fetchone()
    assert habitude is not None
    admin.execute(
        "insert into public.habit_item (habit_id, position, food_id, name, mode, unit_label, unit_g,"
        " usual_quantity) values (%s, 0, null, 'Granola', 'gram', 'g', 1, 40)",
        (habitude[0],),
    )
    admin.execute(
        "insert into public.rappel_reglage (user_id, type, actif) values (%s, 'cloturer_le_mois', false)",
        (personne.id,),
    )
    admin.execute(
        "insert into public.rappel_envoye (user_id, type, cle) values (%s, 'cloturer_le_mois', %s)",
        (personne.id, f"2026-10-{marques.place}"),
    )
    admin.execute(
        "insert into public.aide_signalement (household_id, user_profile_id, question, reponse)"
        " values (%s, %s, %s, 'Une réponse')",
        (foyer, personne.id, marques.question),
    )
    poche = admin.execute(
        "select id from public.poche_epargne where household_id = %s order by created_at limit 1", (foyer,)
    ).fetchone()
    assert poche is not None
    admin.execute(
        "insert into public.versement_epargne (household_id, poche_id, user_profile_id, montant_cents, motif,"
        " fait_le) values (%s, %s, %s, %s, 'correction', '2026-10-20')",
        (foyer, poche[0], personne.id, marques.kcal),
    )
    fabrique.recette(foyer, titre=marques.recette, auteur=personne.id)
    seme_la_semaine_de(admin, foyer, personne, place)
    seme_un_signalement(admin, personne, marques)


def seme_la_semaine_de(admin: psycopg.Connection[Ligne], foyer: UUID, personne: Personne, place: int) -> None:
    """Ses réglages de remplissage, un jour non noté, l'avis d'une part mangée par l'autre (0271)."""
    admin.execute(
        "insert into public.meal_fill_setting (person_id, household_id, lunch, dinner)"
        " values (%s, %s, true, false)",
        (personne.id, foyer),
    )
    admin.execute(
        "insert into public.day_not_noted (person_id, day, created_at)"
        " values (%s, make_date(2026, 9, %s), now())",
        (personne.id, place),
    )
    autre = admin.execute(
        "select id from public.user_profile where household_id = %s and id <> %s", (foyer, personne.id)
    ).fetchone()
    assert autre is not None
    admin.execute(
        "insert into public.portion_taken_notice (id, household_id, owner_id, taken_by, dish_id, day, meal,"
        " created_at) values (gen_random_uuid(), %s, %s, %s, gen_random_uuid(), make_date(2026, 9, %s),"
        " 'diner', now())",
        (foyer, personne.id, autre[0], place),
    )


def seme_un_signalement(admin: psycopg.Connection[Ligne], personne: Personne, marques: Marques) -> None:
    """Un signalement de bug et la réponse du propriétaire (0299)."""
    rapport = admin.execute(
        "insert into public.bug_report (id, person_id, text, screen, app_version, device_os, device_browser,"
        " state_at, created_at)"
        " values (gen_random_uuid(), %s, %s, 'aide', '1.4.2', 'ios', 'safari', now(), now()) returning id",
        (personne.id, marques.signalement),
    ).fetchone()
    assert rapport is not None
    admin.execute(
        "insert into public.bug_report_message (id, report_id, person_id, author, body)"
        " values (gen_random_uuid(), %s, %s, 'owner', 'Réparé.')",
        (rapport[0], personne.id),
    )


def seme_un_virement(admin: psycopg.Connection[Ligne], foyer: UUID, siege: UUID, cents: int) -> None:
    """Un virement, une retenue, une part du reste et une avance d'octobre, posés sans les gardes du Budget
    (plan posé, mois suivi) : seules leurs lignes comptent ici."""
    with admin.transaction():
        admin.execute("set local session_replication_role = replica")
        admin.execute(
            "insert into public.budget_plan (household_id, state, posed_at, tracking_from)"
            " values (%s, 'posed', now(), '2026-10-01') on conflict do nothing",
            (foyer,),
        )
        admin.execute(
            "insert into public.budget_month (household_id, month) values (%s, '2026-10-01')"
            " on conflict do nothing",
            (foyer,),
        )
        admin.execute(
            "insert into public.budget_transfer (household_id, month, seat_id, share_cents, amount_cents)"
            " values (%s, '2026-10-01', %s, %s, %s)",
            (foyer, siege, cents, cents),
        )
        admin.execute(
            "insert into public.budget_transfer_deduction"
            " (household_id, seat_id, leftover_id, amount_cents, sign)"
            " values (%s, %s, gen_random_uuid(), %s, 'deduct')",
            (foyer, siege, cents + 1),
        )
        admin.execute(
            "with reste as (insert into public.budget_leftover"
            " (household_id, months, amount_cents, status, choice)"
            " values (%s, array['2026-10-01'::date], %s, 'decided', 'take') returning id)"
            " insert into public.budget_leftover_share (leftover_id, household_id, seat_id, share_cents)"
            " select id, %s, %s, %s from reste",
            (foyer, cents + 2, foyer, siege, cents + 2),
        )
        admin.execute(
            "with avance as (insert into public.budget_advance"
            " (id, household_id, payer_seat_id, incurred_on, counted_month, mode, state, total_cents)"
            " values (gen_random_uuid(), %s, %s, '2026-10-12', '2026-10-01', 'reimburse', 'confirmed', %s)"
            " returning id)"
            " insert into public.budget_advance_line (advance_id, position, kind, label, amount_cents)"
            " select id, 1, 'post', 'Courses', %s from avance",
            (foyer, siege, cents + 3, cents + 3),
        )


@pytest.fixture
def foyer_seme(fabrique: Fabrique) -> tuple[Personne, Personne]:
    """Le foyer de deux de T14a (charges, saisies, clôture), plus une ligne par section pour chacun."""
    seme = seme_foyer(fabrique, a_deux=True)
    assert seme.b is not None
    seme_les_donnees_de(fabrique, seme.foyer_id, seme.a, MARQUES_A, 1)
    seme_les_donnees_de(fabrique, seme.foyer_id, seme.b, MARQUES_B, 2)
    return seme.a, seme.b


def export(admin: psycopg.Connection[Ligne], personne: UUID) -> dict[str, list[dict[str, object]]]:
    lignes = admin.execute(
        "select section, seq, payload from private.export_de_la_personne(%s)", (personne,)
    ).fetchall()
    sections: dict[str, list[dict[str, object]]] = defaultdict(list)
    for section, seq, payload in lignes:
        assert seq == len(sections[str(section)]) + 1, (
            "les lignes sortent ordonnées, numérotées à partir de 1"
        )
        assert isinstance(payload, dict)
        sections[str(section)].append(payload)
    return dict(sections)


def test_chaque_section_exportee_sort_avec_les_lignes_de_la_personne(
    fabrique: Fabrique, foyer_seme: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_seme
    sections = export(fabrique.admin, a.id)
    assert set(sections) == set(EXPORTEES.values())
    assert len(sections["user_profile"]) == 1
    assert sections["user_profile"][0]["entre_le"] == "2026-01-01"
    ligne = fabrique.admin.execute(
        "select color_slot from public.user_profile where id = %s", (a.id,)
    ).fetchone()
    assert ligne is not None and ligne[0] is not None
    assert sections["user_profile"][0]["color_slot"] == ligne[0]
    assert {r["net_mensuel_cents"] for r in sections["revenu"]} == {400_000, MARQUES_A.revenu_cents}
    assert [r["nom"] for r in sections["compte"]] == [MARQUES_A.compte]
    assert [r["title"] for r in sections["recipe"]] == [MARQUES_A.recette]
    assert [r["question"] for r in sections["aide_signalement"]] == [MARQUES_A.question]
    assert [r["display_name"] for r in sections["budget_seat"]] == [MARQUES_A.place]
    assert [r["label"] for r in sections["meal_extra"]] == [MARQUES_A.extra]
    saisie = fabrique.admin.execute(
        "select e.id, l.extra_id from public.meal_entry e join public.meal_entry_line l on l.entry_id = e.id"
        " where e.person_id = %s",
        (a.id,),
    ).fetchone()
    assert saisie is not None
    assert [(r["id"], r["kind"], r["lines"]) for r in sections["meal_entry"]] == [
        (
            str(saisie[0]),
            "addition",
            [
                {
                    "extra_id": str(saisie[1]),
                    "estimated": True,
                    "version": 1,
                    "amount": None,
                    "unit": None,
                    "unit_g": None,
                    "portion_id": None,
                }
            ],
        )
    ]
    assert [(r["name"], r["items"]) for r in sections["habit"]] == [
        (
            MARQUES_A.habitude,
            [
                {
                    "position": 0,
                    "food_id": None,
                    "name": "Granola",
                    "mode": "gram",
                    "unit_label": "g",
                    "unit_g": 1,
                    "usual_quantity": 40,
                }
            ],
        )
    ]
    assert [r["label"] for r in sections["budget_charge"]] == [MARQUES_A.charge_perso]
    assert [r["amount_cents"] for r in sections["budget_transfer"]] == [MARQUES_A.virement_cents]
    assert [r["amount_cents"] for r in sections["budget_transfer_deduction"]] == [
        MARQUES_A.virement_cents + 1
    ]
    assert [r["share_cents"] for r in sections["budget_leftover_share"]] == [MARQUES_A.virement_cents + 2]
    assert [(r["counted_month"], r["total_cents"], r["lines"]) for r in sections["budget_advance"]] == [
        (
            "2026-10-01",
            MARQUES_A.virement_cents + 3,
            [{"label": "Courses", "amount_cents": MARQUES_A.virement_cents + 3}],
        )
    ]
    assert [(r["lunch"], r["dinner"]) for r in sections["meal_fill_setting"]] == [(True, False)]
    assert [r["day"] for r in sections["day_not_noted"]] == ["2026-09-01"]
    assert [(r["day"], r["meal"], r["read_at"]) for r in sections["portion_taken_notice"]] == [
        ("2026-09-01", "diner", None)
    ]
    assert [(r["text"], r["state"]) for r in sections["bug_report"]] == [(MARQUES_A.signalement, "received")]
    assert [(r["author"], r["body"]) for r in sections["bug_report_message"]] == [("owner", "Réparé.")]
    assert [(r["effective_on"], r["energy_kcal"], r["replaced_by"]) for r in sections["goal_change"]] == [
        ("2026-03-29", MARQUES_A.kcal, None)
    ]


def nombres_de(valeur: object) -> Iterator[int | float]:
    if isinstance(valeur, bool):
        return
    if isinstance(valeur, int | float):
        yield valeur
    elif isinstance(valeur, dict):
        for enfant in valeur.values():
            yield from nombres_de(enfant)
    elif isinstance(valeur, list):
        for enfant in valeur:
            yield from nombres_de(enfant)


def test_la_copie_ne_porte_rien_de_l_autre(fabrique: Fabrique, foyer_seme: tuple[Personne, Personne]) -> None:
    a, b = foyer_seme
    copie = export(fabrique.admin, a.id)
    texte = json.dumps(copie, ensure_ascii=False)
    assert str(b.id) not in texte
    nombres = set(nombres_de(copie))
    for valeur in vars(MARQUES_B).values():
        # Cherché en sous-chaîne, un nombre finit par tomber dans un UUID : on le compare aux nombres.
        if isinstance(valeur, int):
            assert valeur not in nombres
        else:
            assert valeur not in texte
    display_name_de_b = fabrique.admin.execute(
        "select display_name from public.user_profile where id = %s", (b.id,)
    ).fetchone()
    assert display_name_de_b is not None and str(display_name_de_b[0]) not in texte
    saisies_de_b = fabrique.admin.execute(
        "select id from public.meal_entry where person_id = %s", (b.id,)
    ).fetchall()
    assert saisies_de_b and all(str(saisie) not in texte for (saisie,) in saisies_de_b)


def test_les_charges_sont_celles_qu_elle_porte_seule(
    fabrique: Fabrique, foyer_seme: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_seme
    libelles = {r["libelle"] for r in export(fabrique.admin, a.id)["charge"]}
    assert libelles == {"Abonnement de A", "Courses de A", "Assurance", MARQUES_A.charge}


def test_les_lignes_qui_restent_au_foyer_sont_copiees(
    fabrique: Fabrique, foyer_seme: tuple[Personne, Personne]
) -> None:
    """C4 : ses parts, ses choix de clôture et ses versements restent au foyer ; la copie les porte aussi."""
    a, _ = foyer_seme
    sections = export(fabrique.admin, a.id)
    parts = fabrique.admin.execute(
        "select count(*) from public.depense_part where user_profile_id = %s", (a.id,)
    ).fetchone()
    assert parts is not None and len(sections["depense_part"]) == parts[0] > 0
    assert {"Loyer", "Assurance"} <= {r["libelle"] for r in sections["depense_part"]}
    assert [r["mois"] for r in sections["cloture_choix"]] == ["2026-10-01"]
    assert MARQUES_A.kcal in {r["montant_cents"] for r in sections["versement_epargne"]}
    assert [r["montant_cents"] for r in sections["saisie"]] == [1500]


def test_un_objectif_porte_sa_date_d_effet_a_paris(
    fabrique: Fabrique, foyer_seme: tuple[Personne, Personne]
) -> None:
    """E-A8 : 23 h 30 UTC le 28 mars 2026, c'est déjà le 29 à Paris."""
    a, _ = foyer_seme
    objectifs = export(fabrique.admin, a.id)["nutrition_target"]
    assert [(r["kcal"], r["effective_on"]) for r in objectifs] == [(MARQUES_A.kcal, "2026-03-29")]


def test_une_personne_sans_profil_n_a_rien_a_copier(fabrique: Fabrique) -> None:
    assert export(fabrique.admin, fabrique.compte()) == {}


def test_la_fonction_refuse_une_personne_nulle(fabrique: Fabrique) -> None:
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        fabrique.admin.execute("select * from private.export_de_la_personne(null)")


def seme_trois_ans(fabrique: Fabrique) -> tuple[UUID, Personne, Personne]:
    """Un foyer de deux semé sur trois ans : 30 charges, leurs lignes et parts de 36 mois, quatre saisies par
    ligne, trois repas par jour pour chacun. Posé en masse, sans les déclencheurs du Budget."""
    admin = fabrique.admin
    foyer = fabrique.foyer()
    a, b = fabrique.personne(foyer), fabrique.personne(foyer)
    with admin.transaction():
        admin.execute("set local session_replication_role = replica")
        admin.execute(
            """
            with charges as (
              insert into public.charge
                (household_id, libelle, montant_cents, mode, periodicite, categorie, commun, debut)
              select %(f)s, 'Charge ' || i, 1000 + i, 'fixe', 'mensuel', 'autre', i %% 3 = 0, '2024-01-01'
                from generate_series(1, 30) i
              returning id, commun),
            participants as (
              insert into public.charge_participant (charge_id, user_profile_id, household_id)
              select c.id, p, %(f)s
                from charges c cross join unnest(array[%(a)s::uuid, %(b)s::uuid]) p
               where c.commun or p = %(a)s),
            depenses as (
              insert into public.depense
                (household_id, charge_id, mois, libelle, montant_cents, source, facon, nature)
              select %(f)s, c.id, (date '2024-01-01' + make_interval(months => m))::date, 'Ligne', 1000,
                     'modele', 'fixe', 'connue'
                from charges c cross join generate_series(0, 35) m
              returning id),
            parts as (
              insert into public.depense_part
                (depense_id, user_profile_id, household_id, part_cents, part_bps)
              select d.id, %(a)s, %(f)s, 500, 5000 from depenses d)
            insert into public.saisie (id, household_id, depense_id, fait_le, montant_cents, saisi_par)
            select gen_random_uuid(), %(f)s, d.id, '2025-01-01', 250, %(a)s
              from depenses d cross join generate_series(1, 4)
            """,
            {"f": foyer, "a": a.id, "b": b.id},
        )
        admin.execute(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state)"
            " select %s, p, d::date, m, 'prevu'"
            "   from generate_series(date '2024-01-01', date '2026-12-31', interval '1 day') d"
            "  cross join unnest(array['petit_dejeuner', 'dejeuner', 'diner']) m"
            "  cross join unnest(array[%s::uuid, %s::uuid]) p",
            (foyer, a.id, b.id),
        )
    return foyer, a, b


@pytest.mark.serie("mesure une durée")
def test_trois_ans_de_donnees_se_copient_en_moins_de_cinq_secondes(fabrique: Fabrique) -> None:
    """La copie se fait dans la transaction du départ : sa durée est bornée. Seule la lecture est mesurée."""
    admin = fabrique.admin
    _, a, _ = seme_trois_ans(fabrique)
    debut = time.perf_counter()
    lignes = admin.execute("select count(*) from private.export_de_la_personne(%s)", (a.id,)).fetchone()
    duree = time.perf_counter() - debut
    assert lignes is not None and lignes[0] > 8_000
    assert duree < 5, f"copie en {duree:.2f} s"
