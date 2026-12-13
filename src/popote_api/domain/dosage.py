"""Le dosage d'une habitude (plan « Aujourd'hui », § Le dosage) : sans IA, sans base, déterministe.

On cherche, pour chaque ligne, un nombre de pas `k` entre 1 et l'habitude (une ligne ne disparaît jamais et ne
dépasse jamais l'habitude) qui maximise l'énergie totale sans dépasser le reste du jour ; à égalité, la plus
grande protéine, puis le plus proche de l'habitude (somme des écarts relatifs), puis la première ligne de
l'habitude qui garde le plus. Les valeurs d'une ligne sont arrondies par ligne (R15) : c'est ce que la journée
additionnera.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal
from uuid import UUID

from popote_api.domain.valeurs import valeurs_pour

PAS_AU_GRAMME = Decimal(5)
GRAMMES_MAX = Decimal(200)
PIECES_MAX = 20
LIGNES_MAX = 6
# La borne de l'enregistrement (0241), que la lecture (0242) redit : elle borne aussi la durée du calcul.
ENERGIE_MAX = 10_000

ModeDeLigne = Literal["gram", "unit"]
ModeDeDosage = Literal["usual", "adjusted", "minimum"]


@dataclass(frozen=True)
class LigneHabitude:
    food_id: UUID
    name: str
    unit: str
    mode: ModeDeLigne
    # En grammes (multiple de 5, de 5 à 200) au gramme ; en pièces (1 à 20) sinon.
    usual_quantity: Decimal
    # Le poids d'une pièce ; sans effet au gramme.
    unit_g: Decimal
    kcal_100g: Decimal
    protein_100g: Decimal

    def __post_init__(self) -> None:
        if self.mode == "gram":
            valide = (
                PAS_AU_GRAMME <= self.usual_quantity <= GRAMMES_MAX
                and self.usual_quantity % PAS_AU_GRAMME == 0
            )
        else:
            valide = 1 <= self.usual_quantity <= PIECES_MAX and self.usual_quantity % 1 == 0
        if not valide:
            raise ValueError("La quantité habituelle sort du domaine du dosage.")
        if self.kcal_100g < 0 or self.protein_100g < 0 or self.unit_g <= 0:
            raise ValueError("Les valeurs d'un aliment ne sont jamais négatives, une pièce a un poids.")

    @property
    def step(self) -> Decimal:
        return PAS_AU_GRAMME if self.mode == "gram" else Decimal(1)

    @property
    def usual_steps(self) -> int:
        return int(self.usual_quantity / self.step)

    def valeurs(self, pas: int) -> tuple[int, Decimal]:
        quantite = self.step * pas
        grammes = quantite if self.mode == "gram" else quantite * self.unit_g
        return valeurs_pour(self.kcal_100g, self.protein_100g, grammes)


@dataclass(frozen=True)
class LigneDosee:
    line: LigneHabitude
    quantity: Decimal
    kcal: int
    protein_g: Decimal


@dataclass(frozen=True)
class Dosage:
    mode: ModeDeDosage
    # Faux quand le total dépasse le reste : rien n'est interdit, la journée dépassera.
    fits: bool
    items: tuple[LigneDosee, ...]
    total_kcal: int
    total_protein: Decimal


def dose(lignes: Sequence[LigneHabitude], reste_energie: int | None) -> Dosage:
    if not 1 <= len(lignes) <= LIGNES_MAX:
        raise ValueError(f"Une habitude a de 1 à {LIGNES_MAX} lignes.")
    habitude = tuple(ligne.usual_steps for ligne in lignes)
    energie_habituelle = _energie(lignes, habitude)
    if energie_habituelle > ENERGIE_MAX:
        raise ValueError("Une habitude fait au plus 10 000 kcal.")
    if reste_energie is None or reste_energie <= 0 or energie_habituelle <= reste_energie:
        return _dosage("usual", lignes, habitude, reste_energie)
    minimum = (1,) * len(lignes)
    if _energie(lignes, minimum) > reste_energie:
        return _dosage("minimum", lignes, minimum, reste_energie)
    return _dosage("adjusted", lignes, _meilleurs_pas(lignes, reste_energie), reste_energie)


def _energie(lignes: Sequence[LigneHabitude], pas: tuple[int, ...]) -> int:
    return sum(ligne.valeurs(k)[0] for ligne, k in zip(lignes, pas, strict=True))


def _dosage(
    mode: ModeDeDosage, lignes: Sequence[LigneHabitude], pas: tuple[int, ...], reste_energie: int | None
) -> Dosage:
    items = tuple(
        LigneDosee(ligne, ligne.step * k, *ligne.valeurs(k)) for ligne, k in zip(lignes, pas, strict=True)
    )
    total_kcal = sum(item.kcal for item in items)
    return Dosage(
        mode=mode,
        fits=reste_energie is None or total_kcal <= reste_energie,
        items=items,
        total_kcal=total_kcal,
        total_protein=sum((item.protein_g for item in items), Decimal(0)),
    )


def _meilleurs_pas(lignes: Sequence[LigneHabitude], reste: int) -> tuple[int, ...]:
    """Programmation dynamique sur l'énergie entière (au plus 6 lignes de 40 pas, reste sous l'habitude).

    Les trois départages sont additifs ligne par ligne : on les code dans un seul entier, du chiffre le plus
    fort au plus faible (protéines en dixièmes, proximité de l'habitude, pas de chaque ligne), et l'on garde,
    pour chaque énergie atteinte, le plus grand. La proximité `Σ k_i / U_i` est mise au dénominateur commun
    (le PPCM des `U_i`) pour rester entière.
    """
    base_des_pas = max(ligne.usual_steps for ligne in lignes) + 1
    denominateur = math.lcm(*(ligne.usual_steps for ligne in lignes))
    poids_des_pas = base_des_pas ** len(lignes)
    poids_des_proteines = poids_des_pas * (denominateur * len(lignes) + 1)
    options: list[list[tuple[int, int]]] = []
    for rang, ligne in enumerate(lignes):
        poids_du_rang = base_des_pas ** (len(lignes) - 1 - rang)
        options_de_la_ligne = []
        for k in range(1, ligne.usual_steps + 1):
            kcal, proteines = ligne.valeurs(k)
            gain = (
                int(proteines * 10) * poids_des_proteines
                + k * (denominateur // ligne.usual_steps) * poids_des_pas
                + k * poids_du_rang
            )
            options_de_la_ligne.append((kcal, gain))
        options.append(options_de_la_ligne)

    # Les énergies que font ensemble les lignes `rang` et suivantes, en bits d'un entier : la meilleure
    # énergie se lit d'abord, puis seuls les états qui peuvent encore l'atteindre exactement sont gardés.
    masque = (1 << (reste + 1)) - 1
    atteignables = [0] * len(lignes) + [1]
    for rang in range(len(lignes) - 1, -1, -1):
        for kcal, _ in options[rang]:
            atteignables[rang] |= atteignables[rang + 1] << kcal
        atteignables[rang] &= masque
    cible = atteignables[0].bit_length() - 1

    meilleurs = {0: 0}
    for rang, options_de_la_ligne in enumerate(options):
        apres = atteignables[rang + 1]
        suivants: dict[int, int] = {}
        for energie, valeur in meilleurs.items():
            for kcal, gain in options_de_la_ligne:
                total = energie + kcal
                if total > cible:
                    break  # l'énergie d'une ligne croît avec ses pas
                if (apres >> (cible - total)) & 1:
                    candidat = valeur + gain
                    if candidat > suivants.get(total, -1):
                        suivants[total] = candidat
        meilleurs = suivants

    code_des_pas = meilleurs[cible] % poids_des_pas
    pas = []
    for _ in lignes:
        code_des_pas, k = divmod(code_des_pas, base_des_pas)
        pas.append(k)
    return tuple(reversed(pas))
