"""Garde-fous d'architecture sur `src/` (spec § 5.1, § 8.2).

1. Aucun `set role` ni `set` de session : tout se pose par `set local` ou `set_config(…, true)`, donc meurt
   avec la transaction. Un `set role` oublié survivrait au pooler et passerait au client suivant.
   Garde-fou de relecture : il lit les chaînes littérales, pas celles qu'on assemblerait à l'exécution.
2. `Base.service()` (le contournement de la RLS) n'est appelé que par les modules de la liste fermée.
3. `Base.connexion()` (le rôle de connexion nu, pour les fonctions réservées à `popote_api`) de même.
4. L'`Enveloppe` d'un mail (destinataire, objet, texte) n'est fabriquée que dans `infra/mails_textes.py` : une
   réalisation d'`EnvoiMail` n'envoie rien d'autre, donc jamais un objet qui porte un code ou un prénom.
5. Toute fonction SQL qui écrit `login_session.revoked_at` ou supprime des lignes de `login_session` prend
   d'abord `verrouille_la_personne` (0.4bis S6) : sinon une connexion en vol survit à la fermeture.
6. La clé d'envoi des mails (`scaleway_tem_secret_key`) n'est lue que par `infra/mail_scaleway.py` ; seuls les
   réglages, la fabrique d'`EnvoiMail` et ce module la nomment (jamais pour la passer à un autre code).
7. Aucun outil du dépôt ne capture les variables locales des cadres d'une pile (clé d'envoi, adresse, code) :
   pas de `show_locals`, de `rich.traceback`, de `capture_locals=True`, et `sentry_sdk.init`
   n'est appelé qu'avec
   `include_local_variables=False`, `send_default_pii=False` et `max_request_body_size="never"`.
8. Les SDK des fournisseurs de modèles ne s'importent que dans `ia/adaptateurs/`, et aucun module n'importe
   `langchain*` (plan 0.5 IA) : le reste du code ne voit que le protocole `Modele`.
9. Le jeton de déploiement Cloudflare n'est jamais lu à l'exécution : ni le code, ni l'image, ni les
   workflows qui la déploient ne le nomment (seul le jeton réservé à Workers AI l'est).
10. Les fonctions des migrations de Semaine et Frigo (0270 à 0289) ne lisent que l'horloge de Popote
   (`public.maintenant()`, `p_now`) : ni `now()`, ni `current_date`, ni une autre horloge.
11. Les signalements de bug ne vont jamais au modèle (I-A8) : aucun fichier de `ia/` ne nomme `bug_report`.
12. Le nom du foyer n'entre dans aucun mail : ni les modules qui les composent ni les gabarits d'Auth ne le
   citent, et aucun message n'a de champ qui le porte (E-A4).
13. Le pool des points de contrôle (`Base.graphe()`, sans identité) n'est pris que par `ia/memoire.py` ;
    l'élagage (`aprune`) ne part que de l'ouverture d'un tour qui suit un tour complet, jamais d'un
    `finally` ni d'un `except`.
13. Les outils de l'assistant (`ia/outils/`) n'agissent que sous la session de la personne : ils ne nomment ni
    `service`, ni `connexion`, ni `graphe`, et leur seul SQL est l'appel d'une lecture `public.ia_lit_…`,
    dont la projection est imposée par la base (plan 0.5 IA, X3).
14. Plus de mot de passe (0.4bis S15) : aucun module ne lit un hachage d'Auth ni ne vérifie un mot de passe,
    aucune route n'en reçoit un, et le gabarit de récupération d'Auth n'est plus nommé.
"""

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from _commun import reglages

from popote_api.main import create_app

SRC = Path(__file__).parents[2] / "src" / "popote_api"
# La liste fermée : chaque tâche qui ajoute un usage de `service()` ajoute son module ici, relu en revue.
# À venir : les routes internes (T10), l'acceptation d'une invitation et les purges.
APPELANTS_DU_SERVICE: set[str] = {
    "security/acceptation_invitation.py",
    "security/suppressions.py",
    # La passe des départs : les fonctions de 0186 et 0187 sont réservées à `service_role` (F8b).
    "security/departs.py",
    # La passe planifiée de la banque : les fonctions de 0177, 0200 et 0204 sont à `service_role` seul (K6).
    "security/lectures.py",
    # Le classement par un modèle : les fonctions de 0444 sont à `service_role` seul (C6b).
    "security/classement_modele.py",
    # Le relais copie l'image d'un site sous `catalogue/`, que la garde de 0269 réserve au service (R13b).
    "api/images.py",
}
# Idem pour `connexion()` : la connexion, les limites et les sessions ;
# la file d'envoi push, dont les fonctions (`0191`) ne sont exécutables que par `popote_api` nu.
APPELANTS_DE_LA_CONNEXION: set[str] = {
    "infra/push_file.py",
    "security/connexion.py",
    "security/acceptation_invitation.py",
    "security/code_de_connexion.py",
    "security/invitations.py",
    "security/connexion_par_cle.py",
    "security/reauth_preuves.py",
    # La demande de nouveau lien est publique : `demande_un_renouvellement` est réservée à `popote_api`.
    "security/renouvellement_de_lien.py",
    # Prend les mails dus de la file d'envoi : `prend_les_mails` est la seule fonction qui rend une adresse.
    "infra/file_d_envoi.py",
    # Réserver, lire les secrets et ranger une lecture : des fonctions réservées à `popote_api` ; la banque
    # est appelée entre deux transactions, jamais dans l'une d'elles (K5c).
    "api/budget_lecture.py",
    # Le retour de la banque est public : prendre et terminer la demande sont réservés à `popote_api`, qui
    # rattache la session du cookie à la demande ; l'échange a lieu entre les deux transactions (K4b).
    "security/retour_banque.py",
    # La session et l'identité des comptes proposés sont réservées à `popote_api` ; la banque est appelée
    # après cette transaction, le choix rangé dans une autre (K4c).
    "api/budget_banque_choix.py",
    # Réserver et régler le quota de l'assistant : des fonctions réservées à `popote_api`, qui ne
    # rendent aucune donnée d'un membre (I4a).
    "ia/quota.py",
    # Prendre et rendre un quota du mois de Cuisiner : le foyer vient de la session, seuls des compteurs en
    # sortent ; chaque écriture est une courte transaction, jamais autour de l'appel au modèle (R7).
    "ia/quota_cuisiner.py",
    # Tracer un appel de l'assistant : des identifiants et des nombres, aucun contenu (I4d).
    "ia/trace.py",
    # Compter une réponse dite au plafond du jour du foyer : une fonction réservée à `popote_api`, qui ne
    # rend qu'un booléen (J2).
    "ia/voix.py",
    # Lever une alerte de l'assistant, surveiller le solde et le coût : des types, des noms de maillon et de
    # tâche, aucune donnée d'un membre (I17g).
    "ia/alertes.py",
    # Publier les chaînes, réserver, régler et recaler un maillon : des noms de maillon et des nombres, aucune
    # donnée d'un membre (I4c).
    "ia/maillons.py",
    # Lire, garder et valider une lecture du cache de résultats : la fonction vérifie que la personne est du
    # foyer, la ligne ne sort que pour ce foyer (I17c).
    "ia/cache.py",
    # Le routeur lit le réglage du foyer : la fonction vérifie que la personne est du foyer et ne rend qu'un
    # préréglage et des noms de maillon (I17d).
    "ia/reglage.py",
    # Créer le fil, ouvrir, tenir et fermer un tour : les fonctions d'état sont réservées à `popote_api` et
    # prouvent que le fil est à la personne et au foyer de la session ; seuls le jeton, la génération, le
    # message d'un tour interrompu et la réponse gardée en sortent, pour cette personne (I7a).
    "ia/fil.py",
    # Créer un bloc en attente : `ia_cree_le_bloc` est réservée à `popote_api` et prouve, par le jeton du
    # tour, que le fil est à la personne et au foyer de la session ; seuls l'identifiant et la version du
    # bloc en sortent (I13c).
    "ia/blocs.py",
    # Corriger et oublier un fait de l'assistant : `ia_corrige_un_fait` et `ia_supprime_un_fait` sont
    # réservées à `popote_api` et ne touchent qu'un fait de la personne ou de son foyer ; la lecture passe par
    # la RLS (I11d). Noter un retour : `ia_note_un_retour` aussi, sur un tour de la personne seulement (I14c).
    "api/assistant.py",
    # Prendre, lire, renouveler, abandonner et poser un travail de plan : des fonctions réservées à
    # `popote_api` ; le calcul a lieu entre deux transactions, dans un autre processus.
    "infra/plan_worker.py",
    # Un geste hors ligne prend l'heure de l'appui, qu'aucun rôle de personne ne peut donner : la fonction
    # est réservée à `popote_api`, et la personne qu'on lui passe est celle de la session (S10b).
    "api/kitchen.py",
    # Les objectifs des membres ne vont qu'au calcul du dressage : leur lecture est réservée à `popote_api`
    # (A22), dans une connexion courte ouverte pendant la transaction de la personne, qui ne l'attend pas.
    "api/dressing.py",
    # Ranger est réservé à `popote_api` (C7) : la personne vient de la session, les barquettes et les retraits
    # du placard sont recalculés ici ; l'écriture, toute ou rien, a sa propre transaction et sa clé de rejeu.
    "api/rangement.py",
    # Arrêter la session débite le placard comme ranger (S12a2) : réservé à `popote_api`, la personne vient de
    # la session, les recettes à débiter et leurs retraits sont recalculés ici et revérifiés sous verrou.
    "api/kitchen_stop.py",
    # Garder, corriger et enregistrer un ticket lu sont réservés à `popote_api` (C8c) : le contenu est nettoyé
    # et rapproché ici, jamais repris du client ; la personne vient de la session, seuls un statut, un
    # identifiant et une version en sortent.
    "api/receipts.py",
}

# Le pool des points de contrôle n'emprunte aucune identité : seule la mémoire de l'assistant le prend.
MEMOIRE = "ia/memoire.py"
FIL = "ia/fil.py"

SET_DE_SESSION = re.compile(r"(?is)^\s*set\s+(?!local\b)")  # `set x = …` sans `local`, en tête d'instruction
CHANGEMENT_DE_ROLE = re.compile(
    r"(?is)\bset\s+(session\s+)?role\b|\bsession\s+authorization\b|\breset\s+role\b"
)
SET_CONFIG_DE_SESSION = re.compile(r"(?is)set_config\s*\([^)]*,\s*false\s*\)")
SET_CONFIG_DU_ROLE = re.compile(r"(?is)set_config\s*\(\s*'(role|session_authorization)'")


def chaines(arbre: ast.AST) -> Iterator[str]:
    for noeud in ast.walk(arbre):
        if isinstance(noeud, ast.Constant) and isinstance(noeud.value, str):
            yield noeud.value


def defauts_de_session(source: str) -> list[str]:
    """Les chaînes qui changent le rôle ou posent un réglage au-delà de la transaction."""
    fautes = []
    for texte in chaines(ast.parse(source)):
        instructions = texte.split(";")
        if (
            CHANGEMENT_DE_ROLE.search(texte)
            or SET_CONFIG_DE_SESSION.search(texte)
            or SET_CONFIG_DU_ROLE.search(texte)
            or any(SET_DE_SESSION.match(i) for i in instructions)
        ):
            fautes.append(texte)
    return fautes


def appels_a_la_methode(source: str, methode: str) -> int:
    return sum(
        1
        for noeud in ast.walk(ast.parse(source))
        if isinstance(noeud, ast.Call)
        and isinstance(noeud.func, ast.Attribute)
        and noeud.func.attr == methode
    )


def appels_a_service(source: str) -> int:
    return appels_a_la_methode(source, "service")


def appels_a_connexion(source: str) -> int:
    return appels_a_la_methode(source, "connexion")


def fichiers_source() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


@pytest.mark.parametrize("chemin", fichiers_source(), ids=lambda c: str(c.relative_to(SRC)))
def test_aucun_set_de_session_ni_set_role_dans_le_code(chemin: Path) -> None:
    assert defauts_de_session(chemin.read_text()) == []


@pytest.mark.parametrize(
    "sql",
    [
        "set role service_role",
        "SET SESSION ROLE authenticated",
        "set session authorization postgres",
        "reset role",
        "set statement_timeout = '8s'",
        "set local role authenticated; set search_path = public",
        "select set_config('request.jwt.claims', %s, false)",
        "select set_config('role', 'service_role', true)",
    ],
)
def test_le_controle_attrape_un_set_de_session(sql: str) -> None:
    assert defauts_de_session(f"requete = {sql!r}") == [sql]


@pytest.mark.parametrize(
    "sql",
    [
        "set local role authenticated; set local statement_timeout = '8s'",
        "select set_config('request.jwt.claims', %s, true)",
        "update public.recipe set title = %s where id = %s",
    ],
)
def test_le_controle_laisse_passer_ce_qui_meurt_avec_la_transaction(sql: str) -> None:
    assert defauts_de_session(f"requete = {sql!r}") == []


def test_seuls_les_modules_autorises_appellent_service() -> None:
    appelants = {
        str(chemin.relative_to(SRC)) for chemin in fichiers_source() if appels_a_service(chemin.read_text())
    }
    assert appelants <= APPELANTS_DU_SERVICE


def test_le_controle_attrape_un_appel_a_service() -> None:
    assert appels_a_service("async def f(base):\n    async with base.service() as c:\n        pass") == 1
    assert appels_a_service("async def f(base):\n    async with base.personne(p) as c:\n        pass") == 0


def test_seuls_les_modules_autorises_appellent_connexion() -> None:
    appelants = {
        str(chemin.relative_to(SRC)) for chemin in fichiers_source() if appels_a_connexion(chemin.read_text())
    }
    assert appelants <= APPELANTS_DE_LA_CONNEXION


def test_le_controle_attrape_un_appel_a_connexion() -> None:
    assert appels_a_connexion("async def f(base):\n    async with base.connexion() as c:\n        pass") == 1
    assert appels_a_connexion("async def f(base):\n    async with base.service() as c:\n        pass") == 0
    assert appels_a_connexion("async def f(base):\n    async with base.personne(p) as c:\n        pass") == 0


TRANSACTIONS_DE_PERSONNE = frozenset({"personne", "session"})


def transactions_de_personne_sous_connexion(source: str) -> list[int]:
    """Les lignes où un bloc `async with ….connexion()` ouvre `personne()` ou `session()` dans son corps."""
    fautes = []
    for noeud in ast.walk(ast.parse(source)):
        if isinstance(noeud, ast.AsyncWith) and any(
            isinstance(element.context_expr, ast.Call)
            and isinstance(element.context_expr.func, ast.Attribute)
            and element.context_expr.func.attr == "connexion"
            for element in noeud.items
        ):
            fautes += [
                appel.lineno
                for instruction in noeud.body
                for appel in ast.walk(instruction)
                if isinstance(appel, ast.Call)
                and isinstance(appel.func, ast.Attribute)
                and appel.func.attr in TRANSACTIONS_DE_PERSONNE
            ]
    return fautes


@pytest.mark.parametrize("chemin", fichiers_source(), ids=lambda c: str(c.relative_to(SRC)))
def test_qui_tient_connexion_n_attend_pas_le_pool_des_personnes(chemin: Path) -> None:
    """Une route tient sa personne puis prend `connexion()` (#1229) : l'inverse bouclerait les attentes."""
    assert transactions_de_personne_sous_connexion(chemin.read_text()) == []


def test_le_controle_attrape_une_personne_ouverte_sous_connexion() -> None:
    bloc = "async def f(b):\n    async with b.{}() as c:\n        async with b.{}() as d:\n            pass"
    assert transactions_de_personne_sous_connexion(bloc.format("connexion", "personne")) == [3]
    assert transactions_de_personne_sous_connexion(bloc.format("connexion", "session")) == [3]
    assert transactions_de_personne_sous_connexion(bloc.format("personne", "connexion")) == []


def test_seule_la_memoire_prend_le_pool_du_graphe() -> None:
    appelants = {
        str(chemin.relative_to(SRC))
        for chemin in fichiers_source()
        if appels_a_la_methode(chemin.read_text(), "graphe")
    }
    assert appelants == {MEMOIRE}  # et pas un autre : le contrôle ne passe pas à vide


def appels_par_fonction(source: str, methode: str) -> set[str]:
    """Les fonctions qui appellent `.methode(…)` ; `finally` ou `except` si l'appel est dans l'un d'eux."""
    appelants = set()
    for fonction in ast.walk(ast.parse(source)):
        if not isinstance(fonction, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for essai in ast.walk(fonction):
            if isinstance(essai, ast.Try | ast.TryStar):
                secours = [
                    *essai.finalbody,
                    *(n for gestionnaire in essai.handlers for n in gestionnaire.body),
                ]
                if any(appels_a_la_methode(ast.unparse(noeud), methode) for noeud in secours):
                    appelants.add("finally ou except")
        if any(
            isinstance(noeud, ast.Call)
            and isinstance(noeud.func, ast.Attribute)
            and noeud.func.attr == methode
            for noeud in ast.walk(fonction)
        ):
            appelants.add(fonction.name)
    return appelants


def appelants_dans_le_code(methode: str) -> set[tuple[str, str]]:
    return {
        (str(chemin.relative_to(SRC)), fonction)
        for chemin in fichiers_source()
        for fonction in appels_par_fonction(chemin.read_text(), methode)
    }


def test_l_elagage_ne_part_que_de_l_ouverture_qui_suit_un_tour_complet() -> None:
    """`aprune` garde le dernier point : appelé ailleurs que sous le bail d'un tour qui suit un tour complet,
    il effacerait le point dont la génération suivante repart (plan 0.5 IA, I7a)."""
    assert appelants_dans_le_code("aprune") == {(MEMOIRE, "prune")}
    assert appelants_dans_le_code("prune") == {(FIL, "_prepare_the_generation")}


def test_le_controle_attrape_un_elagage_dans_un_finally_ou_un_except() -> None:
    dans_un_finally = "async def f(m):\n    try:\n        pass\n    finally:\n        await m.prune(g)\n"
    dans_un_except = "async def f(m):\n    try:\n        pass\n    except E:\n        await m.prune(g)\n"
    assert "finally ou except" in appels_par_fonction(dans_un_finally, "prune")
    assert "finally ou except" in appels_par_fonction(dans_un_except, "prune")
    assert appels_par_fonction("async def f(m):\n    await m.prune(g)\n", "prune") == {"f"}


FABRIQUE_DES_ENVELOPPES = "infra/mails_textes.py"


def appels_a_enveloppe(source: str) -> int:
    return sum(
        1
        for noeud in ast.walk(ast.parse(source))
        if isinstance(noeud, ast.Call)
        and (
            (isinstance(noeud.func, ast.Name) and noeud.func.id == "Enveloppe")
            or (isinstance(noeud.func, ast.Attribute) and noeud.func.attr == "Enveloppe")
        )
    )


def test_seul_mails_textes_fabrique_une_enveloppe() -> None:
    fabricants = {
        str(chemin.relative_to(SRC)) for chemin in fichiers_source() if appels_a_enveloppe(chemin.read_text())
    }
    assert fabricants == {FABRIQUE_DES_ENVELOPPES}  # et pas un autre : le contrôle ne passe pas à vide


def test_le_controle_attrape_une_enveloppe_fabriquee_ailleurs() -> None:
    assert appels_a_enveloppe("e = Enveloppe(a, 'Code 123456', t, c)") == 1
    assert appels_a_enveloppe("e = textes.Enveloppe(a, 'Code 123456', t, c)") == 1
    assert appels_a_enveloppe("e = textes.enveloppe_du_code(m)") == 0


# Les réalisations qui envoient pour de bon (`infra/mail_*.py`, hors `mails.py` et `mails_textes.py`) ne
# voient que l'`Enveloppe` : jamais le code, le lien, le prénom ni la durée d'un message, jamais le cachet.
ATTRIBUTS_DES_MESSAGES = frozenset(
    {"code", "lien", "prenom_invite", "prenom_hote", "validite_min", "appareil", "but"}
)
NOMS_DES_MESSAGES = frozenset({"MessageCode", "MessageInvitation", "MessageAvis"})


def acces_interdits_a_un_message(source: str) -> list[str]:
    fautes = []
    for noeud in ast.walk(ast.parse(source)):
        if isinstance(noeud, ast.Attribute) and noeud.attr in ATTRIBUTS_DES_MESSAGES:
            fautes.append(noeud.attr)
        elif isinstance(noeud, ast.Name) and noeud.id in NOMS_DES_MESSAGES | {"_CACHET"}:
            fautes.append(noeud.id)
        elif isinstance(noeud, ast.alias) and noeud.name in NOMS_DES_MESSAGES | {"_CACHET"}:
            fautes.append(noeud.name)
    return fautes


def realisations_reelles() -> list[Path]:
    return sorted(p for p in (SRC / "infra").glob("mail_*.py"))


@pytest.mark.parametrize("chemin", realisations_reelles(), ids=lambda c: c.name)
def test_une_realisation_reelle_ne_voit_que_l_enveloppe(chemin: Path) -> None:
    assert acces_interdits_a_un_message(chemin.read_text()) == []


@pytest.mark.parametrize(
    "source",
    [
        "subject = f'Code {message.code}'",
        "lien = message.lien",
        "from popote_api.infra.mails import MessageCode",
        "x: MessageInvitation",
        "from popote_api.infra.mails_textes import _CACHET",
        "n = message.validite_min",
    ],
)
def test_le_controle_attrape_une_realisation_qui_lit_le_message(source: str) -> None:
    assert acces_interdits_a_un_message(source) != []


def test_le_controle_laisse_passer_l_enveloppe() -> None:
    source = "def f(enveloppe: Enveloppe) -> str:\n    return enveloppe.objet + enveloppe.texte"
    assert acces_interdits_a_un_message(source) == []


def test_le_cachet_des_enveloppes_n_est_nomme_que_par_mails_textes() -> None:
    nommeurs = {
        str(chemin.relative_to(SRC)) for chemin in fichiers_source() if "_CACHET" in chemin.read_text()
    }
    assert nommeurs == {FABRIQUE_DES_ENVELOPPES}


# ── 5. Le verrou de personne (0.4bis S6, migration 0148) ────────────────────

MIGRATIONS = Path(__file__).parents[2] / "supabase" / "migrations"
COMMENTAIRE_DE_LIGNE = re.compile(r"--[^\n]*")
COMMENTAIRE_DE_BLOC = re.compile(r"/\*.*?\*/", re.DOTALL)
FONCTION = re.compile(
    r"create\s+(?:or\s+replace\s+)?function\s+([\w.]+)\s*\((.*?)\)\s*returns\b.*?\bas\s+(\$\w*\$)(.*?)\3",
    re.DOTALL | re.IGNORECASE,
)
SUPPRESSION = re.compile(r"drop\s+function\s+(?:if\s+exists\s+)?([\w.]+)\s*\(([^)]*)\)", re.IGNORECASE)
ECRIT_LES_SESSIONS = re.compile(
    r"update\s+(?:only\s+)?(?:public\.)?login_session\b[^;]*?\bset\b(?:(?!\bwhere\b)[^;])*?\brevoked_at\b"
    r"|delete\s+from\s+(?:only\s+)?(?:public\.)?login_session\b"
    r"|truncate\s+(?:table\s+)?(?:only\s+)?(?:public\.)?login_session\b"
    r"|merge\s+into\s+(?:public\.)?login_session\b"
    r"|delete\s+from\s+(?:only\s+)?auth\.users\b",  # les sessions partent en cascade avec la personne
    re.IGNORECASE,
)
# Le verrou au niveau racine du corps (deux espaces) : un appel dans un `if` ne verrouille pas toujours.
LE_VERROU = re.compile(
    r"^ {2}(?:perform|select)\s+(?:private\.|public\.)?verrouille_la_personne\s*\(",
    re.IGNORECASE | re.MULTILINE,
)
# Une écriture OU une lecture qui verrouille une ligne (`for update`, `for share`, `for key share`…).
UNE_ECRITURE = re.compile(
    r"\b(?:update|delete|insert|truncate|merge)\b|\bfor\s+(?:no\s+key\s+update|update|key\s+share|share)\b",
    re.IGNORECASE,
)
# Les fonctions qui ferment des sessions SANS la personne, chacune avec sa raison (une fonction ajoutée ici se
# justifie en relecture).
SANS_VERROU_DE_PERSONNE: dict[str, str] = {
    "public.ferme_session/1": "une seule session, désignée par son jeton : les autres ne sont pas visées",
    "public.ferme_un_appareil/2": "une seule session désignée par la personne : pas les autres",
    "private.purge_login_session/2": "la purge nocturne efface des lignes mortes depuis 30 jours",
    "public.delete_my_account/0": "appelle efface_mes_donnees d'abord, qui prend le verrou de la personne",
}


def arite(parametres: str) -> int:
    profondeur, virgules = 0, 0
    for caractere in parametres:
        profondeur += caractere in "(["
        profondeur -= caractere in ")]"
        virgules += caractere == "," and profondeur == 0
    return virgules + 1 if parametres.strip() else 0


def nettoie(source: str) -> str:
    """Sans commentaire ni guillemet d'identifiant : `public."login_session"` vaut `public.login_session`."""
    return COMMENTAIRE_DE_BLOC.sub(" ", COMMENTAIRE_DE_LIGNE.sub(" ", source)).replace('"', "")


def qualifie(nom: str, parametres: str) -> str:
    return f"{nom.lower() if '.' in nom else f'public.{nom.lower()}'}/{arite(parametres)}"


def fonctions_sql(sources: list[str]) -> dict[str, str]:
    """Le corps de chaque fonction (`schéma.nom/arité`) telle que la dernière migration la définit ; une
    fonction supprimée ensuite n'y est plus."""
    corps: dict[str, str] = {}
    for source in sources:
        propre = nettoie(source)
        creations = list(FONCTION.finditer(propre))
        # Un `drop function` écrit dans le corps d'une fonction ne s'exécute pas avec la migration.
        suppressions = [
            suppression
            for suppression in SUPPRESSION.finditer(propre)
            if not any(creation.start() < suppression.start() < creation.end() for creation in creations)
        ]
        for trouve in sorted([*creations, *suppressions], key=lambda trouve: trouve.start()):
            if trouve.re is FONCTION:
                corps[qualifie(trouve[1], trouve[2])] = trouve[4].lower()
            else:
                corps.pop(qualifie(trouve[1], trouve[2]), None)
    return corps


def fonctions_des_migrations() -> dict[str, str]:
    return fonctions_sql([chemin.read_text() for chemin in sorted(MIGRATIONS.glob("*.sql"))])


def ferment_des_sessions_sans_verrou(fonctions: dict[str, str]) -> list[str]:
    """Les fonctions qui ferment des sessions sans prendre le verrou AVANT leur première écriture."""
    fautives = []
    for nom, texte in fonctions.items():
        if not ECRIT_LES_SESSIONS.search(texte) or nom in SANS_VERROU_DE_PERSONNE:
            continue
        verrou, ecriture = LE_VERROU.search(texte), UNE_ECRITURE.search(texte)
        if verrou is None or (ecriture is not None and ecriture.start() < verrou.start()):
            fautives.append(nom)
    return sorted(fautives)


def ecritures_hors_des_fonctions() -> list[str]:
    """Les migrations qui écrivent `login_session` hors d'une fonction analysée (`do`, `begin atomic`…)."""
    fautes = []
    for chemin in sorted(MIGRATIONS.glob("*.sql")):
        reste = FONCTION.sub(" ", nettoie(chemin.read_text()))
        if ECRIT_LES_SESSIONS.search(reste):
            fautes.append(chemin.name)
    return fautes


def test_toute_fonction_qui_ferme_des_sessions_prend_d_abord_le_verrou_de_la_personne() -> None:
    assert ferment_des_sessions_sans_verrou(fonctions_des_migrations()) == []


def test_les_exceptions_au_verrou_de_personne_existent_encore_et_ferment_bien_des_sessions() -> None:
    fonctions = fonctions_des_migrations()
    for nom in SANS_VERROU_DE_PERSONNE:
        assert nom in fonctions, f"{nom} n'existe plus : retirer l'exception"
        assert ECRIT_LES_SESSIONS.search(fonctions[nom]), (
            f"{nom} ne ferme plus de session : retirer l'exception"
        )


def test_aucune_migration_n_ecrit_les_sessions_hors_d_une_fonction_analysee() -> None:
    assert ecritures_hors_des_fonctions() == []


@pytest.mark.parametrize(
    "nom",
    [
        "private.ouvre_la_session/7",
        "public.ferme_les_autres_appareils/1",
    ],
)
def test_ces_fermetures_prennent_le_verrou_avant_toute_ecriture(nom: str) -> None:
    texte = fonctions_des_migrations()[nom]
    verrou = LE_VERROU.search(texte)
    assert verrou is not None, nom
    assert all(ecriture.start() > verrou.start() for ecriture in UNE_ECRITURE.finditer(texte)), nom


FERME_SANS_VERROU = """
create or replace function public.ferme_tout(p_person uuid) returns void language sql as $$
  update public.login_session set revoked_at = now() where person_id = p_person;
$$;
"""
FERME_AVEC_VERROU = """
create or replace function public.ferme_tout(p_person uuid) returns void language plpgsql as $$
begin
  perform private.verrouille_la_personne(p_person);
  delete from public.login_session where person_id = p_person;
end;
$$;
"""


FERME_PUIS_VERROUILLE = """
create or replace function public.ferme_tout(p_person uuid) returns void language plpgsql as $$
begin
  update public.login_session set revoked_at = now() where person_id = p_person;
  perform private.verrouille_la_personne(p_person);
end;
$$;
"""
FERMETURES_DEGUISEES = [
    "update only public.login_session set revoked_at = now()",
    'update public."login_session" set revoked_at = now()',
    "delete from only public.login_session",
    "truncate public.login_session",
    "truncate table public.login_session",
    "merge into public.login_session s using x on true when matched then delete",
    "update public.login_session set (revoked_at, expires_at) = (now(), now())",
    "update login_session set revoked_at = now()",
    "delete from auth.users where id = 1",
]


def test_le_controle_attrape_une_fonction_qui_ferme_sans_le_verrou() -> None:
    assert ferment_des_sessions_sans_verrou(fonctions_sql([FERME_SANS_VERROU])) == ["public.ferme_tout/1"]
    assert ferment_des_sessions_sans_verrou(fonctions_sql([FERME_AVEC_VERROU])) == []


def test_le_controle_attrape_une_fonction_qui_ecrit_avant_de_verrouiller() -> None:
    assert ferment_des_sessions_sans_verrou(fonctions_sql([FERME_PUIS_VERROUILLE])) == ["public.ferme_tout/1"]


@pytest.mark.parametrize("ecriture", FERMETURES_DEGUISEES)
def test_le_controle_attrape_les_ecritures_deguisees(ecriture: str) -> None:
    source = f"create function public.f() returns void language sql as $$ {ecriture}; $$;"
    assert ferment_des_sessions_sans_verrou(fonctions_sql([source])) == ["public.f/0"]


def test_le_controle_attrape_une_lecture_qui_verrouille_une_ligne_avant_le_verrou() -> None:
    source = (
        "create function public.f(p uuid) returns void language plpgsql as $$\nbegin\n"
        "  perform 1 from public.login_session where person_id = p for update;\n"
        "  perform private.verrouille_la_personne(p);\n  delete from public.login_session;\nend $$;"
    )
    assert ferment_des_sessions_sans_verrou(fonctions_sql([source])) == ["public.f/1"]


def test_un_verrou_pris_seulement_dans_un_if_ne_compte_pas() -> None:
    source = (
        "create function public.f(p uuid) returns void language plpgsql as $$\nbegin\n"
        "  if p is not null then\n    perform private.verrouille_la_personne(p);\n  end if;\n"
        "  delete from public.login_session;\nend $$;"
    )
    assert ferment_des_sessions_sans_verrou(fonctions_sql([source])) == ["public.f/1"]


def test_une_lecture_qui_nomme_revoked_at_dans_sa_condition_n_est_pas_une_fermeture() -> None:
    source = (
        "create function public.f() returns void language sql as $$\n"
        "  update public.login_session set last_seen_at = now() where revoked_at is null;\n$$;"
    )
    assert ferment_des_sessions_sans_verrou(fonctions_sql([source])) == []


def test_un_verrou_cite_dans_une_chaine_ou_un_autre_nom_ne_compte_pas() -> None:
    source = (
        "create function public.f() returns void language plpgsql as $$ begin "
        "perform 'verrouille_la_personne(' ; perform x.ne_verrouille_la_personne(1); "
        "delete from public.login_session; end $$;"
    )
    assert ferment_des_sessions_sans_verrou(fonctions_sql([source])) == ["public.f/0"]


def test_la_derniere_definition_d_une_fonction_est_celle_qui_compte() -> None:
    assert ferment_des_sessions_sans_verrou(fonctions_sql([FERME_SANS_VERROU, FERME_AVEC_VERROU])) == []
    assert ferment_des_sessions_sans_verrou(fonctions_sql([FERME_AVEC_VERROU, FERME_SANS_VERROU])) == [
        "public.ferme_tout/1"
    ]


def test_un_commentaire_qui_cite_une_fonction_n_en_cree_pas_une() -> None:
    source = "-- create function public.ferme_tout() returns void as $$ delete from public.login_session $$;"
    assert fonctions_sql([source]) == {}


def test_une_fonction_supprimee_par_une_migration_suivante_n_est_plus_analysee() -> None:
    suppression = "drop function if exists public.ferme_tout(uuid);"
    assert fonctions_sql([FERME_SANS_VERROU, suppression]) == {}
    assert fonctions_sql([FERME_SANS_VERROU + suppression]) == {}
    assert "public.ferme_tout/1" in fonctions_sql([suppression, FERME_SANS_VERROU])


def test_un_drop_function_dans_le_corps_d_une_fonction_ne_la_supprime_pas() -> None:
    source = (
        "create function public.ferme_tout(p uuid) returns void language plpgsql as $$ begin"
        " execute 'drop function public.ferme_tout(uuid)'; end $$;"
    )
    assert "public.ferme_tout/1" in fonctions_sql([source])


def test_le_controle_ne_passe_pas_a_vide() -> None:
    fonctions = fonctions_des_migrations()
    assert "private.ouvre_la_session/7" in fonctions and "public.ferme_session/1" in fonctions
    assert sum(1 for texte in fonctions.values() if ECRIT_LES_SESSIONS.search(texte)) >= 7


# La clé d'envoi de Scaleway TEM : un seul module la lit (0.4bis S4). Les deux autres la nomment sans
# la lire : les réglages la déclarent, la fabrique passe le `SecretStr` tel quel.
CLE_TEM = "scaleway_tem_secret_key"
ATTRIBUT_DE_LA_CLE_TEM = "_cle_tem"  # le nom unique sous lequel `mail_scaleway.py` garde la clé
LECTEUR_DE_LA_CLE_TEM = "infra/mail_scaleway.py"
NOMMEURS_DE_LA_CLE_TEM: set[str] = {"config.py", "infra/mails.py", LECTEUR_DE_LA_CLE_TEM}


def _nomme_la_cle_tem(noeud: ast.AST) -> bool:
    return any(
        (isinstance(n, ast.Attribute) and n.attr in (CLE_TEM, ATTRIBUT_DE_LA_CLE_TEM))
        or (isinstance(n, ast.Name) and n.id in (CLE_TEM, ATTRIBUT_DE_LA_CLE_TEM))
        or (
            isinstance(n, ast.Constant)
            and isinstance(n.value, str)
            and (CLE_TEM in n.value or ATTRIBUT_DE_LA_CLE_TEM in n.value)
        )
        for n in ast.walk(noeud)
    )


def nomme_la_cle_tem(source: str) -> bool:
    return _nomme_la_cle_tem(ast.parse(source))


def lit_la_cle_tem(source: str) -> bool:
    """Vrai si un `.get_secret_value()` s'applique à une expression qui nomme la clé."""
    return any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "get_secret_value"
        and _nomme_la_cle_tem(n.func.value)
        for n in ast.walk(ast.parse(source))
    )


def test_seul_le_module_d_envoi_lit_la_cle_tem() -> None:
    lecteurs = {
        str(chemin.relative_to(SRC)) for chemin in fichiers_source() if lit_la_cle_tem(chemin.read_text())
    }
    assert lecteurs == {LECTEUR_DE_LA_CLE_TEM}  # exactement lui : le contrôle ne passe pas à vide


def test_seuls_les_reglages_la_fabrique_et_le_module_d_envoi_nomment_la_cle_tem() -> None:
    nommeurs = {
        str(chemin.relative_to(SRC)) for chemin in fichiers_source() if nomme_la_cle_tem(chemin.read_text())
    }
    assert nommeurs <= NOMMEURS_DE_LA_CLE_TEM
    assert LECTEUR_DE_LA_CLE_TEM in nommeurs  # le contrôle ne passe pas à vide


@pytest.mark.parametrize(
    "source",
    [
        "x = reglages.scaleway_tem_secret_key.get_secret_value()",
        "x = (r.scaleway_tem_secret_key or None).get_secret_value()",
        "secret = lambda: getattr(r, 'scaleway_tem_secret_key').get_secret_value()",
        "scaleway_tem_secret_key.get_secret_value()",
        "x = app.state.mails._cle_tem.get_secret_value()",
        "x = getattr(app.state.mails, '_cle_tem').get_secret_value()",
        "x = getattr(reglages, 'scaleway_tem_secret_key').get_secret_value()",
    ],
)
def test_le_controle_attrape_une_lecture_de_la_cle_tem(source: str) -> None:
    assert lit_la_cle_tem(source) and nomme_la_cle_tem(source)


@pytest.mark.parametrize(
    "source",
    [
        "x = reglages.supabase_secret_key.get_secret_value()",
        "x = Envoi(reglages.scaleway_tem_secret_key)",
        "x = self._cle.get_secret_value()",
    ],
)
def test_le_controle_laisse_passer_ce_qui_ne_lit_pas_la_cle_tem(source: str) -> None:
    assert not lit_la_cle_tem(source)


def test_le_controle_attrape_un_autre_code_qui_recoit_la_cle_tem() -> None:
    assert nomme_la_cle_tem("x = _secret(settings.scaleway_tem_secret_key)")
    assert not nomme_la_cle_tem("x = _secret(settings.supabase_secret_key)")


def lectures_de_secret_passees_a_un_appel(source: str, autorises: frozenset[str]) -> list[str]:
    """Les appels qui reçoivent directement le résultat d'un `.get_secret_value()` (hors `autorises`)."""
    fautes = []
    for appel in (n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call)):
        nom = appel.func.id if isinstance(appel.func, ast.Name) else getattr(appel.func, "attr", "")
        arguments = [*appel.args, *(k.value for k in appel.keywords)]
        if nom not in autorises and any(
            isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "get_secret_value"
            for a in arguments
            for n in ast.walk(a)
        ):
            fautes.append(nom)
    return fautes


def test_le_module_d_envoi_ne_lit_la_cle_qu_a_un_endroit_sans_la_passer_a_un_autre_code() -> None:
    source = (SRC / LECTEUR_DE_LA_CLE_TEM).read_text()
    # Une seule lecture, dans `_en_tetes_ou_rien` : une deuxième se relit.
    assert appels_a_la_methode(source, "get_secret_value") == 1
    assert lectures_de_secret_passees_a_un_appel(source, frozenset({"SecretStr"})) == []


@pytest.mark.parametrize(
    "source",
    ["journal.info('%s', self._cle.get_secret_value())", "valide(self._cle.get_secret_value().strip())"],
)
def test_le_controle_attrape_la_cle_passee_a_un_appel(source: str) -> None:
    assert lectures_de_secret_passees_a_un_appel(source, frozenset({"SecretStr"})) != []


def test_le_controle_laisse_passer_secretstr_et_les_methodes_de_chaine() -> None:
    assert (
        lectures_de_secret_passees_a_un_appel(
            "x = SecretStr(c.get_secret_value().strip())", frozenset({"SecretStr"})
        )
        == []
    )


def captures_de_variables_locales(source: str) -> list[str]:
    """Ce qui ferait écrire les variables locales des cadres d'une pile (donc clé, adresse, code) ailleurs."""
    arbre = ast.parse(source)
    fautes = []
    noms_de_init: set[str] = set()  # `init` importé de sentry_sdk, sous son nom ou sous un alias
    for noeud in ast.walk(arbre):
        if isinstance(noeud, ast.ImportFrom):
            if noeud.module == "sentry_sdk":
                for alias in noeud.names:
                    if alias.name == "*":
                        fautes.append("import * de sentry_sdk")
                    elif alias.name == "init":
                        noms_de_init.add(alias.asname or "init")
            if (noeud.module or "").startswith("rich.traceback") or (
                noeud.module == "rich" and any(a.name == "traceback" for a in noeud.names)
            ):
                fautes.append("rich.traceback")
        elif isinstance(noeud, ast.Import) and any(a.name.startswith("rich.traceback") for a in noeud.names):
            fautes.append("rich.traceback")
        elif isinstance(noeud, ast.Constant) and noeud.value == "rich.traceback":  # import_module(...)
            fautes.append("rich.traceback")
        elif isinstance(noeud, ast.Attribute) and noeud.attr == "show_locals":
            fautes.append("show_locals")
    for noeud in ast.walk(arbre):
        if not isinstance(noeud, ast.Call):
            continue
        reglages = {k.arg: k.value for k in noeud.keywords}
        if "show_locals" in reglages:
            fautes.append("show_locals")
        if "capture_locals" in reglages and not _est_la_valeur(reglages["capture_locals"], False):
            fautes.append(
                "capture_locals"
            )  # où que ce soit : `TracebackException(...)`, `from_exception(...)`...
        if _est_un_appel_a_init_de_sentry(noeud, noms_de_init, source):
            for nom, attendue in (
                ("include_local_variables", False),
                ("send_default_pii", False),
                ("max_request_body_size", "never"),
            ):
                if not _est_la_valeur(reglages.get(nom), attendue):
                    fautes.append(nom)
    return fautes


def _est_un_appel_a_init_de_sentry(appel: ast.Call, noms_de_init: set[str], source: str) -> bool:
    if isinstance(appel.func, ast.Name):
        return appel.func.id in noms_de_init
    # `sentry_sdk.init(...)` ou `sdk.init(...)` après `import sentry_sdk as sdk`
    return isinstance(appel.func, ast.Attribute) and appel.func.attr == "init" and "sentry_sdk" in source


def _est_la_valeur(noeud: ast.expr | None, attendue: object, *, absent_ok: bool = False) -> bool:
    if noeud is None:
        return absent_ok
    return isinstance(noeud, ast.Constant) and noeud.value == attendue and type(noeud.value) is type(attendue)


@pytest.mark.parametrize("chemin", fichiers_source(), ids=lambda c: str(c.relative_to(SRC)))
def test_aucun_outil_ne_capture_les_variables_locales_des_cadres(chemin: Path) -> None:
    assert captures_de_variables_locales(chemin.read_text()) == []


SENTRY_SUR = "include_local_variables=False, send_default_pii=False, max_request_body_size='never'"
SENTRY = "import sentry_sdk\nsentry_sdk.init(dsn='x', "


@pytest.mark.parametrize(
    "source",
    [
        "import sentry_sdk\nsentry_sdk.init(dsn='x')",
        SENTRY + SENTRY_SUR.replace("include_local_variables=False", "include_local_variables=True") + ")",
        SENTRY + SENTRY_SUR.replace("include_local_variables=False, ", "") + ")",
        SENTRY + SENTRY_SUR.replace("send_default_pii=False, ", "") + ")",
        SENTRY + SENTRY_SUR.replace("'never'", "'always'") + ")",
        SENTRY + SENTRY_SUR.replace(", max_request_body_size='never'", "") + ")",
        "from sentry_sdk import init\ninit()",
        "import traceback\ntraceback.TracebackException(a, b, c, capture_locals=True)",
        "from rich.traceback import install",
        "import rich.traceback",
        "import rich.traceback as t",
        "from rich import traceback",
        "from rich import traceback as t",
        "import importlib\nimportlib.import_module('rich.traceback')",
        "from sentry_sdk import init as initialise\ninitialise(dsn='x')",
        "import sentry_sdk as sdk\nsdk.init(dsn='x')",
        "from sentry_sdk import *",
        "import traceback\ntraceback.TracebackException.from_exception(e, capture_locals=True)",
        "import traceback\ntraceback.print_exception(e, capture_locals=True)",
        "x = f(capture_locals=flag)",
        "console.print_exception(show_locals=True)",
        "opts = Options(); opts.show_locals",
    ],
)
def test_le_controle_attrape_une_capture_de_variables_locales(source: str) -> None:
    assert captures_de_variables_locales(source) != []


def test_le_controle_laisse_passer_la_configuration_sure_de_sentry() -> None:
    source = SENTRY + SENTRY_SUR + ")\nimport traceback\ntraceback.TracebackException(a, b, c)"
    assert captures_de_variables_locales(source) == []


def fautes_du_client_banque(source: str) -> list[str]:
    """Ce que le client de la banque ne fait jamais : suivre une redirection, lire l'environnement, payer."""
    fautes = []
    for noeud in ast.walk(ast.parse(source)):
        if isinstance(noeud, ast.Call) and getattr(noeud.func, "attr", getattr(noeud.func, "id", "")) in (
            "AsyncClient",
            "Client",
        ):
            reglages = {
                k.arg: isinstance(k.value, ast.Constant) and k.value.value is False for k in noeud.keywords
            }
            fautes += [nom for nom in ("follow_redirects", "trust_env") if not reglages.get(nom)]
        if isinstance(noeud, ast.Constant) and isinstance(noeud.value, str) and "payments" in noeud.value:
            fautes.append("payments")
    return fautes


def clients_de_la_banque() -> list[Path]:
    return sorted((SRC / "infra").glob("banque*.py"))


@pytest.mark.parametrize("chemin", clients_de_la_banque(), ids=lambda c: c.name)
def test_le_client_de_la_banque_ne_suit_rien_ne_lit_pas_l_environnement_et_ne_paie_pas(chemin: Path) -> None:
    assert fautes_du_client_banque(chemin.read_text()) == []


def test_le_controle_du_client_de_la_banque_voit_les_deux_modules() -> None:
    assert {c.name for c in clients_de_la_banque()} >= {"banque.py", "banque_enable.py"}


@pytest.mark.parametrize(
    "source",
    [
        "httpx.AsyncClient(follow_redirects=True)",
        "httpx.AsyncClient()",
        "httpx.AsyncClient(follow_redirects=False)",
        "httpx.AsyncClient(trust_env=flag)",
        "httpx.AsyncClient(trust_env=True)",
        "client.post('/payments', json=x)",
    ],
)
def test_le_controle_attrape_un_client_de_banque_qui_suit_lit_ou_paie(source: str) -> None:
    assert fautes_du_client_banque(source) != []


def test_le_controle_laisse_passer_un_client_de_banque_sobre() -> None:
    assert fautes_du_client_banque("httpx.AsyncClient(follow_redirects=False, trust_env=False)") == []


# --- Les fournisseurs de modèles (plan 0.5 IA, I1) -------------------------------------------------------

RACINE = Path(__file__).parents[2]
ADAPTATEURS = "ia/adaptateurs/"
SDK_DES_FOURNISSEURS = re.compile(r"^(google\.genai|groq|cloudflare|anthropic)(\.|$)")
LANGCHAIN = re.compile(r"^langchain(_[a-z]+)?(\.|$)")
# Les seuls chemins qui appellent `orjson`, sans correctif de ses failles : voir `test_orjson_inutilise.py`.
CHEMINS_D_ORJSON = re.compile(
    r"^(orjson|langgraph_sdk|langgraph\.pregel\.remote|langgraph\.store\.postgres)(\.|$)"
)
JETON_DE_DEPLOIEMENT_CLOUDFLARE = re.compile(r"cloudflare_api_token", re.IGNORECASE)


IMPORTS_DYNAMIQUES = frozenset({"__import__", "import_module"})


def modules_importes(source: str) -> Iterator[str]:
    """Chaque module importé, y compris `google.genai` dans `from google import genai` et un nom littéral
    passé à `__import__` ou `importlib.import_module`."""
    for noeud in ast.walk(ast.parse(source)):
        if isinstance(noeud, ast.Import):
            yield from (alias.name for alias in noeud.names)
        elif isinstance(noeud, ast.ImportFrom) and noeud.module and noeud.level == 0:
            yield noeud.module
            yield from (f"{noeud.module}.{alias.name}" for alias in noeud.names)
        elif (
            isinstance(noeud, ast.Call)
            and getattr(noeud.func, "id", getattr(noeud.func, "attr", None)) in IMPORTS_DYNAMIQUES
            and noeud.args
            and isinstance(noeud.args[0], ast.Constant)
            and isinstance(noeud.args[0].value, str)
        ):
            yield noeud.args[0].value


def imports_interdits(source: str, motif: re.Pattern[str]) -> list[str]:
    return [module for module in modules_importes(source) if motif.match(module)]


def test_les_sdk_des_fournisseurs_ne_s_importent_que_dans_les_adaptateurs() -> None:
    fautes = {
        str(chemin.relative_to(SRC)): imports
        for chemin in fichiers_source()
        if not chemin.relative_to(SRC).as_posix().startswith(ADAPTATEURS)
        and (imports := imports_interdits(chemin.read_text(), SDK_DES_FOURNISSEURS))
    }
    assert fautes == {}


def test_aucun_module_n_importe_langchain() -> None:
    fautes = {
        str(chemin.relative_to(SRC)): imports
        for chemin in fichiers_source()
        if (imports := imports_interdits(chemin.read_text(), LANGCHAIN))
    }
    assert fautes == {}


# « Fait », les minuteurs et la pause marchent quota du mois épuisé et assistant coupé (spec § 8.6, plan R7) :
# les routes de la cuisine n'importent ni le modèle ni ses quotas.
ROUTES_DE_LA_CUISINE = ("api/cuisine.py", "api/cooking_*.py", "api/kitchen*.py")
L_ASSISTANT = re.compile(r"^popote_api\.ia(\.|$)")


def test_les_routes_de_la_cuisine_n_importent_ni_le_modele_ni_ses_quotas() -> None:
    chemins = [chemin for motif in ROUTES_DE_LA_CUISINE for chemin in SRC.glob(motif)]
    fautes = {
        str(chemin.relative_to(SRC)): imports
        for chemin in chemins
        if (imports := imports_interdits(chemin.read_text(), L_ASSISTANT))
    }
    assert len(chemins) >= 8
    assert fautes == {}


@pytest.mark.parametrize(
    "source",
    ["from popote_api.ia.quota_cuisiner import spend", "from popote_api import ia", "import popote_api.ia"],
)
def test_le_controle_attrape_un_import_de_l_assistant(source: str) -> None:
    assert imports_interdits(source, L_ASSISTANT) != []


def test_le_controle_laisse_passer_un_module_dont_le_nom_commence_par_ia() -> None:
    assert imports_interdits("from popote_api.identifiant import uuid7", L_ASSISTANT) == []


@pytest.mark.parametrize(
    "source",
    [
        "import groq",
        "from groq import AsyncGroq",
        "from google import genai",
        "from google.genai import types",
        "import cloudflare.types",
        "from anthropic import AsyncAnthropic",
        'importlib.import_module("groq")',
        '__import__("google.genai")',
    ],
)
def test_le_controle_attrape_un_import_de_sdk_de_fournisseur(source: str) -> None:
    assert imports_interdits(source, SDK_DES_FOURNISSEURS) != []


@pytest.mark.parametrize("source", ["import langchain", "from langchain_core.messages import AIMessage"])
def test_le_controle_attrape_un_import_de_langchain(source: str) -> None:
    assert imports_interdits(source, LANGCHAIN) != []


def test_aucun_module_n_atteint_orjson() -> None:
    fautes = {
        str(chemin.relative_to(SRC)): imports
        for chemin in fichiers_source()
        if (imports := imports_interdits(chemin.read_text(), CHEMINS_D_ORJSON))
    }
    assert fautes == {}


@pytest.mark.parametrize(
    "source",
    [
        "import orjson",
        "from langgraph_sdk import get_client",
        "from langgraph.pregel.remote import RemoteGraph",
        "from langgraph.store.postgres import AsyncPostgresStore",
    ],
)
def test_le_controle_attrape_un_chemin_vers_orjson(source: str) -> None:
    assert imports_interdits(source, CHEMINS_D_ORJSON) != []


def test_le_controle_laisse_passer_les_voisins_d_un_sdk() -> None:
    source = "import groqueur\nfrom google import auth\nfrom langgraph.graph import StateGraph"
    assert imports_interdits(source, SDK_DES_FOURNISSEURS) == []
    assert imports_interdits(source, LANGCHAIN) == []
    assert imports_interdits(source, CHEMINS_D_ORJSON) == []


def fichiers_qui_nomment_le_jeton_de_deploiement() -> list[str]:
    candidats = [
        *(c for c in SRC.rglob("*") if c.is_file() and "__pycache__" not in c.parts),
        RACINE / "Dockerfile",
        *(RACINE / ".github" / "workflows").glob("*.yml"),
    ]
    return sorted(
        str(c.relative_to(RACINE)) for c in candidats if JETON_DE_DEPLOIEMENT_CLOUDFLARE.search(c.read_text())
    )


def test_le_jeton_de_deploiement_cloudflare_n_est_jamais_nomme_a_l_execution() -> None:
    assert fichiers_qui_nomment_le_jeton_de_deploiement() == []


# ── 10. L'horloge de Semaine et Frigo (plan Semaine et Frigo, règles d'exécution) ──

# Les migrations du plan : leurs fonctions lisent `public.maintenant()` (ou `p_now` pour un helper), que
# les tests règlent ; jamais l'heure du début de la transaction (la fenêtre d'annulation de 30 s en
# dépend), ni une autre horloge que les tests ne règlent pas.
TRANCHE_SEMAINE_ET_FRIGO = range(270, 290)
UNE_AUTRE_HORLOGE = re.compile(
    r"\b(?:now|transaction_timestamp|statement_timestamp|clock_timestamp)\s*\("
    r"|\b(?:current_date|current_time|current_timestamp|localtime|localtimestamp)\b",
    re.IGNORECASE,
)


def migrations_semaine_et_frigo() -> list[Path]:
    return [c for c in sorted(MIGRATIONS.glob("*.sql")) if int(c.name[:4]) in TRANCHE_SEMAINE_ET_FRIGO]


def lit_une_autre_horloge(source: str) -> bool:
    return any(UNE_AUTRE_HORLOGE.search(texte) for texte in fonctions_sql([source]).values())


def test_les_fonctions_de_semaine_et_frigo_ne_lisent_que_l_horloge_de_popote() -> None:
    chemins = migrations_semaine_et_frigo()
    assert chemins, "aucune migration de la tranche : le contrôle passerait à vide"
    assert [c.name for c in chemins if lit_une_autre_horloge(c.read_text())] == []


@pytest.mark.parametrize(
    "horloge", ["now()", "pg_catalog.now ()", "current_date", "CURRENT_TIMESTAMP", "clock_timestamp()"]
)
def test_le_controle_attrape_une_autre_horloge(horloge: str) -> None:
    assert lit_une_autre_horloge(
        f"create function private.f() returns date language sql as $$ select {horloge} $$;"
    )


def test_le_controle_laisse_passer_l_horloge_de_popote() -> None:
    source = (
        "create function private.f(p_now timestamptz) returns date language sql as $$\n"
        "  select public.aujourdhui(), public.maintenant(), p_now, private.jour_de_paris(p_now)\n"
        "$$;"
    )
    assert not lit_une_autre_horloge(source)


# D17 : un repas de la semaine passe à `private.fin_du_repas` (15 h, minuit) ; les 12 h et 19 h de
# `private.moment_du_repas` (« Aujourd'hui ») ne servent qu'à dater `eaten_at`, d'une seule façon.
DATE_EATEN_AT = re.compile(r"\bv_eaten_at\s*:=\s*least\(private\.moment_du_repas\(p_day, p_meal\), v_now\);")


def passe_un_repas_a_12_h_ou_19_h(source: str) -> bool:
    return "moment_du_repas" in DATE_EATEN_AT.sub("", source)


def test_les_migrations_de_semaine_et_frigo_ne_passent_pas_un_repas_a_12_h_ou_19_h() -> None:
    assert [
        c.name for c in migrations_semaine_et_frigo() if passe_un_repas_a_12_h_ou_19_h(c.read_text())
    ] == []


@pytest.mark.parametrize(
    ("source", "attrape"),
    [
        ("v_eaten_at := least(private.moment_du_repas(p_day, p_meal), v_now);", False),
        ("if private.moment_du_repas(p_day, p_meal) <= v_now then", True),
        (
            "v_eaten_at := least(private.moment_du_repas(p_day, p_meal), v_now);\n"
            "v_fin := private.moment_du_repas(p_day, p_meal);",
            True,
        ),
    ],
)
def test_le_controle_ne_laisse_passer_les_12_h_et_19_h_que_pour_dater_eaten_at(
    source: str, attrape: bool
) -> None:
    assert passe_un_repas_a_12_h_ou_19_h(source) == attrape


# ── Les types du journal (0.4ter F3b, migration 0185) ───────────────────────

# Chaque pile ajoute ses types au journal. Sur l'essai et en prod, une migration de numéro plus petit peut
# passer APRÈS une autre : en réécrivant la liste, elle retirerait les types de celle-ci. Elle la lit donc et
# la complète (0185, 0203). Jusqu'à 0182, on la réécrivait ; ces migrations, fusionnées, ne changent plus.
DERNIERE_REECRITURE_DU_JOURNAL = 182
REECRIT_LE_JOURNAL = re.compile(
    r"add\s+constraint\s+security_event_kind_check\s+check\s*\(\s*kind\s+in\s*\(\s*'", re.IGNORECASE
)


def reecrivent_le_journal(sources: dict[str, str]) -> list[str]:
    return sorted(
        nom
        for nom, source in sources.items()
        if int(nom[:4]) > DERNIERE_REECRITURE_DU_JOURNAL and REECRIT_LE_JOURNAL.search(nettoie(source))
    )


def test_aucune_migration_recente_ne_reecrit_la_liste_des_types_du_journal() -> None:
    assert (
        reecrivent_le_journal({chemin.name: chemin.read_text() for chemin in MIGRATIONS.glob("*.sql")}) == []
    )


def test_le_controle_attrape_une_liste_du_journal_reecrite() -> None:
    reecriture = (
        "alter table public.security_event add constraint security_event_kind_check check (kind in ('a'))"
    )
    assert reecrivent_le_journal({"0999_x.sql": reecriture, "0182_y.sql": reecriture}) == ["0999_x.sql"]


# ── Les outils de l'assistant (plan 0.5 IA, I6 et X3) ───────────────────────

OUTILS = SRC / "ia" / "outils"
ACCES_INTERDITS_AUX_OUTILS = frozenset({"service", "connexion", "graphe"})
DEBUT_DE_SQL = re.compile(r"(?is)^\s*(select|insert|update|delete|with|merge|call|do)\b")
LECTURE_DE_L_ASSISTANT = re.compile(r"^select public\.ia_lit_[a-z_]+\((?:%s(?:, %s)*)?\) as result$")


def acces_interdits_a_un_outil(source: str) -> list[str]:
    """Nommer la méthode suffit : la passer à un autre code contournerait la session de la personne."""
    return [
        noeud.attr
        for noeud in ast.walk(ast.parse(source))
        if isinstance(noeud, ast.Attribute) and noeud.attr in ACCES_INTERDITS_AUX_OUTILS
    ]


def sql_hors_des_lectures(source: str) -> list[str]:
    return [
        texte
        for texte in chaines(ast.parse(source))
        if DEBUT_DE_SQL.match(texte) and not LECTURE_DE_L_ASSISTANT.match(texte)
    ]


def sources_des_outils() -> dict[str, str]:
    return {chemin.name: chemin.read_text() for chemin in sorted(OUTILS.glob("*.py"))}


def test_un_outil_n_agit_que_sous_la_session_de_la_personne() -> None:
    sources = sources_des_outils()

    assert {"lecture.py", "registre.py"} <= sources.keys()  # le contrôle ne passe pas à vide
    assert {
        nom: fautes for nom, source in sources.items() if (fautes := acces_interdits_a_un_outil(source))
    } == {}


def test_le_controle_attrape_un_outil_qui_contourne_la_session() -> None:
    assert acces_interdits_a_un_outil("async def f(base):\n    async with base.service() as c:\n        pass")
    assert acces_interdits_a_un_outil("def f(base):\n    return base.connexion")
    assert acces_interdits_a_un_outil("def f(base):\n    return g(base.graphe)")
    assert not acces_interdits_a_un_outil(
        "async def f(base, p):\n    async with base.personne(p) as c:\n        pass"
    )


def test_le_seul_sql_d_un_outil_est_une_lecture_de_l_assistant() -> None:
    sources = sources_des_outils()

    assert any(LECTURE_DE_L_ASSISTANT.match(texte) for texte in chaines(ast.parse(sources["lecture.py"])))
    assert {nom: fautes for nom, source in sources.items() if (fautes := sql_hors_des_lectures(source))} == {}


@pytest.mark.parametrize(
    "sql",
    [
        "select * from public.meal_slot where user_profile_id = %s",
        "select public.ia_lit_ma_journee(%s) as result; delete from public.portion",
        "select private.ia_jour_lisible(%s) as result",
        "  with x as (select 1) select * from x",
        "update public.portion set state = 'mange'",
        "SELECT public.ia_lit_le_frigo(%s) as result",
    ],
)
def test_le_controle_attrape_un_sql_libre_dans_un_outil(sql: str) -> None:
    assert sql_hors_des_lectures(f"QUERY = {sql!r}") == [sql]


def test_le_controle_laisse_passer_une_lecture_et_le_texte_courant() -> None:
    source = (
        'A = "select public.ia_lit_les_courses() as result"\n'
        'B = "select public.ia_lit_la_semaine(%s, %s) as result"\n'
        'C = "Sélectionne un écran parmi ceux du catalogue."\n'
    )
    assert sql_hors_des_lectures(source) == []


# ── 11. Les signalements ne vont jamais au modèle (plan Foyer et réglages, I-A8) ──

# Un texte de signalement est écrit par n'importe qui : lu par un modèle, il deviendrait une consigne. Le
# pendant en base (aucune fonction `ia_*` ne cite la table) est dans `tests/integration/test_signalements.py`.
NOMME_LES_SIGNALEMENTS = re.compile(r"bug_report", re.IGNORECASE)


def nomment_les_signalements(sources: dict[str, str]) -> list[str]:
    return sorted(nom for nom, source in sources.items() if NOMME_LES_SIGNALEMENTS.search(source))


def test_aucun_fichier_de_l_ia_ne_nomme_les_signalements() -> None:
    fichiers = [c for c in (SRC / "ia").rglob("*") if c.is_file() and "__pycache__" not in c.parts]
    assert fichiers, "aucun fichier sous ia/ : le contrôle passerait à vide"
    assert nomment_les_signalements({str(c.relative_to(SRC)): c.read_text() for c in fichiers}) == []


@pytest.mark.parametrize(
    "source",
    [
        "from popote_api.domain.bug_reports import lis",
        'requete = "select text from public.bug_report"',
        "table: public.BUG_REPORT_MESSAGE",
    ],
)
def test_le_controle_attrape_un_fichier_qui_nomme_les_signalements(source: str) -> None:
    assert nomment_les_signalements({"ia/x.py": source, "ia/y.py": "import json"}) == ["ia/x.py"]


# ── 12. Le nom du foyer n'entre dans aucun mail (plan Foyer et réglages, E-A4) ──

# E-A4 (arbitrage I6) : le nom du foyer n'entre dans aucun mail, ni objet ni corps. Un membre le choisit,
# l'autre le reçoit : dans un mail, ce texte libre (un hameçon) parlerait au nom de Popote. Les mails de l'API
# se composent dans ces modules, à partir des seuls champs des messages ; ceux d'Auth, dans les gabarits.
MODULES_DES_MAILS = (
    "infra/mails.py",
    "infra/mails_textes.py",
    "infra/mails_gabarit.py",
    "infra/file_d_envoi.py",
)
GABARITS_D_AUTH = RACINE / "supabase" / "templates"
CITE_LE_NOM_DU_FOYER = re.compile(
    r"custom_name|household_name|household\.name|nom_du_foyer|nom_de_foyer", re.IGNORECASE
)
MOTS_DU_NOM_DU_FOYER = frozenset({"household", "foyer", "name", "nom"})
# Les seules variables d'un gabarit d'Auth : `.Data` (les métadonnées du compte) porterait n'importe quoi.
VARIABLES_DES_GABARITS = frozenset({".ConfirmationURL", ".Email", ".NewEmail", ".Token"})


def champs_qui_nomment_le_foyer(source: str) -> list[str]:
    """Les champs des messages (`Message…`) dont un mot dirait le foyer ou un nom (`prenom_…` est admis)."""
    return [
        champ.target.id
        for classe in ast.walk(ast.parse(source))
        if isinstance(classe, ast.ClassDef) and classe.name.startswith("Message")
        for champ in classe.body
        if isinstance(champ, ast.AnnAssign) and isinstance(champ.target, ast.Name)
        if MOTS_DU_NOM_DU_FOYER & set(champ.target.id.lower().split("_"))
    ]


def variables_de_gabarit(gabarit: str) -> set[str]:
    return {variable.split()[0] for variable in re.findall(r"\{\{-?\s*([^}]*?)\s*-?\}\}", gabarit)}


def test_aucun_module_des_mails_ne_cite_le_nom_du_foyer() -> None:
    sources = {module: (SRC / module).read_text() for module in MODULES_DES_MAILS}
    assert {module: CITE_LE_NOM_DU_FOYER.findall(source) for module, source in sources.items()} == {
        module: [] for module in MODULES_DES_MAILS
    }
    assert champs_qui_nomment_le_foyer(sources["infra/mails.py"]) == []


def test_les_messages_ont_bien_des_champs_et_ceux_d_auth_des_gabarits() -> None:
    # Sans eux, les deux contrôles passeraient à vide.
    assert len(re.findall(r"^class Message", (SRC / "infra/mails.py").read_text(), re.M)) >= 6
    assert len(list(GABARITS_D_AUTH.glob("*.html"))) == 4


@pytest.mark.parametrize("gabarit", sorted(GABARITS_D_AUTH.glob("*.html")), ids=lambda chemin: chemin.name)
def test_aucun_gabarit_d_auth_ne_cite_le_nom_du_foyer(gabarit: Path) -> None:
    texte = gabarit.read_text()
    assert CITE_LE_NOM_DU_FOYER.findall(texte) == []
    assert variables_de_gabarit(texte) <= VARIABLES_DES_GABARITS


def test_le_controle_attrape_un_nom_du_foyer_dans_un_mail() -> None:
    assert CITE_LE_NOM_DU_FOYER.findall("f'Bienvenue chez {ligne[\"custom_name\"]}'") == ["custom_name"]
    assert champs_qui_nomment_le_foyer("class MessageInvitation:\n    nom_du_foyer: str\n    lien: str") == [
        "nom_du_foyer"
    ]
    assert champs_qui_nomment_le_foyer("class MessageRetrait:\n    household: str") == ["household"]
    assert champs_qui_nomment_le_foyer("class MessageRetrait:\n    prenom_reste: str") == []
    assert variables_de_gabarit("<p>{{ .Data.household_name }} {{- .Token -}}</p>") == {
        ".Data.household_name",
        ".Token",
    }


# --- 14. Plus de mot de passe (0.4bis S15) ----------------------------------------------------------------

# Le hachage d'Auth, la fonction de pgcrypto qui le vérifie, la liste de fuites qui jugeait un mot de passe.
TRACE_DE_MOT_DE_PASSE = re.compile(r"encrypted_password|\bcrypt\s*\(|pwned", re.IGNORECASE)
GABARIT_DE_RECUPERATION = "recovery.html"


def traces_de_mot_de_passe(source: str) -> list[str]:
    return TRACE_DE_MOT_DE_PASSE.findall(source)


def champs_de_mot_de_passe(contrat: dict[str, Any]) -> list[str]:
    """Les propriétés des schémas et les paramètres des routes dont le nom dit un mot de passe."""
    schemas = contrat.get("components", {}).get("schemas", {})
    proprietes = [nom for schema in schemas.values() for nom in schema.get("properties", {})]
    parametres = [
        parametre.get("name", "")
        for chemin in contrat["paths"].values()
        for operation in chemin.values()
        if isinstance(operation, dict)
        for parametre in operation.get("parameters", [])
    ]
    return [nom for nom in [*proprietes, *parametres] if "password" in nom.lower()]


def test_aucun_module_ne_lit_un_hachage_ni_ne_verifie_un_mot_de_passe() -> None:
    traces = {
        str(chemin.relative_to(SRC)): traces_de_mot_de_passe(chemin.read_text())
        for chemin in fichiers_source()
    }
    assert {module: trouvees for module, trouvees in traces.items() if trouvees} == {}


def test_aucune_route_ne_recoit_de_mot_de_passe() -> None:
    assert champs_de_mot_de_passe(create_app(reglages("local")).openapi()) == []


def test_le_gabarit_de_recuperation_d_auth_n_est_plus_nomme() -> None:
    nommeurs = [
        str(chemin.relative_to(RACINE))
        for dossier in (RACINE / "src", RACINE / "supabase")
        for chemin in sorted(dossier.rglob("*"))
        if chemin.is_file() and chemin.suffix != ".pyc"
        if GABARIT_DE_RECUPERATION in chemin.read_text(errors="replace")
    ]
    assert nommeurs == []
    assert not (GABARITS_D_AUTH / GABARIT_DE_RECUPERATION).exists()


@pytest.mark.parametrize(
    "source",
    [
        "select u.encrypted_password from auth.users u",
        "select extensions.crypt(p, h)",
        "select crypt (p, h)",
        "class PwnedPasswords: ...",
    ],
)
def test_le_controle_attrape_une_trace_de_mot_de_passe(source: str) -> None:
    assert traces_de_mot_de_passe(source) != []


def test_le_controle_laisse_passer_le_chiffrement_des_secrets() -> None:
    assert traces_de_mot_de_passe("cle.encrypt(nonce, clair, contexte) ; cle.decrypt(nonce, chiffre)") == []


def test_le_controle_attrape_un_champ_de_mot_de_passe_dans_un_schema_ou_un_parametre() -> None:
    contrat = {
        "paths": {"/a": {"post": {"parameters": [{"name": "new_password", "in": "query"}]}, "summary": "x"}},
        "components": {"schemas": {"A": {"properties": {"Password": {}, "code": {"format": "password"}}}}},
    }
    assert champs_de_mot_de_passe(contrat) == ["Password", "new_password"]


# --- 15. Aucune image tirée de Docker Hub (16/12/2026) ----------------------------------------------------

# Les exécuteurs de GitHub partagent leurs adresses : Docker Hub y refuse des tirages anonymes (429, 401) et
# fait tomber `image` et `semgrep` sur des demandes qui n'y sont pour rien. Chaque image nomme son registre ;
# celles de Docker Hub passent par le miroir de Google, qui rend les mêmes empreintes, sans compte.
REFERENCE_D_IMAGE = re.compile(
    r"^#[ \t]*syntax[ \t]*=[ \t]*(\S+)|^FROM[ \t]+(?:--\S+[ \t]+)*(\S+)|--from=(\S+)"
    r"|^[ \t]*image:[ \t]*(\S+)",
    re.IGNORECASE | re.MULTILINE,
)
NOMS_DE_DOCKER_HUB = frozenset({"docker.io", "index.docker.io", "registry-1.docker.io"})


def references_d_images(source: str) -> list[str]:
    return [
        next(groupe for groupe in trouvee.groups() if groupe)
        for trouvee in REFERENCE_D_IMAGE.finditer(source)
    ]


def tiree_de_docker_hub(reference: str) -> bool:
    """Sans registre nommé (un premier segment avec un point, un port, ou `localhost`), c'est Docker Hub."""
    premier, _, reste = reference.partition("/")
    nomme = bool(reste) and ("." in premier or ":" in premier or premier == "localhost")
    return not nomme or premier in NOMS_DE_DOCKER_HUB


def images_de_docker_hub(source: str) -> list[str]:
    return [reference for reference in references_d_images(source) if tiree_de_docker_hub(reference)]


def fichiers_qui_tirent_des_images() -> list[Path]:
    return [RACINE / "Dockerfile", *sorted((RACINE / ".github" / "workflows").glob("*.yml"))]


def test_aucune_image_n_est_tiree_de_docker_hub() -> None:
    tirees = {
        str(chemin.relative_to(RACINE)): images_de_docker_hub(chemin.read_text())
        for chemin in fichiers_qui_tirent_des_images()
    }
    assert {chemin: references for chemin, references in tirees.items() if references} == {}


def test_le_controle_voit_les_images_du_dockerfile_et_de_semgrep() -> None:
    # Sans elles, le contrôle passerait à vide : la syntaxe, la base, `uv` et `semgrep`.
    sources = [chemin.read_text() for chemin in fichiers_qui_tirent_des_images()]
    assert sum(len(references_d_images(source)) for source in sources) >= 4


@pytest.mark.parametrize(
    "source",
    [
        "# syntax=docker/dockerfile:1",
        "FROM python:3.13-slim-bookworm@sha256:f0fa",
        "FROM --platform=linux/amd64 docker.io/library/python:3.13",
        "COPY --from=semgrep/semgrep:1.182.0 /usr/local/bin/semgrep /bin/semgrep",
        "    container:\n      image: semgrep/semgrep:1.182.0",
        "      image: index.docker.io/library/postgres:17",
    ],
)
def test_le_controle_attrape_une_image_de_docker_hub(source: str) -> None:
    assert images_de_docker_hub(source) != []


@pytest.mark.parametrize(
    "source",
    [
        "# syntax=mirror.gcr.io/docker/dockerfile:1",
        "FROM mirror.gcr.io/library/python:3.13-slim-bookworm@sha256:f0fa",
        "COPY --from=ghcr.io/astral-sh/uv:0.10.7 /uv /bin/uv",
        "      image: localhost:5000/popote-api:ci",
        "  image:\n    name: image\n    runs-on: ubuntu-24.04",
    ],
)
def test_le_controle_laisse_passer_un_registre_nomme(source: str) -> None:
    assert images_de_docker_hub(source) == []
