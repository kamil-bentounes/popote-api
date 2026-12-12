"""Les préférences de la personne (« Popote parle ») et de l'appareil (« Mains libres »)."""

from pydantic import Field, StrictBool

from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.reglages import SettingsPatch


class PersonPreferences(Sortie):
    speak_replies: bool = Field(description="Popote lit ses réponses à voix haute, sur tous les appareils.")


class DevicePreferences(Sortie):
    hands_free: bool = Field(description="Mains libres, sur l'appareil de cette session seulement.")


class Preferences(Sortie):
    person: PersonPreferences
    device: DevicePreferences = Field(description="Celles de la session qui fait la requête.")


class PreferenceChange(Entree):
    enabled: StrictBool


class PreferenceSet(Sortie):
    key: str
    enabled: bool = Field(description="La valeur écrite.")
    patch: SettingsPatch
