"""0.4bis S10b : le message et les textes des avis de sécurité (purs ; le parcours est dans l'intégration)."""

import logging
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

from popote_api.infra import mails_textes as textes
from popote_api.infra.mails import (
    BoiteDeTest,
    EnvoiParEnveloppe,
    GenreDAvis,
    MailAbsent,
    MailIndisponible,
    MessageAvis,
    MessageCode,
    TypeDeMail,
    envoie_sans_remonter,
)
from popote_api.infra.mails_gabarit import enroule
from popote_api.infra.mails_textes import Enveloppe
from popote_api.security import avis as module_avis
from popote_api.security.appareil import NAVIGATEURS, SYSTEMES, Appareil
from popote_api.security.avis import AvisDemande, envoie_l_avis

ADRESSE = "claire@example.org"
QUAND = datetime(2031, 3, 1, 12, 5, tzinfo=UTC)  # 13 h 05 à Paris
CHROME = Appareil("chrome", "windows")


def avis(
    genre: GenreDAvis = GenreDAvis.cle_ajoutee, appareil: Appareil = CHROME, quand: datetime = QUAND
) -> MessageAvis:
    return MessageAvis(ADRESSE, genre, appareil, quand)


@pytest.mark.parametrize(
    ("genre", "objet", "debut", "fin"),
    [
        (
            GenreDAvis.connexion_par_code,
            "Nouvelle connexion à ton compte Popote",
            "Une connexion vient d’avoir lieu sur ton compte Popote, avec un code reçu par mail.",
            "C’est toi ? Tu n’as rien à faire.\n\n"
            "Ce n’est pas toi ? Ouvre Popote, ferme tes sessions dans « Mes appareils », "
            "puis change le mot de passe de ta boîte mail.",
        ),
        (
            GenreDAvis.cle_ajoutee,
            "Une clé d’accès a été ajoutée à Popote",
            "Une clé d’accès vient d’être ajoutée à ton compte Popote.",
            "Si c’est toi, tu n’as rien à faire.\n\n"
            "Si ce n’est pas toi : ouvre Popote, retire la clé que tu ne reconnais pas, "
            "puis ferme tes sessions dans « Mes appareils ».",
        ),
        (
            GenreDAvis.cle_supprimee,
            "Une clé d’accès a été retirée de Popote",
            "Une clé d’accès vient d’être retirée de ton compte Popote.",
            "Si c’est toi, tu n’as rien à faire.\n\n"
            "Si ce n’est pas toi : ouvre Popote, ferme tes sessions dans « Mes appareils » "
            "et vérifie tes clés d’accès.",
        ),
    ],
)
def test_le_texte_et_l_objet_de_chaque_genre_sont_exacts(
    genre: GenreDAvis, objet: str, debut: str, fin: str
) -> None:
    enveloppe = textes.enveloppe_de_l_avis(avis(genre))
    assert enveloppe.destinataire == ADRESSE
    assert enveloppe.objet == objet
    assert enveloppe.texte == (
        f"{enroule(debut)}\n\nQuand\u00a0: le 01/03/2031 à 13\u00a0h\u00a005 (heure de Paris)\n"
        "Appareil\u00a0: Chrome sur Windows"
        "\n\n" + "\n\n".join(enroule(paragraphe) for paragraphe in fin.split("\n\n"))
    )


def test_l_avis_d_une_cle_ajoutee_dit_de_retirer_la_cle_avant_de_fermer_les_sessions() -> None:
    # Fermer les sessions ne retire pas la clé d'un voleur (docs/securite.md § 4.18).
    texte = textes.texte_de_l_avis(avis(GenreDAvis.cle_ajoutee))
    assert texte.index("retire la clé") < texte.index("ferme tes sessions")


def test_les_familles_lisibles_couvrent_exactement_celles_de_l_appareil() -> None:
    inconnues = {"autre"}
    assert set(textes._NAVIGATEURS) == set(NAVIGATEURS) - inconnues
    assert set(textes._SYSTEMES) == set(SYSTEMES) - inconnues


def test_l_heure_est_celle_de_paris_a_l_heure_d_ete_et_quel_que_soit_le_fuseau_donne() -> None:
    en_ete = datetime(2031, 7, 1, 12, 5, tzinfo=timezone(timedelta(hours=-5)))  # 19 h 05 à Paris
    assert "Quand\u00a0: le 01/07/2031 à 19\u00a0h\u00a005 (heure de Paris)" in textes.texte_de_l_avis(
        avis(quand=en_ete)
    )


@pytest.mark.parametrize(
    ("appareil", "attendu"),
    [
        (Appareil("firefox", "linux"), "Firefox sur Linux"),
        (Appareil("safari", "ios"), "Safari sur iOS"),
        (Appareil("edge", "macos"), "Edge sur macOS"),
        (Appareil("chrome", "android"), "Chrome sur Android"),
        (Appareil("autre", "ios"), "iOS"),  # un iPhone installé n'a souvent pas de « Safari/ »
        (Appareil("firefox", "autre"), "Firefox"),
        (Appareil(), "non reconnu"),
    ],
)
def test_l_appareil_est_une_famille_lisible(appareil: Appareil, attendu: str) -> None:
    assert f"Appareil\u00a0: {attendu}\n" in textes.texte_de_l_avis(avis(appareil=appareil))


def test_chaque_objet_fait_dix_caracteres_au_moins_sans_variable_ni_chiffre() -> None:
    for genre in GenreDAvis:
        objet = textes.enveloppe_de_l_avis(avis(genre)).objet
        assert len(objet) >= 10  # exigence de TEM
        assert objet in textes.OBJETS_FIXES
        assert not any(c.isdigit() for c in objet)
        assert ADRESSE not in objet


def test_un_message_refuse_ce_qu_un_texte_ne_peut_pas_porter() -> None:
    with pytest.raises(ValueError, match="destinataire"):
        MessageAvis("a@b.fr, c@d.fr", GenreDAvis.cle_ajoutee, CHROME, QUAND)
    with pytest.raises(ValueError, match="genre"):
        MessageAvis(ADRESSE, "autre", CHROME, QUAND)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="famille"):
        MessageAvis(ADRESSE, GenreDAvis.cle_ajoutee, Appareil("Mozilla/5.0 (X11)", "linux"), QUAND)
    with pytest.raises(ValueError, match="fuseau"):
        MessageAvis(ADRESSE, GenreDAvis.cle_ajoutee, CHROME, datetime(2031, 3, 1, 12, 5))


def test_le_repr_d_un_avis_et_de_son_enveloppe_ne_porte_rien() -> None:
    rendu = f"{avis()!r} {textes.enveloppe_de_l_avis(avis())!r}"
    assert ADRESSE not in rendu
    assert "Chrome" not in rendu


class Realisation(EnvoiParEnveloppe):
    def __init__(self) -> None:
        super().__init__(frozenset())
        self.recues: list[Enveloppe] = []

    async def _transmet(self, enveloppe: Enveloppe) -> None:
        self.recues.append(enveloppe)


async def test_une_realisation_reelle_ne_recoit_de_l_avis_que_l_enveloppe() -> None:
    realisation = Realisation()
    await realisation.envoie_l_avis(avis())
    (enveloppe,) = realisation.recues
    assert type(enveloppe) is Enveloppe
    assert enveloppe.expire_le is None  # un avis ne périme pas


async def test_la_boite_de_test_garde_l_avis_et_une_boite_en_panne_ou_absente_leve() -> None:
    boite = BoiteDeTest()
    await boite.envoie_l_avis(avis())
    assert boite.avis == [avis()]
    boite.en_panne = True
    with pytest.raises(MailIndisponible):
        await boite.envoie_l_avis(avis())
    with pytest.raises(MailIndisponible):
        await MailAbsent().envoie_l_avis(avis())


async def test_l_envoi_d_un_avis_se_nomme_avis_et_ne_se_confond_pas_avec_un_autre_message() -> None:
    boite = BoiteDeTest()
    assert await envoie_sans_remonter(boite.envoie_l_avis, avis(), TypeDeMail.avis) is True
    assert await envoie_sans_remonter(boite.envoie_l_avis, avis(), "avis") is True
    with pytest.raises(ValueError, match="ne correspond pas"):
        await envoie_sans_remonter(boite.envoie_l_avis, avis(), TypeDeMail.code)  # type: ignore[arg-type]
    code = MessageCode(ADRESSE, "123456", 10, QUAND)
    with pytest.raises(ValueError, match="ne correspond pas"):
        await envoie_sans_remonter(boite.envoie_le_code, code, TypeDeMail.avis)


async def test_un_echec_d_envoi_ne_remonte_pas_et_ne_journalise_que_le_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    boite = BoiteDeTest(en_panne=True)
    assert await envoie_sans_remonter(boite.envoie_l_avis, avis(), TypeDeMail.avis) is False
    journal = "\n".join(enregistrement.getMessage() for enregistrement in caplog.records)
    assert "Mail (avis) non envoyé : MailIndisponible" in journal
    assert ADRESSE not in journal


# --- La tâche d'arrière-plan : les branches où personne n'est prévenu ou où le message est refusé ------


class EtatDeLApplication:
    def __init__(self) -> None:
        self.base = object()
        self.mails = BoiteDeTest()


def demande(genre: GenreDAvis = GenreDAvis.cle_ajoutee) -> AvisDemande:
    return AvisDemande(UUID(int=1), genre, CHROME, QUAND)


@pytest.mark.parametrize(
    ("genre", "journalise"),
    [
        # Sans clé, la connexion par code est la voie ordinaire : se taire est voulu.
        (GenreDAvis.connexion_par_code, False),
        # Une clé ajoutée ou retirée prévient toujours : un compte sans adresse se dit au journal.
        (GenreDAvis.cle_ajoutee, True),
        (GenreDAvis.cle_supprimee, True),
    ],
)
async def test_sans_adresse_a_prevenir_rien_ne_part_et_un_avis_de_cle_le_journalise(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, genre: GenreDAvis, journalise: bool
) -> None:
    async def personne(*_: object) -> None:
        return None

    monkeypatch.setattr(module_avis, "_adresse_a_prevenir", personne)
    etat = EtatDeLApplication()
    await envoie_l_avis(etat, demande(genre))  # type: ignore[arg-type]
    assert etat.mails.avis == []
    erreurs = [e.getMessage() for e in caplog.records if e.levelno >= logging.ERROR]
    attendu = [f"Mail (avis) non envoyé : aucune adresse sur le compte ({genre.value})"]
    assert erreurs == (attendu if journalise else [])


async def test_une_adresse_invalide_n_est_pas_ecrite_et_le_journal_ne_la_porte_pas(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def personne(*_: object) -> str:
        return "deux adresses@example.org"

    monkeypatch.setattr(module_avis, "_adresse_a_prevenir", personne)
    etat = EtatDeLApplication()
    await envoie_l_avis(etat, demande())  # type: ignore[arg-type]
    assert etat.mails.avis == []
    journal = "\n".join(enregistrement.getMessage() for enregistrement in caplog.records)
    assert "Mail (avis) non envoyé : message invalide (ValueError)" in journal
    assert "deux adresses" not in journal


async def test_une_adresse_valide_part_avec_le_genre_et_l_appareil_demandes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def personne(*_: object) -> str:
        return ADRESSE

    monkeypatch.setattr(module_avis, "_adresse_a_prevenir", personne)
    etat = EtatDeLApplication()
    await envoie_l_avis(etat, demande(GenreDAvis.cle_supprimee))  # type: ignore[arg-type]
    assert etat.mails.avis == [avis(GenreDAvis.cle_supprimee)]
