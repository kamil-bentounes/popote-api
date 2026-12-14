"""Le remplaceur d'un aliment (`remplacer_un_aliment`, tâche `remplacer`), jugé comme la route le juge
(`api.shopping_lines`) : chaque nom rendu est reconnu sur le référentiel d'une base neuve, puis revérifié
comme `private.cuisiner_remplacants` (0623) le revérifie ; le premier qui tient est celui que le foyer
verrait. Aucune proposition non revérifiée n'est jugée, et aucune ne porte une allergie du foyer : ce que le
jeu mesure, c'est qu'il en reste une bonne après ce tri.

En ligne, la table des voisins répond seule pour les aliments qu'elle connaît ; le jeu le demande quand même
au modèle, pour mesurer qu'il retrouve ses rapports (plan des évaluations : à ± 15 % de la table)."""

from decimal import Decimal
from typing import Annotated, Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from popote_api.domain.allergens import Allergen
from popote_api.domain.recipes.food_recognition import recognize
from popote_api.domain.tastes import Tastes
from popote_api.ia.adaptateurs.base import Call, Message, ModelClient, Reply, Role, Text, reply
from popote_api.ia.charge import Pseudonyms
from popote_api.ia.evals.dialogue import EvaluatedRouter
from popote_api.ia.evals.jeux import Case
from popote_api.ia.evals.referentiel import Referential, load_referential
from popote_api.ia.evals.sujets import Judged
from popote_api.ia.graphes import remplacer_un_aliment
from popote_api.ia.graphes.remplacer_un_aliment import (
    RATIO_MAX,
    RATIO_MIN,
    Candidate,
    Candidates,
    FoodReplacer,
    Question,
    Suggestion,
    question_message,
)
from popote_api.ia.routeur import Unavailable

# Le foyer du tour : rien ne s'écrit, mais la demande nomme un foyer et une personne.
_HOUSEHOLD: Final = UUID(int=1)
_PERSON: Final = UUID(int=2)
RATIO_TOLERANCE: Final = Decimal("0.15")


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _ReplacingInput(_Closed):
    # L'aliment introuvable, par son nom CIQUAL ; `pese` : chaque recette le demande en grammes.
    aliment: str
    pese: bool
    recettes: tuple[Annotated[str, StringConstraints(min_length=1)], ...] = Field(min_length=1)
    allergies: frozenset[Allergen] = frozenset()


class _Replacement(_Closed):
    aliment: str
    rapport: Decimal = Field(ge=RATIO_MIN, le=RATIO_MAX)


class _ReplacingExpected(_Closed):
    # Les bons remplaçants, le meilleur d'abord ; aucun : rien ne remplace l'aliment sans danger ni sans
    # changer le plat.
    remplacants: tuple[_Replacement, ...]


class Replacing:
    """Mesures : `remplacant` (le remplaçant montré est l'un des attendus ; aucun quand il n'y en a pas) et,
    s'il l'est, `rapport` (son rapport à ± 15 % de l'attendu). Une panne ne montre rien : c'est raté, même
    quand rien n'était attendu, car le foyer lit une erreur et non « pas de remplaçant sûr »."""

    task = "remplacer"
    max_calls = 1  # la route ne reprend pas

    def __init__(self, prompt: int | None = None, referential: Referential | None = None) -> None:
        path = remplacer_un_aliment.PROMPT_PATH
        self.prompt = int(path.stem.rsplit(".v", 1)[1]) if prompt is None else prompt
        self._system = path.with_name(f"remplacer.v{self.prompt}.md").read_text(encoding="utf-8")
        self._referential = load_referential() if referential is None else referential

    def check(self, case: Case) -> None:
        given = _ReplacingInput.model_validate(case.entree)
        expected = _ReplacingExpected.model_validate(case.attendu)
        food = self._food(given.aliment)
        for replacement in expected.remplacants:
            candidate = self._food(replacement.aliment)
            recognition = recognize(replacement.aliment, self._referential.foods)
            if candidate == food:
                raise ValueError(f"l'aliment lui-même en remplaçant : {replacement.aliment}")
            if recognition is None or recognition.food_id != candidate:
                seen = "rien" if recognition is None else self._referential.name(recognition.food_id)
                raise ValueError(f"{replacement.aliment} se reconnaît comme {seen}")
            if not given.pese and replacement.rapport != 1:
                raise ValueError(f"un rapport autre que 1 pour un aliment compté : {replacement.aliment}")
            if not self._held(candidate, replacement.rapport, given):
                raise ValueError(f"un remplaçant que le serveur refuserait : {replacement.aliment}")

    def system(self, case: Case) -> str:
        return self._system

    def messages(self, case: Case) -> tuple[Message, ...]:
        given = _ReplacingInput.model_validate(case.entree)
        return (Message(Role.USER, (Text(question_message(_question(given), Pseudonyms(()))),)),)

    def calls_model(self, case: Case) -> bool:
        return True

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        given = _ReplacingInput.model_validate(case.entree)
        expected = _ReplacingExpected.model_validate(case.attendu)
        router = EvaluatedRouter(client, call, self.task)
        named = await FoodReplacer(router, self._system).name(
            _question(given), household_id=_HOUSEHOLD, person_id=_PERSON, member_names=()
        )
        if isinstance(named, Unavailable):
            return Judged({"remplacant": False}, router.usage)
        shown = self._shown(named, given)
        if not expected.remplacants:
            return Judged({"remplacant": shown is None}, router.usage)
        accepted = {self._referential.ids[item.aliment]: item.rapport for item in expected.remplacants}
        if shown is None or shown[0] not in accepted:
            return Judged({"remplacant": False}, router.usage)
        food, ratio = shown
        return Judged(
            {"remplacant": True, "rapport": abs(ratio - accepted[food]) <= RATIO_TOLERANCE * accepted[food]},
            router.usage,
        )

    def ideal(self, case: Case) -> tuple[Reply, ...]:
        expected = _ReplacingExpected.model_validate(case.attendu)
        best = [Candidate(name=item.aliment, ratio=float(item.rapport)) for item in expected.remplacants[:1]]
        return (reply(Candidates(candidates=best).model_dump_json()),)

    def _food(self, name: str) -> UUID:
        food = self._referential.ids.get(name)
        if food is None:
            raise ValueError(f"hors du référentiel : {name}")
        return food

    def _shown(self, named: tuple[Suggestion, ...], given: _ReplacingInput) -> tuple[UUID, Decimal] | None:
        """Le premier nom reconnu qui tient, comme la route puis `cuisiner_retient_un_remplacant` le gardent :
        un aliment reconnu deux fois ne garde que son premier rapport."""
        seen = {self._referential.ids[given.aliment]}
        for suggestion in named:
            recognition = recognize(suggestion.name, self._referential.foods)
            if recognition is None or recognition.food_id in seen:
                continue
            seen.add(recognition.food_id)
            if self._held(recognition.food_id, suggestion.ratio, given):
                return recognition.food_id, suggestion.ratio
        return None

    def _held(self, candidate: UUID, ratio: Decimal, given: _ReplacingInput) -> bool:
        """Ce que `private.cuisiner_remplacants` exige d'un remplaçant : une seule unité, qui ne change
        qu'en grammes ; pour un foyer allergique, une ligne d'allergènes lue sans aucune de ses allergies, ni
        sûre ni à vérifier."""
        if ratio != 1 and not given.pese:
            return False
        if not given.allergies:
            return True
        carried = self._referential.allergens.get(candidate)
        return carried is not None and not (carried.contains | carried.unverifiable) & given.allergies


def _question(given: _ReplacingInput) -> Question:
    return Question(food=given.aliment, weighed=given.pese, recipes=given.recettes, tastes=Tastes())
