"""Le schéma fermé de `llm-config.yaml` : fournisseurs-paliers, modèles, maillons, tâches, chaînes.

Chargé au démarrage en échec fermé : une clé inconnue, un alias mobile ou une chaîne qui enverrait une donnée
à un palier qui ne l'admet pas empêchent l'API de démarrer, avec toutes les erreurs dites ensemble. Une clé de
fournisseur absente n'est jamais une erreur ici : son palier est « absent » à l'exécution.
"""

import hashlib
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    StringConstraints,
    model_validator,
)

from popote_api.ia.config import ProviderTier

CONFIG_PATH = Path(__file__).with_name("llm-config.yaml")

# Les modèles qu'Anthropic classe « Covered » : leurs conditions excluent notre usage.
COVERED_MODEL_MARKERS = ("fable", "mythos")
FREE_GEMINI_CLASSES = frozenset({"D0", "D1"})

# Les 30 voix préconstruites de Gemini (aistudio.google.com/docs/speech-generation, relevé le 12/12/2026) :
# une liste fermée : aucune voix dessinée ni répliquée d'une personne (`voice_…`, `voicekey_…`) ne parle.
PrebuiltVoice = Literal[
    "Zephyr",
    "Puck",
    "Charon",
    "Kore",
    "Fenrir",
    "Leda",
    "Orus",
    "Aoede",
    "Callirrhoe",
    "Autonoe",
    "Enceladus",
    "Iapetus",
    "Umbriel",
    "Algieba",
    "Despina",
    "Erinome",
    "Algenib",
    "Rasalgethi",
    "Laomedeia",
    "Achernar",
    "Alnilam",
    "Schedar",
    "Gacrux",
    "Pulcherrima",
    "Achird",
    "Zubenelgenubi",
    "Vindemiatrix",
    "Sadachbia",
    "Sadaltager",
    "Sulafat",
]


class DataClass(StrEnum):
    """D2 image, D3 son, D4 libellés bancaires, D5 santé (allergies, régime médical)."""

    D0 = "D0"
    D1 = "D1"
    D2 = "D2"
    D3 = "D3"
    D4 = "D4"
    D5 = "D5"


class DatedSetting(StrEnum):
    """Les lignes datées de `instance_setting` qui, une fois posées, ouvrent une classe ou un palier."""

    BANK_IMPACT_ASSESSMENT = "ia_aipd_banque_le"
    FREE_GEMINI_ACCEPTED = "ia_gemini_gratuit_accepte_le"
    GROQ_ZERO_RETENTION = "ia_groq_zdr_confirme_le"
    CLOUDFLARE_PROCESSING_AGREEMENT = "ia_cloudflare_dpa_lu_le"


class Capability(StrEnum):
    VISION = "vision"
    AUDIO = "audio"
    TOOLS = "tools"
    JSON = "json"
    VOICE = "voice"
    EMBEDDING = "embedding"


# Une image ou un son ne part jamais au palier gratuit (amendement n° 15), quelle que soit la classe écrite.
MEDIA_CAPABILITIES = frozenset({Capability.VISION, Capability.AUDIO, Capability.VOICE})


class ReleaseStatus(StrEnum):
    GA = "ga"
    PREVIEW = "apercu"


class AdmissionLevel(StrEnum):
    EQUIVALENT = "equivalent"
    REDUCED = "reduit"


class ThinkingLevel(StrEnum):
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


class LimitUnit(StrEnum):
    REQUESTS = "requests"
    TOKENS = "tokens"
    AUDIO_SECONDS = "audio_seconds"
    NEURONS = "neurons"


class LimitWindow(StrEnum):
    MINUTE = "minute"
    HOUR = "hour"
    DAY = "day"


class PresetName(StrEnum):
    THRIFTY = "econome"
    BALANCED = "equilibre"
    QUALITY = "qualite"


ModelId = Annotated[str, StringConstraints(pattern=r"^@?[a-z0-9][a-z0-9./_-]*$")]
# `palier/modèle` ; l'identifiant du modèle peut lui-même contenir des `/`.
LinkId = Annotated[str, StringConstraints(pattern=r"^[a-z_]+/@?[a-z0-9][a-z0-9./_-]*$")]
Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Limit(_Closed):
    unit: LimitUnit
    window: LimitWindow
    maximum: PositiveInt


class Provider(_Closed):
    # Le nom que l'écran montre : aucun nom de fournisseur n'est écrit dans le code.
    label: str
    location: str
    keeps: str
    trains: bool
    human_review: bool
    active: bool
    # Un palier inactif que la ligne datée ouvre, sans redéploiement.
    activated_by: DatedSetting | None = None
    data_classes: frozenset[DataClass]
    dated_classes: dict[DataClass, DatedSetting] = Field(default_factory=dict)
    # Les limites partagées par tous les maillons du palier (le pool de neurones de Cloudflare).
    limits: tuple[Limit, ...] = ()

    @property
    def dormant(self) -> bool:
        """Inactif sans ligne datée qui l'ouvre : aucun de ses maillons ne sert."""
        return not self.active and self.activated_by is None


class Model(_Closed):
    capabilities: frozenset[Capability]
    status: ReleaseStatus
    # Vide : le modèle ne prend pas de niveau de réflexion.
    thinking_levels: tuple[ThinkingLevel, ...] = ()
    not_retired_before: date | None = None
    # Au catalogue pour mémoire, sans maillon : `excluded_because` dit pourquoi.
    candidate: bool = True
    excluded_because: str | None = None


class Prices(_Closed):
    """En micro-dollars par million de jetons, ou par minute d'audio."""

    input: NonNegativeInt
    cached_input: NonNegativeInt
    output: NonNegativeInt
    batch_input: NonNegativeInt | None = None
    batch_output: NonNegativeInt | None = None
    audio_minute: NonNegativeInt | None = None


class NeuronRates(_Closed):
    """Les neurones de Cloudflare comptés par million de jetons, ou par minute d'audio."""

    input: NonNegativeFloat | None = None
    output: NonNegativeFloat | None = None
    audio_minute: NonNegativeFloat | None = None


class Link(_Closed):
    prices: Prices
    limits: tuple[Limit, ...] = ()
    neurons: NeuronRates | None = None

    @property
    def per_minute(self) -> bool:
        return self.prices.audio_minute is not None or (
            self.neurons is not None and self.neurons.audio_minute is not None
        )


class Variant(_Closed):
    max_input_tokens: PositiveInt
    max_output_tokens: PositiveInt
    required_capabilities: frozenset[Capability]


class Estimate(_Closed):
    """Un appel ordinaire de la tâche et leur nombre par jour pour un foyer : le coût annoncé à l'écran."""

    calls_per_day: PositiveFloat
    input_tokens: PositiveInt
    output_tokens: PositiveInt
    thinking_tokens: NonNegativeInt = 0


class Task(_Closed):
    data_class: DataClass
    # Une tâche d'exactitude ne se sert jamais en mode réduit.
    exactness: bool
    required_capabilities: frozenset[Capability]
    max_input_tokens: PositiveInt
    max_output_tokens: PositiveInt
    max_audio_seconds: PositiveInt | None = None
    thinking: ThinkingLevel | None = None
    # Sous les 25 s de la requête qui l'attend.
    timeout_seconds: float = Field(gt=0, lt=25)
    target_cost_microusd: NonNegativeInt
    result_cache: bool
    variants: dict[Name, Variant] = Field(default_factory=dict)
    estimate: Estimate | None = None


class Admission(_Closed):
    # L'empreinte SHA-256 du rapport d'évaluation qui a admis le maillon.
    report: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    level: AdmissionLevel
    date: date


class ChainEntry(_Closed):
    link: LinkId
    variant: Name | None = None
    thinking: ThinkingLevel | None = None
    group: Name | None = None
    # Appelé en lot (API Batch) : personne n'attend la réponse, le prix est moitié moindre.
    batch: bool = False
    # Pour un maillon qui parle : la voix retenue à l'écoute à l'aveugle (0.6, J3).
    voice: PrebuiltVoice | None = None
    admission: Admission | None = None


class PresetChoice(_Closed):
    first: LinkId
    thinking: ThinkingLevel | None = None


class Preset(_Closed):
    # Le gratuit avant le payant même en mode réduit : le routeur ordonne d'abord par le prix.
    paid_last: bool = False
    tasks: dict[Name, PresetChoice] = Field(default_factory=dict)


class Caps(_Closed):
    household_day_microusd: PositiveInt
    household_month_microusd: PositiveInt


def model_id_of(link: str) -> str:
    return link.split("/", 1)[1]


def tier_of(link: str) -> str:
    return link.split("/", 1)[0]


class LlmConfig(_Closed):
    config_version: Annotated[str, StringConstraints(pattern=r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")]
    providers: dict[ProviderTier, Provider]
    models: dict[ModelId, Model]
    links: dict[LinkId, Link]
    tasks: dict[Name, Task]
    chains: dict[Name, tuple[ChainEntry, ...]]
    nodes: dict[Name, Name]
    presets: dict[PresetName, Preset] = Field(default_factory=dict)
    caps: Caps

    def admitted_chain(self, task: str) -> tuple[ChainEntry, ...]:
        """Les maillons admis par un rapport, dans l'ordre ; un maillon pas encore admis est écarté."""
        return tuple(entry for entry in self.chains.get(task, ()) if entry.admission is not None)

    def label_of(self, link: str) -> str:
        """Le fournisseur et le modèle, à montrer tels quels."""
        return f"{self.providers[ProviderTier(tier_of(link))].label} ({model_id_of(link)})"

    def is_reduced(self, task_name: str, entry: ChainEntry) -> bool:
        """Sous le niveau de la tâche : admis `reduit`, ou une variante privée d'une capacité de la tâche."""
        task = self.tasks[task_name]
        variant = task.variants[entry.variant] if entry.variant is not None else None
        return (entry.admission is not None and entry.admission.level == AdmissionLevel.REDUCED) or (
            variant is not None and not task.required_capabilities <= variant.required_capabilities
        )

    def selectable_chain(self, task_name: str) -> tuple[ChainEntry, ...]:
        """Les maillons admis qui peuvent servir la tâche quel que soit l'appel : appelés sans attendre (pas
        en lot), d'un palier qui peut s'ouvrir, à son niveau si elle exige l'exactitude. La capacité et le
        droit sur la donnée de la tâche, la validation les garantit à chaque maillon de sa chaîne ; le routeur
        y ajoute ce que l'appel demande."""
        task = self.tasks[task_name]
        return tuple(
            entry
            for entry in self.admitted_chain(task_name)
            if not entry.batch
            and not self.providers[ProviderTier(tier_of(entry.link))].dormant
            and not (task.exactness and self.is_reduced(task_name, entry))
        )

    @model_validator(mode="after")
    def _check(self) -> Self:
        errors = [
            *self._model_errors(),
            *self._provider_errors(),
            *self._link_errors(),
            *self._task_errors(),
            *self._chain_errors(),
            *self._node_and_preset_errors(),
        ]
        if self.caps.household_day_microusd > self.caps.household_month_microusd:
            errors.append("plafonds : celui du jour dépasse celui du mois")
        if errors:
            raise ValueError("\n".join(errors))
        return self

    def _model_errors(self) -> list[str]:
        errors = []
        for model_id, model in self.models.items():
            if "latest" in model_id:
                errors.append(f"{model_id} : alias mobile, un identifiant épinglé est exigé")
            if any(marker in model_id for marker in COVERED_MODEL_MARKERS):
                errors.append(f"{model_id} : modèle « Covered » d'Anthropic, refusé")
            if model_id.startswith("gemini-4-") and ThinkingLevel.MINIMAL in model.thinking_levels:
                errors.append(f"{model_id} : la réflexion minimal n'existe pas sur Gemini 4")
            if not model.candidate and not model.excluded_because:
                errors.append(f"{model_id} : un modèle écarté dit pourquoi")
            if model.candidate and model.excluded_because is not None:
                errors.append(f"{model_id} : une raison d'écart sans écart")
        return errors

    def _provider_errors(self) -> list[str]:
        errors = []
        for tier, provider in self.providers.items():
            if provider.active and provider.activated_by is not None:
                errors.append(f"{tier} : déjà actif, il n'attend aucune ligne datée")
            admitted = provider.data_classes | provider.dated_classes.keys()
            errors += [
                f"{tier} : {data_class} à la fois admise et sur ligne datée"
                for data_class in sorted(provider.data_classes & provider.dated_classes.keys())
            ]
            if DataClass.D4 in provider.data_classes or (
                DataClass.D4 in provider.dated_classes
                and (
                    tier != ProviderTier.GEMINI_PAID
                    or provider.dated_classes[DataClass.D4] != DatedSetting.BANK_IMPACT_ASSESSMENT
                )
            ):
                errors.append(
                    f"{tier} : D4 n'est admise que sur la ligne datée {DatedSetting.BANK_IMPACT_ASSESSMENT}"
                )
            if DataClass.D5 in admitted and provider.trains:
                errors.append(f"{tier} : D5 refusée, ce palier entraîne sur les données")
            if tier == ProviderTier.GEMINI_FREE:
                errors += [
                    f"{tier} : {data_class} refusée, ce palier n'admet que D0 et D1"
                    for data_class in sorted(admitted - FREE_GEMINI_CLASSES)
                ]
        return errors

    def _link_errors(self) -> list[str]:
        errors = []
        for link_id, link in self.links.items():
            tier = tier_of(link_id)
            model = self.models.get(model_id_of(link_id))
            if tier not in self.providers:
                errors.append(f"{link_id} : palier inconnu")
            elif link.neurons is None and any(
                limit.unit == LimitUnit.NEURONS for limit in self.providers[ProviderTier(tier)].limits
            ):
                errors.append(f"{link_id} : son palier compte des neurones, le maillon n'en a pas les taux")
            if model is None:
                errors.append(f"{link_id} : modèle inconnu")
            elif not model.candidate:
                errors.append(f"{link_id} : le modèle {model_id_of(link_id)} est écarté")
        return errors

    def _task_errors(self) -> list[str]:
        return [
            f"{task_name} : une tâche qui écoute un son dit sa durée maximale"
            for task_name, task in self.tasks.items()
            if Capability.AUDIO in task.required_capabilities and task.max_audio_seconds is None
        ]

    def _chain_errors(self) -> list[str]:
        errors = []
        for task_name, chain in self.chains.items():
            task = self.tasks.get(task_name)
            if task is None:
                errors.append(f"chaîne {task_name} : tâche inconnue")
                continue
            for entry in chain:
                errors += [f"{task_name} : {message}" for message in self._entry_errors(task, entry)]
            errors += [f"{task_name} : {message}" for message in self._group_errors(chain)]
            errors += [f"{task_name} : {message}" for message in self._preview_head_errors(task_name)]
        return errors

    def _entry_errors(self, task: Task, entry: ChainEntry) -> list[str]:
        link = entry.link
        if (
            link not in self.links
            or tier_of(link) not in self.providers
            or model_id_of(link) not in self.models
        ):
            return [f"maillon inconnu {link}"]
        errors = []
        provider = self.providers[ProviderTier(tier_of(link))]
        model = self.models[model_id_of(link)]
        required = task.required_capabilities
        worst_case = task.max_input_tokens + task.max_output_tokens
        if entry.variant is not None:
            variant = task.variants.get(entry.variant)
            if variant is None:
                errors.append(f"{link} demande la variante inconnue {entry.variant}")
            else:
                required = variant.required_capabilities
                worst_case = variant.max_input_tokens + variant.max_output_tokens
        errors += [
            f"{link} n'a pas la capacité {capability}" for capability in sorted(required - model.capabilities)
        ]
        # Le routeur saute sans appel un maillon dont le reste est sous le pire cas : il ne servirait jamais.
        errors += [
            f"{link}, le pire cas de {worst_case} jetons dépasse sa limite "
            f"de {limit.maximum} ({limit.window})"
            for limit in self.links[link].limits
            if limit.unit == LimitUnit.TOKENS and worst_case > limit.maximum
        ]
        if task.data_class not in provider.data_classes | provider.dated_classes.keys():
            errors.append(f"{link} n'admet pas {task.data_class}")
        if (
            tier_of(link) == ProviderTier.GEMINI_FREE
            and (task.required_capabilities | required) & MEDIA_CAPABILITIES
        ):
            errors.append(f"{link} : le palier gratuit ne reçoit ni image ni son")
        if Capability.VOICE not in required and entry.voice is not None:
            errors.append(f"{link} ne parle pas, la voix est de trop")
        # Jamais la voix par défaut du fournisseur : les deux téléphones entendraient peut-être deux voix.
        if Capability.VOICE in required and entry.voice is None and entry.admission is not None:
            errors.append(f"{link} exige une voix écrite")
        thinking = entry.thinking or task.thinking
        if model.thinking_levels:
            # Jamais le défaut du fournisseur : il change d'un modèle à l'autre et coûte cher.
            if thinking is None:
                errors.append(f"{link} exige un niveau de réflexion écrit")
            elif thinking not in model.thinking_levels:
                errors.append(f"{link} n'a pas la réflexion {thinking}")
        prices = self.links[link].prices
        if entry.batch and (prices.batch_input is None or prices.batch_output is None):
            errors.append(f"{link} n'a pas de prix en lot")
        if self.links[link].per_minute and task.max_audio_seconds is None:
            errors.append(f"{link} se compte à la minute, la tâche n'a pas de durée maximale")
        if task.exactness and entry.admission is not None and entry.admission.level == AdmissionLevel.REDUCED:
            errors.append(f"tâche d'exactitude, {link} est admis en {AdmissionLevel.REDUCED}")
        return errors

    @staticmethod
    def _group_errors(chain: tuple[ChainEntry, ...]) -> list[str]:
        seen: set[str] = set()
        cut: set[str] = set()
        levels: dict[str, set[AdmissionLevel]] = {}
        previous = None
        for entry in chain:
            if entry.group is not None:
                if entry.group != previous and entry.group in seen:
                    cut.add(entry.group)
                seen.add(entry.group)
                if entry.admission is not None:
                    levels.setdefault(entry.group, set()).add(entry.admission.level)
            previous = entry.group
        return [f"le groupe {group} est coupé" for group in sorted(cut)] + [
            f"le groupe {group} mêle deux niveaux"
            for group, found in sorted(levels.items())
            if len(found) > 1
        ]

    def _preview_head_errors(self, task_name: str) -> list[str]:
        admitted = self.admitted_chain(task_name)
        if not admitted:
            return []
        head = model_id_of(admitted[0].link)
        if self.models[head].status != ReleaseStatus.PREVIEW:
            return []
        if len(admitted) > 1 and self.models[model_id_of(admitted[1].link)].status != ReleaseStatus.PREVIEW:
            return []
        return [f"la tête {head} est en aperçu sans maillon admis hors aperçu juste après"]

    def _node_and_preset_errors(self) -> list[str]:
        errors = [
            f"nœud {node} : tâche inconnue {task}"
            for node, task in self.nodes.items()
            if task not in self.tasks
        ]
        for name, preset in self.presets.items():
            for task_name, choice in preset.tasks.items():
                if task_name not in self.tasks:
                    errors.append(f"préréglage {name} : tâche inconnue {task_name}")
                elif choice.first not in {entry.link for entry in self.chains.get(task_name, ())}:
                    errors.append(f"préréglage {name} : {task_name} n'a pas {choice.first} dans sa chaîne")
                elif (
                    choice.thinking is not None
                    and choice.thinking not in self.models[model_id_of(choice.first)].thinking_levels
                ):
                    errors.append(
                        f"préréglage {name} : {choice.first} n'a pas la réflexion {choice.thinking}"
                    )
        return errors


class _UniqueKeyLoader(yaml.CSafeLoader):
    """Le chargeur sûr, qui refuse une clé écrite deux fois au lieu de garder la dernière en silence.

    Celui de libyaml : chaque application construite relit ce fichier, et chaque test HTTP en construit une.
    """

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise ValueError(f"llm-config.yaml : clé en double : {key}")
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def load_llm_config(path: Path | None = None) -> LlmConfig:
    with (path or CONFIG_PATH).open(encoding="utf-8") as file:
        content = yaml.load(file, Loader=_UniqueKeyLoader)  # noqa: S506 : un CSafeLoader
    return LlmConfig.model_validate(content)


def missing_reports(config: LlmConfig, directory: Path) -> list[str]:
    """Les empreintes de rapport citées par une admission et qu'aucun fichier du répertoire ne porte.

    L'image ne livre pas les rapports : la vérification tourne en test, sur le dépôt.
    """
    present = (
        {hashlib.sha256(file.read_bytes()).hexdigest() for file in directory.iterdir() if file.is_file()}
        if directory.is_dir()
        else set()
    )
    cited = {
        entry.admission.report
        for chain in config.chains.values()
        for entry in chain
        if entry.admission is not None
    }
    return sorted(cited - present)
