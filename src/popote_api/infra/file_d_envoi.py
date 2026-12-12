"""La file d'envoi des mails qui comptent (0.4ter F1b) : vider ce que la base a mis en file.

La fonction d'effet écrit la ligne dans sa propre transaction (`private.met_en_file`, migration 0181) : rien
ne se perd entre la validation et l'envoi. Ce module la vide APRÈS la réponse d'une route et pendant la tâche
quotidienne : une prise globale et bornée (`prend_les_mails`, les identifiants qu'une route vient d'écrire ne
font que passer en tête), un envoi par ligne, puis `confirme_l_envoi` ou `echec_d_envoi`.

Sémantique « repris jusqu'à l'échéance utile, puis abandon visible » : une ligne échue est abandonnée par la
base avant tout envoi (événement `mail_abandonne`). Un doublon reste possible si le processus meurt entre
l'acceptation par le fournisseur et `confirme_l_envoi` : l'identifiant du premier envoi est alors inconnu.
Le journal ne dit que le genre du mail et le type d'une erreur, jamais l'adresse ni un prénom.
"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from popote_api.infra.db import Base
from popote_api.infra.mails import (
    EnvoiMail,
    MessageDemandeDeLien,
    MessageDepartDeLAutre,
    MessageRappelDEffacement,
    MessageRetrait,
    TypeDeMail,
    envoie_sans_remonter,
)

journal = logging.getLogger(__name__)

PRISE_PAR_DEFAUT = 20


@dataclass(frozen=True, slots=True)
class BilanDeLaFile:
    envoyes: int
    echecs: int
    invalides: (
        int  # des paramètres qui n'ont pas la forme de leur genre : repris, puis abandonnés à l'échéance
    )


@dataclass(frozen=True, slots=True)
class _Genre:
    sorte: TypeDeMail
    construit: Callable[[str, dict[str, Any]], Any]
    envoie: Callable[[EnvoiMail], Callable[[Any], Awaitable[str | None]]]


GENRES: dict[str, _Genre] = {
    "demande_de_lien": _Genre(
        TypeDeMail.demande_de_lien,
        lambda adresse, p: MessageDemandeDeLien(adresse, p["prenom_demandeur"]),
        lambda envoi: envoi.envoie_la_demande_de_lien,
    ),
    "retrait": _Genre(
        TypeDeMail.retrait,
        lambda adresse, p: MessageRetrait(adresse, p["prenom_reste"]),
        lambda envoi: envoi.envoie_le_retrait,
    ),
    "depart_de_l_autre": _Genre(
        TypeDeMail.depart_de_l_autre,
        lambda adresse, p: MessageDepartDeLAutre(adresse, p["prenom_parti"]),
        lambda envoi: envoi.envoie_le_depart_de_l_autre,
    ),
    "rappel_d_effacement": _Genre(
        TypeDeMail.rappel_d_effacement,
        lambda adresse, p: MessageRappelDEffacement(adresse, datetime.fromisoformat(p["efface_le"])),
        lambda envoi: envoi.envoie_le_rappel_d_effacement,
    ),
}


async def vide_la_file(
    base: Base,
    envoi: EnvoiMail,
    *,
    limite: int = PRISE_PAR_DEFAUT,
    indice: Sequence[UUID] | None = None,
) -> BilanDeLaFile:
    """Prend au plus `limite` mails dus, les envoie un par un et rend le bilan. Une annulation repart : la
    ligne reste réservée (une minute et 25 secondes par mail du lot), puis la prochaine passe la reprend."""
    async with base.connexion() as curseur:
        await curseur.execute(
            "select * from public.prend_les_mails(%s, %s)", (limite, list(indice or []) or None)
        )
        lignes = await curseur.fetchall()
    envoyes = echecs = invalides = 0
    for ligne in lignes:
        genre = GENRES.get(ligne["kind"])
        try:
            if genre is None:
                raise KeyError(ligne["kind"])
            message = genre.construit(ligne["adresse"], ligne["params"])
        except (KeyError, ValueError, TypeError):
            journal.error("File d'envoi : paramètres invalides pour un mail (%s)", ligne["kind"])
            invalides += 1
            await _echec(base, ligne)
            continue
        parti, identifiant = await _envoie(genre, envoi, message)
        if parti:
            envoyes += 1
            await _confirme(base, ligne, identifiant)
        else:
            echecs += 1
            await _echec(base, ligne)
    return BilanDeLaFile(envoyes, echecs, invalides)


async def vide_la_file_apres_la_reponse(
    base: Base, envoi: EnvoiMail, indice: Sequence[UUID] | None = None
) -> None:
    """Une prise après la réponse d'une route : la réponse est partie, une panne n'a plus personne à
    qui le dire. Le type de l'erreur seul au journal ; les lignes restent en file, la tâche quotidienne
    les reprend. `indice` : les lignes que la route vient d'écrire, prises en tête."""
    try:
        await vide_la_file(base, envoi, indice=indice)
    except Exception as erreur:
        journal.error("File d'envoi : prise impossible après la réponse (%s)", type(erreur).__name__)


async def _envoie(genre: _Genre, envoi: EnvoiMail, message: Any) -> tuple[bool, str | None]:
    identifiants: list[str | None] = []

    async def transmet(contenu: Any) -> None:
        identifiants.append(await genre.envoie(envoi)(contenu))

    parti = await envoie_sans_remonter(transmet, message, genre.sorte)
    return parti, identifiants[0] if identifiants else None


async def _confirme(base: Base, ligne: dict[str, Any], identifiant: str | None) -> None:
    """Le mail est parti : une panne de la base ici ne doit pas priver le reste du lot de son tour (la ligne,
    restée prise, repart à la fin de sa réservation)."""
    try:
        async with base.connexion() as curseur:
            await curseur.execute(
                "select public.confirme_l_envoi(%s, %s, %s) as confirmee",
                (ligne["id"], ligne["claim"], identifiant),
            )
            confirmee = await curseur.fetchone()
    except Exception as erreur:
        journal.error("File d'envoi : confirmation impossible (%s)", type(erreur).__name__)
        return
    if confirmee is not None and confirmee["confirmee"] is False:
        journal.warning("File d'envoi : confirmation refusée, la ligne avait été reprise (%s)", ligne["kind"])


async def _echec(base: Base, ligne: dict[str, Any]) -> None:
    try:
        async with base.connexion() as curseur:
            await curseur.execute("select public.echec_d_envoi(%s, %s)", (ligne["id"], ligne["claim"]))
    except Exception as erreur:
        journal.error("File d'envoi : remise en attente impossible (%s)", type(erreur).__name__)
