"""Les licences des paquets installés (plan 0.5 IA, I1) : une liste fermée, après normalisation.

Les métadonnées disent la licence de trois façons : une expression SPDX (`License-Expression`), un texte libre
(`License` : « Modified BSD License », « Apache 2.0 »…) ou des classificateurs. On lit la première présente,
on ramène chaque écriture à une famille, et tout ce qui n'est pas reconnu est refusé. Un champ `License` de
plusieurs lignes est le texte entier de la licence, pas son nom : on lit alors les classificateurs.
"""

import re
from email.message import Message
from importlib import metadata
from typing import Protocol

import pytest

ADMISES = frozenset({"MIT", "MIT-CMU", "BSD", "Apache-2.0", "PSF", "ISC", "MPL-2.0"})
# La LGPL n'est admise que pour psycopg, déjà là avant l'IA : une bibliothèque liée, jamais modifiée.
LGPL = "LGPL-3.0"
ADMIS_SOUS_LGPL = frozenset({"psycopg", "psycopg-binary", "psycopg-pool"})
NOTRE_PAQUET = "popote-api"

# Les écritures rencontrées (identifiants SPDX, textes libres, fin des classificateurs), en minuscules.
FAMILLES = {
    "mit": "MIT",
    "mit-0": "MIT",
    "mit license": "MIT",
    "mit-cmu": "MIT-CMU",
    "bsd": "BSD",
    "bsd-2-clause": "BSD",
    "bsd-3-clause": "BSD",
    "bsd license": "BSD",
    "modified bsd license": "BSD",
    "apache-2.0": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "apache license": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "psf-2.0": "PSF",
    "psfl": "PSF",
    "python software foundation license": "PSF",
    "isc": "ISC",
    "isc license (iscl)": "ISC",
    "mpl-2.0": "MPL-2.0",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "lgpl-3.0-only": LGPL,
    "lgpl-3.0-or-later": LGPL,
}
JETONS = re.compile(r"\(|\)|[^\s()]+")
OSI = "License :: OSI Approved"


class Metadonnees(Protocol):
    def get(self, name: str, failobj: None = None) -> str | None: ...

    def get_all(self, name: str, failobj: None = None) -> list[str] | None: ...


def famille_admise(ecriture: str, paquet: str) -> bool:
    famille = FAMILLES.get(ecriture.strip().lower())
    return famille in ADMISES or (famille == LGPL and paquet in ADMIS_SOUS_LGPL)


def expression_admise(expression: str, paquet: str) -> bool:
    """`A OR B` : l'une suffit ; `A AND B` : il faut les deux ; `A WITH exception` : on juge A."""
    jetons = JETONS.findall(expression)
    position = 0

    def suivant() -> str | None:
        return jetons[position] if position < len(jetons) else None

    def alternative() -> bool:
        nonlocal position
        admise = conjonction()
        while suivant() == "OR":
            position += 1
            admise = conjonction() or admise
        return admise

    def conjonction() -> bool:
        nonlocal position
        admise = terme()
        while suivant() == "AND":
            position += 1
            admise = terme() and admise
        return admise

    def terme() -> bool:
        nonlocal position
        jeton = suivant()
        if jeton is None or jeton in {")", "OR", "AND", "WITH"}:
            raise ValueError(f"expression illisible : {expression!r}")
        position += 1
        if jeton == "(":
            admise = alternative()
            if suivant() != ")":
                raise ValueError(f"parenthèse non fermée : {expression!r}")
            position += 1
        else:
            admise = famille_admise(jeton, paquet)
        if suivant() == "WITH":
            position += 2
        return admise

    admise = alternative()
    if position != len(jetons):
        raise ValueError(f"expression illisible : {expression!r}")
    return admise


def refus(paquet: str, meta: Metadonnees) -> str | None:
    """Pourquoi la licence du paquet est refusée, ou `None` si elle est admise."""
    if expression := meta.get("License-Expression"):
        return None if expression_admise(expression, paquet) else expression
    texte = meta.get("License")
    if texte and "\n" not in texte.strip():
        admise = famille_admise(texte, paquet)
        if not admise:
            try:
                admise = expression_admise(texte, paquet)
            except ValueError:
                admise = False
        return None if admise else texte
    classificateurs = [
        c.rsplit("::", 1)[-1] for c in meta.get_all("Classifier") or [] if c.startswith("License ::")
    ]
    if not classificateurs:
        return "aucune licence déclarée"
    refuses = [c.strip() for c in classificateurs if not famille_admise(c, paquet)]
    return ", ".join(refuses) or None


def test_chaque_paquet_installe_a_une_licence_admise() -> None:
    refuses = {
        d.metadata["Name"]: raison
        for d in metadata.distributions()
        if d.metadata["Name"] != NOTRE_PAQUET and (raison := refus(d.metadata["Name"].lower(), d.metadata))
    }

    assert refuses == {}


def meta(**champs: str | list[str]) -> Message:
    message = Message()
    for nom, valeur in champs.items():
        for une in valeur if isinstance(valeur, list) else [valeur]:
            message[nom.replace("_", "-")] = une
    return message


@pytest.mark.parametrize(
    "champs",
    [
        {"License_Expression": "MIT"},
        {"License_Expression": "Apache-2.0 OR BSD-3-Clause"},
        {"License_Expression": "MPL-2.0 AND (Apache-2.0 OR MIT)"},
        {"License_Expression": "GPL-3.0-only OR MIT"},
        {"License_Expression": "Apache-2.0 WITH LLVM-exception"},
        {"License": "Modified BSD License"},
        {"License": "Apache 2.0"},
        {"License": "MIT OR Apache-2.0"},
        {"License": "Apache License\n  Version 2.0", "Classifier": [f"{OSI} :: Apache Software License"]},
        {"Classifier": [f"{OSI} :: MIT License"]},
    ],
)
def test_les_ecritures_d_une_licence_admise_sont_reconnues(champs: dict[str, str | list[str]]) -> None:
    assert refus("exemple", meta(**champs)) is None


@pytest.mark.parametrize(
    "champs",
    [
        {"License_Expression": "GPL-3.0-only"},
        {"License_Expression": "MIT AND GPL-3.0-or-later"},
        {"License_Expression": "LGPL-3.0-only"},
        {"License": "GNU General Public License v3"},
        {"License": "Propriétaire"},
        # La première source présente fait foi : un texte refusé ne se rattrape pas par un classificateur.
        {"License": "GPL-2.0", "Classifier": [f"{OSI} :: MIT License"]},
        {"Classifier": [f"{OSI} :: GNU General Public License v3 (GPLv3)"]},
        {"License": "MIT License\n\nPermission is hereby granted"},
        {"Classifier": [f"{OSI} :: MIT License", f"{OSI} :: GNU Affero General Public License v3"]},
        {},
    ],
)
def test_une_licence_hors_liste_ou_illisible_est_refusee(champs: dict[str, str | list[str]]) -> None:
    assert refus("exemple", meta(**champs)) is not None


def test_la_lgpl_n_est_admise_que_pour_psycopg() -> None:
    assert refus("psycopg-pool", meta(License_Expression="LGPL-3.0-only")) is None
    assert refus("autre", meta(License_Expression="LGPL-3.0-only")) == "LGPL-3.0-only"


@pytest.mark.parametrize("expression", ["MIT OR", "(MIT", "MIT)", "AND MIT", ""])
def test_une_expression_mal_formee_ne_passe_pas(expression: str) -> None:
    with pytest.raises(ValueError, match=r"^(expression illisible|parenthèse non fermée) : "):
        expression_admise(expression, "exemple")
