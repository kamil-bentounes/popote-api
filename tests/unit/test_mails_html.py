"""Les mails au style « Jeu » : HTML et texte, objets, échappement, aucun suivi, contraste, instantanés."""

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

import pytest
from _commun import reglages

from popote_api.infra import mails_gabarit as gabarit
from popote_api.infra import mails_textes as textes
from popote_api.infra.mails import (
    BoiteDeTest,
    EnvoiParEnveloppe,
    GenreDAvis,
    MailAbsent,
    MailIndisponible,
    MessageAvis,
    MessageCode,
    MessageDemandeDeLien,
    MessageDepartDeLAutre,
    MessageInvitation,
    MessageRappelDEffacement,
    MessageRetrait,
)
from popote_api.infra.mails_gabarit import Bouton, Contenu
from popote_api.infra.mails_textes import Enveloppe
from popote_api.security.appareil import Appareil

ADRESSE = "claire@example.org"
ORIGINE = "https://essai.notre-popote.fr"
ORIGINES = reglages("essai").origines
LIEN = f"{ORIGINE}/invitation#jeton-secret"
MARMITE = f"{ORIGINE}/mails/marmite.png"
QUAND = datetime(2026, 11, 13, 9, 30, tzinfo=UTC)
ECHEANCE = datetime(2026, 11, 20, 10, 30, tzinfo=UTC)
EFFACEMENT = datetime(2026, 12, 13, 4, 11, tzinfo=UTC)
INSTANTANES = Path(__file__).parent / "snapshots" / "mails"
HOSTILES = [
    "<script>alert(1)</script>",
    '"><img src=x onerror=1>',
    "&amp;",
    "'",
    "ligne un\nligne deux",
    "x" * 200,
]


def code(but: str = "connexion") -> MessageCode:
    return MessageCode(ADRESSE, "482916", 10, QUAND, but)  # type: ignore[arg-type]


def avis(genre: GenreDAvis) -> MessageAvis:
    return MessageAvis(ADRESSE, genre, Appareil("chrome", "windows"), QUAND)


# Le nom du mail, l'enveloppe rendue avec l'origine publique, et ce qui doit y figurer.
RENDUS: dict[str, Callable[[str | None], Enveloppe]] = {
    "code": lambda o: textes.enveloppe_du_code(code(), o),
    "code_reauth": lambda o: textes.enveloppe_du_code(code("reauth"), o),
    "code_invitation": lambda o: textes.enveloppe_du_code(code("invitation"), o),
    "invitation": lambda o: textes.enveloppe_de_l_invitation(
        MessageInvitation(ADRESSE, "Claire", "Marc", LIEN, ECHEANCE), ORIGINES, o
    ),
    "avis_connexion": lambda o: textes.enveloppe_de_l_avis(avis(GenreDAvis.connexion_par_code), o),
    "avis_cle_ajoutee": lambda o: textes.enveloppe_de_l_avis(avis(GenreDAvis.cle_ajoutee), o),
    "avis_cle_supprimee": lambda o: textes.enveloppe_de_l_avis(avis(GenreDAvis.cle_supprimee), o),
    "demande_de_lien": lambda o: textes.enveloppe_de_la_demande_de_lien(
        MessageDemandeDeLien(ADRESSE, "Léa"), o
    ),
    "retrait": lambda o: textes.enveloppe_du_retrait(MessageRetrait(ADRESSE, "Sam"), o),
    "depart_de_l_autre": lambda o: textes.enveloppe_du_depart_de_l_autre(
        MessageDepartDeLAutre(ADRESSE, "Léa"), o
    ),
    "rappel_d_effacement": lambda o: textes.enveloppe_du_rappel_d_effacement(
        MessageRappelDEffacement(ADRESSE, EFFACEMENT), o
    ),
}
NOMS = list(RENDUS)
AVEC_BOUTON = {
    "invitation",
    "avis_connexion",
    "avis_cle_ajoutee",
    "avis_cle_supprimee",
    "demande_de_lien",
    "retrait",
    "rappel_d_effacement",
}


def html_de(nom: str, origine: str | None = ORIGINE) -> str:
    html = RENDUS[nom](origine).html
    assert html is not None
    return html


@dataclass
class Balises:
    ouvertes: list[str]
    attributs: list[tuple[str, dict[str, str | None]]]
    textes: list[str]
    erreurs: list[str]


class Lecteur(HTMLParser):
    """Relit le HTML rendu : balises, attributs, texte, et fermetures qui s'appareillent."""

    VIDES = frozenset({"meta", "img", "br", "link", "hr", "input"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pile: list[str] = []
        self.rendu = Balises([], [], [], [])

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.rendu.attributs.append((tag, dict(attrs)))
        if tag not in self.VIDES:
            self.pile.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if not self.pile or self.pile.pop() != tag:
            self.rendu.erreurs.append(f"fermeture inattendue : {tag}")

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.rendu.textes.append(data.strip())


def lit(html: str) -> Balises:
    lecteur = Lecteur()
    lecteur.feed(html)
    lecteur.close()
    if lecteur.pile:
        lecteur.rendu.erreurs.append(f"balises non fermées : {lecteur.pile}")
    return lecteur.rendu


# --- Forme ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("nom", NOMS)
def test_le_html_est_bien_forme_en_francais_et_declare_les_deux_schemas_de_couleur(nom: str) -> None:
    html = html_de(nom)
    assert html.startswith('<!doctype html>\n<html lang="fr">')
    assert '<meta name="color-scheme" content="light dark">' in html
    assert '<meta name="supported-color-schemes" content="light dark">' in html
    assert lit(html).erreurs == []


@pytest.mark.parametrize("nom", NOMS)
def test_chaque_mail_porte_un_texte_et_un_html_ensemble_sous_100_ko(nom: str) -> None:
    enveloppe = RENDUS[nom](ORIGINE)
    assert enveloppe.texte.strip()
    assert enveloppe.html is not None and len(enveloppe.html.encode()) < 100_000


ATTRIBUTS_ADMIS = frozenset(
    "lang charset name content class bgcolor style role width height cellpadding cellspacing border align "
    "href src alt".split()
)


@pytest.mark.parametrize("nom", NOMS)
def test_chaque_attribut_est_connu_et_les_polices_de_repli_tiennent_dans_leur_style(nom: str) -> None:
    attributs = lit(html_de(nom)).attributs
    for tag, valeurs in attributs:
        assert set(valeurs) <= ATTRIBUTS_ADMIS, (tag, valeurs)
    titres = [a for t, a in attributs if t == "h1"]
    assert "'Nunito'" in (titres[0]["style"] or "")


def test_un_html_de_plus_de_100_ko_est_refuse() -> None:
    with pytest.raises(ValueError, match="100 Ko"):
        Enveloppe(ADRESSE, textes.OBJET_DU_CODE, "texte", textes._CACHET, html="x" * 100_001)


# --- Objets ----------------------------------------------------------------------------------------------

OBJETS = {
    "code": "Ton code de connexion Popote",
    "code_reauth": "Confirme ton geste sur Popote",
    "code_invitation": "Ton code pour rejoindre Popote",
    "invitation": "Marc t’a gardé une place en cuisine",
    "avis_connexion": "Nouvelle connexion à ton compte Popote",
    "avis_cle_ajoutee": "Une clé d’accès a été ajoutée à Popote",
    "avis_cle_supprimee": "Une clé d’accès a été retirée de Popote",
    "demande_de_lien": "Une demande de nouveau lien",
    "retrait": "Tu n’es plus dans le foyer de Sam",
    "depart_de_l_autre": "Un départ dans ton foyer",
    "rappel_d_effacement": "Ton compte Popote s’efface dans 7 jours",
}


@pytest.mark.parametrize("nom", NOMS)
def test_l_objet_est_celui_de_la_liste(nom: str) -> None:
    objet = RENDUS[nom](ORIGINE).objet
    assert objet == OBJETS[nom]
    assert len(objet) >= 10  # TEM


@pytest.mark.parametrize("nom", NOMS)
def test_aucun_objet_ne_porte_le_code_ni_le_lien(nom: str) -> None:
    objet = RENDUS[nom](ORIGINE).objet
    assert "482916" not in objet and "jeton" not in objet


def test_seuls_l_invitation_et_le_retrait_portent_un_prenom_dans_l_objet() -> None:
    assert "Léa" not in RENDUS["demande_de_lien"](ORIGINE).objet
    assert "Léa" not in RENDUS["depart_de_l_autre"](ORIGINE).objet
    assert "Claire" not in RENDUS["invitation"](ORIGINE).objet  # l'invitée : jamais dans l'objet
    assert "Sam" in RENDUS["retrait"](ORIGINE).objet


@pytest.mark.parametrize("prenom", ["<b>Sam</b>", "Sam@x.fr", "Sam2", "x" * 31, "", "  "])
def test_un_prenom_refuse_donne_l_objet_de_repli_du_retrait(prenom: str) -> None:
    objet = textes.enveloppe_du_retrait(MessageRetrait(ADRESSE, prenom), ORIGINE).objet
    assert objet == "Tu n’es plus dans ton foyer Popote"
    assert textes.objet_admis(objet)


def test_le_gabarit_d_objet_du_retrait_n_admet_que_le_prenom_valide() -> None:
    assert textes.objet_admis("Tu n’es plus dans le foyer de Sam")
    assert not textes.objet_admis("Tu n’es plus dans le foyer de <b>Sam")
    assert not textes.objet_admis("Tu n’es plus dans le foyer de " + "x" * 31)
    assert not textes.objet_admis("Tu n’es plus dans le foyer de ")
    assert not textes.objet_admis("Bonjour, tu n’es plus dans le foyer de Sam")


# --- Le code n'est que dans le mail de code --------------------------------------------------------------


@pytest.mark.parametrize("nom", NOMS)
def test_le_code_n_apparait_que_dans_les_mails_de_code(nom: str) -> None:
    enveloppe = RENDUS[nom](ORIGINE)
    present = "482916" in enveloppe.texte and "482916" in (enveloppe.html or "")
    assert present is nom.startswith("code")
    if not nom.startswith("code"):
        assert "482916" not in enveloppe.texte and "482916" not in (enveloppe.html or "")


# --- Échappement, sur le rendu seul ------------------------------------------------------------------------


@pytest.mark.parametrize("hostile", HOSTILES)
def test_toute_valeur_inseree_est_echappee_sur_le_rendu_seul(hostile: str) -> None:
    contenu = Contenu(
        "soleil",
        hostile,
        (hostile, f"Quand : {hostile}\nAppareil : {hostile}"),
        mis_en_avant=hostile,
        bouton=Bouton(hostile, f"{ORIGINE}/compte"),
        note=hostile,
    )
    rendu = lit(gabarit.rend_le_html(contenu, ORIGINE))
    assert rendu.erreurs == []
    balises = {tag for tag, _ in rendu.attributs}
    assert "script" not in balises
    for tag, attributs in rendu.attributs:
        assert not any(nom.startswith("on") for nom in attributs), tag
    assert [a for t, a in rendu.attributs if t == "img"] == [
        {
            "src": MARMITE,
            "alt": "Popote, la petite marmite",
            "width": "120",
            "height": "120",
            "style": "display:block;margin:0 auto 8px auto;border:0;",
        }
    ]


def test_le_texte_hostile_reste_lisible_dans_le_rendu() -> None:
    contenu = Contenu("ciel", "<script>alert(1)</script>", ("a &amp; b",))
    rendu = lit(gabarit.rend_le_html(contenu, ORIGINE))
    assert "<script>alert(1)</script>" in rendu.textes
    assert "a &amp; b" in rendu.textes


@pytest.mark.parametrize(
    "lien",
    [
        "javascript:alert(1)",
        "data:text/html,<b>x</b>",
        "ftp://example.org/x",
        "https://notre-popote.fr@evil.example/x",
        'https://example.org/"onmouseover="x',
        "http://example.org/x",
        "",
    ],
)
def test_un_lien_d_action_qui_n_est_pas_https_est_refuse(lien: str) -> None:
    with pytest.raises(ValueError, match="lien refusé"):
        gabarit.rend_le_html(Contenu("ciel", "t", ("p",), bouton=Bouton("Ouvrir", lien)), ORIGINE)


def test_http_vers_l_hote_local_est_admis_et_ailleurs_refuse() -> None:
    assert gabarit.lien_d_action_admis("http://localhost:5173/compte")
    assert not gabarit.lien_d_action_admis("http://notre-popote.fr/compte")


def test_un_chemin_de_bouton_hors_de_la_liste_est_refuse() -> None:
    with pytest.raises(ValueError, match="liste fermée"):
        gabarit.lien_de_bouton(ORIGINE, "/ailleurs")
    assert gabarit.lien_de_bouton(None, "/compte") is None


# --- Aucun suivi ------------------------------------------------------------------------------------------

MOTIFS_DE_SUIVI = ("url(", "@import", "srcset", "<link", "<script", "<iframe", "<form", "background=")


@pytest.mark.parametrize("nom", NOMS)
def test_une_seule_image_la_marmite_a_une_adresse_constante_sans_parametre(nom: str) -> None:
    images = [a for t, a in lit(html_de(nom)).attributs if t == "img"]
    assert len(images) == 1
    assert images[0]["src"] == MARMITE and images[0]["alt"]
    assert "?" not in images[0]["src"]  # type: ignore[operator]


@pytest.mark.parametrize("nom", NOMS)
def test_aucun_motif_de_suivi_ni_autre_url_distante(nom: str) -> None:
    html = html_de(nom)
    for motif in MOTIFS_DE_SUIVI:
        assert motif not in html.lower(), motif
    adresses = set(re.findall(r"https?://[^\s\"'<>]+", html))
    permises = {MARMITE} | {a for a in adresses if a.startswith((ORIGINE + "/compte", ORIGINE + "/foyer"))}
    permises |= {a for a in adresses if a.startswith((ORIGINE + "/sans-foyer", ORIGINE + "/invitation#"))}
    assert adresses <= permises
    liens = [a["href"] for t, a in lit(html).attributs if t == "a"]
    assert len(liens) == (1 if nom in AVEC_BOUTON else 0)


@pytest.mark.parametrize("nom", NOMS)
def test_sans_origine_ni_image_ni_lien_d_action_hors_invitation(nom: str) -> None:
    html = html_de(nom, None)
    assert "<img" not in html
    if nom != "invitation":
        assert "<a " not in html


@pytest.mark.parametrize("nom", NOMS)
def test_le_mail_reste_lisible_sans_images(nom: str) -> None:
    html = re.sub(r"<img[^>]*>", "", html_de(nom))
    textes_lus = lit(html).textes
    assert "Popote" in textes_lus
    assert len(textes_lus) >= 3
    if nom in AVEC_BOUTON:
        assert "<a href=" in html


# --- Le texte ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("nom", ["invitation", "demande_de_lien", "retrait", "rappel_d_effacement"])
def test_le_lien_d_action_est_en_clair_dans_le_texte_et_dans_le_html(nom: str) -> None:
    enveloppe = RENDUS[nom](ORIGINE)
    (lien,) = [a["href"] for t, a in lit(enveloppe.html or "").attributs if t == "a"]
    assert lien and lien in enveloppe.texte
    assert enveloppe.html is not None and enveloppe.html.count(lien) == 2  # le bouton, puis le lien en clair


@pytest.mark.parametrize("nom", sorted(AVEC_BOUTON))
def test_le_lien_en_clair_vient_en_petit_apres_une_phrase_qui_dit_quoi_en_faire(nom: str) -> None:
    html = html_de(nom)
    (lien,) = [a["href"] for t, a in lit(html).attributs if t == "a"]
    paragraphe = re.search(r'</a></td></tr></table><p style="([^"]*)"[^>]*>([^<]*)<br>([^<]*)</p>', html)
    assert paragraphe is not None
    style, phrase, en_clair = paragraphe.groups()
    assert (phrase, en_clair) == ("Le bouton ne marche pas\u202f? Copie ce lien\u00a0:", lien)
    taille = re.search(r"font:\d+ (\d+)px", style)
    assert taille is not None and int(taille.group(1)) <= 12


@pytest.mark.parametrize("nom", NOMS)
def test_les_textes_ecrivent_l_apostrophe_typographique_comme_les_ecrans(nom: str) -> None:
    enveloppe = RENDUS[nom](ORIGINE)
    assert "'" not in enveloppe.objet
    assert "'" not in enveloppe.texte
    assert all("'" not in texte for texte in lit(enveloppe.html or "").textes)


@pytest.mark.parametrize("nom", NOMS)
def test_les_lignes_du_texte_font_72_caracteres_au_plus_hors_lien(nom: str) -> None:
    for ligne in RENDUS[nom](ORIGINE).texte.splitlines():
        assert len(ligne) <= 72 or ligne.startswith("http")


def test_le_code_est_dans_le_texte_et_dans_le_html() -> None:
    for nom in ("code", "code_reauth", "code_invitation"):
        enveloppe = RENDUS[nom](ORIGINE)
        assert "482916" in enveloppe.texte
        assert "482916" in lit(enveloppe.html or "").textes


def test_les_mails_composes_disent_la_meme_chose_en_texte_et_en_html() -> None:
    contenu = Contenu(
        "ciel",
        "Titre",
        ("un\ndeux", "trois"),
        mis_en_avant="123456",
        bouton=Bouton("Ouvrir", f"{ORIGINE}/compte"),
        note="Note finale",
    )
    texte = gabarit.rend_le_texte(contenu)
    assert texte == (
        "Popote\n\nTitre\n\nun\ndeux\n\ntrois\n\n123456\n\nOuvrir\u00a0:\nhttps://essai.notre-popote.fr/compte"
        "\n\nNote finale\n"
    )
    lus = lit(gabarit.rend_le_html(contenu, ORIGINE)).textes
    for attendu in ("Titre", "123456", "Ouvrir", "Note finale", "trois"):
        assert attendu in lus


def test_le_retrait_et_le_depart_disent_les_charges_encore_a_regler_et_trente_jours() -> None:
    assert "30 jours" in RENDUS["retrait"](ORIGINE).texte
    depart = RENDUS["depart_de_l_autre"](ORIGINE).texte
    assert "charges communes encore à régler passent à 100 % pour toi" in depart
    assert "toutes" not in depart


def test_le_rappel_donne_la_date_d_effacement_a_paris() -> None:
    assert "13/12/2026" in RENDUS["rappel_d_effacement"](ORIGINE).texte


def test_le_prenom_refuse_d_un_corps_donne_le_repli_et_jamais_la_valeur_brute() -> None:
    enveloppe = textes.enveloppe_de_la_demande_de_lien(MessageDemandeDeLien(ADRESSE, "<b>x</b>"), ORIGINE)
    assert "<b>" not in enveloppe.texte and "<b>" not in (enveloppe.html or "")
    assert "Quelqu’un demande un nouveau lien" in enveloppe.texte


# --- Contraste (WCAG 1.4.3) ---------------------------------------------------------------------------------


def luminance(couleur: str) -> float:
    canaux = [int(couleur[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lineaires = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in canaux]
    return 0.2126 * lineaires[0] + 0.7152 * lineaires[1] + 0.0722 * lineaires[2]


def contraste(fond: str, texte: str) -> float:
    clair, sombre = sorted((luminance(fond), luminance(texte)), reverse=True)
    return (clair + 0.05) / (sombre + 0.05)


@pytest.mark.parametrize(("fond", "texte"), gabarit.PAIRES_CLAIRES)
def test_chaque_paire_claire_atteint_4_5_pour_1(fond: str, texte: str) -> None:
    assert contraste(fond, texte) >= 4.5


@pytest.mark.parametrize(("fond", "texte"), gabarit.PAIRES_SOMBRES)
def test_chaque_paire_sombre_atteint_4_5_pour_1(fond: str, texte: str) -> None:
    assert contraste(fond, texte) >= 4.5


@pytest.mark.parametrize("nom", NOMS)
def test_les_couleurs_du_rendu_sont_toutes_dans_les_paires_declarees(nom: str) -> None:
    declarees = {c.upper() for paire in gabarit.PAIRES_CLAIRES + gabarit.PAIRES_SOMBRES for c in paire}
    vues = {c.upper() for c in re.findall(r"#[0-9A-Fa-f]{6}", html_de(nom))}
    assert vues <= declarees


# --- Messages et réalisations -----------------------------------------------------------------------------


def test_les_messages_ne_montrent_ni_adresse_ni_prenom_ni_date_dans_leur_repr() -> None:
    rendus = [
        repr(MessageDemandeDeLien(ADRESSE, "Léa")),
        repr(MessageRetrait(ADRESSE, "Sam")),
        repr(MessageDepartDeLAutre(ADRESSE, "Léa")),
        repr(MessageRappelDEffacement(ADRESSE, EFFACEMENT)),
        repr(textes.enveloppe_du_retrait(MessageRetrait(ADRESSE, "Sam"), ORIGINE)),
    ]
    for rendu in rendus:
        assert ADRESSE not in rendu and "Léa" not in rendu and "Sam" not in rendu and "2026" not in rendu


@pytest.mark.parametrize(
    "construit",
    [
        lambda: MessageDemandeDeLien("a@b.fr,c@d.fr", "Léa"),
        lambda: MessageRetrait("pas une adresse", "Sam"),
        lambda: MessageDepartDeLAutre("", "Léa"),
        lambda: MessageRappelDEffacement("a@b.fr,c@d.fr", EFFACEMENT),
        lambda: MessageRappelDEffacement(ADRESSE, datetime(2026, 12, 13)),
    ],
)
def test_un_message_refuse_un_destinataire_ou_une_date_invalide(construit: Callable[[], object]) -> None:
    with pytest.raises(ValueError):
        construit()


class Transmetteur(EnvoiParEnveloppe):
    def __init__(self) -> None:
        super().__init__(ORIGINES, ORIGINE)
        self.vues: list[Enveloppe] = []

    async def _transmet(self, enveloppe: Enveloppe) -> None:
        self.vues.append(enveloppe)


async def test_chaque_methode_envoie_l_enveloppe_rendue_avec_l_origine_publique() -> None:
    envoi = Transmetteur()
    await envoi.envoie_la_demande_de_lien(MessageDemandeDeLien(ADRESSE, "Léa"))
    await envoi.envoie_le_retrait(MessageRetrait(ADRESSE, "Sam"))
    await envoi.envoie_le_depart_de_l_autre(MessageDepartDeLAutre(ADRESSE, "Léa"))
    await envoi.envoie_le_rappel_d_effacement(MessageRappelDEffacement(ADRESSE, EFFACEMENT))
    await envoi.envoie_le_code(code())
    assert [e.objet for e in envoi.vues] == [
        OBJETS["demande_de_lien"],
        OBJETS["retrait"],
        OBJETS["depart_de_l_autre"],
        OBJETS["rappel_d_effacement"],
        OBJETS["code"],
    ]
    assert all(e.html is not None and MARMITE in e.html for e in envoi.vues)


async def test_la_boite_de_test_garde_les_quatre_nouveaux_messages_et_peut_tomber_en_panne() -> None:
    boite = BoiteDeTest()
    demande, retrait = MessageDemandeDeLien(ADRESSE, "Léa"), MessageRetrait(ADRESSE, "Sam")
    depart, rappel = MessageDepartDeLAutre(ADRESSE, "Léa"), MessageRappelDEffacement(ADRESSE, EFFACEMENT)
    await boite.envoie_la_demande_de_lien(demande)
    await boite.envoie_le_retrait(retrait)
    await boite.envoie_le_depart_de_l_autre(depart)
    await boite.envoie_le_rappel_d_effacement(rappel)
    assert (boite.demandes_de_lien, boite.retraits, boite.departs, boite.rappels) == (
        [demande],
        [retrait],
        [depart],
        [rappel],
    )
    boite.en_panne = True
    with pytest.raises(MailIndisponible):
        await boite.envoie_le_retrait(retrait)


async def test_sans_fournisseur_les_quatre_nouveaux_envois_echouent_proprement() -> None:
    absent = MailAbsent()
    with pytest.raises(MailIndisponible):
        await absent.envoie_la_demande_de_lien(MessageDemandeDeLien(ADRESSE, "Léa"))
    with pytest.raises(MailIndisponible):
        await absent.envoie_le_retrait(MessageRetrait(ADRESSE, "Sam"))
    with pytest.raises(MailIndisponible):
        await absent.envoie_le_depart_de_l_autre(MessageDepartDeLAutre(ADRESSE, "Léa"))
    with pytest.raises(MailIndisponible):
        await absent.envoie_le_rappel_d_effacement(MessageRappelDEffacement(ADRESSE, EFFACEMENT))


# Une espace ordinaire avant ? ! : ; » ou après « (ou autour du « h » d'une heure) : le texte coupé à 72
# caractères, ou le client de messagerie, peut laisser la ponctuation seule en tête (ou en fin) de ligne.
ESPACE_SECABLE_DE_PONCTUATION = re.compile(r"« | [»?!:;]|\d h\b|\bh \d")


@pytest.mark.parametrize("nom", NOMS)
def test_ni_la_ponctuation_ni_l_heure_ne_se_coupent_au_milieu(nom: str) -> None:
    enveloppe = RENDUS[nom](ORIGINE)
    assert enveloppe.html is not None
    sans_style = re.sub(r"<style>.*?</style>", "", enveloppe.html, flags=re.DOTALL)
    for texte in (enveloppe.texte, *lit(sans_style).textes):
        assert ESPACE_SECABLE_DE_PONCTUATION.search(texte) is None, texte


@pytest.mark.parametrize(
    "paragraphe",
    [
        # Coupées avec des espaces ordinaires, ces phrases laissent « » » puis « « » seuls sur une ligne.
        "Si ce n’est pas toi, ferme vite toutes tes sessions dans « Mes appareils » puis change de clé.",
        "Si ce n’est pas toi, ouvre vite Popote, puis ferme tes sessions dans « Mes appareils » tout de "
        "suite.",
    ],
    ids=["guillemet_fermant", "guillemet_ouvrant"],
)
def test_le_texte_coupe_ne_laisse_aucun_guillemet_seul_au_bord_d_une_ligne(paragraphe: str) -> None:
    lignes = gabarit.enroule(paragraphe).split("\n")

    assert len(lignes) == 2
    for ligne in lignes:
        assert not ligne.startswith("»") and not ligne.endswith("«"), lignes


# --- Instantanés : un rendu par mail, régénérés à la demande seulement ---


@pytest.mark.parametrize("nom", NOMS)
@pytest.mark.parametrize("suffixe", ["html", "txt"])
def test_le_rendu_est_celui_de_l_instantane(nom: str, suffixe: str) -> None:
    enveloppe = RENDUS[nom](ORIGINE)
    rendu = enveloppe.html if suffixe == "html" else enveloppe.texte
    assert rendu is not None
    fichier = INSTANTANES / f"{nom}.{suffixe}"
    if os.environ.get("REGENERE_LES_INSTANTANES") == "1":
        fichier.parent.mkdir(parents=True, exist_ok=True)
        fichier.write_text(rendu, encoding="utf-8")
    assert fichier.read_text(encoding="utf-8") == rendu
