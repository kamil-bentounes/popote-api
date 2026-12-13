"""Aucun IBAN en clair dans `tests/` (K9) : un test fabrique le sien par morceaux, jamais d'un bloc."""

import re
from pathlib import Path

TESTS = Path(__file__).parent.parent
# Le contrat du prestataire est copié à l'octet près (son empreinte est dans son nom) : ses exemples restent.
CONTRAT_DU_PRESTATAIRE = TESTS / "fixtures" / "banque"
FORME = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}\b")


def est_un_iban(texte: str) -> bool:
    """La clé de contrôle de l'ISO 13616 : le reste modulo 97 vaut 1."""
    compact = texte.replace(" ", "")
    tourne = compact[4:] + compact[:4]
    return int("".join(str(int(signe, 36)) for signe in tourne)) % 97 == 1


def ibans_dans(texte: str) -> list[str]:
    return [trouve.group(0) for trouve in FORME.finditer(texte) if est_un_iban(trouve.group(0))]


def test_la_forme_reconnait_un_iban_valide_et_ecarte_le_reste() -> None:
    valide = "FR76" + "3000600001" + "1234567890189"
    espace = " ".join(valide[rang : rang + 4] for rang in range(0, len(valide), 4))
    assert ibans_dans(f"compte {valide}.") == [valide]
    assert ibans_dans(espace) == [espace]
    assert ibans_dans("FR76" + "3000600001" + "1234567890188") == []
    assert ibans_dans("PT000000000045M") == []


def test_aucun_iban_dans_les_tests() -> None:
    trouves = [
        f"{chemin.relative_to(TESTS)}: {iban[:4]}…"
        for chemin in sorted(TESTS.rglob("*"))
        if chemin.is_file()
        and "__pycache__" not in chemin.parts
        and not chemin.is_relative_to(CONTRAT_DU_PRESTATAIRE)
        for iban in ibans_dans(chemin.read_text(encoding="utf-8", errors="ignore"))
    ]
    assert trouves == []
