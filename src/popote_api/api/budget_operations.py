"""`/api/v1/budget/operations` et ses voisines : ranger les opérations du joint et des perso (B7, B14, B15).

Tout le foyer lit et range le joint. Une opération se lit d'abord « à ranger » (proposée ou « À toi de
dire ») ; la personne accepte ou corrige son étiquette, dans la liste fermée de son sens (un débit n'est
jamais un virement reçu), puis la valide, seule ou avec les autres. Une opération perso se range dans la
liste de son titulaire (ses charges « à moi », « Pas prévu », « Autre »), par lui seul : l'autre la lit
sans y toucher (D39 à D41). Exception au joint : à « Payée deux fois ? » (une charge avancée qui passe aussi
sur le joint, 0213), seule la personne qui a payé ou celle qui a dit l'avance répond. L'historique ne se
montre jamais. Deux virements attendus du même montant : un crédit que rien ne départage pose « C'est le
tien ? » à chacun, et ne s'attribue que quand les réponses s'accordent. Un libellé de banque est une
donnée : rendu tel quel, jamais journalisé.
"""

from datetime import date
from typing import Annotated, Any, Final, Literal, LiteralString
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from psycopg import sql
from psycopg.types.json import Jsonb

from popote_api.api.budget_mise_en_place import REFUS, PersonneDuBudget, _appelle
from popote_api.api.budget_regles import lit_une_regle
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.errors import Probleme, ValeurRefusee, reponses_erreur
from popote_api.formats import Montant
from popote_api.infra.db import Curseur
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
from popote_api.schemas.budget_etat import PersonneNommee
from popote_api.schemas.budget_operations import (
    GENRES_A_CHARGE,
    AttributionDeVirement,
    ChangementDEtiquette,
    ChoixDEtiquettes,
    Etiquette,
    EtiquettePosee,
    EtiquettePossible,
    Operation,
    OperationsAValider,
    OperationsValidees,
    ProblemeOperationPerimee,
    ReponseAuDoublePaiement,
    ReponseDeVirement,
    ResultatDUneLigne,
    VirementAttribue,
)
from popote_api.security.idempotence import RouteIdempotente

router = APIRouter(prefix="/budget", tags=["budget"], route_class=RouteIdempotente)

TRI_DES_OPERATIONS: Final = Tri(nom="budget-operations", cle="op_date", type_cle="jour", descendant=True)
ETATS: Final[dict[str, list[str]]] = {
    "to_sort": ["proposed", "to_tell"],
    "validated": ["validated"],
    "all": ["proposed", "to_tell", "validated"],
}
MOIS: Final = r"^[1-9][0-9]{3}-(0[1-9]|1[0-2])$"
# La base dit `introuvable` d'une ligne d'un autre foyer comme d'une ligne qui n'existe pas.
RESULTATS_DE_LA_BASE: Final = {"introuvable": "not_found"}
REFUS_DU_RANGEMENT: Final[dict[str, tuple[int, str, str]]] = {
    "aucun_foyer": REFUS["aucun_foyer"],
    "aucune_place": REFUS["aucune_place"],
    "place_inconnue": REFUS["place_inconnue"],
    "introuvable": (404, "operation_introuvable", "Cette opération n'existe pas."),
    "etiquette_hors_liste": (
        422,
        "etiquette_hors_liste",
        "Cette étiquette n'est pas dans la liste de cette opération.",
    ),
    "compte_d_un_autre": (
        403,
        "compte_d_un_autre",
        "Cette opération est celle du compte perso d'un autre membre du foyer : lui seul la range.",
    ),
    "mois_valide": (409, "mois_valide", "Le point de ce mois est validé : l'opération ne se corrige plus."),
    "sans_double_paiement": (
        409,
        "sans_double_paiement",
        "La question « Payée deux fois ? » est déjà tranchée, ou l'avance a été annulée.",
    ),
    "reserve_au_payeur": (
        403,
        "reserve_au_payeur",
        "Seule la personne qui a payé, ou celle qui a dit l'avance, répond à « Payée deux fois ? ».",
    ),
    "mois_clos": (
        409,
        "mois_clos",
        "Cette opération est validée et son mois est passé : elle ne se corrige plus.",
    ),
    "trop_de_regles": (
        409,
        "trop_de_regles",
        "Popote retient 500 libellés au plus : oublie une règle avant d'en retenir une autre.",
    ),
    "pas_ta_place": (422, "reponse_pour_soi", "Réponds pour toi : ta place, ou « pas le mien »."),
    "question_close": (409, "question_close", "Personne ne demande à qui est ce crédit."),
    "virement_a_departager": (
        409,
        "virement_a_departager",
        "Deux virements ont ce montant : chacun dit si c'est le sien.",
    ),
}

LIT_LES_OPERATIONS: Final[LiteralString] = """
    select o.id, o.version, o.op_date, o.counted_month, o.amount_cents, o.label, o.state, o.label_kind,
           o.charge_id, c.label as charge_label, o.transfer_seat_id,
           coalesce(u.display_name, s.display_name) as seat_name, o.estimated, o.label_chosen,
           coalesce(o.household_question, case when o.state = 'to_tell' and exists (
             select 1 from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
              where l.id = o.conflict_advance_line_id and a.state <> 'cancelled') then 'double_payment' end)
             as household_question,
           public.budget_attend_le_credit(o.link_state, o.op_date) as waiting_credit,
           o.validated_at, o.validated_by, v.display_name as validator_name,
           o.validated_by = auth.uid() as validated_by_me, o.scope, o.owner_person_id,
           t.display_name as owner_name, coalesce(o.owner_person_id = auth.uid(), false) as owner_is_me,
           (select coalesce(jsonb_agg(jsonb_build_object(
                     'first_name', coalesce(ru.display_name, rs.display_name),
                     'is_me', coalesce(rs.person_id = auth.uid(), false),
                     'seat_id', r.seat_id, 'answered_at', r.claimed_at)
                   order by r.claimed_at, r.id), '[]'::jsonb)
              from public.budget_transfer_claim r
              join public.budget_seat rs on rs.id = r.author_seat_id
              left join public.user_profile ru on ru.id = rs.person_id
             where r.operation_id = o.id) as transfer_answers
      from public.budget_operation o
      left join public.budget_charge c on c.id = o.charge_id
      left join public.budget_seat s on s.id = o.transfer_seat_id
      left join public.user_profile u on u.id = s.person_id
      left join public.user_profile v on v.id = o.validated_by
      left join public.user_profile t on t.id = o.owner_person_id
     where o.household_id = (select public.current_household()) and o.state <> 'history'
"""
# Sans `scope` : le joint et son propre perso, ce que la personne a à ranger (D48).
PERIMETRES: Final[dict[tuple[str | None, str | None], LiteralString]] = {
    (None, None): "(scope = 'household' or owner_is_me)",
    ("household", None): "scope = 'household'",
    ("personal", None): "scope = 'personal' and owner_is_me",
    ("personal", "me"): "scope = 'personal' and owner_is_me",
    ("personal", "partner"): "scope = 'personal' and not owner_is_me",
}
OWNER_SANS_PERSO: Final = "`owner` ne se dit que d'un perso : avec `scope=personal`."
LIT_UNE_OPERATION: Final[LiteralString] = LIT_LES_OPERATIONS + " and o.id = %s"
CHOIX: Final[LiteralString] = "select public.budget_choix_d_etiquette(%s::uuid) as resultat"
ETIQUETTE: Final[LiteralString] = (
    "select public.budget_etiquette_une_operation(%s::uuid, %s::text, %s::uuid, %s::boolean, %s::integer)"
    " as resultat"
)
TRANCHE: Final[LiteralString] = (
    "select public.budget_tranche_un_double_paiement(%s::uuid, %s::text, %s::integer) as resultat"
)
CORRIGE_PERSO: Final[LiteralString] = (
    "select public.budget_corrige_une_operation_perso(%s::uuid, %s::text, %s::uuid, %s::boolean, %s::integer)"
    " as resultat"
)
# Le périmètre ne change jamais (déclencheur de 0176) : lu avant l'appel, il choisit la fonction qui range.
PERIMETRE_DE_L_OPERATION: Final[LiteralString] = (
    "select scope from public.budget_operation where id = %s and state <> 'history'"
)
ATTRIBUE: Final[LiteralString] = "select public.budget_attribue_un_virement(%s::uuid, %s::uuid) as resultat"
VALIDE: Final[LiteralString] = "select public.budget_valide_les_operations(%s::jsonb) as resultat"


def _refus(resultat: dict[str, Any]) -> Probleme:
    statut = resultat["status"]
    if statut not in REFUS_DU_RANGEMENT:
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    return Probleme(*REFUS_DU_RANGEMENT[statut])


def operation_de_la_ligne(ligne: dict[str, Any]) -> Operation:
    genre = ligne["label_kind"]
    return Operation(
        id=ligne["id"],
        version=ligne["version"],
        date=ligne["op_date"],
        counted_month=ligne["counted_month"].strftime("%Y-%m") if ligne["counted_month"] else None,
        direction="debit" if ligne["amount_cents"] < 0 else "credit",
        amount=Montant(amount_cents=ligne["amount_cents"], currency="EUR"),
        bank_label=ligne["label"],
        label=Etiquette(
            kind=genre,
            charge_id=ligne["charge_id"],
            charge_label=ligne["charge_label"],
            seat_id=ligne["transfer_seat_id"],
            seat_name=ligne["seat_name"],
        )
        if genre
        else None,
        status="validated" if ligne["state"] == "validated" else "to_sort",
        estimated=ligne["estimated"],
        chosen=ligne["label_chosen"],
        question=ligne["household_question"],
        validated_at=ligne["validated_at"],
        validated_by=PersonneNommee(first_name=ligne["validator_name"], is_me=ligne["validated_by_me"])
        if ligne["validated_by"]
        else None,
        scope=ligne["scope"],
        owner=PersonneNommee(first_name=ligne["owner_name"], is_me=ligne["owner_is_me"])
        if ligne["owner_person_id"]
        else None,
        transfer_answers=[
            ReponseDeVirement(
                person=PersonneNommee(first_name=reponse["first_name"], is_me=reponse["is_me"]),
                seat_id=reponse["seat_id"],
                answered_at=reponse["answered_at"],
            )
            for reponse in ligne["transfer_answers"]
        ],
    )


async def _lit_une_operation(curseur: Curseur, operation_id: UUID) -> Operation:
    await curseur.execute(LIT_UNE_OPERATION, (operation_id,))
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # la base vient de la trouver, sous le verrou du foyer
    return operation_de_la_ligne(ligne)


def perimetre_demande(
    scope: Annotated[
        Literal["household", "personal"] | None,
        Query(description="`household` : le joint ; `personal` : un perso. Sans : le joint et ton perso."),
    ] = None,
    owner: Annotated[
        Literal["me", "partner"] | None,
        Query(description="Avec `scope=personal` : ton perso (`me`, par défaut) ou celui de l'autre."),
    ] = None,
) -> LiteralString:
    if owner is not None and scope != "personal":
        erreur = {
            "type": "value_error",
            "loc": ("query", "owner"),
            "msg": "",
            "ctx": {"error": ValeurRefusee(OWNER_SANS_PERSO)},
        }
        raise RequestValidationError([erreur])
    return PERIMETRES[scope, owner]


def _etiquette_permise(choix: dict[str, Any]) -> EtiquettePossible:
    a_charge, virement = choix["kind"] in GENRES_A_CHARGE, choix["kind"] == "transfer"
    return EtiquettePossible(
        kind=choix["kind"],
        charge_id=choix["ref"] if a_charge else None,
        charge_label=choix["name"] if a_charge else None,
        seat_id=choix["ref"] if virement else None,
        seat_name=choix["name"] if virement else None,
    )


@router.get(
    "/operations",
    operation_id="list_budget_operations",
    summary="Les opérations du joint et des perso",
    description=(
        "La plus récente d'abord (jour, puis identifiant). `status=to_sort` : à ranger (proposées ou « À toi "
        "de dire ») ; `validated` : rangées ; `all` (par défaut) : les deux. `month` : le mois où elles "
        "comptent ; `charge_id` : celles d'un poste ou d'une charge fixe. Sans `scope`, le joint et ton "
        "perso ; `scope=personal&owner=partner` : le perso de l'autre, en lecture seule. L'historique n'y "
        "est jamais, ni un débit du perso qui attend, trois jours au plus, le crédit de son virement vers le "
        "joint."
    ),
    response_model=Page[Operation],
    responses=reponses_erreur(400, 403, 422),
)
async def liste_les_operations(
    personne: PersonneDuBudget,
    page: Annotated[Parametres, Depends(parametres_de_page)],
    perimetre: Annotated[LiteralString, Depends(perimetre_demande)],
    status: Literal["to_sort", "validated", "all"] = "all",
    month: Annotated[str | None, Query(pattern=MOIS, description="Un mois civil, `YYYY-MM`.")] = None,
    charge_id: Annotated[UUID | None, Query(description="Un poste ou une charge fixe du foyer.")] = None,
) -> Page[Operation]:
    mois = date(int(month[:4]), int(month[5:]), 1) if month else None
    apres, parametres = clause_apres(TRI_DES_OPERATIONS, lire_curseur(TRI_DES_OPERATIONS, page.cursor))
    requete = sql.SQL(
        "select * from ({lecture}) as operations"
        " where state = any(%s) and not waiting_credit and (%s::date is null or counted_month = %s::date)"
        " and (%s::uuid is null or charge_id = %s::uuid) and {perimetre} and {apres}"
        " order by {ordre} limit %s"
    ).format(
        lecture=sql.SQL(LIT_LES_OPERATIONS),
        perimetre=sql.SQL(perimetre),
        apres=apres,
        ordre=ordre(TRI_DES_OPERATIONS),
    )
    await personne.curseur.execute(
        requete, (ETATS[status], mois, mois, charge_id, charge_id, *parametres, page.limit + 1)
    )
    lignes = await personne.curseur.fetchall()
    positions = {ligne["id"]: Position(ligne["op_date"], ligne["id"]) for ligne in lignes}
    return construit_page(
        [operation_de_la_ligne(ligne) for ligne in lignes],
        page.limit,
        TRI_DES_OPERATIONS,
        lambda operation: positions[operation.id],
    )


@router.get(
    "/label-choices",
    operation_id="list_budget_label_choices",
    summary="Les étiquettes possibles d'une opération",
    description=(
        "La liste fermée, dans l'ordre de l'écran et selon le sens. Le joint : un débit se range sur un "
        "poste, une charge fixe, le remboursement d'une avance ou la reprise d'une part du reste (au montant "
        "exact d'une part pas encore reprise) ; un crédit, sur le virement d'une place ; les deux, « Pas "
        "pour le foyer » ou « Autre ». Ton perso : un débit sur un poste ou une charge fixe « à moi », ou "
        "« Virement vers le joint » ; les deux, « Pas prévu » ou « Autre ». `404 operation_introuvable` hors "
        "du foyer ; `403 compte_d_un_autre` pour le perso de l'autre."
    ),
    response_model=ChoixDEtiquettes,
    responses=reponses_erreur(403, 404, 422),
)
async def liste_les_choix(
    personne: PersonneDuBudget, operation_id: Annotated[UUID, Query(description="L'opération à ranger.")]
) -> ChoixDEtiquettes:
    resultat = await _appelle(personne, CHOIX, (operation_id,))
    if resultat["status"] != "ok":
        raise _refus(resultat)
    return ChoixDEtiquettes(choices=[_etiquette_permise(choix) for choix in resultat["choices"]])


@router.patch(
    "/operations/{id}",
    operation_id="update_budget_operation",
    summary="Poser l'étiquette d'une opération, ou trancher « Payée deux fois ? »",
    description=(
        "`{label, remember_rule}` : accepter ou corriger une proposition, répondre à « À toi de dire », "
        "recorriger une opération validée tant que le point de son mois ne l'est pas (`409 mois_valide`) ; "
        "pour un perso, dans le mois courant seulement (`409 mois_clos`), et par son titulaire seul "
        "(`403 compte_d_un_autre`) ; un perso « pour le foyer » rangé autrement annule l'avance qu'il avait "
        "notée (`409 mois_valide` si le point de son mois est validé). L'étiquette doit être dans la liste "
        "de l'opération (`422 etiquette_hors_liste`) ; un crédit à départager ne se range pas chez une "
        "place (`409 virement_a_departager` : chacun répond). `remember_rule` retient le libellé (pour un "
        "perso, une règle à toi) : la règle est rendue (`409 trop_de_regles` au-delà de 500, rien n'est "
        "alors rangé). `{double_payment}` (`question: double_payment`) : l'opération se range sur la charge "
        "avancée ; `mistaken` annule aussi l'avance (`409 mois_valide` si son point est validé). La "
        "personne qui a payé ou celle qui a dit l'avance répond (`403 reserve_au_payeur`) ; "
        "`409 sans_double_paiement` si la question est tombée. "
        '`If-Match: "v<version>"` ; version périmée : `412` avec l\'opération à jour.'
    ),
    response_model=EtiquettePosee,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La nouvelle version.", "schema": {"type": "string"}}}},
        412: {"model": ProblemeOperationPerimee, "description": "L'opération a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 422, 428),
    },
)
async def etiquette_une_operation(
    id: UUID,
    corps: ChangementDEtiquette | ReponseAuDoublePaiement,
    request: Request,
    response: Response,
    personne: PersonneDuBudget,
) -> EtiquettePosee:
    version = exige_une_version(request)
    if isinstance(corps, ReponseAuDoublePaiement):
        resultat = await _appelle(personne, TRANCHE, (id, corps.double_payment, version))
    else:
        etiquette = corps.label
        await personne.curseur.execute(PERIMETRE_DE_L_OPERATION, (id,))
        lue = await personne.curseur.fetchone()
        range_ = CORRIGE_PERSO if lue and lue["scope"] == "personal" else ETIQUETTE
        resultat = await _appelle(
            personne, range_, (id, etiquette.kind, etiquette.ref, corps.remember_rule, version)
        )
    if resultat["status"] == "version_perimee":
        courante = await _lit_une_operation(personne.curseur, id)
        raise Probleme(
            412,
            "precondition_echouee",
            "Cette opération a changé depuis que tu l'as lue : relis-la avant de réessayer.",
            headers={"ETag": etag_de_version(courante.version)},
            extensions={"current": courante.model_dump(mode="json")},
        )
    if resultat["status"] != "ok":
        raise _refus(resultat)
    operation = await _lit_une_operation(personne.curseur, id)
    regle = resultat["retained_rule"]
    response.headers["ETag"] = etag_de_version(operation.version)
    return EtiquettePosee(
        operation=operation,
        retained_rule=await lit_une_regle(personne.curseur, regle) if regle else None,
    )


@router.post(
    "/operations/{id}/transfer-attributions",
    operation_id="attribute_budget_transfer",
    summary="Répondre à « C'est le tien ? »",
    description=(
        "Deux virements attendus du même montant, un crédit que ni le libellé ni une annonce ne départage : "
        "chacun dit si c'est le sien (`seat_id` de sa place) ou non (`seat_id: null`), et peut changer sa "
        "réponse ; personne ne répond pour l'autre (`422 reponse_pour_soi`). Le crédit s'attribue sur un "
        "seul « le mien » ; sans réponse, l'annonce d'une place (« C'est fait ») vaut « le mien ». "
        "`409 question_close` : personne ne demande à qui est ce crédit ; `404 place_introuvable` : une "
        "place hors du foyer."
    ),
    response_model=VirementAttribue,
    status_code=200,
    responses=reponses_erreur(400, 403, 404, 409, 422),
)
async def attribue_un_virement(
    id: UUID, corps: AttributionDeVirement, personne: PersonneDuBudget
) -> VirementAttribue:
    resultat = await _appelle(personne, ATTRIBUE, (id, corps.seat_id))
    if resultat["status"] != "ok":
        raise _refus(resultat)
    return VirementAttribue(
        outcome=resultat["outcome"], operation=await _lit_une_operation(personne.curseur, id)
    )


@router.post(
    "/operation-validations",
    operation_id="validate_budget_operations",
    summary="Valider des opérations rangées",
    description=(
        "« Tout valider » ou une seule ligne : les lignes montrées, avec la version lue (500 au plus). Un "
        "résultat par ligne, dans l'ordre : `validated` ; `already_validated` (l'autre l'a déjà fait) ; "
        "`stale_version` (elle a changé : rien n'est fait) ; `needs_label` (« À toi de dire ») ; "
        "`not_found` ; `forbidden` (le perso de l'autre : rien n'est fait)."
    ),
    response_model=OperationsValidees,
    status_code=200,
    responses=reponses_erreur(400, 403, 409, 422),
)
async def valide_des_operations(corps: OperationsAValider, personne: PersonneDuBudget) -> OperationsValidees:
    lues = Jsonb([{"id": str(ligne.id), "version": ligne.version} for ligne in corps.operations])
    resultat = await _appelle(personne, VALIDE, (lues,))
    if resultat["status"] != "ok":
        raise _refus(resultat)
    return OperationsValidees(
        results=[
            ResultatDUneLigne(
                id=ligne["id"],
                result=RESULTATS_DE_LA_BASE.get(ligne["result"], ligne["result"]),
                version=ligne["version"],
            )
            for ligne in resultat["results"]
        ]
    )
