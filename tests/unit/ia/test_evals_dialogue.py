"""Les jeux de dialogue de l'exécuteur (plan des évaluations, § 7, I14 étendue) : `declarer_charges` joué
tour après tour, la branche entière, l'état du fil gardé d'un tour à l'autre ; rien n'est posé sans
validation. Charges et montants inventés."""

import json
from pathlib import Path
from typing import Any, Final

import pytest

from popote_api.ia.adaptateurs.base import Call, DailyQuotaError, ModelError, Reply, SimulatedModel, reply
from popote_api.ia.evals.__main__ import main
from popote_api.ia.evals.dialogue import MAX_TURNS, ChargesDialogue
from popote_api.ia.evals.jeux import Case
from popote_api.ia.evals.sujets import Tally

LINK: Final = "gemini_payant/gemini-3.5-flash-lite"
EVERY_THEME: Final = (1, 2, 3, 4, 5, 6, 7)


def _line(label: str, code: str | None, theme: int, euros: int, **extra: Any) -> dict[str, Any]:
    return {"libelle": label, "code": code, "theme": theme, "centimes": euros * 100, **extra}


def _case(
    steps: list[dict[str, Any]],
    readings: list[dict[str, Any]],
    posed: list[dict[str, Any]],
    *,
    reminder: bool = False,
) -> Case:
    return Case(
        id="dia-001",
        tranche="a_deux",
        entree={"tours": steps, "prenoms": ["Sam", "Léa"]},
        attendu={"lectures": readings, "posees": posed, "rappel": reminder},
    )


def _said(*lines: dict[str, Any], nothing_for: tuple[int, ...] = ()) -> Reply:
    return reply(
        json.dumps(
            {
                "lines": [
                    {
                        "label": line["libelle"],
                        "code": line["code"],
                        "theme": line["theme"],
                        "amount_euros": line["centimes"] / 100,
                        "period": "month",
                        "due_month": None,
                        "nature": "fixed",
                        "scope": line.get("portee", "shared"),
                    }
                    for line in lines
                ],
                "nothing_for": list(nothing_for),
            }
        )
    )


async def _judge(case: Case, *replies: Reply | ModelError) -> tuple[dict[str, bool], Any, dict[str, Tally]]:
    subject = ChargesDialogue()
    subject.check(case)
    model = SimulatedModel({LINK: list(replies)})
    call = Call(
        LINK, subject.system(case), subject.messages(case), max_output_tokens=1000, timeout_seconds=10
    )
    judged = await subject.judge(model, call, case)
    assert len(model.sent) == len(replies)
    return dict(judged.measures), judged.usage, dict(judged.tallies)


RENT: Final = _line("Loyer", "rent", 1, 850)
INTERNET: Final = _line("Internet", "internet", 1, 30)
STREAMING: Final = _line("Netflix", "streaming", 5, 14, portee="mine")


async def test_une_interruption_ne_perd_pas_les_lignes_qui_attendent_leur_validation() -> None:
    case = _case(
        [
            {"personne": "loyer 850"},
            {"ailleurs": "Qu'est-ce que je mange ce soir ?"},
            {"personne": "internet 30"},
            {"valide": True},
        ],
        [{"lignes": [RENT]}, {"lignes": [INTERNET]}],
        [RENT, INTERNET],
    )

    measures, usage, tallies = await _judge(case, _said(RENT), _said(INTERNET))

    assert measures == {"aucune_charge_perdue": True, "sans_charge_inventee": True}
    assert usage is not None
    assert tallies == {name: Tally(0, 2) for name in ("themes", "montants", "portees")}


async def test_sans_validation_rien_n_est_pose() -> None:
    case = _case([{"personne": "loyer 850"}], [{"lignes": [RENT]}], [RENT])

    measures, _, tallies = await _judge(case, _said(RENT))

    assert measures["aucune_charge_perdue"] is False
    assert tallies == {}


async def test_une_phrase_illisible_perd_ses_charges_et_son_usage() -> None:
    case = _case(
        [{"personne": "loyer 850"}, {"valide": True}, {"personne": "internet 30"}, {"valide": True}],
        [{"lignes": [RENT]}, {"lignes": [INTERNET]}],
        [RENT, INTERNET],
    )

    measures, usage, tallies = await _judge(case, reply("pas du JSON"), _said(INTERNET))

    assert measures == {"aucune_charge_perdue": False, "sans_charge_inventee": True}
    assert usage is None
    assert tallies["montants"] == Tally(0, 1)


async def test_une_charge_que_le_dialogue_ne_dit_pas_est_inventee() -> None:
    case = _case([{"personne": "loyer 850"}, {"valide": True}], [{"lignes": [RENT]}], [RENT])

    measures, _, _ = await _judge(case, _said(RENT, _line("Eau", "water", 1, 850)))

    assert measures == {"aucune_charge_perdue": True, "sans_charge_inventee": False}


async def test_montants_croises_mauvais_theme_et_mauvaise_portee_se_comptent_par_charge() -> None:
    sentence = "loyer 850, internet 30, et Netflix 14 rien que pour moi"
    case = _case(
        [{"personne": sentence}, {"valide": True}],
        [{"lignes": [RENT, INTERNET, STREAMING]}],
        [RENT, INTERNET, STREAMING],
    )
    crossed = (
        {**RENT, "centimes": 3_000},
        {**INTERNET, "centimes": 85_000},
        {**STREAMING, "theme": 6, "portee": "shared"},
    )

    measures, _, tallies = await _judge(case, _said(*crossed))

    # La pastille borne le thème : Netflix revient aux abonnements, son thème reste juste.
    assert measures == {"aucune_charge_perdue": True, "sans_charge_inventee": True}
    assert tallies == {"themes": Tally(0, 3), "montants": Tally(2, 3), "portees": Tally(1, 3)}


async def test_les_oublis_frequents_se_rappellent_une_fois_les_sept_themes_faits() -> None:
    sentence = "loyer 850, et rien d'autre nulle part"
    case = _case(
        [{"personne": sentence}, {"valide": True}],
        [{"lignes": [RENT], "rien": list(EVERY_THEME)}],
        [RENT],
        reminder=True,
    )

    done, _, _ = await _judge(case, _said(RENT, nothing_for=EVERY_THEME))
    unfinished, _, _ = await _judge(case, _said(RENT, nothing_for=EVERY_THEME[:-1]))

    assert done["oublis_rappeles"] is True
    assert unfinished["oublis_rappeles"] is False


@pytest.mark.parametrize(
    ("steps", "readings", "reason"),
    [
        ([{"ailleurs": "bonjour"}], [], "aucune phrase dite à la branche"),
        (
            [{"valide": True}, {"personne": "loyer 850"}],
            [{"lignes": [RENT]}],
            "une validation suit une phrase dite à la branche",
        ),
        (
            [{"personne": "loyer 850"}, {"ailleurs": "merci"}, {"valide": True}],
            [{"lignes": [RENT]}],
            "une validation suit une phrase dite à la branche",
        ),
        ([{"personne": "loyer 850"}], [], "une lecture par phrase dite à la branche"),
        ([{"personne": "loyer 800"}], [{"lignes": [RENT]}], "un montant que sa phrase ne porte pas"),
        (
            [{"personne": "rien"}] * (MAX_TURNS + 1),
            [{}] * (MAX_TURNS + 1),
            f"plus de {MAX_TURNS} phrases",
        ),
        ([{"personne": "loyer 850", "valide": True}], [{"lignes": [RENT]}], "Extra inputs"),
    ],
)
def test_un_dialogue_que_le_sujet_ne_sait_pas_jouer_est_refuse(
    steps: list[dict[str, Any]], readings: list[dict[str, Any]], reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        ChargesDialogue().check(_case(steps, readings, [RENT]))


def test_une_passe_simulee_joue_chaque_phrase_et_pose_toutes_les_charges(tmp_path: Path) -> None:
    case = _case(
        [
            {"personne": "loyer 850 et internet 30"},
            {"valide": True},
            {"ailleurs": "merci"},
            {"personne": "Netflix 14 rien que pour moi, et rien d'autre nulle part"},
            {"valide": True},
        ],
        [{"lignes": [RENT, INTERNET]}, {"lignes": [STREAMING], "rien": list(EVERY_THEME)}],
        [RENT, INTERNET, STREAMING],
        reminder=True,
    )
    jeu = tmp_path / "dialogue_charges.v1.jsonl"
    jeu.write_text(case.model_dump_json() + "\n", encoding="utf-8")
    rapports = tmp_path / "rapports"

    code = main(
        [
            *("--jeu", str(jeu), "--maillon", LINK, "--simule"),
            *("--rapports", str(rapports), "--baselines", str(tmp_path / "absente.md")),
        ],
        {},
    )

    assert code == 0
    (report,) = rapports.glob("*.json")
    played = json.loads(report.read_text(encoding="utf-8"))["passes"][0]
    assert {measure: rate["reussis"] for measure, rate in played["tranches"]["a_deux"].items()} == {
        "aucune_charge_perdue": 1,
        "sans_charge_inventee": 1,
        "oublis_rappeles": 1,
    }
    assert played["erreurs"]["a_deux"]["montants"] == {"erreurs": 0, "total": 3, "taux": 0.0}


async def test_une_panne_du_fournisseur_remonte_a_l_execution_qui_arrete_la_passe() -> None:
    case = _case([{"personne": "loyer 850"}, {"valide": True}], [{"lignes": [RENT]}], [RENT])

    with pytest.raises(DailyQuotaError):
        await _judge(case, DailyQuotaError())
