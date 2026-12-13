"""Les textes du mode réduit et du repos (plan socle 0.5 IA, I17e, § 7 du routeur) : fabriqués par le serveur,
avec le nom venu de la configuration, le reste et les heures venus des compteurs. Données inventées."""

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from popote_api.ia import mode_reduit
from popote_api.ia.llm_config import load_llm_config
from popote_api.ia.mode_reduit import Reduced, announcement, rest_notice

# Un vendredi à Paris (UTC+1) ; le 29 mars 2027, Paris passe à l'heure d'été (UTC+2).
NOW = datetime(2026, 11, 20, 10, 30, tzinfo=UTC)


def reduced(**changes: object) -> Reduced:
    values: dict[str, object] = {
        "served_by": "Un service (petit-modele)",
        "reason": "day",
        "remaining_today": 12,
        "remaining_until": datetime(2026, 11, 21, 8, tzinfo=UTC),
        "back_at": datetime(2026, 11, 21, 5, tzinfo=UTC),
    }
    return Reduced(**(values | changes))  # type: ignore[arg-type]


def test_le_mode_reduit_dit_le_nom_le_reste_et_les_heures_des_compteurs() -> None:
    assert announcement(reduced(), NOW) == (
        "Je suis en mode réduit. Je réponds avec un autre modèle (Un service (petit-modele)) ; il me reste "
        "12 réponses d'ici demain à 9 h. Retour à la normale demain à 6 h."
    )


@pytest.mark.parametrize(
    ("remaining", "expected"),
    [(1, "il me reste 1 réponse d'ici"), (0, "il ne me reste plus de réponse d'ici")],
)
def test_le_reste_s_accorde_et_dit_la_derniere_reponse(remaining: int, expected: str) -> None:
    assert expected in announcement(reduced(remaining_today=remaining), NOW)


def test_sans_compteur_d_un_jour_le_reste_ne_se_devine_pas() -> None:
    text = announcement(reduced(remaining_today=None, remaining_until=None), NOW)

    assert text == (
        "Je suis en mode réduit. Je réponds avec un autre modèle (Un service (petit-modele)). "
        "Retour à la normale demain à 6 h."
    )


def test_sans_heure_de_retour_le_mode_reduit_n_en_promet_aucune() -> None:
    assert announcement(reduced(back_at=None), NOW).endswith("d'ici demain à 9 h.")


@pytest.mark.parametrize(
    ("back_at", "expected"),
    [
        (datetime(2026, 11, 20, 13, 0, tzinfo=UTC), "Je me repose. De retour à 14 h."),
        (datetime(2026, 11, 20, 13, 5, tzinfo=UTC), "Je me repose. De retour à 14 h 05."),
        (datetime(2026, 11, 20, 23, 0, tzinfo=UTC), "Je me repose. De retour à minuit."),
        (datetime(2026, 11, 21, 5, 0, tzinfo=UTC), "Je me repose. De retour demain à 6 h."),
        (datetime(2026, 11, 23, 5, 0, tzinfo=UTC), "Je me repose. De retour lundi à 6 h."),
        (datetime(2026, 12, 1, 5, 0, tzinfo=UTC), "Je me repose. De retour le 1er décembre à 6 h."),
        (datetime(2026, 11, 22, 23, 0, tzinfo=UTC), "Je me repose. De retour dimanche à minuit."),
        (datetime(2027, 4, 1, 4, 0, tzinfo=UTC), "Je me repose. De retour le 1er avril à 6 h."),
        (None, "Je me repose pour le moment."),
    ],
)
def test_le_repos_dit_l_heure_de_retour_a_l_heure_de_paris(back_at: datetime | None, expected: str) -> None:
    assert rest_notice(back_at, NOW) == expected


def test_le_jour_se_compte_a_paris_et_non_en_utc() -> None:
    # 23 h 30 à Paris le 20 : minuit et demie UTC du 21 est encore le 21 à Paris, « demain ».
    late = datetime(2026, 11, 20, 22, 30, tzinfo=UTC)

    assert (
        rest_notice(datetime(2026, 11, 20, 23, 30, tzinfo=UTC), late)
        == "Je me repose. De retour demain à 0 h 30."
    )


def test_aucun_nom_de_fournisseur_n_est_ecrit_dans_le_code_du_mode_reduit() -> None:
    labels = {provider.label for provider in load_llm_config().providers.values()}
    names = {word for label in labels for word in re.findall(r"[A-Z][a-z]+", label)}
    source = Path(mode_reduit.__file__).read_text(encoding="utf-8")

    assert names and not {name for name in names if name in source}
