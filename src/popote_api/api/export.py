"""`/api/v1/me/export` : télécharger ses données, le droit d'accès complet (0.4ter F10a, amendement E-A1).

L'index compte chaque section ; une section se lit par pages complètes et indépendantes, chacune par une
fonction SQL cadrée sur `auth.uid()` (migrations 0253 et 0295) : la route ne passe jamais l'identifiant de la
personne. Les sections personnelles, puis `reglages` et celles de l'assistant, puis une section
`foyer.<table>` par table rangée au foyer dans le registre (G20b) : tout ce que la personne lit du foyer dans
l'appli, sous sa RLS.
Le curseur porte la clé de la dernière ligne lue (`TriCompose`) : une page en erreur se redemande avec le même
curseur, et une ligne écrite entre deux pages ne décale pas les suivantes. Il n'est pas signé : il ne déplace
la lecture que parmi les lignes de la personne ou de son foyer (`docs/securite.md` § 4.36 et § 4.61).

Aucune page ne se lit sans une preuve de moins de 5 minutes (E-A1) : le front la refait et reprend au même
curseur. Une lecture n'écrit aucun événement (spec § 3.6). Ouvert sans foyer : une personne partie y lit la
copie de ses données faite à son départ.

Les fils de l'assistant (I11b) sont la seule section que la base ne rend pas entière : leurs messages et leur
résumé vivent dans les points de contrôle, que l'API lit et ajoute à chaque fil (`ia/export.py`).
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Annotated, Any, Final, LiteralString

from fastapi import APIRouter, Path, Query, Request, Response

from popote_api.domain.export_registry import HOUSEHOLD_TABLES
from popote_api.errors import Probleme, reponses_erreur
from popote_api.formats import jour_a_paris
from popote_api.ia.export import thread_item
from popote_api.ia.memoire import Memory
from popote_api.infra.db import Curseur
from popote_api.pagination import (
    TriCompose,
    TypeCle,
    curseur_invalide,
    encode_curseur_compose,
    lire_curseur_compose,
)
from popote_api.schemas.export import IndexDExport, PageDExport, SectionDExport
from popote_api.security.reauth import EXIGE_UNE_REAUTHENTIFICATION
from popote_api.security.session import PersonneDeLaSession

router = APIRouter(prefix="/me/export", tags=["export"], dependencies=[EXIGE_UNE_REAUTHENTIFICATION])

LIMITE_MAX: Final = 500
VERSION_DU_FORMAT: Final = 1


@dataclass(frozen=True, slots=True)
class Section:
    """Comment lire une section : sa requête et, si elle se pagine, son tri et les colonnes de sa clé.

    La requête d'une section paginée prend ses `parametres`, la clé de la dernière ligne lue puis la taille de
    page. Une section du foyer n'existe pas pour une personne sans foyer. `complete` fait l'élément d'une
    ligne quand la base ne le rend pas entier, ou rend `None` pour une ligne effacée entre-temps.
    """

    requete: LiteralString
    tri: TriCompose | None = None
    colonnes_de_la_cle: tuple[str, ...] = ()
    parametres: tuple[str, ...] = ()
    du_foyer: bool = False
    complete: Callable[[Memory, Curseur, dict[str, Any]], Awaitable[dict[str, Any] | None]] | None = None


def _paginee(nom: str, requete: LiteralString, **cle: TypeCle) -> Section:
    """Une section paginée sur `cle` : ses colonnes, dans l'ordre, et le type de chacune."""
    return Section(requete, TriCompose(nom=f"export.{nom}", types=tuple(cle.values())), tuple(cle))


def _du_foyer(table: str) -> Section:
    """Une table du foyer, paginée sur l'empreinte de sa clé primaire (migration 0295)."""
    return Section(
        "select cle, item from public.mon_export_table(%s, %s, %s)",
        TriCompose(nom=f"export.foyer.{table}", types=("texte",)),
        ("cle",),
        parametres=(table,),
        du_foyer=True,
    )


PREFIXE_DU_FOYER: Final = "foyer."


# L'ordre de l'index et du fichier assemblé par le front.
SECTIONS: Final = {
    "donnees": _paginee(
        "donnees",
        "select source, cle, item from public.mon_export_donnees(%s, %s, %s)",
        source="texte",
        cle="texte",
    ),
    "sortie": Section("select item from public.mon_export_sortie()"),
    "sessions": _paginee(
        "sessions",
        "select created_at, id, item from public.mon_export_sessions(%s, %s, %s)",
        created_at="instant",
        id="uuid",
    ),
    "evenements": _paginee(
        "evenements", "select id, item from public.mon_export_evenements(%s, %s)", id="entier"
    ),
    "cles": _paginee(
        "cles",
        "select created_at, id, item from public.mon_export_cles(%s, %s, %s)",
        created_at="instant",
        id="uuid",
    ),
    "mails": _paginee(
        "mails",
        "select created_at, id, item from public.mon_export_mails(%s, %s, %s)",
        created_at="instant",
        id="uuid",
    ),
    "compte": Section("select item from public.mon_export_compte()"),
    "reglages": Section("select item from public.mon_export_reglages()"),
    "assistant_fils": replace(
        _paginee(
            "assistant_fils",
            "select cree_le, id, point, generation, item from public.mon_export_assistant_fils(%s, %s, %s)",
            cree_le="instant",
            id="uuid",
        ),
        complete=thread_item,
    ),
    "assistant_faits": _paginee(
        "assistant_faits",
        "select cree_le, id, item from public.mon_export_assistant_faits(%s, %s, %s)",
        cree_le="instant",
        id="uuid",
    ),
    "assistant_usage": _paginee(
        "assistant_usage",
        "select cree_le, id, item from public.mon_export_assistant_usage(%s, %s, %s)",
        cree_le="instant",
        id="uuid",
    ),
    "assistant_retours": _paginee(
        "assistant_retours",
        "select cree_le, id, item from public.mon_export_assistant_retours(%s, %s, %s)",
        cree_le="instant",
        id="uuid",
    ),
    "assistant_phrases": _paginee(
        "assistant_phrases",
        "select sortie_le, tour_id, item from public.mon_export_assistant_phrases(%s, %s, %s)",
        sortie_le="instant",
        tour_id="uuid",
    ),
    **{f"{PREFIXE_DU_FOYER}{table}": _du_foyer(table) for table in HOUSEHOLD_TABLES},
}
PERSONNELLES: Final = [nom for nom, section in SECTIONS.items() if not section.du_foyer]
INDEX: Final[LiteralString] = (
    "select i.*, (select count(*) from public.mon_export_reglages()) as reglages, a.*"
    " from public.mon_export_index() i cross join public.mon_export_assistant_index() a"
)
INDEX_DU_FOYER: Final[LiteralString] = "select section, total from public.mon_export_index_du_foyer()"
A_UN_FOYER: Final[LiteralString] = "select public.current_household() is not null as a_un_foyer"


@router.get(
    "",
    operation_id="get_my_export_index",
    summary="L'index de mes données",
    description=(
        "Le droit d'accès complet : ce que la base garde de la personne, ni plus (rien de personnel à une "
        "autre personne) ni moins, puis une section `foyer.<table>` par table du foyer : ce que la personne "
        "en lit dans l'appli, l'autre membre compris (aucune sans foyer). L'index compte chaque "
        "section ; le client lit ensuite chacune, page après page, et assemble le fichier. Il n'y a pas "
        "d'instantané entre les pages : une ligne écrite pendant le téléchargement peut manquer ou figurer. "
        "Exige une preuve de moins de 5 minutes."
    ),
    response_model=IndexDExport,
    responses={
        200: {
            "headers": {
                "Content-Disposition": {
                    "description": (
                        '`attachment; filename="popote-mes-donnees-AAAA-MM-JJ.json"` (jour à Paris).'
                    ),
                    "schema": {"type": "string"},
                }
            }
        },
        **reponses_erreur(403),
    },
)
async def index_de_l_export(
    request: Request, response: Response, personne: PersonneDeLaSession
) -> IndexDExport:
    await personne.curseur.execute(INDEX)
    comptes = await personne.curseur.fetchone()
    assert comptes is not None  # noqa: S101  # un `select` de fonction qui rend une ligne
    await personne.curseur.execute(INDEX_DU_FOYER)
    du_foyer = {ligne["section"]: ligne["total"] for ligne in await personne.curseur.fetchall()}
    totaux = {nom: comptes[nom] for nom in PERSONNELLES}
    if du_foyer:
        totaux |= {f"{PREFIXE_DU_FOYER}{table}": du_foyer[table] for table in HOUSEHOLD_TABLES}
    exporte_le = request.app.state.horloge()
    response.headers["Content-Disposition"] = (
        f'attachment; filename="popote-mes-donnees-{jour_a_paris(exporte_le).isoformat()}.json"'
    )
    return IndexDExport(
        sections=[
            SectionDExport(name=nom, count=total, href=request.url_for("lit_une_section", section=nom).path)
            for nom, total in totaux.items()
        ],
        exported_at=exporte_le,
        format_version=VERSION_DU_FORMAT,
    )


@router.get(
    "/{section}",
    operation_id="get_my_export_section",
    summary="Une page d'une section de mes données",
    description=(
        "Une page complète, lue seule : en cas d'erreur, se redemande avec le même `cursor`, sans effet. "
        "`sortie`, `compte` et `reglages` tiennent en une page. Une section du foyer n'existe pas sans "
        "foyer. Un curseur altéré, ou d'une autre section, est un `400`."
    ),
    response_model=PageDExport,
    responses=reponses_erreur(400, 403, 404, 422),
)
async def lit_une_section(
    request: Request,
    personne: PersonneDeLaSession,
    section: Annotated[
        str,
        Path(
            description=(
                f"Une section de l'index : {', '.join(PERSONNELLES)}, "
                "ou `foyer.<table>` pour une table du foyer."
            )
        ),
    ],
    limit: Annotated[
        int, Query(ge=1, le=LIMITE_MAX, description="Éléments par page (500 par défaut et au plus).")
    ] = LIMITE_MAX,
    cursor: Annotated[str | None, Query(description="Curseur opaque rendu par la page précédente.")] = None,
) -> PageDExport:
    lecture = SECTIONS.get(section)
    if lecture is not None and lecture.du_foyer:
        await personne.curseur.execute(A_UN_FOYER)
        ligne = await personne.curseur.fetchone()
        if ligne is None or not ligne["a_un_foyer"]:
            lecture = None
    if lecture is None:
        raise Probleme(404, "section_introuvable", "Cette section de l'export n'existe pas.")
    if lecture.tri is None:
        if cursor is not None:
            raise curseur_invalide()
        await personne.curseur.execute(lecture.requete)
        return PageDExport(
            section=section,
            items=[ligne["item"] for ligne in await personne.curseur.fetchall()],
            next_cursor=None,
        )

    apres = lire_curseur_compose(lecture.tri, cursor) or (None,) * len(lecture.colonnes_de_la_cle)
    await personne.curseur.execute(lecture.requete, (*lecture.parametres, *apres, limit + 1))
    lignes = await personne.curseur.fetchall()
    suite = None
    if len(lignes) > limit:
        lignes = lignes[:limit]
        suite = encode_curseur_compose(lecture.tri, tuple(lignes[-1][c] for c in lecture.colonnes_de_la_cle))
    if lecture.complete is None:
        return PageDExport(section=section, items=[ligne["item"] for ligne in lignes], next_cursor=suite)
    memoire = Memory.of(request.app.state.base)
    elements = [await lecture.complete(memoire, personne.curseur, ligne) for ligne in lignes]
    return PageDExport(
        section=section, items=[element for element in elements if element is not None], next_cursor=suite
    )
