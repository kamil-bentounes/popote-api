"""Aides des tests de la banque : une scène à heure fixe, où l'on change de personne et de rôle."""

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_foyers import Foyers, Ligne, comme
from psycopg import Cursor, sql
from psycopg.types.json import Jsonb

MAINTENANT = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
SECRET = b"\x07" * 32
AUTRE_SECRET = b"\x08" * 32
SESSION = b"session-chiffree-de-la-banque"
UID = base64.b64encode(b"uid-chiffre-invente" * 2).decode()  # 38 octets, la taille d'un uid chiffré

FONCTIONS = {
    "budget_demarre_un_accord(uuid, text, text, text, text, uuid, bytea)": {"authenticated"},
    "budget_choisit_les_comptes(uuid, uuid[], text, int, jsonb, smallint)": {"authenticated"},
    "budget_prend_la_demande(uuid, bytea, uuid, timestamptz)": {"popote_api"},
    "budget_termine_la_demande(uuid, uuid, bytea, smallint, jsonb, text, timestamptz, text[], timestamptz)": {
        "popote_api"
    },
    "budget_secret_du_candidat(uuid, uuid)": {"popote_api"},
    "budget_comptes_retenus(uuid, uuid, uuid[])": {"popote_api"},
    "budget_identites_branchees(uuid)": {"popote_api"},
    "budget_ecarte_la_demande(uuid, uuid, bytea, smallint)": {"popote_api"},
    "budget_secret_de_fermeture(uuid)": {"service_role"},
}
ROLES = ("anon", "authenticated", "service_role", "popote_api", "popote_internal")


class Scene:
    """Une transaction à heure fixe, où l'on change de personne et de rôle comme les appelants réels."""

    def __init__(self, curseur: Cursor[Ligne], monde: Foyers) -> None:
        self.cx, self.f = curseur, monde
        # `postgres` administre `popote_api` sans pouvoir le devenir : le droit se pose dans la transaction.
        curseur.execute("grant popote_api to postgres with set true")
        curseur.execute("select set_config('popote.maintenant', %s, true)", (MAINTENANT.isoformat(),))

    def moi(self, personne: UUID) -> "Scene":
        self.cx.execute("reset role")
        self.cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne), "role": "authenticated"}),),
        )
        self.cx.execute("set local role authenticated")
        return self

    def en_tant_que(self, role: str) -> "Scene":
        self.cx.execute("reset role")
        self.cx.execute(sql.SQL("set local role {}").format(sql.Identifier(role)))
        return self

    def appel(self, texte: str, *parametres: Any) -> dict[str, Any]:
        ligne = self.cx.execute(texte, parametres).fetchone()
        assert ligne is not None
        resultat: dict[str, Any] = ligne[0]
        return resultat

    def demarre(
        self,
        personne: UUID,
        *,
        id: UUID | None = None,
        but: str = "new",
        usage: str = "joint",
        remplace: UUID | None = None,
        secret: bytes = SECRET,
        banque: str = "Caisse d'exemple 01",
    ) -> dict[str, Any]:
        self.moi(personne)
        return self.appel(
            "select public.budget_demarre_un_accord(%s, %s, %s, %s, 'FR', %s, %s)",
            id or uuid4(), but, usage, banque, remplace, secret,
        )  # fmt: skip

    def prend(
        self,
        id: UUID,
        secret: bytes = SECRET,
        personne: UUID | None = None,
        *,
        apres: int = 10,
    ) -> dict[str, Any]:
        self.en_tant_que("popote_api")
        return self.appel(
            "select public.budget_prend_la_demande(%s, %s, %s, %s)",
            id, secret, personne, MAINTENANT + timedelta(seconds=apres),
        )  # fmt: skip

    def termine(
        self,
        id: UUID,
        *,
        resultat: str = "consumed",
        comptes: list[dict[str, Any]] | None = None,
        connexion: UUID | None = None,
        apres: int = 20,
    ) -> dict[str, Any]:
        self.en_tant_que("popote_api")
        return self.appel(
            "select public.budget_termine_la_demande(%s, %s, %s, %s::smallint, %s, %s, %s, %s::text[], %s)",
            id, connexion, SESSION, 1, Jsonb(comptes if comptes is not None else [compte(0)]), resultat,
            MAINTENANT + timedelta(days=90), ["PSU-IP-ADDRESS"], MAINTENANT + timedelta(seconds=apres),
        )  # fmt: skip

    def choisit(
        self,
        personne: UUID,
        connexion: UUID,
        comptes: list[UUID],
        *,
        confirmation: str = "confirm_joint",
        version: int = 1,
        porteurs: dict[UUID, UUID] | None = None,
    ) -> dict[str, Any]:
        """`porteurs` : le compte qui portera l'`uid` de chaque compte proposé (lu comme l'API par défaut)."""
        if porteurs is None:
            porteurs = self.porteurs(personne, connexion, comptes)
        uids = {str(porteurs.get(c, c)): UID for c in comptes}
        self.moi(personne)
        return self.appel(
            "select public.budget_choisit_les_comptes(%s, %s::uuid[], %s, %s, %s, %s::smallint)",
            connexion, comptes, confirmation, version, Jsonb(uids), 1,
        )  # fmt: skip

    def porteurs(self, personne: UUID, connexion: UUID, comptes: list[UUID]) -> dict[UUID, UUID]:
        self.cx.execute("reset role")
        lignes = self.cx.execute(
            "select proposed_id, retained_id from public.budget_comptes_retenus(%s, %s, %s::uuid[])",
            (personne, connexion, comptes),
        ).fetchall()
        return {propose: retenu for propose, retenu in lignes}

    def un(self, requete: str, *parametres: Any) -> Ligne | None:
        self.cx.execute("reset role")
        return self.cx.execute(requete, parametres).fetchone()

    def comptes_de(self, connexion: UUID) -> list[Ligne]:
        self.cx.execute("reset role")
        return self.cx.execute(
            "select id, ordinal, chosen, uid_enc is not null from public.budget_bank_account"
            " where connection_id = %s order by ordinal",
            (connexion,),
        ).fetchall()

    def etat(self, connexion: UUID) -> Ligne:
        ligne = self.un("select state, version from public.budget_bank_connection where id = %s", connexion)
        assert ligne is not None
        return ligne

    def accorde(
        self, personne: UUID, *, usage: str = "joint", comptes: list[dict[str, Any]] | None = None,
        but: str = "new", remplace: UUID | None = None, banque: str = "Caisse d'exemple 01",
    ) -> tuple[UUID, UUID, list[UUID]]:  # fmt: skip
        """Le chemin entier jusqu'à une connexion candidate : (demande, connexion, comptes)."""
        demande, connexion = uuid4(), uuid4()
        assert (
            self.demarre(personne, id=demande, usage=usage, but=but, remplace=remplace, banque=banque)[
                "status"
            ]
            == "ok"
        )
        assert self.prend(demande)["status"] == "ok"
        assert self.termine(demande, connexion=connexion, comptes=comptes)["status"] == "ok"
        return demande, connexion, [row[0] for row in self.comptes_de(connexion)]

    def branche(self, personne: UUID, **options: Any) -> tuple[UUID, list[UUID]]:
        """Le chemin entier jusqu'à une connexion qui lit : (connexion, comptes choisis)."""
        usage = options.get("usage", "joint")
        _, connexion, ids = self.accorde(personne, **options)
        choix = ids[:1] if usage == "joint" else ids
        confirmation = "confirm_joint" if usage == "joint" else "confirm_personal"
        resultat = self.choisit(personne, connexion, choix, confirmation=confirmation)
        assert resultat["status"] == "ok", resultat
        return connexion, choix


def compte(ordinal: int, *, kind: str = "CACC", empreinte: str | None = None) -> dict[str, Any]:
    return {
        "ordinal": ordinal, "last4": f"{ordinal + 1:04d}", "kind": kind,
        "identity_hmac": empreinte or f"{ordinal + 1:02x}" * 32,
    }  # fmt: skip


@pytest.fixture
def scene(foyers: Foyers) -> Any:
    with comme(foyers.admin, None) as curseur:
        yield Scene(curseur, foyers)
