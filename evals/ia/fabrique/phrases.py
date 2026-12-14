"""Les 60 phrases « à nous » de l'écran (plan des évaluations, § 2 et E6), écrites par nous dans six
registres : l'oral familier, les SMS, les fautes, deux demandes dans une phrase, « on a… » à la place de
« j'ai… », les abréviations. Les 40 de l'aiguillage (`aiguillage.v2`) et les 20 de noter un repas
(`noter_repas.v1`) sont déjà dans leurs jeux : avec celles-ci, 120. `naviguer.v2` est `naviguer.v1`, inchangé,
suivi de ces phrases.

Deux demandes dans une phrase n'ouvrent pas un écran au hasard : la navigation demande par lequel commencer.

    uv run python evals/ia/fabrique/phrases.py --jeu evals/ia/jeux/naviguer.v<N>.jsonl
"""

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

from popote_api.ia.evals.jeux import Case, load_dataset

FIRST_VERSION: Final = Path(__file__).parents[1] / "jeux" / "naviguer.v1.jsonl"
SLICE: Final = "a_nous"

# Une phrase et l'écran attendu ; deux écrans : la navigation demande lequel.
type Phrase = tuple[str, str] | tuple[str, str, str]

SCREEN_PHRASES: Final[Mapping[str, tuple[Phrase, ...]]] = {
    "oral_familier": (
        ("bon, ouvre-moi le frigo vite fait", "/frigo"),
        ("euh attends, c'est où qu'on voit le menu de la semaine", "/semaine"),
        ("franchement on a claqué combien ce mois-ci, montre", "/budget"),
        ("allez, on cuisine quoi là", "/cuisiner"),
        ("bon ben faut que je change mon mot de passe", "/compte"),
        ("j'en peux plus de ces rappels, coupe-moi ça", "/reglages/notifications"),
        ("tiens, y a des opérations de la banque à ranger non ?", "/budget/operations"),
        ("vas-y fais-moi le point du mois", "/budget/point"),
        ("bon j'ai un nouveau robot, faut que je l'ajoute à mes appareils", "/reglages/cuisine"),
        ("ouais je veux inviter ma sœur dans le foyer", "/foyer"),
    ),
    "sms": (
        ("frigo stp", "/frigo"),
        ("c koi le menu d la semaine", "/semaine"),
        ("jveux voir le budget", "/budget"),
        ("ya des trucs a classer ds la banque ?", "/budget/operations"),
        ("faut chang mon mot d passe", "/compte"),
        ("jveux quitter le foyer mais garder mon compte", "/compte/quitter"),
        ("trop d rappels la", "/reglages/notifications"),
        ("on depense trop en course, jveux changer le budget", "/budget/poser"),
        ("jveux + de proteines ds mes objectifs", "/reglages/objectifs"),
        ("c ou pr inviter qqn", "/foyer"),
    ),
    "fautes": (
        ("ouvre le réfrijérateur", "/frigo"),
        ("je veu voir le plannig de la semène", "/semaine"),
        ("ou en est le budjet se mois", "/budget"),
        ("les operation a rangé", "/budget/operations"),
        ("je veut chanjer mes objectif", "/reglages/objectifs"),
        ("les notificasion m'énerve", "/reglages/notifications"),
        ("je veux relié notre banqe", "/budget/banque"),
        ("la banque se met plus a jour", "/budget/banque/renouveler"),
        ("je veux suprimer mon conte", "/compte/supprimer"),
        ("je veux renommé le foyé", "/reglages/foyer"),
    ),
    "deux_demandes": (
        ("montre le frigo et la semaine", "/frigo", "/semaine"),
        ("je veux voir le budget et le point du mois", "/budget", "/budget/point"),
        ("change mon mot de passe et coupe les notifications", "/compte", "/reglages/notifications"),
        ("les opérations à ranger puis les catégories", "/budget/operations", "/budget/reglages"),
        ("on cuisine quoi, et il reste quoi au frigo", "/cuisiner", "/frigo"),
        ("inviter quelqu'un et renommer le foyer", "/foyer", "/reglages/foyer"),
        ("mes objectifs et le menu de la semaine", "/reglages/objectifs", "/semaine"),
        ("brancher le compte joint et mon compte perso", "/budget/banque", "/budget/banque/perso"),
        ("le bilan du mois et fixer le budget", "/budget/point", "/budget/poser"),
        ("mes appareils et mes objectifs", "/reglages/cuisine", "/reglages/objectifs"),
    ),
    "on_a": (
        ("on a fait les courses, on veut voir le budget", "/budget"),
        ("on a cuisiné dimanche, on veut voir ce qui reste", "/frigo"),
        ("on a prévu quoi cette semaine", "/semaine"),
        ("on a dépensé quoi ce mois, catégorie par catégorie", "/budget/point"),
        ("on a une nouvelle friteuse", "/reglages/cuisine"),
        ("on a reçu plein d'opérations de la banque à trier", "/budget/operations"),
        ("on a changé de banque, faut relier la nouvelle", "/budget/banque"),
        ("on a décidé de dépenser moins en courses", "/budget/poser"),
        ("on a un nouveau coloc à inviter", "/foyer"),
        ("on a envie de cuisiner ce soir", "/cuisiner"),
    ),
    "abreviations": (
        ("param notifs", "/reglages/notifications"),
        ("chg mdp", "/compte"),
        ("obj prot", "/reglages/objectifs"),
        ("budg du mois", "/budget"),
        ("opés à ranger", "/budget/operations"),
        ("cpt joint à brancher", "/budget/banque"),
        ("cpt perso", "/budget/banque/perso"),
        ("suppr mon cpte", "/compte/supprimer"),
        ("rglg cuisine", "/reglages/cuisine"),
        ("menu sem pro", "/semaine"),
    ),
}


def fabricate() -> tuple[Case, ...]:
    first = load_dataset(FIRST_VERSION).cases
    ours = [phrase for of_register in SCREEN_PHRASES.values() for phrase in of_register]
    return (*first, *(_case(index, phrase) for index, phrase in enumerate(ours, start=len(first) + 1)))


def dataset(cases: Sequence[Case]) -> str:
    return "".join(case.model_dump_json() + "\n" for case in cases)


def _case(index: int, phrase: Phrase) -> Case:
    request, *screens = phrase
    expected = {"action": "aller" if len(screens) == 1 else "demander", "ecrans": screens}
    return Case(id=f"nav-{index:03d}", tranche=SLICE, entree={"demande": request}, attendu=expected)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Écrit le jeu `naviguer` et ses phrases « à nous ».")
    parser.add_argument(
        "--jeu", type=Path, required=True, help="le jeu à écrire (une version neuve seulement)"
    )
    arguments = parser.parse_args(argv)
    arguments.jeu.write_text(dataset(fabricate()), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
