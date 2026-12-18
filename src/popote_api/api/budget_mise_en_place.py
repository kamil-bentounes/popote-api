"""`/api/v1/budget` : la mise en place du Budget (places, revenus, charges, brouillon, accord), son catalogue.

Tout le foyer lit tout et l'un ou l'autre écrit : aucune route ne distingue l'auteur d'une charge. Les
fonctions SQL (0158, 0159) lisent `auth.uid()` et le foyer dans leur corps, prennent le verrou du foyer et
rendent un STATUT ; ce module les traduit en HTTP et ne décide de rien.

Versions. Le brouillon porte `plan_version` : une écriture du plan (revenu, étape, accord) la donne dans
`If-Match: "v<plan_version>"`, et la base la compare sous verrou. Une version périmée rend
`409 plan_perime` avec le brouillon à jour. Une charge a sa propre version (`If-Match: "v<version>"`) :
périmée,
elle rend `412` avec l'`ETag` courant.
"""

from collections.abc import Mapping
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from psycopg import sql
from psycopg.types.json import Jsonb

from popote_api.conditionnel import (
    EN_TETES_CONDITIONNELS,
    REPONSE_304,
    etag_de_contenu,
    etag_de_version,
    exige_une_version,
    repond_ou_304,
)
from popote_api.domain.budget.catalogue import CODES_DES_OUBLIS, THEMES, oublis_a_rappeler, themes_de
from popote_api.errors import Probleme, reponses_erreur
from popote_api.formats import Montant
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
from popote_api.schemas.budget_mise_en_place import (
    AccordDonne,
    AccordRendu,
    BrouillonAvance,
    Catalogue,
    ChangementDeCharge,
    ChangementDuBrouillon,
    Charge,
    ChargeCorrigee,
    ChargeDite,
    ChargePosee,
    Oubli,
    PastilleDuCatalogue,
    Place,
    PlaceCreee,
    PlaceDemandee,
    ProblemeChargeExistante,
    ProblemeChargePerimee,
    ProblemePlanPerime,
    RevenuDit,
    RevenuPose,
    Setup,
    ThemeDuCatalogue,
    TotalDePlace,
    Totaux,
)
from popote_api.security.idempotence import RouteIdempotenteSaufPut
from popote_api.security.session import PersonneConnectee, PersonneDeLaSession

router = APIRouter(prefix="/budget", tags=["budget"], route_class=RouteIdempotenteSaufPut)

LIT_LE_PLAN: Final[LiteralString] = """
    select public.current_household() as foyer_id,
           (select state from public.budget_plan) as etat,
           exists (select 1 from public.budget_seat where person_id = auth.uid()) as a_une_place,
           (exists (select 1 from public.user_profile p
                     where not exists (select 1 from public.budget_seat s where s.person_id = p.id))
            and (select count(*) < 2 or bool_or(person_id is null)
                   from public.budget_seat)) as membre_sans_place
"""
DEMARRE: Final[LiteralString] = "select public.budget_demarre() as resultat"
LIE_MON_SIEGE: Final[LiteralString] = "select public.budget_lie_mon_siege() as resultat"
LIT_LE_PLAN_COURANT: Final[LiteralString] = (
    "select state, version, draft_step, draft_theme, share_rule,"
    " to_char(public.budget_mois_courant(), 'YYYY-MM') as month from public.budget_plan"
)
# `income_editable` suit `private.budget_peut_dire_le_revenu` (0157), qui garde l'écriture du revenu.
LIT_LES_PLACES: Final[LiteralString] = """
    select s.id, s.slot, s.person_id, coalesce(u.display_name, s.display_name) as display_name, u.color_slot,
           s.income_cents, s.income_confirmed_at is not null as income_confirmed,
           coalesce(s.person_id = auth.uid(), false)
             or (s.income_confirmed_at is null and coalesce(p.author_id = auth.uid(), false))
             as income_editable,
           s.share_accepted_at is not null as share_accepted
      from public.budget_seat s
      join public.budget_plan p on p.household_id = s.household_id
      left join public.user_profile u on u.id = s.person_id
     order by s.slot
"""
CHAMPS_DE_CHARGE: Final[LiteralString] = (
    "id, scope, owner_seat_id, label, code, theme, amount_cents,"
    " public.budget_mensualise(amount_cents, period) as monthly_cents, period, due_month, nature, version"
)
LIT_UNE_PLACE: Final[LiteralString] = """
    select coalesce(u.display_name, s.display_name) as display_name
      from public.budget_seat s left join public.user_profile u on u.id = s.person_id
     where s.id = %s
"""
LIT_LES_CHARGES: Final[LiteralString] = (
    f"select {CHAMPS_DE_CHARGE}, from_forgotten from public.budget_charge order by created_at, id"  # noqa: S608  # constante
)
VIENT_DES_OUBLIS: Final[LiteralString] = "select from_forgotten from public.budget_charge where id = %s"
LIT_LES_TOTAUX: Final[LiteralString] = "select public.budget_totaux() as resultat"
AVANCE_LE_BROUILLON: Final[LiteralString] = (
    "select public.budget_avance_le_brouillon(%s::int, %s::jsonb) as resultat"
)
ACCEPTE: Final[LiteralString] = "select public.budget_accepte(%s::int) as resultat"
POSE_UNE_PLACE: Final[LiteralString] = "select public.budget_pose_une_place(%s::uuid, %s::text) as resultat"
POSE_UN_REVENU: Final[LiteralString] = (
    "select public.budget_pose_un_revenu(%s::uuid, %s::bigint, %s::int) as resultat"
)
POSE_UNE_CHARGE: Final[LiteralString] = """
    select public.budget_pose_une_charge(
        %s::uuid, %s::text, %s::uuid, %s::text, %s::text, %s::smallint, %s::bigint, %s::text,
        %s::smallint, %s::text, %s::boolean
    ) as resultat
"""
CORRIGE_UNE_CHARGE: Final[LiteralString] = (
    "select public.budget_corrige_une_charge(%s::uuid, %s::int, %s::jsonb) as resultat"
)
RETIRE_UNE_CHARGE: Final[LiteralString] = (
    "select public.budget_retire_une_charge(%s::uuid, %s::int) as resultat"
)

DEPLACEMENT_SUR_ELLE_MEME: Final = "La charge neuve est celle qu'on retire : il n'y a rien à déplacer."
ENTIER_MAX_DE_LA_BASE: Final = 2_147_483_647
TRI_DES_CHARGES: Final = Tri(nom="budget-charges", cle="created_at", type_cle="instant")

# statut de la base -> (statut HTTP, code stable, phrase pour la personne). Ceux de ce tableau sont des refus
# métier ; `plan_perime` et `charge_perimee` rendent la ressource à jour et se traitent à part.
REFUS: Final[Mapping[str, tuple[int, str, str]]] = {
    "aucune_place": (409, "aucune_place", "Le budget n'a pas de place pour toi."),
    "aucun_foyer": (
        403,
        "aucun_foyer",
        "Ton compte n'appartient à aucun foyer : le budget est celui d'un foyer.",
    ),
    "place_inconnue": (404, "place_introuvable", "Cette place n'existe pas."),
    "charge_inconnue": (404, "charge_introuvable", "Cette charge n'existe pas."),
    "regle_introuvable": (404, "regle_introuvable", "Cette règle n'existe pas."),
    "plan_non_modifiable": (
        409,
        "plan_non_modifiable",
        "Le budget est en pause : ce changement n'est pas possible.",
    ),
    "plan_non_pose": (409, "plan_non_pose", "Le budget n'est pas posé : il n'y a rien à accepter."),
    "plan_incomplet": (
        422,
        "budget_incomplet",
        "Le budget est incomplet : il manque un revenu, une place, une charge à deux ou la règle de partage.",
    ),
    "revenu_de_l_autre": (
        403,
        "revenu_de_l_autre",
        "Ce revenu ne se change plus que par sa personne : elle l'a confirmé ou ne t'a pas laissé le dire.",
    ),
    "foyer_complet": (409, "foyer_complet", "Le foyer a déjà deux places."),
    "charge_existe": (409, "charge_existe", "Une charge de ce nom existe déjà."),
    "conflit_de_cle": (409, "conflit", "Cet identifiant est déjà pris."),
    "sans_place": (409, "aucune_place", "Le budget n'a pas de place pour toi."),
    "revenu_invalide": (422, "revenu_invalide", "Un revenu va de 0 à 99 999 € par mois."),
    "prenom_invalide": (422, "prenom_invalide", "Ce prénom n'est pas accepté."),
    "libelle_invalide": (
        422,
        "libelle_invalide",
        "Le nom d'une charge fait de 1 à 80 caractères, sans caractère de contrôle.",
    ),
    "code_invalide": (422, "code_invalide", "Ce code ne figure pas au catalogue."),
    "theme_invalide": (422, "theme_invalide", "Le thème va de 1 à 7."),
    "montant_invalide": (422, "montant_invalide", "Une charge va de 0,01 à 99 999 €."),
    "periode_invalide": (422, "periode_invalide", "La période est `month`, `quarter` ou `year`."),
    "echeance_manquante": (
        422,
        "echeance_manquante",
        "Une charge qui ne tombe pas chaque mois dit son mois d'échéance.",
    ),
    "echeance_inattendue": (422, "echeance_inattendue", "Une charge mensuelle n'a pas de mois d'échéance."),
    "echeance_invalide": (422, "echeance_invalide", "Le mois d'échéance va de 1 à 12."),
    "nature_invalide": (422, "nature_invalide", "La nature est `fixed` ou `post`."),
    "portee_invalide": (
        422,
        "portee_invalide",
        "Une charge à deux n'a pas de place ; une charge de place en a une.",
    ),
    "etape_invalide": (422, "etape_invalide", "Cette étape n'existe pas."),
    "valeur_invalide": (422, "valeur_invalide", "Une valeur du changement n'est pas du bon type."),
    "regle_invalide": (422, "regle_invalide", "La règle de partage est `income`, `half` ou `custom`."),
    "regle_indisponible": (
        422,
        "regle_indisponible",
        "Selon les revenus n'est pas possible quand les deux revenus valent 0.",
    ),
    "parts_invalides": (422, "parts_invalides", "Autre : la part de la première place va de 0 à 10 000."),
    "place_de_l_autre_manquante": (
        409,
        "place_de_l_autre_manquante",
        "La place de l'autre n'existe pas encore : nomme-le d'abord.",
    ),
    "budget_deja_pose": (409, "budget_deja_pose", "Le budget est déjà posé."),
    "proposition_en_cours": (
        409,
        "proposition_en_cours",
        "Une proposition de budget attend sa réponse : elle se règle avant tout autre changement.",
    ),
    "proposition_inconnue": (404, "proposition_introuvable", "Cette proposition n'existe pas."),
    "proposition_close": (409, "proposition_close", "Cette proposition a déjà reçu une autre réponse."),
    "auteur_ne_repond_pas": (
        403,
        "auteur_ne_repond_pas",
        "Tu ne réponds pas à ta propre proposition : tu peux la retirer.",
    ),
    "seul_l_auteur_retire": (403, "seul_l_auteur_retire", "Seul l'auteur retire sa proposition."),
    "seul_l_auteur_lit_le_refus": (
        403,
        "seul_l_auteur_lit_le_refus",
        "Seul l'auteur lit le refus de sa proposition.",
    ),
    "proposition_pas_refusee": (409, "proposition_pas_refusee", "Cette proposition n'a pas été refusée."),
    "point_valide": (409, "point_valide", "Le point de ce mois est validé : sa décision ne change plus."),
    "genre_non_pris_en_charge": (
        409,
        "proposition_non_prise_en_charge",
        "Cette demande ne se règle pas encore ici.",
    ),
    "plan_en_pause": (
        409,
        "plan_en_pause",
        "Le budget est en pause : il reprend quand un second membre rejoint le foyer.",
    ),
    "virement_inconnu": (404, "virement_introuvable", "Ce virement n'existe pas, ou ce n'est pas le tien."),
    "virement_recu": (409, "virement_recu", "Ce virement est déjà reçu : il ne change plus."),
    "virement_perime": (
        409,
        "virement_perime",
        "Ce virement a changé depuis que tu l'as lu : relis-le avant de le dire.",
    ),
    "part_a_confirmer": (
        409,
        "part_a_confirmer",
        "La part n'est pas encore acceptée : le virement se dit après son « D'accord ».",
    ),
    "virement_deja_annonce": (
        409,
        "virement_deja_annonce",
        "Ce virement est déjà annoncé : on ne rappelle plus celui qui a dit « C'est fait ».",
    ),
    "rappel_de_soi": (403, "rappel_de_soi", "On ne rappelle que le virement de l'autre."),
    "autre_absent": (
        422,
        "autre_absent",
        "L'autre n'a pas encore rejoint le foyer : il n'y a personne à rappeler.",
    ),
    "rappel_deja_envoye": (
        429,
        "rappel_deja_envoye",
        "Un rappel est déjà parti aujourd'hui pour ce virement.",
    ),
}
# Ce que les routes ne peuvent pas provoquer : un statut de plus serait une faute de programmation.
IMPOSSIBLES: Final = frozenset(
    {"sans_plan", "id_invalide", "champ_inconnu", "bloc_manquant", "reponse_invalide", "choix_invalide"}
)


async def _appelle(
    personne: PersonneConnectee, requete: LiteralString, parametres: tuple[Any, ...] = ()
) -> dict[str, Any]:
    await personne.curseur.execute(requete, parametres)
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    return resultat


def _refuse(resultat: Mapping[str, Any]) -> Probleme:
    statut = resultat["status"]
    if statut in IMPOSSIBLES or statut not in REFUS:
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    http, code, detail = REFUS[statut]
    raisons = resultat.get("reasons")
    attente = resultat.get("retry_after_s")
    return Probleme(
        http,
        code,
        detail,
        headers={"Retry-After": str(attente)} if attente is not None else None,
        extensions={"reasons": raisons} if raisons else None,
    )


async def personne_du_budget(personne: PersonneDeLaSession) -> PersonneConnectee:
    """La personne, avec un plan et une place : crée le plan s'il manque, lie les places quand il le faut.

    La liaison n'est appelée ni à chaque requête, ni sans raison : la personne n'a pas de place, le plan est
    en pause, ou un membre du foyer n'en a pas (celui qui reste doit pouvoir lier le nouveau venu).
    """
    await personne.curseur.execute(LIT_LE_PLAN)
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` sans `from` rend toujours une ligne
    if ligne["foyer_id"] is None:
        raise _refuse({"status": "aucun_foyer"})
    if ligne["etat"] is None:
        resultat = await _appelle(personne, DEMARRE)
    elif ligne["etat"] == "paused" or not ligne["a_une_place"] or ligne["membre_sans_place"]:
        resultat = await _appelle(personne, LIE_MON_SIEGE)
    else:
        return personne
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    return personne


PersonneDuBudget = Annotated[PersonneConnectee, Depends(personne_du_budget)]


def suite_du_changement(resultat: Mapping[str, Any]) -> dict[str, Any]:
    """`proposal_id` et `auto_accepted` d'un changement.

    Sans `proposal_id` dans la réponse de la base, le budget n'est pas posé : rien à accepter.
    Un `proposal_id` nul sans drapeau : l'auteur l'a dit pour l'autre (accord d'office).
    """
    return {
        "proposal_id": resultat.get("proposal_id"),
        "auto_accepted": resultat.get("auto_accepted", "proposal_id" in resultat),
    }


def _montant(centimes: int) -> Montant:
    return Montant(amount_cents=centimes, currency="EUR")


async def lit_le_brouillon(personne: PersonneConnectee) -> Setup:
    """Le brouillon tel que le foyer le voit, relu sous la RLS de la personne."""
    curseur = personne.curseur
    await curseur.execute(LIT_LE_PLAN_COURANT)
    plan = await curseur.fetchone()
    assert plan is not None  # noqa: S101  # `personne_du_budget` a posé le plan
    await curseur.execute(LIT_LES_PLACES)
    places = await curseur.fetchall()
    await curseur.execute(LIT_LES_CHARGES)
    lignes = await curseur.fetchall()
    charges = [Charge.depuis_la_base(ligne) for ligne in lignes]
    totaux = await _appelle(personne, LIT_LES_TOTAUX)
    # Un oubli posé depuis sa carte y reste : la carte ne cache que ceux posés dans leur thème.
    posees_ailleurs = frozenset(
        ligne["code"] for ligne in lignes if ligne["code"] and not ligne["from_forgotten"]
    )
    return Setup(
        state=plan["state"],
        plan_version=plan["version"],
        step=plan["draft_step"],
        theme=plan["draft_theme"],
        share_rule=plan["share_rule"],
        month=plan["month"],
        places=[
            Place(
                id=p["id"],
                slot=p["slot"],
                display_name=p["display_name"],
                is_me=p["person_id"] == personne.id,
                color_slot=p["color_slot"],
                linked=p["person_id"] is not None,
                income=_montant(p["income_cents"]) if p["income_cents"] is not None else None,
                income_confirmed=p["income_confirmed"],
                income_editable=p["income_editable"],
                share_accepted=p["share_accepted"],
            )
            for p in places
        ],
        charges=charges,
        totals=Totaux(
            shared=_montant(totaux["shared_cents"]),
            seats=[TotalDePlace(seat_id=s["seat_id"], own=_montant(s["own_cents"])) for s in totaux["seats"]],
        ),
        forgotten=[_oubli(o) for o in oublis_a_rappeler(posees_ailleurs)],
    )


def _oubli(oubli: Any) -> Oubli:
    return Oubli(
        code=oubli.code,
        label=oubli.label,
        theme=oubli.theme,
        period=oubli.period,
        nature=oubli.nature,
        annual_first=oubli.annual_first,
    )


async def _plan_perime(personne: PersonneConnectee) -> Probleme:
    """Le `409 plan_perime` : le brouillon à jour est dans le corps, le client le relit sans second appel."""
    brouillon = await lit_le_brouillon(personne)
    return Probleme(
        409,
        "plan_perime",
        "Le budget vient de changer : relis-le avant de continuer.",
        headers={"ETag": etag_de_version(brouillon.plan_version)},
        extensions={"draft": brouillon.model_dump(mode="json")},
    )


async def _verifie_le_plan(personne: PersonneConnectee, resultat: Mapping[str, Any]) -> None:
    """Refuse selon le statut du plan : périmé (avec le brouillon), ou un refus métier."""
    if resultat["status"] == "ok":
        return
    if resultat["status"] == "plan_perime":
        raise await _plan_perime(personne)
    raise _refuse(resultat)


def _corps_de_charge(charge: Charge) -> dict[str, Any]:
    return charge.model_dump(mode="json")


def _refus_de_charge(resultat: Mapping[str, Any]) -> Probleme:
    """Le refus d'une écriture de charge ; une charge périmée rend l'`ETag` courant (`412`)."""
    if resultat["status"] == "charge_perimee":
        courante = Charge.depuis_la_base(resultat["charge"])
        return Probleme(
            412,
            "precondition_echouee",
            "Cette charge a changé depuis que tu l'as lue : relis-la avant de réessayer.",
            headers={"ETag": etag_de_version(courante.version)},
            extensions={"current": _corps_de_charge(courante)},
        )
    if resultat["status"] == "charge_existe" and "charge" in resultat:
        existante = Charge.depuis_la_base(resultat["charge"])
        return Probleme(
            409,
            "charge_existe",
            "Cette charge existe déjà avec un autre montant : modifie-la, ou donne un autre nom à celle-ci.",
            headers={"ETag": etag_de_version(existante.version)},
            extensions={"outcome": "exists_other_amount", "existing": _corps_de_charge(existante)},
        )
    return _refuse(resultat)


# ── Le catalogue ─────────────────────────────────────────────────────────────────────────────────


def _catalogue() -> Catalogue:
    return Catalogue(
        themes=[
            ThemeDuCatalogue(
                number=theme.number,
                label=theme.label,
                pastilles=[
                    PastilleDuCatalogue(
                        code=p.code,
                        label=p.label,
                        period=p.period,
                        nature=p.nature,
                        credit_code=p.credit_code,
                        also_in=[n for n in themes_de(p.code) if n != theme.number],
                    )
                    for p in theme.pastilles
                ],
            )
            for theme in THEMES
        ],
        forgotten=[_oubli(o) for o in oublis_a_rappeler(frozenset())],
    )


REPONSE_LUE: Final[dict[int | str, dict[str, Any]]] = {
    200: {"headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}},
    304: REPONSE_304,
}


@router.get(
    "/catalog",
    operation_id="get_budget_catalog",
    summary="Le catalogue du Budget : thèmes, charges habituelles, oublis fréquents",
    description=(
        "Les libellés sont des données, rendus tels quels. Une pastille dit sa période et sa nature ; "
        "`also_in` nomme les autres thèmes où elle s'affiche. Non mis en cache : ni le navigateur, ni le "
        "service worker ; `ETag` pour les lectures conditionnelles."
    ),
    response_model=Catalogue,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**REPONSE_LUE, **reponses_erreur(400, 412)},
)
async def lit_le_catalogue(request: Request) -> Response:
    corps = _catalogue().model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)


# ── Le brouillon ─────────────────────────────────────────────────────────────────────────────────


@router.get(
    "/setup",
    operation_id="get_budget_setup",
    summary="Le brouillon du budget, les places, les charges et les oublis",
    description=(
        "Le brouillon se reprend sur n'importe quel appareil : même étape, mêmes charges. Tout le foyer lit "
        'tout. `plan_version` se renvoie dans `If-Match: "v<plan_version>"` pour écrire dans le brouillon. '
        "Les oublis ne contiennent aucune charge déjà posée dans le foyer, celles des places comprises. La "
        "première lecture crée le brouillon et lie les places du foyer."
    ),
    response_model=Setup,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={**REPONSE_LUE, **reponses_erreur(400, 403, 412)},
)
async def lit_le_brouillon_du_budget(request: Request, personne: PersonneDuBudget) -> Response:
    corps = (await lit_le_brouillon(personne)).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)


@router.post(
    "/seats",
    operation_id="create_budget_seat",
    summary="Nommer l'autre, qui n'a pas encore rejoint le foyer",
    description=(
        "Pose la place de l'autre. Le prénom est filtré (lettres, espaces, tirets, 30 au plus). "
        "L'identifiant est tiré par le client : rejouer la demande ne crée pas de seconde place."
    ),
    status_code=201,
    response_model=PlaceCreee,
    responses=reponses_erreur(403, 409, 422),
)
async def pose_une_place(corps: PlaceDemandee, personne: PersonneDuBudget) -> PlaceCreee:
    resultat = await _appelle(personne, POSE_UNE_PLACE, (corps.id, corps.display_name))
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    return PlaceCreee(
        id=resultat["seat_id"],
        slot=resultat["slot"],
        display_name=corps.display_name,
        linked=resultat["linked"],
    )


@router.put(
    "/seats/{seat_id}/income",
    operation_id="put_budget_seat_income",
    summary="Dire le revenu d'une place",
    description=(
        "Sa place : toujours. Celle de l'autre : tant qu'elle n'a pas confirmé (`403 revenu_de_l_autre` "
        'ensuite). `If-Match: "v<plan_version>"` ; version périmée : `409 plan_perime` avec le brouillon. '
        "Sur un budget posé, le changer ouvre une proposition (`409 proposition_en_cours` si une autre "
        "attend) ; celui qui a posé le dit pour l'autre sans proposition tant qu'elle n'a rien confirmé."
    ),
    response_model=RevenuPose,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "La nouvelle version du plan.", "schema": {"type": "string"}}}
        },
        409: {
            "model": ProblemePlanPerime,
            "description": "Le plan est périmé (`plan_perime`), en pause, ou une proposition attend.",
        },
        **reponses_erreur(400, 403, 404, 422, 428),
    },
)
async def dit_un_revenu(
    seat_id: UUID, corps: RevenuDit, request: Request, response: Response, personne: PersonneDuBudget
) -> RevenuPose:
    version = exige_une_version(request)
    resultat = await _appelle(personne, POSE_UN_REVENU, (seat_id, corps.amount.amount_cents, version))
    await _verifie_le_plan(personne, resultat)
    response.headers["ETag"] = etag_de_version(resultat["plan_version"])
    return RevenuPose(
        seat_id=seat_id,
        income=corps.amount,
        plan_version=resultat["plan_version"],
        **suite_du_changement(resultat),
    )


# ── Les charges ──────────────────────────────────────────────────────────────────────────────────


@router.get(
    "/charges",
    operation_id="list_budget_charges",
    summary="Les charges du foyer",
    description="Celles à deux et celles de chaque place, la plus ancienne d'abord. Tout le foyer lit tout.",
    response_model=Page[Charge],
    responses=reponses_erreur(400, 403, 422),
)
async def liste_les_charges(
    personne: PersonneDuBudget, page: Annotated[Parametres, Depends(parametres_de_page)]
) -> Page[Charge]:
    apres, parametres = clause_apres(TRI_DES_CHARGES, lire_curseur(TRI_DES_CHARGES, page.cursor))
    requete = sql.SQL(
        "select {champs}, created_at from public.budget_charge where {apres} order by {ordre} limit %s"
    ).format(champs=sql.SQL(CHAMPS_DE_CHARGE), apres=apres, ordre=ordre(TRI_DES_CHARGES))
    await personne.curseur.execute(requete, (*parametres, page.limit + 1))
    lignes = await personne.curseur.fetchall()
    positions = {ligne["id"]: Position(ligne["created_at"], ligne["id"]) for ligne in lignes}
    charges = [Charge.depuis_la_base(ligne) for ligne in lignes]
    return construit_page(charges, page.limit, TRI_DES_CHARGES, lambda charge: positions[charge.id])


@router.post(
    "/charges",
    operation_id="create_budget_charge",
    summary="Poser une charge",
    description=(
        "À deux (`scope: shared`) ou à une place (`scope: seat`, `owner_seat_id`) ; l'un ou l'autre membre "
        "pose toute charge du foyer. Une charge dite deux fois n'en fait qu'une : même identité "
        "(pastille, propriétaire, et nom quand le foyer a deux charges de la même pastille) et même "
        "montant : "
        "`200` `outcome: already_exists` ; même identité et autre montant : `409 charge_existe`, la charge "
        "existante est rendue. `due_month` est obligatoire quand la période n'est pas `month` "
        "(`422 echeance_manquante`). Sur un budget posé, une charge à deux ouvre une proposition."
    ),
    status_code=201,
    response_model=ChargePosee,
    responses={
        200: {
            "model": ChargePosee,
            "description": "La même charge existait déjà (`outcome: already_exists`).",
        },
        201: {
            "description": "La charge est posée.",
            "headers": {
                "Location": {"description": "La ressource de la charge.", "schema": {"type": "string"}},
                "ETag": {"description": "La version de la charge.", "schema": {"type": "string"}},
            },
        },
        409: {
            "model": ProblemeChargeExistante,
            "description": "Autre montant (`charge_existe`), plan en pause, ou une proposition attend.",
        },
        **reponses_erreur(403, 404, 422),
    },
)
async def pose_une_charge(corps: ChargeDite, response: Response, personne: PersonneDuBudget) -> ChargePosee:
    resultat = await _appelle(
        personne,
        POSE_UNE_CHARGE,
        (
            corps.id,
            corps.scope,
            corps.owner_seat_id,
            corps.label,
            corps.code,
            corps.theme,
            corps.amount.amount_cents,
            corps.period,
            corps.due_month,
            corps.nature,
            corps.from_forgotten,
        ),
    )
    if resultat["status"] != "ok":
        raise _refus_de_charge(resultat)
    charge = Charge.depuis_la_base(resultat["charge"])
    if resultat["outcome"] == "created":
        response.headers["Location"] = f"/api/v1/budget/charges/{charge.id}"
    else:
        response.status_code = 200
    response.headers["ETag"] = etag_de_version(charge.version)
    return ChargePosee(**charge.model_dump(), outcome=resultat["outcome"], **suite_du_changement(resultat))


@router.patch(
    "/charges/{id}",
    operation_id="update_budget_charge",
    summary="Corriger une charge",
    description=(
        "JSON Merge Patch : une clé absente ne change rien, `due_month: null` efface l'échéance. "
        '`If-Match: "v<version>"` ; version périmée : `412` avec la charge à jour. Après la pose, changer '
        "une charge à deux ouvre une proposition (`409 proposition_en_cours` si une autre attend)."
    ),
    response_model=ChargeCorrigee,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {
                "ETag": {"description": "La nouvelle version de la charge.", "schema": {"type": "string"}}
            }
        },
        412: {"model": ProblemeChargePerimee, "description": "La charge a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 422, 428),
    },
)
async def corrige_une_charge(
    id: UUID, corps: ChangementDeCharge, request: Request, response: Response, personne: PersonneDuBudget
) -> ChargeCorrigee:
    version = exige_une_version(request)
    changements: dict[str, Any] = {}
    for nom in corps.model_fields_set:
        valeur = getattr(corps, nom)
        if nom == "amount":
            if valeur is None:
                raise Probleme(422, "montant_invalide", REFUS["montant_invalide"][2])
            changements["amount_cents"] = valeur.amount_cents
        elif valeur is None and nom != "due_month":
            raise Probleme(422, "valeur_invalide", REFUS["valeur_invalide"][2])
        else:
            changements[nom] = valeur
    resultat = await _appelle(personne, CORRIGE_UNE_CHARGE, (id, version, Jsonb(changements)))
    if resultat["status"] != "ok":
        raise _refus_de_charge(resultat)
    charge = Charge.depuis_la_base(resultat["charge"])
    response.headers["ETag"] = etag_de_version(charge.version)
    return ChargeCorrigee(**charge.model_dump(), **suite_du_changement(resultat))


@router.delete(
    "/charges/{id}",
    operation_id="delete_budget_charge",
    summary="Retirer une charge",
    description=(
        '`If-Match: "v<version>"` ; version périmée : `412`. Pas d\'`Idempotency-Key` : une charge retirée '
        "n'existe plus (`404`)."
    ),
    status_code=204,
    response_class=Response,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        204: {"description": "La charge est retirée."},
        412: {"model": ProblemeChargePerimee, "description": "La charge a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 428),
    },
)
async def retire_une_charge(id: UUID, request: Request, personne: PersonneDuBudget) -> Response:
    version = exige_une_version(request)
    resultat = await _appelle(personne, RETIRE_UNE_CHARGE, (id, version))
    if resultat["status"] != "ok":
        raise _refus_de_charge(resultat)
    return Response(status_code=204)


@router.post(
    "/charges/{id}/moves",
    operation_id="move_budget_charge",
    summary="Changer une charge de mains, ou de pastille",
    description=(
        "Pose la charge du corps, comme `POST /budget/charges`, et retire la charge `{id}`, d'un bloc : "
        "un refus de l'une ou de l'autre ne laisse rien de changé. "
        '`If-Match: "v<version>"` est celle de la charge retirée ; périmée : `412` avec la charge à jour. '
        "La même charge existe déjà chez son nouveau propriétaire, au même montant : elle reste seule "
        "(`200` `outcome: already_exists`). Une charge posée depuis la carte des oublis le reste, "
        "si sa pastille est toujours un oubli. Le corps qui désigne la charge retirée elle-même : "
        "`422 deplacement_sur_elle_meme`. Sur un budget posé, la pose ou le retrait d'une charge à deux "
        "ouvre la proposition ; les deux à la fois : `409 proposition_en_cours`."
    ),
    status_code=201,
    response_model=ChargePosee,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "model": ChargePosee,
            "description": "La même charge existait chez son propriétaire (`outcome: already_exists`).",
        },
        201: {
            "description": "La charge neuve est posée, l'ancienne retirée.",
            "headers": {
                "Location": {"description": "La ressource de la charge neuve.", "schema": {"type": "string"}},
                "ETag": {"description": "La version de la charge neuve.", "schema": {"type": "string"}},
            },
        },
        409: {
            "model": ProblemeChargeExistante,
            "description": "Autre montant (`charge_existe`), plan en pause, ou une proposition attend.",
        },
        412: {"model": ProblemeChargePerimee, "description": "La charge retirée a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 422, 428),
    },
)
async def deplace_une_charge(
    id: UUID, corps: ChargeDite, request: Request, response: Response, personne: PersonneDuBudget
) -> ChargePosee:
    version = exige_une_version(request)
    await personne.curseur.execute(VIENT_DES_OUBLIS, (id,))
    ancienne = await personne.curseur.fetchone()
    if ancienne is not None and ancienne["from_forgotten"] and corps.code in CODES_DES_OUBLIS:
        corps = corps.model_copy(update={"from_forgotten": True})
    posee = await pose_une_charge(corps, response, personne)
    if posee.id == id:
        raise Probleme(422, "deplacement_sur_elle_meme", DEPLACEMENT_SUR_ELLE_MEME)
    # Un refus du retrait lève : la transaction de la personne s'annule, la pose avec.
    retrait = await _appelle(personne, RETIRE_UNE_CHARGE, (id, version))
    if retrait["status"] != "ok":
        raise _refus_de_charge(retrait)
    if posee.proposal_id is None and not posee.auto_accepted:
        return posee.model_copy(update=suite_du_changement(retrait))
    return posee


# ── Le brouillon et l'accord de l'autre ──────────────────────────────────────────────────────────

NOMS_DU_BROUILLON: Final = {"step": "draft_step", "theme": "draft_theme"}


@router.patch(
    "/plan",
    operation_id="update_budget_plan",
    summary="Dire où en est le brouillon : l'étape et le thème",
    description=(
        "JSON Merge Patch : une clé absente ne change rien, `null` l'efface. "
        '`If-Match: "v<plan_version>"` ; version périmée : `409 plan_perime` avec le brouillon. '
        "Fermer l'écran avant la validation ne pose rien : le brouillon reste `drafting` et se reprend à "
        "cette étape sur n'importe quel appareil. Une fois le budget posé, l'étape (la banque) s'écrit "
        "encore ; un plan en pause la refuse (`409 plan_non_modifiable`)."
    ),
    response_model=BrouillonAvance,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La version du plan.", "schema": {"type": "string"}}}},
        409: {"model": ProblemePlanPerime, "description": "Le plan est périmé (`plan_perime`) ou en pause."},
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def avance_le_brouillon(
    corps: ChangementDuBrouillon, request: Request, response: Response, personne: PersonneDuBudget
) -> BrouillonAvance:
    version = exige_une_version(request)
    changements = {NOMS_DU_BROUILLON[nom]: getattr(corps, nom) for nom in corps.model_fields_set}
    resultat = await _appelle(personne, AVANCE_LE_BROUILLON, (version, Jsonb(changements)))
    await _verifie_le_plan(personne, resultat)
    await personne.curseur.execute(LIT_LE_PLAN_COURANT)
    plan = await personne.curseur.fetchone()
    assert plan is not None  # noqa: S101  # `personne_du_budget` a posé le plan
    response.headers["ETag"] = etag_de_version(plan["version"])
    return BrouillonAvance(plan_version=plan["version"], step=plan["draft_step"], theme=plan["draft_theme"])


@router.post(
    "/acceptances",
    operation_id="create_budget_acceptance",
    summary="Dire « D'accord » au budget posé par l'autre, la première fois",
    description=(
        "Confirme le revenu et la part de la personne qui répond. `plan_version` est celle du "
        "récapitulatif affiché : périmée, `409 plan_perime` avec le brouillon. `201` la première fois, "
        "`200` si la personne avait déjà accepté (rien ne change). Le budget doit être posé "
        "(`409 plan_non_pose`) et complet (`422 budget_incomplet`)."
    ),
    status_code=201,
    response_model=AccordRendu,
    responses={
        200: {"model": AccordRendu, "description": "Déjà d'accord : rien ne change."},
        409: {
            "model": ProblemePlanPerime,
            "description": "Le plan est périmé (`plan_perime`) ou pas encore posé.",
        },
        **reponses_erreur(403, 422),
    },
)
async def donne_son_accord(corps: AccordDonne, response: Response, personne: PersonneDuBudget) -> AccordRendu:
    # Une version au-delà d'un entier de la base ne peut pas être celle du plan : elle est périmée.
    resultat = await _appelle(personne, ACCEPTE, (min(corps.plan_version, ENTIER_MAX_DE_LA_BASE),))
    await _verifie_le_plan(personne, resultat)
    if resultat["already_accepted"]:
        response.status_code = 200
    return AccordRendu(
        already_accepted=resultat["already_accepted"], transfers_from=resultat["transfers_from"]
    )
