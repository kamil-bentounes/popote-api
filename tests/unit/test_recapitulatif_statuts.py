"""Ce qu'aucun banc d'intégration ne provoque : les statuts de `public.popote_disponible_pour_moi` (0464,
0465) et Popote indisponible pendant la lecture.

`popote_au_repos` : remplacer la disponibilité de Popote dérangerait les autres bancs. La route le
traduit avant de lire la phrase ou les photos, et un statut qu'elle ne connaît pas est une faute de
programmation, jamais une réponse. Une limite atteinte pendant la lecture rend `429 limite_assistant` et
l'heure du retour ; une panne, `503`.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from PIL import Image
from starlette.types import Message

from popote_api.api.recapitulatif import create_stock_photo_recap, create_stock_recap
from popote_api.errors import Probleme
from popote_api.ia.routeur import Unavailable, UnavailableReason
from popote_api.infra.photos import PreparedPhoto
from popote_api.schemas.recapitulatif import PhotoDraft, PhotoKind, RecapDraft, StockRecapRequest

MAINTENANT = datetime(2026, 11, 20, 18, 0, tzinfo=UTC)
FOYER = UUID("00000000-0000-4000-8000-0000000000f0")
DISPONIBLE = {"status": "ok", "household_id": str(FOYER), "member_names": ["Léa", "Sam"]}


class CurseurFaux:
    def __init__(self, resultat: dict[str, Any]) -> None:
        self.resultat = resultat

    async def execute(self, requete: object, parametres: object = None) -> None:
        pass

    async def fetchone(self) -> dict[str, Any]:
        return {"result": self.resultat}


class BaseFausse:
    def __init__(self, resultat: dict[str, Any]) -> None:
        self.resultat = resultat

    @asynccontextmanager
    async def personne(self, personne_id: UUID) -> AsyncIterator[CurseurFaux]:
        yield CurseurFaux(self.resultat)


class LecteurQuiNeDoitPasLire:
    async def read(
        self, text: str, *, household_id: UUID, person_id: UUID, recap_id: UUID, member_names: tuple[str, ...]
    ) -> RecapDraft:
        pytest.fail("La phrase ne se lit pas quand Popote ne le peut pas.")


@dataclass
class LecteurIndisponible:
    issue: Unavailable
    foyers: list[tuple[UUID, tuple[str, ...]]] = field(default_factory=list)

    async def read(
        self, text: str, *, household_id: UUID, person_id: UUID, recap_id: UUID, member_names: tuple[str, ...]
    ) -> Unavailable:
        self.foyers.append((household_id, member_names))
        return self.issue


async def range_avec(
    disponibilite: dict[str, Any], lecteur: LecteurIndisponible | LecteurQuiNeDoitPasLire | None = None
) -> None:
    app = FastAPI()
    app.state.base = BaseFausse(disponibilite)
    app.state.horloge = lambda: MAINTENANT
    app.state.stock_recap_reader = lecteur or LecteurQuiNeDoitPasLire()
    corps = StockRecapRequest.model_validate({"id": str(uuid4()), "text": "deux yaourts"})
    await create_stock_recap(corps, Request({"type": "http", "app": app}), SimpleNamespace(id=uuid4()))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("back_at", "attendu"), [("2026-11-14T18:30:00+00:00", "2026-11-14T18:30:00Z"), (None, None)]
)
async def test_popote_au_repos_dit_quand_elle_revient_sans_lire_la_phrase(
    back_at: str | None, attendu: str | None
) -> None:
    with pytest.raises(Probleme) as refus:
        await range_avec({"status": "popote_au_repos", "back_at": back_at})

    assert (refus.value.status, refus.value.code) == (409, "popote_au_repos")
    assert refus.value.extensions == {"back_at": attendu}


async def test_un_statut_inconnu_est_une_faute_de_programmation() -> None:
    with pytest.raises(RuntimeError, match="statut_venu_d_ailleurs"):
        await range_avec({"status": "statut_venu_d_ailleurs"})


@pytest.mark.parametrize(
    ("back_at", "attendu", "attente"),
    [
        (datetime(2026, 11, 21, 5, 0, tzinfo=UTC), "2026-11-21T05:00:00Z", "39600"),
        # Une fraction de seconde compte pour une seconde entière ; un retour déjà passé, pour une.
        (datetime(2026, 11, 20, 18, 0, 1, 500_000, tzinfo=UTC), "2026-11-20T18:00:01.500000Z", "2"),
        (datetime(2026, 11, 20, 17, 0, tzinfo=UTC), "2026-11-20T17:00:00Z", "1"),
    ],
)
async def test_une_limite_atteinte_pendant_la_lecture_dit_quand_popote_revient(
    back_at: datetime, attendu: str, attente: str
) -> None:
    lecteur = LecteurIndisponible(Unavailable("repas_dit", UnavailableReason.LIMIT, back_at))

    with pytest.raises(Probleme) as refus:
        await range_avec(DISPONIBLE, lecteur)

    assert (refus.value.status, refus.value.code) == (429, "limite_assistant")
    assert refus.value.extensions == {"back_at": attendu}
    assert refus.value.headers == {"Retry-After": attente}


async def test_une_limite_sans_heure_de_retour_ne_dit_pas_quand_reessayer() -> None:
    lecteur = LecteurIndisponible(Unavailable("repas_dit", UnavailableReason.LIMIT, None))

    with pytest.raises(Probleme) as refus:
        await range_avec(DISPONIBLE, lecteur)

    assert (refus.value.status, refus.value.code, refus.value.headers) == (429, "limite_assistant", None)
    assert refus.value.extensions == {"back_at": None}


@pytest.mark.parametrize(
    ("raison", "code"),
    [
        (UnavailableReason.OUTAGE, "lecture_indisponible"),
        (UnavailableReason.CUT, "lecture_indisponible"),
        (UnavailableReason.IMPOSSIBLE, "pas_encore_possible"),
    ],
)
async def test_popote_qui_ne_peut_pas_lire_rend_503(raison: UnavailableReason, code: str) -> None:
    lecteur = LecteurIndisponible(Unavailable("repas_dit", raison, None))

    with pytest.raises(Probleme) as refus:
        await range_avec(DISPONIBLE, lecteur)

    assert (refus.value.status, refus.value.code) == (503, code)


async def test_le_lecteur_recoit_le_foyer_et_ses_prenoms() -> None:
    lecteur = LecteurIndisponible(Unavailable("repas_dit", UnavailableReason.OUTAGE, None))

    with pytest.raises(Probleme):
        await range_avec(DISPONIBLE, lecteur)

    assert lecteur.foyers == [(FOYER, ("Léa", "Sam"))]


# La photo (S11) : les mêmes statuts, dits de la photo, et rien n'est lu du formulaire quand Popote se repose.

FRONTIERE = "frontiere-de-sam"


def formulaire_d_une_photo() -> bytes:
    photo = BytesIO()
    Image.new("RGB", (8, 8), "orange").save(photo, format="JPEG")
    return (
        (
            f'--{FRONTIERE}\r\nContent-Disposition: form-data; name="kind"\r\n\r\nfridge\r\n'
            f'--{FRONTIERE}\r\nContent-Disposition: form-data; name="photo"; filename="frigo.jpg"\r\n\r\n'
        ).encode()
        + photo.getvalue()
        + f"\r\n--{FRONTIERE}--\r\n".encode()
    )


@dataclass
class LecteurDePhotoIndisponible:
    issue: Unavailable

    async def read(
        self,
        photos: tuple[PreparedPhoto, ...],
        kind: PhotoKind,
        *,
        household_id: UUID,
        person_id: UUID,
        recap_id: UUID,
        member_names: tuple[str, ...],
    ) -> Unavailable:
        return self.issue


class LecteurDePhotoQuiNeDoitPasLire:
    async def read(
        self,
        photos: tuple[PreparedPhoto, ...],
        kind: PhotoKind,
        *,
        household_id: UUID,
        person_id: UUID,
        recap_id: UUID,
        member_names: tuple[str, ...],
    ) -> PhotoDraft:
        pytest.fail("La photo ne se lit pas quand Popote ne le peut pas.")


async def photographie_avec(
    disponibilite: dict[str, Any],
    lecteur: LecteurDePhotoIndisponible | LecteurDePhotoQuiNeDoitPasLire,
    *,
    formulaire_lisible: bool = True,
) -> None:
    app = FastAPI()
    app.state.base = BaseFausse(disponibilite)
    app.state.horloge = lambda: MAINTENANT
    app.state.stock_photo_reader = lecteur

    async def recoit() -> Message:
        if not formulaire_lisible:
            pytest.fail("Le formulaire ne se lit pas quand Popote ne le peut pas.")
        return {"type": "http.request", "body": formulaire_d_une_photo(), "more_body": False}

    scope = {
        "type": "http",
        "app": app,
        "headers": [(b"content-type", f"multipart/form-data; boundary={FRONTIERE}".encode())],
    }
    await create_stock_photo_recap(Request(scope, recoit), SimpleNamespace(id=uuid4()))  # type: ignore[arg-type]


async def test_popote_au_repos_ne_lit_ni_le_formulaire_ni_la_photo() -> None:
    with pytest.raises(Probleme) as refus:
        await photographie_avec(
            {"status": "popote_au_repos", "back_at": None},
            LecteurDePhotoQuiNeDoitPasLire(),
            formulaire_lisible=False,
        )

    assert (refus.value.status, refus.value.code) == (409, "popote_au_repos")
    assert refus.value.detail == "Popote se repose : elle ne peut pas lire ta photo pour l'instant."


async def test_une_limite_atteinte_pendant_la_lecture_d_une_photo_dit_quand_popote_revient() -> None:
    lecteur = LecteurDePhotoIndisponible(
        Unavailable("lire_frigo", UnavailableReason.LIMIT, datetime(2026, 11, 21, 5, 0, tzinfo=UTC))
    )

    with pytest.raises(Probleme) as refus:
        await photographie_avec(DISPONIBLE, lecteur)

    assert (refus.value.status, refus.value.code) == (429, "limite_assistant")
    assert refus.value.detail == "Popote a atteint sa limite : elle pourra lire ta photo à son retour."
    assert refus.value.extensions == {"back_at": "2026-11-21T05:00:00Z"}
    assert refus.value.headers == {"Retry-After": "39600"}


@pytest.mark.parametrize(
    ("raison", "code"),
    [
        (UnavailableReason.OUTAGE, "lecture_indisponible"),
        (UnavailableReason.CUT, "lecture_indisponible"),
        (UnavailableReason.IMPOSSIBLE, "pas_encore_possible"),
    ],
)
async def test_popote_qui_ne_peut_pas_lire_une_photo_rend_503(raison: UnavailableReason, code: str) -> None:
    lecteur = LecteurDePhotoIndisponible(Unavailable("lire_frigo", raison, None))

    with pytest.raises(Probleme) as refus:
        await photographie_avec(DISPONIBLE, lecteur)

    assert (refus.value.status, refus.value.code) == (503, code)
