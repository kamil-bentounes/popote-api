"""0.4ter F3b : une personne partie, encore connectée, n'atteint plus rien du foyer quitté (C4, S3).

Ses lignes gardent son identifiant (charges, parts, versements, saisies) : une politique qui teste
`auth.uid()` sans `current_household()` lui rouvrirait l'ancien foyer. Deux preuves, sur tout `public` :
- dynamique : après son départ, chaque table sous RLS lui rend ce qu'elle rend à un compte qui n'a jamais eu
  de foyer ; elle n'y efface, n'y modifie, n'y insère rien (une ligne témoin du foyer, réécrite à son nom) ;
- statique : toute politique d'écriture passe par `current_household()` (dans son expression ou dans le corps
  des fonctions qu'elle appelle), sauf les exceptions écrites avec leur raison.
Le plan prévoyait ce balayage en Vitest ; il est ici parce qu'il lit le catalogue et réécrit des lignes en
administrateur, ce que fait déjà ce harnais (comme `test_export_de_la_personne`). Le client Supabase est
couvert par `tests/db/sans-foyer.test.ts`. Données inventées.
"""

import re
from collections.abc import Iterator
from uuid import UUID, uuid4

import psycopg
import psycopg.errors
import pytest
from _fabrique import Fabrique
from _suppression import en_tant_que, seme_foyer
from psycopg import sql
from psycopg.types.json import Jsonb
from test_export_de_la_personne import MARQUES_A, MARQUES_B, seme_les_donnees_de

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]
Lecture = tuple[int, str] | str

# Les politiques d'écriture qui ne passent pas par `current_household()`, et pourquoi une personne sans foyer
# n'y écrit rien de son ancien foyer.
SANS_FOYER_PAR_CONSTRUCTION = {
    "idempotency_key_insert": "la clé d'idempotence est celle du compte, pas du foyer (C6)",
    "idempotency_key_delete": "idem ; ses clés sont effacées au départ",
    **{
        f"{table}_{commande}": "lignes du profil, parties avec lui (en cascade) ; l'insertion bute sur la clé"
        for table in ("nutrition_target", "rappel_reglage")
        for commande in ("insert", "update", "delete")
    },
    "revenu_delete": "lignes du profil, parties avec lui (clé en cascade)",
}
# Les tables où une ligne témoin ne peut pas être réécrite : elles restent couvertes par la lecture, la
# suppression, la modification et le test statique.
SANS_TEMOIN = {
    "idempotency_key": "la seule table où elle écrit encore, voulu (C6)",
}
# Le balayage n'est pas vide : ces tables portent des lignes à son nom ou au catalogue partagé.
DOIVENT_AVOIR_UN_TEMOIN = {
    "charge",
    "charge_participant",
    "compte",
    "depense",
    "depense_part",
    "versement_epargne",
    "saisie",
    "meal_slot",
    "recipe",
    "recipe_ingredient",
    "recipe_step",
    "recipe_nutrition",
    "recipe_step_dependency",
    "recipe_step_ingredient",
}
# Les recettes n'ont pas de clé étrangère vers le foyer : leur témoin est la recette du foyer quitté, et pour
# leurs lignes celle du catalogue que pose le test. Une recette prise ailleurs dans la base peut porter une
# photo, que `tg_recipe_photo` refuse (23514) avant que la RLS ne dise non.
ETAPES_DU_CATALOGUE = "select id from public.recipe_step where recipe_id = %(catalogue)s"
RECETTES_SANS_CLE_VERS_LE_FOYER = {
    "recipe": "owner_household_id = %(foyer)s",
    "recipe_ingredient": "recipe_id = %(catalogue)s",
    "recipe_nutrition": "recipe_id = %(catalogue)s",
    "recipe_step": "recipe_id = %(catalogue)s",
    "recipe_step_dependency": f"before_id in ({ETAPES_DU_CATALOGUE})",
    "recipe_step_ingredient": f"step_id in ({ETAPES_DU_CATALOGUE})",
}
# Les tables de la personne, pas du foyer : elles la suivent quand elle part, et elle n'y lit que ses lignes.
A_LA_PERSONNE = {
    "bug_report": "ses signalements, que l'autre membre n'a jamais lus (0299)",
    "bug_report_message": "les mots de ses signalements (0299)",
}
REFUS_D_ECRITURE = (psycopg.errors.InsufficientPrivilege, psycopg.errors.ForeignKeyViolation)


@pytest.fixture
def catalogue(fabrique: Fabrique) -> Iterator[UUID]:
    """Une recette du catalogue partagé (sans foyer propriétaire), ses étapes liées, un ingrédient lié à la
    première, sa nutrition. Le catalogue ne part pas avec un foyer : elle est effacée à la main."""
    admin = fabrique.admin
    recette = uuid4()
    admin.execute(
        "insert into public.recipe (id, owner_household_id, origin, visibility, title)"
        " values (%s, null, 'importee', 'publique', %s)",
        (recette, f"catalogue-{recette.hex[:8]}"),
    )
    etapes = [
        admin.execute(
            "insert into public.recipe_step (recipe_id, ordinal, text) values (%s, %s, %s) returning id",
            (recette, rang, f"Étape {rang}"),
        ).fetchone()
        for rang in (1, 2)
    ]
    assert etapes[0] is not None and etapes[1] is not None
    admin.execute(
        "insert into public.recipe_step_dependency (before_id, after_id) values (%s, %s)",
        (etapes[0][0], etapes[1][0]),
    )
    ingredient = admin.execute(
        "insert into public.recipe_ingredient (recipe_id, ordinal, raw_text) values (%s, 1, '200 g de riz')"
        " returning id",
        (recette,),
    ).fetchone()
    assert ingredient is not None
    admin.execute(
        "insert into public.recipe_step_ingredient (step_id, ingredient_id) values (%s, %s)",
        (etapes[0][0], ingredient[0]),
    )
    admin.execute(
        "insert into public.recipe_nutrition"
        " (recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g, coverage)"
        " values (%s, 200, 700, 14, 2, 150, 2, 1)",
        (recette,),
    )
    yield recette
    admin.execute("delete from public.recipe where id = %s", (recette,))


def tables_sous_rls(admin: psycopg.Connection[Ligne]) -> list[str]:
    return [
        str(nom)
        for (nom,) in admin.execute(
            "select relname from pg_class where relnamespace = 'public'::regnamespace"
            " and relkind in ('r', 'p') and relrowsecurity order by relname"
        ).fetchall()
    ]


def ce_que_lisent(
    admin: psycopg.Connection[Ligne], personnes: list[UUID], tables: list[str]
) -> list[dict[str, Lecture]]:
    """Par personne et par table : le nombre de lignes visibles et leur empreinte, ou le code du refus.

    Toutes lisent dans le même instantané : les tables communes (le catalogue), que d'autres tests écrivent
    en même temps, sont lues au même instant pour chacune.
    """
    lectures: list[dict[str, Lecture]] = []
    with admin.transaction(force_rollback=True):
        admin.execute("set transaction isolation level repeatable read")
        for personne in personnes:
            en_tant_que(admin, personne)
            lu: dict[str, Lecture] = {}
            for table in tables:
                try:
                    with admin.transaction():
                        ligne = admin.execute(
                            sql.SQL(
                                "select count(*), coalesce(md5(string_agg(h, '' order by h)), '')"
                                " from (select md5(t::text) as h from public.{} t) q"
                            ).format(sql.Identifier(table))
                        ).fetchone()
                except psycopg.errors.InsufficientPrivilege:
                    lu[table] = "42501"
                    continue
                assert ligne is not None
                lu[table] = (int(str(ligne[0])), str(ligne[1]))
            lectures.append(lu)
    return lectures


def colonnes_vers(admin: psycopg.Connection[Ligne], table: str, cibles: tuple[str, ...]) -> list[str]:
    """Les colonnes de `table` qui portent une clé étrangère (d'une colonne) vers l'une des `cibles`."""
    return [
        str(colonne)
        for (colonne,) in admin.execute(
            "select a.attname from pg_constraint c"
            " join pg_attribute a on a.attrelid = c.conrelid and a.attnum = c.conkey[1]"
            " where c.contype = 'f' and c.conrelid = ('public.' || quote_ident(%s))::regclass"
            " and cardinality(c.conkey) = 1 and c.confrelid::regclass::text = any(%s)",
            (table, list(cibles)),
        ).fetchall()
    ]


def colonnes_a_inserer(admin: psycopg.Connection[Ligne], table: str) -> list[str]:
    """Les colonnes qu'une insertion fournit : ni générées, ni identité, ni clé primaire à valeur par défaut
    (la ligne témoin en reçoit une neuve, pour ne pas buter sur l'unicité)."""
    return [
        str(colonne)
        for (colonne,) in admin.execute(
            "select a.attname from pg_attribute a"
            " left join pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum"
            " left join pg_index i on i.indrelid = a.attrelid and i.indisprimary and a.attnum = any(i.indkey)"
            " where a.attrelid = ('public.' || quote_ident(%s))::regclass"
            " and a.attnum > 0 and not a.attisdropped and a.attgenerated = '' and a.attidentity = ''"
            " and not (d.adbin is not null and i.indrelid is not null)"
            " order by a.attnum",
            (table,),
        ).fetchall()
    ]


def temoin(
    admin: psycopg.Connection[Ligne], table: str, foyer: UUID, catalogue: UUID, personne: UUID
) -> dict[str, object] | None:
    """Une ligne de l'ancien foyer (ou du catalogue), réécrite au nom de la personne partie."""
    vers_le_foyer = colonnes_vers(admin, table, ("household",))
    vers_la_personne = colonnes_vers(admin, table, ("user_profile", "auth.users"))
    if table in RECETTES_SANS_CLE_VERS_LE_FOYER:
        filtre: sql.Composable = sql.SQL(RECETTES_SANS_CLE_VERS_LE_FOYER[table])
    elif vers_le_foyer:
        filtre = sql.SQL(" or ").join(
            sql.SQL("{} = %(foyer)s").format(sql.Identifier(c)) for c in vers_le_foyer
        )
    else:
        filtre = sql.SQL("true")
    ligne = admin.execute(
        sql.SQL("select to_jsonb(t) from public.{} t where {} limit 1").format(sql.Identifier(table), filtre),
        {"foyer": foyer, "catalogue": catalogue},
    ).fetchone()
    if ligne is None:
        return None
    rangee = dict(ligne[0])  # type: ignore[call-overload]
    rangee.update(dict.fromkeys(vers_le_foyer, str(foyer)))
    rangee.update(dict.fromkeys(vers_la_personne, str(personne)))
    return rangee


def ecrit(
    admin: psycopg.Connection[Ligne], requete: sql.Composable, parametres: tuple[object, ...] = ()
) -> str:
    """Le nombre de lignes touchées, ou le code du refus ; dans un point de reprise, toujours annulé."""
    try:
        with admin.transaction(force_rollback=True):
            return str(admin.execute(requete, parametres).rowcount)
    except psycopg.Error as erreur:
        return str(erreur.sqlstate)


class TestUnePersonnePartieNAtteintPlusRien:
    @pytest.fixture
    def depart(self, fabrique: Fabrique, catalogue: UUID) -> tuple[UUID, UUID]:
        """Le foyer de deux semé en entier, puis A part. Rend (ancien foyer, A)."""
        graine = seme_foyer(fabrique, a_deux=True)
        assert graine.b is not None
        seme_les_donnees_de(fabrique, graine.foyer_id, graine.a, MARQUES_A, 1)
        seme_les_donnees_de(fabrique, graine.foyer_id, graine.b, MARQUES_B, 2)
        admin = fabrique.admin
        with admin.transaction():
            en_tant_que(admin, graine.a.id)
            ligne = admin.execute("select issue from public.quitte_le_foyer()").fetchone()
        assert ligne == ("ok",)
        # Ses saisies portaient sur une dépense à elle, partie avec elle : B en fait une dans un mois ouvert.
        admin.execute(
            "insert into public.charge (household_id, libelle, montant_cents, mode, periodicite, categorie,"
            " commun, debut) values (%s, 'Courses du foyer', 30000, 'au_fil', 'mensuel', 'autre', false,"
            " '2026-01-01')",
            (graine.foyer_id,),
        )
        admin.execute(
            "insert into public.charge_participant (charge_id, user_profile_id, household_id)"
            " select id, %s, household_id from public.charge where household_id = %s"
            " and libelle = 'Courses du foyer'",
            (graine.b.id, graine.foyer_id),
        )
        with admin.transaction():
            en_tant_que(admin, graine.b.id)
            admin.execute("select public.ouvre_le_mois('2026-11-01')")
        admin.execute(
            "insert into public.saisie (id, household_id, depense_id, fait_le, montant_cents, saisi_par)"
            " select gen_random_uuid(), d.household_id, d.id, '2026-11-06', 900, %s from public.depense d"
            " join public.charge c on c.id = d.charge_id"
            " where c.household_id = %s and c.libelle = 'Courses du foyer' and d.mois = '2026-11-01'",
            (graine.b.id, graine.foyer_id),
        )
        return graine.foyer_id, graine.a.id

    def test_elle_lit_ce_que_lit_un_compte_sans_foyer(
        self, fabrique: Fabrique, depart: tuple[UUID, UUID]
    ) -> None:
        admin = fabrique.admin
        _, partie = depart
        tables = [table for table in tables_sous_rls(admin) if table not in A_LA_PERSONNE]
        lu_par_la_partie, lu_sans_foyer = ce_que_lisent(admin, [partie, fabrique.compte()], tables)
        assert lu_par_la_partie == lu_sans_foyer
        with admin.transaction(force_rollback=True):
            en_tant_que(admin, partie)
            for table in A_LA_PERSONNE:
                ligne = admin.execute(
                    sql.SQL("select count(*) filter (where person_id = %s), count(*) from public.{}").format(
                        sql.Identifier(table)
                    ),
                    (partie,),
                ).fetchone()
                assert ligne is not None
                siennes, visibles = ligne
                assert siennes == visibles >= 1, table

    def test_elle_n_efface_ni_ne_modifie_rien(self, fabrique: Fabrique, depart: tuple[UUID, UUID]) -> None:
        admin = fabrique.admin
        _, partie = depart
        ecarts: dict[str, tuple[str, str]] = {}
        with admin.transaction(force_rollback=True):
            en_tant_que(admin, partie)
            for table in tables_sous_rls(admin):
                cible = sql.Identifier(table)
                premiere = sql.Identifier(colonnes_a_inserer(admin, table)[0])
                effacees = ecrit(admin, sql.SQL("delete from public.{}").format(cible))
                modifiees = ecrit(
                    admin, sql.SQL("update public.{} set {} = {}").format(cible, premiere, premiere)
                )
                if not {effacees, modifiees} <= {"0", "42501"}:
                    ecarts[table] = (effacees, modifiees)
        assert ecarts == {}

    def test_elle_n_insere_rien_dans_son_ancien_foyer(
        self, fabrique: Fabrique, catalogue: UUID, depart: tuple[UUID, UUID]
    ) -> None:
        admin = fabrique.admin
        foyer, partie = depart
        temoins = {
            table: rangee
            for table in tables_sous_rls(admin)
            if table not in SANS_TEMOIN
            and (rangee := temoin(admin, table, foyer, catalogue, partie)) is not None
        }
        assert DOIVENT_AVOIR_UN_TEMOIN <= temoins.keys()
        ecarts: dict[str, str] = {}
        with admin.transaction(force_rollback=True):
            en_tant_que(admin, partie)
            for table, rangee in temoins.items():
                colonnes = [c for c in colonnes_a_inserer(admin, table) if c in rangee]
                liste = sql.SQL(", ").join(map(sql.Identifier, colonnes))
                issue = ecrit(
                    admin,
                    sql.SQL(
                        "insert into public.{} ({}) select {} from jsonb_populate_record(null::public.{}, %s)"
                    ).format(sql.Identifier(table), liste, liste, sql.Identifier(table)),
                    (Jsonb(rangee),),
                )
                if issue not in {"42501", "23503"}:
                    ecarts[table] = issue
        assert ecarts == {}


def appels(expression: str) -> set[str]:
    return set(re.findall(r"\b([a-z_][a-z0-9_]*)\s*\(", expression))


def test_toute_politique_d_ecriture_passe_par_le_foyer(fabrique: Fabrique) -> None:
    admin = fabrique.admin
    corps = {
        str(nom): str(source)
        for nom, source in admin.execute(
            "select proname, prosrc from pg_proc where pronamespace = 'public'::regnamespace"
        ).fetchall()
    }

    def passe_par_le_foyer(texte: str, vues: set[str]) -> bool:
        if "current_household" in texte:
            return True
        appelees = (appels(texte) & corps.keys()) - vues
        return any(passe_par_le_foyer(corps[nom], vues | appelees) for nom in appelees)

    politiques = admin.execute(
        "select policyname, coalesce(qual, '') || ' ' || coalesce(with_check, '') from pg_policies"
        " where schemaname = 'public' and cmd <> 'SELECT'"
        " and roles && array['authenticated', 'anon', 'public']::name[]"
    ).fetchall()
    assert len(politiques) > 100
    sans_le_foyer = {str(nom) for nom, texte in politiques if not passe_par_le_foyer(str(texte), set())}
    assert sans_le_foyer == SANS_FOYER_PAR_CONSTRUCTION.keys()
