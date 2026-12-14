"""Tests de ops/banque_essai.py contre un faux Enable Banking (transport httpx, aucun réseau)."""

import base64
import json
import re
import sys
import textwrap
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from popote_api.infra.jwt_banque import SignataireBanque

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import banque_essai as essai

APPLICATION = "00000000-0000-4000-8000-000000000001"
CODE = "code-secret-de-la-banque"
SESSION = "session-secrete-0001"
# Construit en deux morceaux : aucune valeur de forme d'IBAN n'est écrite dans le dépôt.
IBAN_FORME = "FR76" + "30006000011234567890189"
DOCUMENT = (
    "avant\n<!-- essai:bac-a-sable:debut -->\nvieux\n<!-- essai:bac-a-sable:fin -->\n"
    "<!-- essai:reel:debut -->\n<!-- essai:reel:fin -->\napres\n"
)


@pytest.fixture(scope="module")
def cle() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(65537, 3072)


def pem_de(cle: rsa.RSAPrivateKey) -> str:
    return cle.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


@dataclass
class FauxEnableBanking:
    """Reproduit ce que le script lit ; rend un 429 à la requête de données qui suit `plafond`."""

    environnement: str = "SANDBOX"
    plafond: int | None = None
    deux_comptes: bool = True
    code_du_rejeu: str = "ALREADY_AUTHORIZED"
    requetes: list[tuple[str, str]] = field(default_factory=list)
    en_tetes: list[httpx.Headers] = field(default_factory=list)
    donnees: int = 0
    rejeu_accepte: bool = False
    suppression_refusee: bool = False
    banques: list[dict[str, Any]] = field(default_factory=list)
    pays_demandes: list[str | None] = field(default_factory=list)
    octets_de_la_liste: int = 0

    def __call__(self, requete: httpx.Request) -> httpx.Response:
        chemin = requete.url.path
        self.requetes.append((requete.method, chemin))
        self.en_tetes.append(requete.headers)
        if chemin == "/application":
            return httpx.Response(
                200,
                json={
                    "name": "Popote",
                    "kid": APPLICATION,
                    "environment": self.environnement,
                    "redirect_urls": ["http://localhost:5173/retour"],
                    "active": True,
                    "countries": ["FR", "FI"],
                    "services": ["AIS"],
                },
            )
        if chemin == "/aspsps":
            return self.liste_de(requete.url.params.get("country"))
        if chemin == "/auth":
            return httpx.Response(
                200, json={"url": "https://banque.enablebanking.com/x", "authorization_id": "a"}
            )
        if chemin == "/sessions" and requete.method == "POST":
            if json.loads(requete.content)["code"] != CODE:
                return httpx.Response(401, json={"error": "WRONG_AUTHORIZATION_CODE", "message": IBAN_FORME})
            if (
                any(m == "POST" and c == "/sessions" for m, c in self.requetes[:-1])
                and not self.rejeu_accepte
            ):
                return httpx.Response(422, json={"error": self.code_du_rejeu})
            comptes = [{"uid": "uid-1", "identification_hash": "h1"}]
            if self.deux_comptes:
                comptes.append({"uid": "uid-2", "identification_hash": "h2"})
            return httpx.Response(200, json={"session_id": SESSION, "accounts": comptes})
        if chemin == f"/sessions/{SESSION}" and requete.method == "GET":
            return httpx.Response(200, json={"status": "AUTHORIZED", "accounts": [], "created": "x"})
        if chemin == f"/sessions/{SESSION}" and requete.method == "DELETE":
            return httpx.Response(500 if self.suppression_refusee else 200, json={})
        if re.fullmatch(r"/accounts/uid-\d/(balances|transactions)", chemin):
            return self.donnees_de(chemin, requete)
        return httpx.Response(404, json={"error": "SESSION_DOES_NOT_EXIST"})

    def donnees_de(self, chemin: str, requete: httpx.Request) -> httpx.Response:
        self.donnees += 1
        if self.plafond is not None and self.donnees > self.plafond:
            return httpx.Response(429, json={"error": "ASPSP_RATE_LIMIT_EXCEEDED"})
        if chemin.endswith("/balances"):
            return httpx.Response(
                200, json={"balances": [{"balance_type": "ITBD"}, {"balance_type": "CLBD"}]}
            )
        suite = requete.url.params.get("continuation_key")
        operations = [
            {
                "status": "BOOK",
                "entry_reference": "r",
                "booking_date": "2026-11-01",
                "creditor": {"name": "Tiers"},
            }
            for _ in range(10)
        ]
        operations.append({"status": "PDNG", "creditor": {"name": IBAN_FORME}})
        corps: dict[str, Any] = {"transactions": operations}
        if suite is None:
            corps["continuation_key"] = "suite-secrete"
        return httpx.Response(200, json=corps)

    def liste_de(self, pays: str | None) -> httpx.Response:
        self.pays_demandes.append(pays)
        if pays is None:
            # Toute la liste du bac à sable dépasse 1 Mio (relevé du 14/12) : le Mock y est une fois par pays.
            reponse = httpx.Response(200, json={"aspsps": [self.mock("FI")] * 20_000})
        else:
            banques = self.banques or [self.mock(pays)]
            reponse = httpx.Response(200, json={"aspsps": [b for b in banques if b["country"] == pays]})
        self.octets_de_la_liste = len(reponse.content)
        return reponse

    @staticmethod
    def mock(pays: str) -> dict[str, Any]:
        return {"name": "Mock ASPSP", "country": pays, "maximum_consent_validity": 86_400 * 90}


@dataclass
class Poste:
    """Les moyens du script : tout ce qui sort est gardé pour être fouillé."""

    faux: FauxEnableBanking
    pem: str
    adresse_collee: list[str]
    sorties: list[str] = field(default_factory=list)
    presse_papiers_vide: int = 0

    def moyens(self) -> essai.Moyens:
        adresses = iter(self.adresse_collee)

        def vide() -> None:
            self.presse_papiers_vide += 1

        return essai.Moyens(
            presse_papiers=lambda: self.pem,
            vide_le_presse_papiers=vide,
            saisie_secrete=lambda _: base64.b64encode(self.pem.encode()).decode(),
            saisie=lambda _: next(adresses),
            sortie=self.sorties.append,
            horloge=lambda: 1_800_000_000.0,
            transport=httpx.MockTransport(self.faux),
        )


@pytest.fixture
def poste(cle: rsa.RSAPrivateKey) -> Poste:
    retour = f"http://localhost:5173/retour?code={CODE}&state=%s"
    return Poste(FauxEnableBanking(), pem_de(cle), [retour])


def lance(poste: Poste, tmp_path: Path, *arguments: str) -> int:
    preuves, banques = tmp_path / "preuves.md", tmp_path / "banques.json"
    if not preuves.exists():
        preuves.write_text(DOCUMENT, encoding="utf-8")
    return essai.lance(
        [*arguments, "--application-id", APPLICATION, "--preuves", str(preuves), "--banques", str(banques)],
        poste.moyens(),
    )


def prepare_le_retour(poste: Poste, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le `state` du départ est tiré au hasard : on le fixe pour que le retour collé le porte."""
    monkeypatch.setattr(essai.secrets, "token_hex", lambda _: "etat-du-depart")
    poste.adresse_collee[:] = [a % "etat-du-depart" for a in poste.adresse_collee]


class TestCle:
    def test_presse_papiers_vide_apres_une_cle_valide(self, poste: Poste) -> None:
        essai.lis_la_cle(False, APPLICATION, poste.moyens())
        assert poste.presse_papiers_vide == 1

    def test_presse_papiers_vide_meme_si_la_cle_est_illisible(self, poste: Poste) -> None:
        poste.pem = "ceci n'est pas une clé"
        with pytest.raises(essai.AccesError) as erreur:
            essai.lis_la_cle(False, APPLICATION, poste.moyens())
        assert poste.presse_papiers_vide == 1
        assert "ceci" not in str(erreur.value)

    def test_cle_elliptique_refusee(self, poste: Poste) -> None:
        from cryptography.hazmat.primitives.asymmetric import ec

        poste.pem = (
            ec.generate_private_key(ec.SECP256R1())
            .private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
            .decode()
        )
        with pytest.raises(essai.AccesError):
            essai.lis_la_cle(False, APPLICATION, poste.moyens())

    def test_cle_trop_courte_refusee(self, poste: Poste) -> None:
        poste.pem = pem_de(rsa.generate_private_key(65537, 2048))
        with pytest.raises(essai.AccesError):
            essai.lis_la_cle(False, APPLICATION, poste.moyens())

    def test_saisie_secrete_ne_touche_pas_au_presse_papiers(self, poste: Poste) -> None:
        essai.lis_la_cle(True, APPLICATION, poste.moyens())
        assert poste.presse_papiers_vide == 0


def fichier_de_cle(dossier: Path, contenu: str | bytes, mode: int = 0o600) -> Path:
    chemin = dossier / "application.pem"
    chemin.write_bytes(contenu.encode() if isinstance(contenu, str) else contenu)
    chemin.chmod(mode)
    return chemin


class TestFichierDeCle:
    def test_une_cle_lisible_de_soi_seul_est_lue(self, poste: Poste, tmp_path: Path) -> None:
        for mode in (0o600, 0o400):
            chemin = fichier_de_cle(tmp_path, poste.pem, mode)
            assert essai.lis_le_fichier_de_cle(chemin) == poste.pem.encode()

    @pytest.mark.parametrize("mode", [0o640, 0o604, 0o660])
    def test_un_fichier_lisible_par_d_autres_est_refuse(
        self, poste: Poste, tmp_path: Path, mode: int
    ) -> None:
        chemin = fichier_de_cle(tmp_path, poste.pem, mode)
        with pytest.raises(essai.AccesError, match="chmod 600") as erreur:
            essai.lis_le_fichier_de_cle(chemin)
        assert "PRIVATE" not in str(erreur.value)

    def test_un_lien_symbolique_est_refuse(self, poste: Poste, tmp_path: Path) -> None:
        lien = tmp_path / "lien.pem"
        lien.symlink_to(fichier_de_cle(tmp_path, poste.pem))
        with pytest.raises(essai.AccesError):
            essai.lis_le_fichier_de_cle(lien)

    def test_un_dossier_ou_un_fichier_absent_est_refuse(self, tmp_path: Path) -> None:
        for chemin in (tmp_path, tmp_path / "absent.pem"):
            with pytest.raises(essai.AccesError):
                essai.lis_le_fichier_de_cle(chemin)

    def test_un_fichier_trop_gros_est_refuse(self, tmp_path: Path) -> None:
        chemin = fichier_de_cle(tmp_path, b"x" * (essai.OCTETS_MAX_FICHIER_DE_CLE + 1))
        with pytest.raises(essai.AccesError, match="trop gros"):
            essai.lis_le_fichier_de_cle(chemin)

    def test_le_releve_lit_la_cle_du_fichier_sans_toucher_au_presse_papiers(
        self, poste: Poste, tmp_path: Path
    ) -> None:
        chemin = fichier_de_cle(tmp_path, poste.pem)
        poste.faux.environnement = "PRODUCTION"
        poste.pem = "le presse-papiers ne doit pas être lu"
        assert lance(poste, tmp_path, "--reel", "--cle", str(chemin)) == 0
        assert poste.presse_papiers_vide == 0
        assert poste.faux.requetes == [("GET", "/application"), ("GET", "/aspsps")]

    def test_le_releve_refuse_un_fichier_lisible_par_d_autres(self, poste: Poste, tmp_path: Path) -> None:
        chemin = fichier_de_cle(tmp_path, poste.pem, 0o644)
        assert lance(poste, tmp_path, "--reel", "--cle", str(chemin)) == 2
        assert poste.faux.requetes == []

    def test_cle_et_cle_saisie_s_excluent(self, poste: Poste, tmp_path: Path) -> None:
        with pytest.raises(SystemExit):
            lance(poste, tmp_path, "--reel", "--cle-saisie", "--cle", str(tmp_path / "cle.pem"))


class TestAblanc:
    @pytest.mark.parametrize("mode", ["--bac-a-sable", "--reel"])
    def test_aucune_requete_aucune_lecture_aucune_ecriture(
        self, poste: Poste, tmp_path: Path, mode: str
    ) -> None:
        poste.pem = "ne doit pas être lu"
        assert lance(poste, tmp_path, "--a-blanc", mode) == 0
        assert poste.faux.requetes == []
        assert poste.presse_papiers_vide == 0
        assert (tmp_path / "preuves.md").read_text(encoding="utf-8") == DOCUMENT
        assert not (tmp_path / "banques.json").exists()
        assert any("GET /" in ligne or "POST /" in ligne for ligne in poste.sorties)


class TestReel:
    def banques(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "Crédit Agricole Alpes",
                "country": "FR",
                "group": {"name": "Crédit Agricole"},
                "maximum_consent_validity": 15_552_000,
                "required_psu_headers": ["Psu-Ip-Address"],
            },
            {
                "name": "Crédit Agricole Midi",
                "country": "FR",
                "group": {"name": "Crédit Agricole"},
                "maximum_consent_validity": 7_776_000,
            },
            {"name": "Caisse d'Épargne Nord", "country": "FR"},
            {"name": IBAN_FORME, "country": "FR"},
        ]

    def test_seuls_application_et_banques_sont_appeles(self, poste: Poste, tmp_path: Path) -> None:
        poste.faux.environnement = "PRODUCTION"
        poste.faux.banques = self.banques()
        assert lance(poste, tmp_path, "--reel") == 0
        assert poste.faux.requetes == [("GET", "/application"), ("GET", "/aspsps")]

    def test_ecrit_les_noms_publics_et_les_nombres(self, poste: Poste, tmp_path: Path) -> None:
        poste.faux.environnement = "PRODUCTION"
        poste.faux.banques = self.banques()
        lance(poste, tmp_path, "--reel")
        banques = json.loads((tmp_path / "banques.json").read_text(encoding="utf-8"))
        assert [b["name"] for b in banques] == [
            "Caisse d'Épargne Nord",
            "Crédit Agricole Alpes",
            "Crédit Agricole Midi",
        ]
        assert IBAN_FORME not in (tmp_path / "banques.json").read_text(encoding="utf-8")
        preuves = (tmp_path / "preuves.md").read_text(encoding="utf-8")
        assert "| N1 | `entrees_credit_agricole` | 2 |" in preuves
        assert "| N1 | `groupes_distincts_credit_agricole` | 1 |" in preuves
        assert "| N3 | `en_tetes_psu_vus` | Psu-Ip-Address |" in preuves
        assert "| N3 | `banques_avec_en_tetes_psu_requis` | 1 |" in preuves
        assert "avant\n" in preuves
        assert preuves.endswith("apres\n")

    def test_la_taille_de_la_liste_de_france_est_relevee(self, poste: Poste, tmp_path: Path) -> None:
        poste.faux.environnement = "PRODUCTION"
        poste.faux.banques = self.banques()
        lance(poste, tmp_path, "--reel")
        preuves = (tmp_path / "preuves.md").read_text(encoding="utf-8")
        assert poste.faux.pays_demandes == ["FR"]
        assert f"| contrat | `octets_de_la_liste_fr` | {poste.faux.octets_de_la_liste} |" in preuves

    def test_refuse_une_application_de_bac_a_sable(self, poste: Poste, tmp_path: Path) -> None:
        assert lance(poste, tmp_path, "--reel") == 2
        assert poste.faux.requetes == [("GET", "/application")]


class TestBacASable:
    def test_parcours_complet_et_nettoyage_de_la_session(
        self, poste: Poste, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        prepare_le_retour(poste, monkeypatch)
        assert lance(poste, tmp_path, "--bac-a-sable") == 0
        assert poste.faux.requetes[-1] == ("DELETE", f"/sessions/{SESSION}")
        preuves = (tmp_path / "preuves.md").read_text(encoding="utf-8")
        assert "| N2 | `erreur_du_rejeu_du_code` | ALREADY_AUTHORIZED |" in preuves
        assert "| N4 | `types_de_solde_compte_0` | CLBD, ITBD |" in preuves
        assert "| N5 | `taille_des_pages_compte_0` | p11, p11 |" in preuves
        assert "| N6 | `operations_sans_booking_date_compte_0` | 2 |" in preuves
        assert "| N12 | `comptes_sans_uid` | 0 |" in preuves
        assert "| N13 | `limite_atteinte` | non |" in preuves

    def test_le_mock_se_cherche_dans_la_liste_d_un_pays_qui_tient_sous_la_borne(
        self, poste: Poste, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        prepare_le_retour(poste, monkeypatch)
        assert lance(poste, tmp_path, "--bac-a-sable") == 0
        assert poste.faux.pays_demandes == ["FR"]
        preuves = (tmp_path / "preuves.md").read_text(encoding="utf-8")
        assert f"| contrat | `octets_de_la_liste_fr` | {poste.faux.octets_de_la_liste} |" in preuves

    def test_session_supprimee_meme_si_le_parcours_echoue(
        self, poste: Poste, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        prepare_le_retour(poste, monkeypatch)
        poste.faux.plafond = 0
        assert lance(poste, tmp_path, "--bac-a-sable") == 1
        assert poste.faux.requetes[-1] == ("DELETE", f"/sessions/{SESSION}")

    def test_plafond_releve_en_nombre_de_requetes(
        self, poste: Poste, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        prepare_le_retour(poste, monkeypatch)
        poste.faux.plafond = 5
        lance(poste, tmp_path, "--bac-a-sable")
        preuves = (tmp_path / "preuves.md").read_text(encoding="utf-8")
        assert "| N13 | `requetes_de_donnees_faites` | 6 |" in preuves
        assert "| N13 | `limite_atteinte` | oui |" in preuves
        assert "| N13 | `code_du_premier_refus` | ASPSP_RATE_LIMIT_EXCEEDED |" in preuves

    def test_jamais_plus_de_six_requetes_de_donnees(
        self, poste: Poste, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        prepare_le_retour(poste, monkeypatch)
        lance(poste, tmp_path, "--bac-a-sable")
        assert poste.faux.donnees == essai.REQUETES_DE_DONNEES_MAX

    def test_refuse_une_application_de_production(
        self, poste: Poste, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        prepare_le_retour(poste, monkeypatch)
        poste.faux.environnement = "PRODUCTION"
        assert lance(poste, tmp_path, "--bac-a-sable") == 2
        assert [m for m, _ in poste.faux.requetes] == ["GET"]

    def test_state_different_refuse_sans_echange_du_code(self, poste: Poste, tmp_path: Path) -> None:
        poste.adresse_collee[:] = [f"http://localhost:5173/retour?code={CODE}&state=autre"]
        assert lance(poste, tmp_path, "--bac-a-sable") == 1
        assert ("POST", "/sessions") not in poste.faux.requetes

    def test_accord_refuse_releve_les_noms_sans_les_valeurs(self, poste: Poste, tmp_path: Path) -> None:
        poste.adresse_collee[:] = [
            "http://localhost:5173/retour?error=access_denied&state=x&error_description=secret"
        ]
        assert lance(poste, tmp_path, "--bac-a-sable") == 1
        assert ("POST", "/sessions") not in poste.faux.requetes

    def test_lecture_du_retour(self) -> None:
        retour = essai.lis_le_retour(
            "http://x/r?code=le-code&state=etat-secret&error=access_denied&error_description=t"
        )
        assert retour.noms == ("code", "error", "error_description", "state")
        assert retour.erreur == "access_denied"
        assert "le-code" not in repr(retour)
        assert "etat-secret" not in repr(retour)

    def test_avec_refus_releve_les_parametres_du_retour_refuse(
        self, poste: Poste, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        prepare_le_retour(poste, monkeypatch)
        poste.adresse_collee.append("http://localhost:5173/retour?error=access_denied&state=etat-du-depart")
        assert lance(poste, tmp_path, "--bac-a-sable", "--avec-refus") == 0
        preuves = (tmp_path / "preuves.md").read_text(encoding="utf-8")
        assert "| N2 | `parametres_du_retour_refuse` | error, state |" in preuves
        assert "| N2 | `valeur_de_error_au_refus` | access_denied |" in preuves


class TestSecrets:
    def test_aucun_secret_dans_la_sortie_ni_dans_le_document(
        self, poste: Poste, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        prepare_le_retour(poste, monkeypatch)
        caplog.set_level("DEBUG")
        lance(poste, tmp_path, "--bac-a-sable")
        corps_de_la_cle = poste.pem.splitlines()[1]
        jetons = {e["authorization"].removeprefix("Bearer ") for e in poste.faux.en_tetes}
        tout = "\n".join([*poste.sorties, caplog.text, (tmp_path / "preuves.md").read_text(encoding="utf-8")])
        for secret in (
            corps_de_la_cle,
            CODE,
            SESSION,
            "etat-du-depart",
            "suite-secrete",
            "uid-1",
            IBAN_FORME,
            *jetons,
        ):
            assert secret not in tout

    def test_repr_du_client_ne_montre_ni_cle_ni_jeton(self, cle: rsa.RSAPrivateKey) -> None:
        client = essai.Client(SignataireBanque(pem_de(cle).encode(), APPLICATION))
        assert "PRIVATE" not in repr(client)
        assert APPLICATION not in repr(client)


class TestEcritureDesPreuves:
    def test_un_iban_est_refuse(self) -> None:
        with pytest.raises(essai.ValeurRefusee):
            essai.Releve("N1", "groupe", (IBAN_FORME,))

    def test_un_iban_avec_espaces_dans_un_nom_de_banque_est_ecarte(self) -> None:
        assert (
            essai.banque_publique({"name": " ".join(textwrap.wrap(IBAN_FORME, 4)), "country": "FR"}) is None
        )

    @pytest.mark.parametrize("valeur", ["avec|barre", "deux mots", "ligne\nsuivante", "12345678"])
    def test_une_valeur_qui_n_est_pas_un_nom_est_refusee(self, valeur: str) -> None:
        with pytest.raises(essai.ValeurRefusee):
            essai.Releve("N1", "cle", (valeur,))

    def test_cle_de_releve_invalide(self) -> None:
        with pytest.raises(essai.ValeurRefusee):
            essai.Releve("N1", "Cle|piegee", 1)

    def test_les_noms_de_champs_hostiles_sont_ecartes(self) -> None:
        assert essai.noms_des_champs({"ok": 1, "a b": 2, "x|y": 3, IBAN_FORME: 4}) == ("ok",)

    def test_document_sans_reperes_refuse(self, tmp_path: Path) -> None:
        chemin = tmp_path / "preuves.md"
        chemin.write_text("rien\n", encoding="utf-8")
        with pytest.raises(essai.AccesError):
            essai.ecrit_la_section(chemin, "reel", [], date(2026, 12, 1))
        assert chemin.read_text(encoding="utf-8") == "rien\n"

    def test_ecrire_deux_fois_remplace_la_section(self, tmp_path: Path) -> None:
        chemin = tmp_path / "preuves.md"
        chemin.write_text(DOCUMENT, encoding="utf-8")
        for valeur in (1, 2):
            essai.ecrit_la_section(
                chemin, "reel", [essai.Releve("N1", "banques_de_france", valeur)], date(2026, 12, 1)
            )
        texte = chemin.read_text(encoding="utf-8")
        assert texte.count("banques_de_france") == 1
        assert "| 2 |" in texte
        assert "vieux" in texte


class TestRobustesse:
    def test_le_rejeu_qui_ouvre_une_seconde_session_la_ferme_aussi(
        self, poste: Poste, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        prepare_le_retour(poste, monkeypatch)
        poste.faux.rejeu_accepte = True
        assert lance(poste, tmp_path, "--bac-a-sable") == 0
        assert poste.faux.requetes.count(("DELETE", f"/sessions/{SESSION}")) == 2

    def test_une_suppression_refusee_est_dite(
        self, poste: Poste, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        prepare_le_retour(poste, monkeypatch)
        poste.faux.suppression_refusee = True
        assert lance(poste, tmp_path, "--bac-a-sable") == 0
        assert any("n'a pas pu être supprimée" in ligne for ligne in poste.sorties)

    def test_retour_sans_state_refuse(self, poste: Poste, tmp_path: Path) -> None:
        poste.adresse_collee[:] = [f"http://localhost:5173/retour?code={CODE}"]
        assert lance(poste, tmp_path, "--bac-a-sable") == 1
        assert ("POST", "/sessions") not in poste.faux.requetes

    def test_state_non_ascii_refuse_sans_trace(self, poste: Poste, tmp_path: Path) -> None:
        poste.adresse_collee[:] = [f"http://localhost:5173/retour?code={CODE}&state=%C3%A9"]
        assert lance(poste, tmp_path, "--bac-a-sable") == 1

    def test_reponse_de_forme_inattendue_sort_en_un(self, poste: Poste, tmp_path: Path) -> None:
        poste.faux.banques = [{"name": "Mock ASPSP", "maximum_consent_validity": "pas un nombre"}]
        poste.adresse_collee[:] = ["http://localhost:5173/retour"]
        assert lance(poste, tmp_path, "--bac-a-sable") == 1

    @pytest.mark.parametrize(
        "adresse", ["http://banque.enablebanking.com/x", "https://enablebanking.com.evil.test/x"]
    )
    def test_adresse_de_la_banque_hors_hote_refusee(self, adresse: str) -> None:
        assert not essai.adresse_de_la_banque_valide(adresse)

    def test_aucun_fichier_de_banques_si_le_document_n_a_pas_de_reperes(
        self, poste: Poste, tmp_path: Path
    ) -> None:
        poste.faux.environnement = "PRODUCTION"
        (tmp_path / "preuves.md").write_text("rien\n", encoding="utf-8")
        assert lance(poste, tmp_path, "--reel") == 2
        assert not (tmp_path / "banques.json").exists()

    def test_nombre_hors_bornes_refuse(self) -> None:
        with pytest.raises(essai.ValeurRefusee):
            essai.Releve("N5", "cle", 10**12)
