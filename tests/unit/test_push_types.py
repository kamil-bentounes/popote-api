"""Le registre des notifications : chaque entrée respecte les bornes de la base et de l'écran verrouillé."""

import json
import re
from string import Formatter
from typing import get_args

import pytest

from popote_api.push.charge import TAILLE_MAX, charge_utile
from popote_api.push.garde_texte import (
    JOURS_EN_LETTRES,
    PARAMETRES_AUTORISES,
    TEXTE_MAX,
    forme_le_texte,
    parametres_du_gabarit,
    verifie_le_texte,
)
from popote_api.push.types import (
    DEFINITIONS,
    MONDE_ACTIF_PAR_DEFAUT,
    Conduite,
    DefinitionDePush,
    Monde,
    TypeDePush,
)

FORME_DU_TYPE = re.compile(r"[a-z][a-z0-9_]{2,40}")
FORME_DU_MONDE = re.compile(r"[a-z][a-z0-9_]{2,40}")  # `push_setting.world`
# Le nom court de `private.push_condition_<nom>`, qui tient dans les 63 octets d'un nom de Postgres.
FORME_DE_LA_CONDITION = re.compile(r"[a-z][a-z0-9_]{2,40}")
# Les plus longues valeurs que la base laisse passer (0297) : le prénom à 40 signes, le plat à 80.
PLUS_LONGS_PARAMETRES = {
    "prenom": "x" * 40,
    "plat": "x" * 80,
    "jours": 7,
    "jours_mot": max(JOURS_EN_LETTRES.values(), key=len),
}


def gabarits(definition: DefinitionDePush) -> list[str]:
    return [definition.texte] if isinstance(definition.texte, str) else list(definition.texte.values())


def test_chaque_monde_a_une_valeur_par_defaut() -> None:
    assert set(MONDE_ACTIF_PAR_DEFAUT) == set(Monde)
    assert all(MONDE_ACTIF_PAR_DEFAUT.values())


@pytest.mark.parametrize("monde", list(Monde))
def test_la_valeur_d_un_monde_est_une_cle_acceptee_par_la_base(monde: Monde) -> None:
    assert FORME_DU_MONDE.fullmatch(monde.value)


def test_la_cle_du_registre_est_le_type_de_la_definition() -> None:
    assert all(cle == definition.type for cle, definition in DEFINITIONS.items())


def test_chaque_type_a_une_definition_et_inversement() -> None:
    assert set(DEFINITIONS) == set(TypeDePush)


@pytest.mark.parametrize("type_", list(TypeDePush))
def test_la_valeur_d_un_type_a_la_forme_de_la_base(type_: TypeDePush) -> None:
    assert FORME_DU_TYPE.fullmatch(type_.value)


@pytest.mark.parametrize("definition", DEFINITIONS.values(), ids=lambda d: d.type.value)
class TestUneDefinition:
    def test_la_duree_de_vie_est_celle_de_la_base(self, definition: DefinitionDePush) -> None:
        assert 60 <= definition.ttl_s <= 86400

    def test_le_chemin_est_interne_a_l_appli(self, definition: DefinitionDePush) -> None:
        chemin = definition.chemin
        assert chemin.startswith("/") and not chemin.startswith("//")
        assert not any(c in chemin for c in ":\\ \t\n")

    def test_le_gabarit_ne_dit_rien_d_intime(self, definition: DefinitionDePush) -> None:
        for gabarit in gabarits(definition):
            assert gabarit
            verifie_le_texte(gabarit)

    def test_un_texte_constant_tient_en_quatre_vingts_signes(self, definition: DefinitionDePush) -> None:
        for gabarit in gabarits(definition):
            assert parametres_du_gabarit(gabarit) or len(gabarit) <= 80

    def test_le_plus_long_texte_forme_reste_sous_la_borne_du_garde_fou(
        self, definition: DefinitionDePush
    ) -> None:
        for gabarit in gabarits(definition):
            assert len(gabarit.format_map(PLUS_LONGS_PARAMETRES)) <= TEXTE_MAX

    def test_le_gabarit_ne_nomme_que_des_parametres_autorises_sans_conversion(
        self, definition: DefinitionDePush
    ) -> None:
        for gabarit in gabarits(definition):
            for _, nom, format_, conversion in Formatter().parse(gabarit):
                assert nom is None or (nom in PARAMETRES_AUTORISES and not format_ and conversion is None)

    def test_le_plus_long_texte_forme_tient_dans_la_charge(self, definition: DefinitionDePush) -> None:
        # Quatre octets par signe, la borne du texte formé : aucun paramètre ne peut faire déborder la charge.
        charge = charge_utile("\U0001f600" * TEXTE_MAX, definition.chemin, "https://" + "x" * 60 + ".fr")
        assert len(charge) <= TAILLE_MAX
        assert json.loads(charge)["notification"]["body"] == "\U0001f600" * TEXTE_MAX

    def test_l_urgence_est_connue(self, definition: DefinitionDePush) -> None:
        assert definition.urgence in {"very-low", "low", "normal", "high"}

    def test_le_sujet_des_envois_d_un_type_regle_est_son_monde(self, definition: DefinitionDePush) -> None:
        # Hors d'un monde : la cuisine (jamais coupée), l'essai (demandé) ; l'accès à la banque n'a pas
        # d'interrupteur (sans lui, la lecture s'arrêterait en silence) mais se range sous le Budget.
        if definition.type is TypeDePush.BUDGET_ACCES_BANQUE:
            attendu = {"budget"}
        elif definition.type in {TypeDePush.IA_RAPPORT, TypeDePush.IA_SOLDE, TypeDePush.IA_MAILLON}:
            attendu = {"assistant"}
        else:
            attendu = {definition.monde.value} if definition.monde else {"kitchen", "test"}
        assert definition.sujet_des_envois in attendu

    def test_la_conduite_aux_heures_calmes_est_connue(self, definition: DefinitionDePush) -> None:
        assert definition.aux_heures_calmes in get_args(Conduite)

    def test_la_condition_est_un_nom_court_de_fonction(self, definition: DefinitionDePush) -> None:
        assert definition.condition is None or FORME_DE_LA_CONDITION.fullmatch(definition.condition)


def test_une_definition_qui_oublie_sa_conduite_aux_heures_calmes_ne_se_construit_pas() -> None:
    with pytest.raises(TypeError, match="aux_heures_calmes"):
        DefinitionDePush(  # type: ignore[call-arg]
            type=TypeDePush.ESSAI,
            texte="Sans conduite.",
            chemin="/",
            ttl_s=300,
            urgence="normal",
            monde=None,
            une_par_jour=False,
            sujet_des_envois="test",
        )


def test_une_definition_a_laquelle_manque_une_forme_du_texte_ne_se_construit_pas() -> None:
    with pytest.raises(ValueError, match="un_autre_jour"):
        DefinitionDePush(
            type=TypeDePush.RELANCE_DES_JOURNEES,
            texte={"hier": "Hier.", "plusieurs": "{jours_mot} jours."},
            chemin="/semaine",
            ttl_s=300,
            urgence="normal",
            monde=Monde.SEMAINE,
            aux_heures_calmes="abandonner",
            une_par_jour=True,
            sujet_des_envois="week",
        )


def test_l_essai_part_toujours_et_tout_de_suite() -> None:
    essai = DEFINITIONS[TypeDePush.ESSAI]
    assert (essai.monde, essai.aux_heures_calmes, essai.une_par_jour, essai.condition) == (
        None,
        "passer",
        False,
        None,
    )


def test_l_arrivee_dans_le_foyer_attend_le_matin_sous_le_sujet_du_foyer() -> None:
    arrivee = DEFINITIONS[TypeDePush.FOYER_ARRIVEE]
    assert arrivee.type.value == "household_member_joined"
    assert (arrivee.texte, arrivee.chemin) == ("Quelqu'un a rejoint ton foyer.", "/foyer")
    # La durée de vie qu'en donne la mise en file (0297) : un jour.
    assert arrivee.ttl_s == 86400
    assert (arrivee.monde, arrivee.sujet_des_envois) == (Monde.FOYER, "household")
    assert (arrivee.aux_heures_calmes, arrivee.une_par_jour, arrivee.condition) == ("differer", False, None)


def test_la_relance_des_journees_est_de_la_semaine_une_par_jour_et_abandonnee_la_nuit() -> None:
    relance = DEFINITIONS[TypeDePush.RELANCE_DES_JOURNEES]
    assert relance.type.value == "day_reminder"
    assert (relance.monde, relance.sujet_des_envois, relance.chemin) == (Monde.SEMAINE, "week", "/semaine")
    assert (relance.aux_heures_calmes, relance.une_par_jour) == ("abandonner", True)
    assert relance.condition == "relance_des_journees"
    # Mise en file pour 10 h, elle vit jusqu'à 22 h de Paris (0298).
    assert relance.ttl_s == 12 * 3600


@pytest.mark.parametrize(
    ("parametres", "attendu"),
    [
        (
            {"forme": "hier", "prenom": "Léa", "jours": 1},
            "Hier est tout vide dans ton carnet, Léa ! Dis-moi ce que tu as mangé, même si c'était un chili.",
        ),
        (
            {"forme": "un_autre_jour", "prenom": "Léa", "jours": 1},
            "Une journée est vide dans ton carnet, Léa : on la remplit ensemble ?",
        ),
        (
            {"forme": "plusieurs", "prenom": "Léa", "jours": 3},
            "Trois journées sont vides dans ton carnet, Léa : on les remplit ensemble ?",
        ),
    ],
    ids=["hier", "un_autre_jour", "plusieurs"],
)
def test_la_relance_des_journees_a_trois_formes(parametres: dict[str, object], attendu: str) -> None:
    assert forme_le_texte(DEFINITIONS[TypeDePush.RELANCE_DES_JOURNEES].texte, parametres) == attendu


@pytest.mark.parametrize(
    ("type_", "monde", "chemin", "ttl_s", "condition", "parametres", "texte"),
    [
        pytest.param(
            "fridge_take_out",
            Monde.FRIGO,
            "/frigo?arrivee=sortir",
            3 * 3600,
            "rappel_a_sortir",
            {"prenom": "Léa", "plat": "curry"},
            "Léa, le curry dort au congélateur. Réveille-le ce soir pour demain !",
            id="a_sortir",
        ),
        pytest.param(
            "fridge_last_day",
            Monde.FRIGO,
            "/frigo",
            12 * 3600,
            "rappel_du_dernier_jour",
            {"prenom": "Léa", "plat": "Lasagnes"},
            "Lasagnes fête son dernier jour au frigo. Un dernier repas, Léa ?",
            id="dernier_jour",
        ),
        pytest.param(
            "week_empty",
            Monde.SEMAINE,
            "/semaine",
            4 * 3600,
            "rappel_de_la_semaine_vide",
            {"prenom": "Léa"},
            "Léa, ta semaine est encore blanche. Il reste des parts à placer !",
            id="semaine_vide",
        ),
    ],
)
def test_les_rappels_du_frigo_et_de_la_semaine_sont_abandonnes_la_nuit_et_relus_a_l_envoi(
    type_: str,
    monde: Monde,
    chemin: str,
    ttl_s: int,
    condition: str,
    parametres: dict[str, object],
    texte: str,
) -> None:
    definition = DEFINITIONS[TypeDePush(type_)]
    assert (definition.monde, definition.sujet_des_envois, definition.chemin) == (monde, monde.value, chemin)
    # Mis en file à l'heure pile (0461) : « À sortir » et « Semaine vide » vivent jusqu'à 22 h de Paris.
    assert definition.ttl_s == ttl_s
    assert (definition.aux_heures_calmes, definition.une_par_jour, definition.condition) == (
        "abandonner",
        True,
        condition,
    )
    assert forme_le_texte(definition.texte, parametres) == texte


@pytest.mark.parametrize(
    ("type_", "texte"),
    [
        ("report_fixed", "Un bug que tu as signalé est réparé."),
        ("report_answered", "Ton signalement a une réponse."),
    ],
)
def test_les_nouvelles_d_un_signalement_attendent_le_matin_sous_le_sujet_du_foyer(
    type_: str, texte: str
) -> None:
    definition = DEFINITIONS[TypeDePush(type_)]
    assert (definition.texte, definition.chemin) == (texte, "/reglages/aide")
    # La durée de vie qu'en donne la mise en file (`owner_passe`, 0306) : un jour.
    assert definition.ttl_s == 86400
    assert (definition.monde, definition.sujet_des_envois) == (Monde.FOYER, "household")
    assert (definition.aux_heures_calmes, definition.une_par_jour, definition.condition) == (
        "differer",
        False,
        None,
    )


# Le Budget : un seul interrupteur, et aucun texte ne dit un montant (spec Budget § 16).
@pytest.mark.parametrize(
    ("type_", "texte", "ttl_s", "une_par_jour", "condition"),
    [
        (
            "budget_transfer_due",
            "Bientôt le 1er : ton virement est prêt.",
            12 * 3600,
            False,
            "budget_virement_a_faire",
        ),
        (
            "budget_transfer_late",
            "Ton virement du mois n'est pas encore arrivé. On s'y met ?",
            12 * 3600,
            False,
            "budget_virement_en_retard",
        ),
        (
            "budget_transfer_nudge",
            "{prenom} te fait un petit signe : ton virement t'attend.",
            24 * 3600,
            True,
            "budget_virement_non_recu",
        ),
        (
            "budget_partner_transferred",
            "{prenom} a fait son virement. À toi !",
            12 * 3600,
            False,
            "budget_l_autre_a_vire",
        ),
    ],
)
def test_un_rappel_de_virement_attend_le_matin_sous_le_sujet_du_budget(
    type_: str, texte: str, ttl_s: int, une_par_jour: bool, condition: str
) -> None:
    definition = DEFINITIONS[TypeDePush(type_)]
    assert (definition.texte, definition.chemin, definition.ttl_s) == (texte, "/budget", ttl_s)
    assert (definition.monde, definition.sujet_des_envois, definition.urgence) == (
        Monde.BUDGET,
        "budget",
        "normal",
    )
    assert (definition.aux_heures_calmes, definition.une_par_jour, definition.condition) == (
        "differer",
        une_par_jour,
        condition,
    )


@pytest.mark.parametrize(
    ("type_", "texte", "chemin", "ttl_s", "monde", "conduite", "condition"),
    [
        (
            "budget_share_to_confirm",
            "{prenom} a posé le budget. À toi de dire si ça te va !",
            "/budget",
            24 * 3600,
            Monde.BUDGET,
            "differer",
            "budget_a_confirmer",
        ),
        (
            "budget_to_sort",
            "Quelques opérations t'attendent. Deux minutes, promis.",
            "/budget/operations",
            10 * 3600,
            Monde.BUDGET,
            "abandonner",
            "budget_a_ranger",
        ),
        (
            "budget_bank_access",
            "Ta banque va te redemander ton accord. Un petit tour chez elle ?",
            "/budget/reglages",
            24 * 3600,
            None,
            "differer",
            "budget_acces_a_renouveler",
        ),
        (
            "budget_month_review",
            "Le mois est dans la boîte : on fait le point ensemble ?",
            "/budget/point",
            12 * 3600,
            Monde.BUDGET,
            "differer",
            "budget_point_a_faire",
        ),
        (
            "budget_proposal",
            "{prenom} te propose quelque chose : jette un œil !",
            "/budget",
            24 * 3600,
            Monde.BUDGET,
            "differer",
            "budget_proposition_ouverte",
        ),
    ],
)
def test_les_autres_notifications_du_budget_suivent_la_spec(
    type_: str, texte: str, chemin: str, ttl_s: int, monde: Monde | None, conduite: str, condition: str
) -> None:
    definition = DEFINITIONS[TypeDePush(type_)]
    assert (definition.texte, definition.chemin, definition.ttl_s) == (texte, chemin, ttl_s)
    assert (definition.monde, definition.sujet_des_envois, definition.urgence) == (monde, "budget", "normal")
    assert (definition.aux_heures_calmes, definition.une_par_jour, definition.condition) == (
        conduite,
        False,
        condition,
    )


@pytest.mark.parametrize(
    "type_",
    [type_ for type_ in TypeDePush if type_.value.startswith("budget_")],
    ids=lambda type_: type_.value,
)
def test_un_texte_du_budget_ne_nomme_que_l_autre_membre(type_: TypeDePush) -> None:
    texte = DEFINITIONS[type_].texte
    assert isinstance(texte, str)
    assert parametres_du_gabarit(texte) <= {"prenom"}
    if parametres_du_gabarit(texte):
        assert forme_le_texte(texte, {"prenom": "Léa"}).startswith("Léa ")


def test_le_rapport_de_la_semaine_previent_le_proprietaire_sans_interrupteur_et_attend_le_matin() -> None:
    definition = DEFINITIONS[TypeDePush("ai_weekly_report")]
    assert (definition.texte, definition.chemin) == (
        "Le rapport de la semaine de l'assistant est prêt.",
        "/reglages/popote",
    )
    # La durée de vie qu'en donne la mise en file (`ops/ia_rapport_hebdo.py`) : un jour.
    assert definition.ttl_s == 86400
    assert (definition.monde, definition.sujet_des_envois) == (None, "assistant")
    assert (definition.aux_heures_calmes, definition.une_par_jour, definition.condition) == (
        "differer",
        False,
        None,
    )


@pytest.mark.parametrize(
    ("type_", "texte"),
    [
        ("ai_balance_low", "Le solde de l'assistant est bas ou épuisé : pense à le recharger."),
        ("ai_link_alert", "Un modèle de l'assistant est à vérifier : une alerte est ouverte."),
    ],
)
def test_une_alerte_de_l_assistant_previent_le_proprietaire_sans_interrupteur_et_attend_le_matin(
    type_: str, texte: str
) -> None:
    definition = DEFINITIONS[TypeDePush(type_)]
    assert (definition.texte, definition.chemin) == (texte, "/reglages/popote")
    # La durée de vie qu'en donne la mise en file (0583) : un jour.
    assert definition.ttl_s == 86400
    assert (definition.monde, definition.sujet_des_envois) == (None, "assistant")
    assert (definition.aux_heures_calmes, definition.une_par_jour, definition.condition) == (
        "differer",
        False,
        None,
    )
