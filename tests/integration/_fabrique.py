"""Des foyers et des personnes de test, créés en direct dans la base puis retirés par `nettoie()`.

Données inventées seulement. La connexion est celle de l'administrateur local : c'est la préparation
des données, jamais le chemin éprouvé. Les sessions de connexion sont posées en direct dans leur table : la
création par la connexion est l'étape 0.4.
"""

import base64
import hashlib
import json
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg


@dataclass(frozen=True)
class Personne:
    id: UUID
    foyer_id: UUID


@dataclass(frozen=True)
class SessionDeTest:
    """Le jeton tel que le cookie le porte, et l'empreinte que la base garde."""

    id: UUID
    jeton: str
    empreinte: bytes


def jeton_et_empreinte() -> tuple[str, bytes]:
    octets = secrets.token_bytes(32)
    return base64.urlsafe_b64encode(octets).decode("ascii").rstrip("="), hashlib.sha256(octets).digest()


class Fabrique:
    def __init__(self, admin: psycopg.Connection[tuple[object, ...]]) -> None:
        self._admin = admin
        self._foyers: list[UUID] = []
        self._utilisateurs: list[UUID] = []
        self._recettes: list[UUID] = []
        self._photos: list[UUID] = []

    @property
    def admin(self) -> psycopg.Connection[tuple[object, ...]]:
        """La connexion de préparation, pour relire ou fausser une ligne que le test inspecte."""
        return self._admin

    def foyer(self) -> UUID:
        foyer_id = uuid4()
        self._admin.execute(
            "insert into public.household (id, name) values (%s, %s)", (foyer_id, f"foyer-{foyer_id.hex[:8]}")
        )
        self._foyers.append(foyer_id)
        return foyer_id

    def compte(self) -> UUID:
        """Un compte Auth sans profil : une personne qui n'est dans aucun foyer."""
        compte_id = uuid4()
        self._admin.execute(
            """
            insert into auth.users
              (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
            values ('00000000-0000-0000-0000-000000000000', %s, 'authenticated', 'authenticated', %s,
                    now(), now(), now())
            """,
            (compte_id, f"{compte_id.hex[:12]}@test.local"),
        )
        self._utilisateurs.append(compte_id)
        return compte_id

    def personne(self, foyer_id: UUID) -> Personne:
        personne_id = uuid4()
        self._admin.execute(
            """
            insert into auth.users
              (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
            values ('00000000-0000-0000-0000-000000000000', %s, 'authenticated', 'authenticated', %s,
                    now(), now(), now())
            """,
            (personne_id, f"{personne_id.hex[:12]}@test.local"),
        )
        self._utilisateurs.append(personne_id)
        self._admin.execute(
            "insert into public.user_profile (id, household_id, display_name) values (%s, %s, %s)",
            (personne_id, foyer_id, f"personne-{personne_id.hex[:6]}"),
        )
        return Personne(personne_id, foyer_id)

    def recule_l_arrivee(self, *personnes: UUID, de: timedelta = timedelta(days=30)) -> None:
        """Arrivées `de` plus tôt, dans le même ordre : leurs repas d'avant aujourd'hui sont à noter."""
        self._admin.execute(
            "update public.user_profile set created_at = created_at - %s where id = any(%s)",
            (de, list(personnes)),
        )

    def recette(self, foyer_id: UUID, *, titre: str | None = None, auteur: UUID | None = None) -> UUID:
        """Une recette privée du foyer, sans photo."""
        recette_id = uuid4()
        self._admin.execute(
            "insert into public.recipe (id, owner_household_id, origin, visibility, title, created_by)"
            " values (%s, %s, 'manuelle', 'privee', %s, %s)",
            (recette_id, foyer_id, titre or f"recette-{recette_id.hex[:8]}", auteur),
        )
        self._recettes.append(recette_id)
        return recette_id

    def session(
        self,
        personne_id: UUID,
        *,
        vue_il_y_a: timedelta = timedelta(0),
        echeance_dans: timedelta = timedelta(days=30),
        absolue_dans: timedelta = timedelta(days=90),
        revoquee: bool = False,
        ouverte_par: str = "autre",
        ouverte_avec_la_cle: UUID | None = None,
        preuve_il_y_a: timedelta = timedelta(0),
    ) -> SessionDeTest:
        """Une session posée en direct (la connexion est l'étape 0.4) ; elle part avec sa personne."""
        jeton, empreinte = jeton_et_empreinte()
        ligne = self._admin.execute(
            """
            insert into public.login_session
              (token_hash, person_id, created_at, last_seen_at, expires_at, absolute_expires_at, revoked_at,
               opened_with, opened_with_credential, reauth_at)
            values (%s, %s, now() - %s, now() - %s, now() + %s, now() + %s,
                    case when %s then now() end, %s, %s, now() - %s)
            returning id
            """,
            (
                empreinte,
                personne_id,
                vue_il_y_a,
                vue_il_y_a,
                echeance_dans,
                absolue_dans,
                revoquee,
                ouverte_par,
                ouverte_avec_la_cle,
                preuve_il_y_a,
            ),
        ).fetchone()
        assert ligne is not None
        return SessionDeTest(ligne[0], jeton, empreinte)

    def cle(self, personne_id: UUID, *, nom: str = "Clé de test", multi_appareil: bool = False) -> UUID:
        """Une clé d'accès posée en direct (clé publique factice : elle ne sert à aucune signature)."""
        self._admin.execute(
            "insert into public.webauthn_user (person_id, user_handle) values (%s, %s)"
            " on conflict (person_id) do nothing",
            (personne_id, secrets.token_bytes(64)),
        )
        ligne = self._admin.execute(
            "insert into public.webauthn_credential"
            " (person_id, credential_id, public_key, transports, backup_eligible, backup_state,"
            "  uv_initialized, aaguid, name) values (%s, %s, %s, '{internal}', %s, %s, true, %s, %s)"
            " returning id",
            (
                personne_id,
                secrets.token_bytes(32),
                b"\x01" * 77,
                multi_appareil,
                multi_appareil,
                uuid4(),
                nom,
            ),
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def photo(
        self, auteur: UUID, foyer_id: UUID, *, taille: int = 1024, type_declare: str | None = "image/jpeg"
    ) -> UUID:
        """Un objet du seau des photos de plats, tel que l'envoi de son autrice l'aurait laissé : son nom,
        sa taille et son type déclaré ; le fichier lui-même n'existe pas (le stockage des tests est faux)."""
        metadonnees = {"size": taille} | ({"mimetype": type_declare} if type_declare else {})
        ligne = self._admin.execute(
            "insert into storage.objects (bucket_id, name, owner, owner_id, metadata)"
            " values ('photos-des-plats', %s, %s, %s, %s::jsonb) returning id",
            (f"{foyer_id}/plat-{uuid4().hex[:8]}.jpg", auteur, str(auteur), json.dumps(metadonnees)),
        ).fetchone()
        assert ligne is not None
        self._photos.append(ligne[0])  # type: ignore[arg-type]
        return ligne[0]  # type: ignore[no-any-return]

    def fil_et_son_bloc(
        self, personne: Personne, genre: str = "recapitulatif", charge: Mapping[str, Any] | None = None
    ) -> tuple[UUID, UUID]:
        """Un fil de l'assistant et le bloc qu'un tour y aurait laissé, en attente de validation (version 1) ;
        par défaut, le récapitulatif de 150 g de pomme au déjeuner d'aujourd'hui. Le fil passe en cours le
        temps de l'écrire."""
        fil = self._admin.execute(
            "select private.ia_cree_le_fil(%s, %s)", (personne.foyer_id, personne.id)
        ).fetchone()
        jour = self._admin.execute("select public.aujourdhui()").fetchone()
        assert fil is not None and jour is not None
        ligne = {
            "id": str(uuid4()),
            "mark": "compris",
            "label": "Pomme",
            "quantity": {"value": 150, "unit": "g"},
            "kcal": 78,
            "protein_g": 0.4,
            "source": "dit",
            "food_id": None,
            "question": None,
            "already_noted": False,
        }
        recapitulatif = {
            "target": {"day": str(jour[0]), "meal": "lunch", "portion_id": None},
            "lines": [ligne],
            "total": {"kcal": 78, "protein_g": 0.4, "estimated": False},
            "missing": 0,
            "can_validate": True,
            "question": None,
        }
        self._admin.execute(
            "update public.ia_fil set etat = 'en_cours', jeton = id,"
            " bail_jusqu_a = now() + interval '90 seconds' where id = %s",
            fil,
        )
        bloc = self._admin.execute(
            "select private.ia_cree_le_bloc(%s, %s, %s, %s, %s, %s::jsonb, true) ->> 'id'",
            (personne.foyer_id, personne.id, fil[0], fil[0], genre, json.dumps(charge or recapitulatif)),
        ).fetchone()
        assert bloc is not None
        self._admin.execute(
            "update public.ia_fil set etat = 'attente_validation', jeton = null, bail_jusqu_a = null"
            " where id = %s",
            fil,
        )
        return fil[0], UUID(str(bloc[0]))  # type: ignore[arg-type]

    def tour_fini(self, personne: Personne, fil: UUID, texte: str | None, reponse: str = "Noté.") -> UUID:
        """Un tour répondu du fil : le message de la personne (`None` passé ses deux jours) et la réponse."""
        tour = uuid4()
        self._admin.execute(
            "insert into public.ia_tour (fil_id, id, person_id, empreinte, etat, issue, reponse, texte,"
            " cree_le, fini_le)"
            " values (%s, %s, %s, repeat('0', 64), 'fini', 'repondu', %s::jsonb, %s, now(), now())",
            (fil, tour, personne.id, json.dumps({"segments": [{"t": "txt", "v": reponse}]}), texte),
        )
        return tour

    def nettoie(self) -> None:
        # Le stockage refuse qu'on retire un objet en SQL, sauf à le dire pour la transaction.
        with self._admin.transaction():
            self._admin.execute("set local storage.allow_delete_query = 'true'")
            self._admin.execute("delete from storage.objects where id = any(%s)", (self._photos,))
        # Pas de clé étrangère de la recette vers le foyer : la suppression du foyer ne l'emporte pas.
        self._admin.execute("delete from public.recipe where id = any(%s)", (self._recettes,))
        # Le foyer ensuite : la suppression emporte les profils et tout ce qui en dépend.
        self._admin.execute("delete from public.household where id = any(%s)", (self._foyers,))
        self._admin.execute("delete from auth.users where id = any(%s)", (self._utilisateurs,))
