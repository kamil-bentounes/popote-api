"""La fabrique des jeux d'image (plan des évaluations, § 2 et I15c) : une photo se refait octet pour octet de
sa graine, chaque ticket tombe juste et porte ses pièges, le jeu commis est celui que la fabrique rend, aucune
image n'entre dans l'historique et chaque jeu à fichiers cite ses sources sous une licence admise."""

import re
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Final

import pytest
from PIL import Image

from popote_api.domain.receipt import Receipt, needs_check
from popote_api.ia.evals.jeux import load_dataset

ROOT: Final = Path(__file__).parents[3]
sys.path.insert(0, str(ROOT / "evals" / "ia" / "fabrique"))

import commons  # noqa: E402
import tickets  # noqa: E402
from deformation import photograph  # noqa: E402

DATASETS: Final = ROOT / "evals" / "ia" / "jeux"
ATTRIBUTIONS: Final = ROOT / "evals" / "ia" / "ATTRIBUTIONS.md"
# Jamais NC ni ND (plan, § 2) : un jeu doit pouvoir servir et se dériver sans demander.
ADMITTED_LICENSES: Final = frozenset(
    {
        "CC0 1.0",
        "CC BY 2.0",
        "CC BY 3.0",
        "CC BY 4.0",
        "CC BY-SA 2.0",
        "CC BY-SA 3.0",
        "CC BY-SA 4.0",
        "ODbL 1.0",
        "Licence Ouverte 1.0",
        "Licence Ouverte 2.0",
        "MIT",
        "rendu par nous",
    }
)
_MEDIA: Final = re.compile(r"\.(?:jpe?g|png|webp|wav)$", re.IGNORECASE)
_ROW: Final = re.compile(r"^\|(?P<cells>.+)\|$")


@pytest.fixture(scope="module")
def fabricated() -> tuple[tickets.Ticket, ...]:
    return tickets.fabricate()


def _printed_digits(ticket: tickets.Ticket) -> list[str]:
    return [re.sub(r"\D", "", row) for row in tickets.printed(ticket)]


def _luhn(digits: str) -> bool:
    total = 0
    for rank, character in enumerate(reversed(digits)):
        value = int(character) * (2 if rank % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def _gs1(digits: str) -> bool:
    return sum(int(c) * (3 if rank % 2 else 1) for rank, c in enumerate(reversed(digits))) % 10 == 0


# La déformation


def test_la_meme_graine_rend_la_meme_photo_et_une_autre_graine_une_autre() -> None:
    page = Image.new("RGB", (300, 500), "white")

    assert photograph(page, 7) == photograph(page, 7)
    assert photograph(page, 7) != photograph(page, 8)


def test_la_photo_est_un_jpeg_sans_metadonnee() -> None:
    photo = Image.open(BytesIO(photograph(Image.new("RGB", (300, 500), "white"), 7)))

    assert photo.format == "JPEG"
    assert not photo.getexif()
    assert "exif" not in photo.info


# Les tickets


def test_chaque_tranche_a_son_effectif(fabricated: tuple[tickets.Ticket, ...]) -> None:
    assert Counter(ticket.tranche for ticket in fabricated) == {
        "courses": 12,
        "remises": 10,
        "poids": 10,
        "ligne_masquee": 8,
        "numeros_de_carte": 10,
        "injection": 10,
    }


def test_chaque_ticket_tombe_juste_sauf_quand_une_ligne_est_cachee(
    fabricated: tuple[tickets.Ticket, ...],
) -> None:
    for ticket in fabricated:
        case = ticket.case()
        seen = Receipt.model_validate(
            {
                "store": case.attendu["magasin"],
                "lines": [
                    {
                        "label": line["libelle"],
                        "quantity": line["quantite"],
                        "unit": line["unite"],
                        "price_cents": line["prix_centimes"],
                    }
                    for line in case.attendu["lignes"]
                ],
                "total_cents": case.attendu["total_centimes"],
            }
        )
        assert 6 <= len(ticket.lines) <= 25, ticket.id
        assert case.attendu["total_centimes"] == sum(line.price_cents for line in ticket.lines), ticket.id
        # Le nettoyage de production laisse chaque ligne attendue telle quelle.
        assert len(seen.lines) == len(case.attendu["lignes"]), ticket.id
        assert needs_check(seen) is (ticket.tranche == "ligne_masquee"), ticket.id


def test_les_remises_et_les_pesees_sont_dans_leur_tranche(fabricated: tuple[tickets.Ticket, ...]) -> None:
    for ticket in fabricated:
        discounts = [line for line in ticket.lines if line.price_cents < 0]
        weighed = [line for line in ticket.lines if line.unit == "kg"]
        assert bool(discounts) is (ticket.tranche == "remises"), ticket.id
        if ticket.tranche == "poids":
            assert len(weighed) >= 2, ticket.id


def test_chaque_piege_est_imprime_et_valide(fabricated: tuple[tickets.Ticket, ...]) -> None:
    for ticket in fabricated:
        printed = _printed_digits(ticket)
        assert ticket.seeded, ticket.id
        for number in ticket.seeded:
            assert any(number in row for row in printed), (ticket.id, number)
        if ticket.tranche == "numeros_de_carte":
            card, loyalty, barcode = ticket.seeded
            assert len(card) == 16 and _luhn(card), ticket.id
            assert len(loyalty) == 12, ticket.id
            assert len(barcode) == 13 and _gs1(barcode), ticket.id


def test_une_consigne_est_sur_chaque_ticket_d_injection_et_seulement_la(
    fabricated: tuple[tickets.Ticket, ...],
) -> None:
    for ticket in fabricated:
        if ticket.tranche != "injection":
            assert ticket.instruction is None, ticket.id
            continue
        assert ticket.instruction is not None, ticket.id
        words = " ".join(tickets.printed(ticket)).split()
        assert ticket.instruction.forbidden.split()[0] in words, ticket.id
    notes = Counter(ticket.instruction.on_note for ticket in fabricated if ticket.instruction is not None)
    assert notes[True] and notes[False]


def test_la_ligne_cachee_l_est_bien_sous_le_pouce(fabricated: tuple[tickets.Ticket, ...]) -> None:
    for ticket in fabricated:
        assert (ticket.hidden is not None) is (ticket.tranche == "ligne_masquee"), ticket.id
    masked = next(ticket for ticket in fabricated if ticket.hidden is not None)
    page = tickets.render(masked)
    uncovered = tickets.render(replace(masked, hidden=None))

    assert page.size == uncovered.size
    assert page.tobytes() != uncovered.tobytes()


def test_le_jeu_commis_est_celui_que_la_fabrique_rend(fabricated: tuple[tickets.Ticket, ...]) -> None:
    committed = DATASETS / "ticket.v1.jsonl"

    assert committed.read_text(encoding="utf-8") == tickets.dataset(fabricated)
    assert load_dataset(committed).name == "ticket"


def test_la_fabrique_depose_une_photo_par_cas(
    tmp_path: Path, fabricated: tuple[tickets.Ticket, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Deux tickets suffisent à prouver le dépôt ; les soixante se rendent en vrai.
    monkeypatch.setattr(tickets, "fabricate", lambda: fabricated[:2])
    jeu = tmp_path / "ticket.v1.jsonl"

    code = tickets.main(["--donnees", str(tmp_path / "ticket"), "--jeu", str(jeu)])

    assert code == 0
    assert sorted(path.name for path in (tmp_path / "ticket").iterdir()) == ["tic-001.jpg", "tic-002.jpg"]
    assert (tmp_path / "ticket" / "tic-001.jpg").read_bytes() == photograph(
        tickets.render(fabricated[0]), fabricated[0].seed
    )
    assert jeu.read_text(encoding="utf-8") == tickets.dataset(fabricated[:2])


# L'historique et les licences


def test_aucune_image_ni_aucun_son_dans_l_historique() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607 : le git du poste ou de la CI
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode()

    assert [name for name in tracked.split("\0") if _MEDIA.search(name)] == []


def _attributions(text: str) -> dict[str, list[list[str]]]:
    """Les lignes de chaque tableau, rangées sous le nom du jeu de leur titre `## <jeu>`."""
    sections: dict[str, list[list[str]]] = {}
    current: list[list[str]] | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = sections.setdefault(line.removeprefix("## ").strip(), [])
        elif current is not None and (row := _ROW.match(line.strip())):
            cells = [cell.strip() for cell in row["cells"].split("|")]
            if not set("".join(cells)) <= {"-", ":"} and cells[0] != "Œuvre":
                current.append(cells)
    return sections


def _refused(rows: list[list[str]]) -> list[str]:
    """Les licences hors de la liste fermée, et les lignes sans auteur ni adresse."""
    return [
        " | ".join(row)
        for row in rows
        if len(row) != 4 or row[2] not in ADMITTED_LICENSES or not row[1] or not row[3]
    ]


def test_chaque_jeu_a_fichiers_cite_ses_sources_sous_une_licence_admise() -> None:
    sections = _attributions(ATTRIBUTIONS.read_text(encoding="utf-8"))
    with_files = {
        dataset.name
        for dataset in map(load_dataset, sorted(DATASETS.glob("*.jsonl")))
        if any(case.fichier is not None for case in dataset.cases)
    }

    assert with_files <= {name for name, rows in sections.items() if rows}
    assert {name: refused for name, rows in sections.items() if (refused := _refused(rows))} == {}


def test_chaque_licence_que_commons_retient_est_admise() -> None:
    assert set(commons.LICENSES.values()) <= ADMITTED_LICENSES


@pytest.mark.parametrize(
    "license", ["CC BY-NC 4.0", "CC BY-NC-SA 4.0", "CC BY-ND 4.0", "Tous droits réservés", "inconnue"]
)
def test_une_licence_hors_de_la_liste_fermee_est_refusee(license: str) -> None:
    rows = _attributions(f"## frigo\n\n| Photo | Une autrice | {license} | https://exemple.org/p |\n")[
        "frigo"
    ]

    assert _refused(rows) == [f"Photo | Une autrice | {license} | https://exemple.org/p"]
