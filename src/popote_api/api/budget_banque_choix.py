"""`/api/v1/budget/bank-connections` : les consentements du foyer, choisir leurs comptes, les débrancher (B5).

Tout le foyer lit la liste ; seul le donneur d'un consentement y écrit. Choisir enchaîne trois temps : (1)
`popote_api` rend la session de la candidate et, pour chaque compte proposé, le compte qui restera et son
identité ; (2) la banque est appelée hors de ces transactions, et l'`uid` de chaque compte y est retrouvé par
son identité, puis chiffré pour le compte qui restera ; (3) la base juge et range le choix d'un seul tenant,
et refuse si le compte qui restera a changé entre-temps. Aucun `uid` ni session ne sort de la route, ni vers
le journal.
"""

import asyncio
import base64
import logging
from dataclasses import dataclass, field
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from psycopg import sql
from psycopg.types.json import Jsonb

from popote_api.api.budget_banque import DELAI_DE_LA_BANQUE_S, INDISPONIBLE, NON_CONFIGUREE
from popote_api.api.budget_banque import REFUS as REFUS_DU_DEPART
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.domain.banque.proposition import identite
from popote_api.errors import Probleme, reponses_erreur
from popote_api.infra.banque import AccesPerdu, Banque, BanqueError
from popote_api.infra.banque_fabrique import DispositifBancaire
from popote_api.infra.db import Base, Curseur
from popote_api.infra.secrets_banque import Coffre, SecretIllisible
from popote_api.pagination import (
    Page,
    Parametres,
    Position,
    Tri,
    clause_apres,
    construit_page,
    lire_curseur,
    ordre,
    parametres_de_page,
)
from popote_api.schemas.budget_banque import (
    ChoixDeComptes,
    CompteDuConsentement,
    ConnexionBancaire,
    ProblemeConnexionPerimee,
)
from popote_api.schemas.budget_etat import PersonneNommee
from popote_api.security.idempotence import RouteIdempotenteSaufPut
from popote_api.security.session import PersonneDeLaSession

journal = logging.getLogger(__name__)

router = APIRouter(prefix="/budget", tags=["budget"], route_class=RouteIdempotenteSaufPut)

# Le joint d'abord, puis les perso de la personne, puis ceux de l'autre membre.
TRI_DES_CONNEXIONS: Final = Tri(nom="budget-connexions", cle="rang", type_cle="entier")
LIT_LES_CONNEXIONS: Final[LiteralString] = """
    select c.id, c.account_use, c.state, c.valid_until, c.version, nullif(p.display_name, '') as first_name,
           coalesce(c.granted_by = auth.uid(), false) as is_me,
           case when c.account_use = 'joint' then 0 when c.granted_by = auth.uid() then 1 else 2 end as rang,
           (select r.outcome from public.budget_bank_read r
             where r.connection_id = c.id order by r.started_at desc limit 1) as read_state
      from public.budget_bank_connection c
      left join public.user_profile p on p.id = c.granted_by
     where c.state <> 'revoked'
       -- Un accès échu dont le remplaçant a pris les comptes n'a plus rien à montrer ni à renouveler.
       and not (c.state = 'expired'
                and exists (select 1 from public.budget_bank_connection n where n.supersedes_id = c.id)
                and not exists (select 1 from public.budget_bank_account a where a.connection_id = c.id))
"""
# Sous RLS : les comptes choisis du foyer, et les comptes proposés des candidates de la personne seule.
LIT_LES_COMPTES: Final[LiteralString] = (
    "select id, connection_id, last4, kind, chosen from public.budget_bank_account"
    " where connection_id = any (%s::uuid[]) order by ordinal"
)
# Une connexion révoquée compte : la débrancher de nouveau est un rejeu, pas un `404`.
LIT_LE_DONNEUR: Final[LiteralString] = (
    "select account_use, state, version, coalesce(granted_by = auth.uid(), false) as a_moi"
    " from public.budget_bank_connection where id = %s"
)
LIT_LE_SECRET: Final[LiteralString] = "select session_enc from public.budget_secret_du_candidat(%s, %s)"  # noqa: S105
LIT_LES_RETENUS: Final[LiteralString] = (
    "select proposed_id, retained_id, identity_hex from public.budget_comptes_retenus(%s, %s, %s::uuid[])"
)
CHOISIT: Final[LiteralString] = (
    "select public.budget_choisit_les_comptes(%s, %s::uuid[], %s, %s, %s, %s) as resultat"
)
DEBRANCHE: Final[dict[str, LiteralString]] = {
    "joint": "select public.budget_debranche(%s, %s) as resultat",
    "personal": "select public.budget_debranche_un_perso(%s, %s) as resultat",
}

CONFIRMATION: Final = {"joint": "confirm_joint", "personal": "confirm_personal"}

ACCES_ARRETE: Final = (409, "acces_arrete", "L'accès à la banque s'est arrêté : recommence l'accord.")
COMPTE_ABSENT: Final = (
    409,
    "compte_absent",
    "La banque ne donne plus accès à ce compte : recommence l'accord.",
)
INTROUVABLE: Final = REFUS_DU_DEPART["introuvable"]
REFUS: Final[dict[str, tuple[int, str, str]]] = {
    **{statut: REFUS_DU_DEPART[statut] for statut in ("aucun_foyer", "sans_plan", "plan_en_pause")},
    "introuvable": INTROUVABLE,
    "connexion_existante": (
        409,
        "connexion_existante",
        "Le compte joint est déjà branché : cet accord est abandonné.",
    ),
    "compte_d_un_autre": (
        403,
        "compte_d_un_autre",
        "Cet accès a été donné par l'autre membre : lui seul le gère.",
    ),
    "compte_deja_branche": (409, "compte_deja_branche", "Ce compte est déjà branché dans le foyer."),
    "confirmation_requise": (422, "confirmation_requise", "La confirmation ne correspond pas à cet accès."),
    "un_seul_compte": (422, "un_seul_compte", "Le joint se branche sur un seul compte."),
    "compte_inconnu": (422, "compte_inconnu", "Ce compte n'est pas proposé par cet accès."),
    "compte_non_courant": (422, "compte_non_courant", "Le joint se branche sur un compte courant."),
    "comptes_changes": (
        409,
        "comptes_changes",
        "Les comptes de cet accès ont changé pendant le choix : réessaie.",
    ),
}
# Traités à part : le succès, et la version périmée qui rend le consentement à jour.
A_PART: Final = frozenset({"ok", "version_perimee"})
# La route valide le corps et choisit la fonction selon l'usage : la base ne peut pas les rendre.
IMPOSSIBLES: Final = frozenset({"parametre_invalide", "mauvais_usage"})


def refus(resultat: dict[str, Any]) -> Probleme:
    statut = resultat["status"]
    if statut not in REFUS:
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    attendue = resultat.get("expected")
    return Probleme(*REFUS[statut], extensions={"expected": attendue} if attendue else None)


async def _connexions(curseur: Curseur, lignes: list[dict[str, Any]]) -> list[ConnexionBancaire]:
    await curseur.execute(LIT_LES_COMPTES, ([ligne["id"] for ligne in lignes],))
    comptes: dict[UUID, list[CompteDuConsentement]] = {ligne["id"]: [] for ligne in lignes}
    for compte in await curseur.fetchall():
        comptes[compte["connection_id"]].append(
            CompteDuConsentement(
                id=compte["id"], last4=compte["last4"], kind=compte["kind"], chosen=compte["chosen"]
            )
        )
    return [
        ConnexionBancaire(
            id=ligne["id"],
            account_use=ligne["account_use"],
            owner=PersonneNommee(first_name=ligne["first_name"], is_me=ligne["is_me"]),
            can_manage=ligne["is_me"],
            state=ligne["state"],
            valid_until=ligne["valid_until"],
            read_state=ligne["read_state"],
            version=ligne["version"],
            accounts=comptes[ligne["id"]],
        )
        for ligne in lignes
    ]


async def _connexion(curseur: Curseur, connexion_id: UUID) -> ConnexionBancaire:
    requete = sql.SQL("select * from ({lecture}) as c where id = %s").format(
        lecture=sql.SQL(LIT_LES_CONNEXIONS)
    )
    await curseur.execute(requete, (connexion_id,))
    lignes = await curseur.fetchall()
    if not lignes:
        raise Probleme(*INTROUVABLE)
    [connexion] = await _connexions(curseur, lignes)
    return connexion


async def _version_perimee(curseur: Curseur, connexion_id: UUID) -> Probleme:
    courante = await _connexion(curseur, connexion_id)
    return Probleme(
        412,
        "precondition_echouee",
        "Cet accès a changé depuis que tu l'as lu : relis-le avant de réessayer.",
        headers={"ETag": etag_de_version(courante.version)},
        extensions={"current": courante.model_dump(mode="json")},
    )


async def _a_moi(curseur: Curseur, connexion_id: UUID) -> dict[str, Any]:
    """La connexion lue sous RLS : `404` hors du foyer, `403` pour l'autre membre, qui la voit."""
    await curseur.execute(LIT_LE_DONNEUR, (connexion_id,))
    ligne: dict[str, Any] | None = await curseur.fetchone()
    if ligne is None:
        raise Probleme(*INTROUVABLE)
    if not ligne["a_moi"]:
        raise Probleme(*REFUS["compte_d_un_autre"])
    return ligne


@dataclass(frozen=True, slots=True)
class _Outils:
    banque: Banque
    coffre: Coffre
    cle_de_dedoublonnage: bytes = field(repr=False)


def _outils(request: Request) -> _Outils:
    dispositif: DispositifBancaire = request.app.state.banque_configuree
    if not dispositif.configure or dispositif.coffre is None or dispositif.cle_de_dedoublonnage is None:
        raise Probleme(*NON_CONFIGUREE)
    return _Outils(dispositif.banque, dispositif.coffre, dispositif.cle_de_dedoublonnage)


def _attend_ce_choix(connexion: dict[str, Any], version: int, corps: ChoixDeComptes) -> bool:
    """Faux quand la base jugera sans la banque : un rejeu, une version périmée, un refus annoncé."""
    usage = connexion["account_use"]
    return (
        connexion["state"] == "choosing_account"
        and connexion["version"] == version
        and corps.confirmation == CONFIRMATION[usage]
        and (usage == "personal" or len(corps.account_ids) == 1)
    )


async def _uids_chiffres(
    base: Base, outils: _Outils, personne_id: UUID, connexion_id: UUID, comptes: list[UUID]
) -> dict[str, str]:
    """`{compte qui restera: son uid chiffré pour lui}`, l'`uid` pris à la session de la banque.

    Vide quand la base n'a rien à rapprocher (la candidate n'en est plus une, un compte n'est pas le sien) :
    elle refusera sans regarder les `uid`. Lecture et banque tiennent ensemble dans le délai de la banque :
    la transaction de la session, inactive pendant ce temps, est coupée par la base après 15 s.
    """
    echeance = asyncio.get_running_loop().time() + DELAI_DE_LA_BANQUE_S
    async with base.connexion() as curseur:
        await curseur.execute(LIT_LE_SECRET, (personne_id, connexion_id))
        secret = await curseur.fetchone()
        await curseur.execute(LIT_LES_RETENUS, (personne_id, connexion_id, comptes))
        retenus = await curseur.fetchall()
    if secret is None or len(retenus) != len(comptes):
        return {}
    try:
        session_id = outils.coffre.dechiffre(
            bytes(secret["session_enc"]), f"budget_bank_secret|session|{connexion_id}".encode()
        ).decode()
    except (SecretIllisible, UnicodeDecodeError) as erreur:
        journal.warning("Session de la banque illisible pour un choix de comptes.")
        raise Probleme(*INDISPONIBLE) from erreur
    try:
        async with asyncio.timeout_at(echeance):
            detail = await outils.banque.session(session_id)
    except AccesPerdu as erreur:
        raise Probleme(*ACCES_ARRETE) from erreur
    except (BanqueError, TimeoutError) as erreur:
        raise Probleme(*INDISPONIBLE) from erreur
    if detail.status != "AUTHORIZED":
        raise Probleme(*ACCES_ARRETE)
    uids = {identite(outils.cle_de_dedoublonnage, c.identification_hash): c.uid for c in detail.comptes}
    chiffres: dict[str, str] = {}
    for retenu in retenus:
        uid = uids.get(retenu["identity_hex"])
        if uid is None:
            raise Probleme(*COMPTE_ABSENT)
        contexte = f"budget_bank_account|uid|{retenu['retained_id']}".encode()
        chiffres[str(retenu["retained_id"])] = base64.b64encode(
            outils.coffre.chiffre(uid.encode(), contexte)
        ).decode("ascii")
    return chiffres


async def _issue_du_choix(
    curseur: Curseur, connexion_id: UUID, resultat: dict[str, Any]
) -> ConnexionBancaire | Probleme:
    """Lue dans la transaction du choix, et rendue plutôt que levée : un refus ne l'annule pas."""
    if resultat["status"] == "version_perimee":
        return await _version_perimee(curseur, connexion_id)
    if resultat["status"] != "ok":
        return refus(resultat)
    return await _connexion(curseur, connexion_id)


@router.get(
    "/bank-connections",
    operation_id="list_bank_connections",
    summary="Les banques branchées du foyer",
    description=(
        "Les consentements du foyer : le joint d'abord, puis les perso de la personne, puis ceux de l'autre "
        "membre. Tout le foyer lit la liste ; `can_manage` n'est vrai que pour le donneur. Les comptes "
        "proposés d'une candidate (`choosing_account`) ne se montrent qu'à son donneur. Un consentement "
        "débranché n'y est plus, ni un consentement échu dont le remplaçant a repris les comptes."
    ),
    response_model=Page[ConnexionBancaire],
    responses=reponses_erreur(400, 422),
)
async def liste_les_connexions(
    personne: PersonneDeLaSession, page: Annotated[Parametres, Depends(parametres_de_page)]
) -> Page[ConnexionBancaire]:
    apres, parametres = clause_apres(TRI_DES_CONNEXIONS, lire_curseur(TRI_DES_CONNEXIONS, page.cursor))
    requete = sql.SQL("select * from ({lecture}) as c where {apres} order by {ordre} limit %s").format(
        lecture=sql.SQL(LIT_LES_CONNEXIONS), apres=apres, ordre=ordre(TRI_DES_CONNEXIONS)
    )
    await personne.curseur.execute(requete, (*parametres, page.limit + 1))
    lignes = await personne.curseur.fetchall()
    rangs = {ligne["id"]: Position(ligne["rang"], ligne["id"]) for ligne in lignes}
    connexions = await _connexions(personne.curseur, lignes)
    return construit_page(connexions, page.limit, TRI_DES_CONNEXIONS, lambda connexion: rangs[connexion.id])


@router.put(
    "/bank-connections/{id}/accounts",
    operation_id="choose_bank_accounts",
    summary="Choisir les comptes d'un accès à sa banque",
    description=(
        "Le donneur seul (`403 compte_d_un_autre` pour l'autre membre). Joint : un seul compte courant et "
        "`confirmation: confirm_joint` ; perso : un ou plusieurs comptes et `confirm_personal` (sinon "
        "`422 confirmation_requise`, avec `expected`). Rien n'est coché d'avance. Renouveler ou reprendre "
        "rattache les comptes de l'accès remplacé par leur identité, puis le révoque. "
        '`If-Match: "v<version>"` ; version périmée : `412` avec l\'accès à jour. Rejouer le même choix '
        "rend le même résultat. `409 compte_deja_branche` si un compte l'est déjà dans le foyer ; "
        "`409 acces_arrete` ou `409 compte_absent` si la banque n'y donne plus accès, "
        "`409 comptes_changes` si l'accès remplacé a changé pendant le choix (réessayer) ; `503` si la "
        "banque ne répond pas, et rien n'est écrit."
    ),
    response_model=ConnexionBancaire,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La nouvelle version.", "schema": {"type": "string"}}}},
        412: {"model": ProblemeConnexionPerimee, "description": "L'accès a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 422, 428, 503),
    },
)
async def choisit_les_comptes(
    id: UUID, corps: ChoixDeComptes, request: Request, response: Response, personne: PersonneDeLaSession
) -> ConnexionBancaire:
    version = exige_une_version(request)
    connexion = await _a_moi(personne.curseur, id)
    outils = _outils(request)
    base: Base = request.app.state.base
    uids: dict[str, str] = {}
    if _attend_ce_choix(connexion, version, corps):
        uids = await _uids_chiffres(base, outils, personne.id, id, corps.account_ids)
        # Relue après la banque : la transaction de la session n'attend plus et voit un départ du foyer.
        await _a_moi(personne.curseur, id)
    # Une transaction à part, validée même sur un refus : `connexion_existante` abandonne la candidate.
    async with base.personne(personne.id) as curseur:
        await curseur.execute(
            CHOISIT,
            (id, corps.account_ids, corps.confirmation, version, Jsonb(uids), outils.coffre.id_courant),
        )
        ligne = await curseur.fetchone()
        assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
        issue = await _issue_du_choix(curseur, id, ligne["resultat"])
    if isinstance(issue, Probleme):
        raise issue
    response.headers["ETag"] = etag_de_version(issue.version)
    return issue


@router.delete(
    "/bank-connections/{id}",
    operation_id="delete_bank_connection",
    summary="Débrancher une banque",
    description=(
        "Le donneur seul (`403 compte_d_un_autre` pour l'autre membre). Coupe l'accès et met sa session en "
        "fermeture. Joint : efface les soldes, les comptes et les opérations non validées ; les opérations "
        "validées et les totaux restent. Perso : efface toutes ses opérations. Une candidate débranchée est "
        'abandonnée. `If-Match: "v<version>"` ; version périmée : `412` ; rejouer rend `204`.'
    ),
    status_code=204,
    response_class=Response,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        204: {"description": "La banque est débranchée."},
        412: {"model": ProblemeConnexionPerimee, "description": "L'accès a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 428),
    },
)
async def debranche(id: UUID, request: Request, personne: PersonneDeLaSession) -> Response:
    version = exige_une_version(request)
    connexion = await _a_moi(personne.curseur, id)
    await personne.curseur.execute(DEBRANCHE[connexion["account_use"]], (id, version))
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    if resultat["status"] == "version_perimee":
        raise await _version_perimee(personne.curseur, id)
    if resultat["status"] != "ok":
        raise refus(resultat)
    return Response(status_code=204)
