"""La recette d'une page lue par un lien : le bloc JSON-LD `Recipe`, à défaut le texte de la page.

Les cas de `worker/test/jsonld.test.ts` y sont tous repris, sur des pages écrites à la main ; les
cas propres à ce portage suivent (image vérifiée comme une adresse, texte de repli, entrées hostiles).
"""

import json
import time
from typing import Any

import pytest

from popote_api.domain.recipes import web_page
from popote_api.domain.recipes.web_page import (
    MAX_IMAGE_CANDIDATES,
    WebPage,
    WebRecipe,
    decode_entities,
    read_web_page,
)
from popote_api.infra.link_reading import CheckedAddress, Page, check_address

PAGE_URL = "https://www.cuisine-de-lea.example/recettes/poulet-42"

RECIPE: dict[str, Any] = {
    "@context": "https://schema.org",
    "@type": "Recipe",
    "name": "Poulet basquaise de Léa",
    "recipeYield": "4 personnes",
    "totalTime": "PT1H15M",
    "prepTime": "PT25M",
    "cookTime": "PT50M",
    "recipeIngredient": ["500 g de poulet", "2 poivrons", "1 oignon"],
    "recipeInstructions": [
        {"@type": "HowToStep", "text": "Émincez les oignons."},
        {"@type": "HowToStep", "text": "Faites revenir le poulet."},
    ],
    "publisher": {"@type": "Organization", "name": "La cuisine de Sam"},
}


def html(*blocks: object, head: str = "", body: str = "peu importe") -> str:
    scripts = "".join(f'<script type="application/ld+json">{json.dumps(block)}</script>' for block in blocks)
    return f"<!doctype html><html><head>{head}{scripts}</head><body>{body}</body></html>"


def read(text: str, url: str = PAGE_URL) -> WebPage:
    return read_web_page(Page(url, text))


def recipe(**changes: Any) -> WebRecipe:
    found = read(html({**RECIPE, **changes})).recipe
    assert found is not None
    return found


def steps(instructions: object) -> tuple[str, ...]:
    """Les étapes lues ; une recette sans étape n'est pas rendue, d'où le tuple vide."""
    found = read(html({**RECIPE, "recipeInstructions": instructions})).recipe
    return () if found is None else found.steps


def image(value: object, *, head: str = "") -> str | None:
    return read(html({**RECIPE, "image": value}, head=head)).image_url


# Les blocs de la page


def test_un_bloc_casse_n_empeche_pas_de_lire_les_autres() -> None:
    text = '<script type="application/ld+json">{ pas du json</script>' + html(RECIPE)
    assert read(text).recipe is not None


def test_une_page_sans_ld_json_n_a_pas_de_recette() -> None:
    assert read("<html><body>rien</body></html>").recipe is None


def test_un_bloc_qui_ecrit_nan_est_ecarte_comme_json_invalide() -> None:
    nan = html(RECIPE).replace('"recipeYield": "4 personnes"', '"recipeYield": NaN')
    assert read(nan).recipe is None


def test_un_script_d_un_autre_type_n_est_pas_lu() -> None:
    assert read(f'<script type="text/javascript">{json.dumps(RECIPE)}</script>').recipe is None


def test_le_type_du_script_se_lit_sans_casse_ni_parametre() -> None:
    text = f'<script type=" Application/LD+JSON; charset=utf-8">{json.dumps(RECIPE)}</script>'
    assert read(text).recipe is not None


def nested(inner: object, wrapper: str, depth: int) -> str:
    """Du JSON que `json.loads` lit encore, mais qu'un parcours récursif ferait déborder."""
    return f'{{"{wrapper}": [' * depth + json.dumps(inner) + "]}" * depth


def script(text: str) -> str:
    return f'<script type="application/ld+json">{text}</script>'


def recipe_with_raw(field: str, raw: str) -> str:
    """Le bloc de la recette dont un champ est écrit tel quel, hors de portée de `json.dumps`."""
    return json.dumps({**RECIPE, field: None}).replace(f'"{field}": null', f'"{field}": {raw}')


def test_un_bloc_tres_imbrique_ne_fait_pas_deborder_la_pile() -> None:
    too_deep = "[" * 100_000 + "]" * 100_000
    assert read(script(too_deep) + script(nested(RECIPE, "@graph", 1_000))).recipe is not None


# Trouver la recette dans le graphe


def test_la_recette_a_la_racine() -> None:
    assert recipe().title == "Poulet basquaise de Léa"


def test_la_recette_dans_un_graph() -> None:
    graph = {"@graph": [{"@type": "WebSite", "name": "Site"}, {"@type": "BreadcrumbList"}, RECIPE]}
    found = read(html(graph)).recipe
    assert found is not None and found.title == "Poulet basquaise de Léa"


def test_la_recette_quand_le_type_est_une_liste() -> None:
    assert read(html({**RECIPE, "@type": ["Recipe", "NewsArticle"]})).recipe is not None


def test_une_page_sans_recette() -> None:
    assert read(html({"@type": "Article", "headline": "Les dix meilleurs woks"})).recipe is None


def test_une_recette_sans_etape_n_est_pas_rendue() -> None:
    assert read(html({**RECIPE, "recipeInstructions": []})).recipe is None


def test_une_recette_sans_ingredient_n_est_pas_rendue() -> None:
    assert read(html({**RECIPE, "recipeIngredient": []})).recipe is None


def test_une_page_produit_dont_les_etapes_sont_l_etiquette_n_est_pas_une_recette() -> None:
    """Vérification du 18/12, tour 10 : HelloFresh publie ses produits « en extra » comme des recettes."""
    label = (
        "Ingrédients : pois chiches cuits 69 % (pois chiches, eau), sel.",
        "Conservation et préparation : Conservation entre 0 et 4 °C.",
        "Service consommateur / exploitant : Premium Foods Solutions, 47310.",
        "Pour votre santé, mangez au moins cinq fruits et légumes par jour.",
    )
    product = {
        **RECIPE,
        "name": "Houmous aux poivrons en extra  175 g",
        "recipeIngredient": ["1 pièce(s) Houmous de poivrons"],
        "recipeInstructions": [{"@type": "HowToStep", "text": text} for text in label],
    }

    assert read(html(product)).recipe is None


def test_une_recette_qui_dit_comment_la_conserver_reste_une_recette() -> None:
    keeping = "Conservation : trois jours au réfrigérateur, dans une boîte fermée."
    instructions = [*RECIPE["recipeInstructions"], {"@type": "HowToStep", "text": keeping}]

    assert recipe(recipeInstructions=instructions).steps[-1] == keeping


def test_la_premiere_recette_dans_l_ordre_du_document() -> None:
    page = {"@type": "WebPage", "mainEntity": RECIPE, "hasPart": {**RECIPE, "name": "La tarte de Sam"}}
    found = read(html(page)).recipe
    assert found is not None and found.title == "Poulet basquaise de Léa"


def test_la_premiere_recette_exploitable_l_emporte() -> None:
    empty = {**RECIPE, "name": "Vide", "recipeIngredient": []}
    second = {**RECIPE, "name": "La tarte de Sam"}
    found = read(html(empty, second)).recipe
    assert found is not None and found.title == "La tarte de Sam"


# Les durées ISO 8601


@pytest.mark.parametrize(
    ("written", "minutes"),
    [
        ("PT25M", 25),
        ("PT1H", 60),
        ("PT1H30M", 90),
        ("P0DT2H15M", 135),
        ("PT2H", 120),
        ("P1D", 1440),
        ("PT000000000045M", 45),
        ("PT12345678M", 12_345_678),
        (45, 45),
        (12.6, 13),
    ],
)
def test_une_duree_se_lit_en_minutes(written: object, minutes: int) -> None:
    assert recipe(totalTime=written).total_minutes == minutes


@pytest.mark.parametrize(
    "written", ["bientôt", None, "PT", True, -5, "PT123456789M", "PT" + "9" * 5_000 + "M"]
)
def test_ce_qui_n_est_pas_une_duree_n_en_donne_pas(written: object) -> None:
    assert recipe(totalTime=written).total_minutes is None


@pytest.mark.parametrize(
    ("field", "attribute"), [("totalTime", "total_minutes"), ("recipeYield", "servings")]
)
def test_un_nombre_infini_n_est_ni_une_duree_ni_un_nombre_de_parts(field: str, attribute: str) -> None:
    found = read(script(recipe_with_raw(field, "1e400"))).recipe
    assert found is not None and getattr(found, attribute) is None


def test_les_trois_durees_sont_lues() -> None:
    found = recipe()
    assert (found.total_minutes, found.preparation_minutes, found.cooking_minutes) == (75, 25, 50)


# Le nombre de parts


@pytest.mark.parametrize(
    ("written", "servings"),
    [
        ("4", 4),
        ("4 personnes", 4),
        ("Pour 6 personnes", 6),
        (6, 6),
        (["8", "8 parts"], 8),
        ("1 tarte pour 8 personnes", 8),
        ("2 plaques, 12 parts", 12),
        ("1 cake (10 portions)", 10),
        ("4 à 6 convives", 4),
        ("Recette pour 6", 6),
        ("1 kg", 1),
        (4.4, 4),
        ([None, "750 g", "pour 2"], 2),
    ],
)
def test_le_nombre_de_parts(written: object, servings: int) -> None:
    assert recipe(recipeYield=written).servings == servings


@pytest.mark.parametrize(
    "written",
    [
        "750 g",
        "environ 500 g",
        "à volonté",
        None,
        0,
        0.4,
        51,
        True,
        "1050 personnes, ou 6",
        "9" * 5_000 + " personnes",
    ],
)
def test_ce_qui_n_est_pas_un_nombre_de_parts(written: object) -> None:
    assert recipe(recipeYield=written).servings is None


def test_une_longue_suite_de_chiffres_se_lit_en_temps_lineaire() -> None:
    started = time.perf_counter()

    assert recipe(recipeYield="9" * 100_000).servings is None

    assert time.perf_counter() - started < 1


# Les étapes


def test_une_liste_de_howtostep() -> None:
    assert steps(RECIPE["recipeInstructions"]) == ("Émincez les oignons.", "Faites revenir le poulet.")


def test_les_howtosection_portent_leurs_etapes() -> None:
    sections = [
        {
            "@type": "HowToSection",
            "name": "La garniture",
            "itemListElement": [{"@type": "HowToStep", "text": "Émincez les oignons."}],
        },
        {
            "@type": "HowToSection",
            "name": "La cuisson",
            "itemListElement": [{"@type": "HowToStep", "text": "Enfournez 25 minutes."}],
        },
    ]
    assert steps(sections) == ("Émincez les oignons.", "Enfournez 25 minutes.")


@pytest.mark.parametrize("separator", ["\n", "\r\n", "\n\n"])
def test_une_chaine_unique_se_coupe_aux_retours_a_la_ligne(separator: str) -> None:
    assert steps(f"Émincez les oignons.{separator}Enfournez.") == ("Émincez les oignons.", "Enfournez.")


def test_une_chaine_unique_se_coupe_aux_etapes_numerotees() -> None:
    assert steps("Étape 1 : Émincez. Etape 2 - Enfournez 25 min.") == ("Émincez.", "Enfournez 25 min.")


def test_une_etape_citee_dans_un_mot_ne_coupe_pas() -> None:
    assert steps("Reprenez la sous-étape 2 puis servez.") == ("Reprenez la sous-étape 2 puis servez.",)


def test_une_chaine_unique_ne_se_coupe_pas_au_point() -> None:
    assert steps("Préchauffez le four à 180 °C. Enfournez 25 minutes.") == (
        "Préchauffez le four à 180 °C. Enfournez 25 minutes.",
    )


def test_une_etape_ecrite_en_html_rend_un_element_de_liste_par_etape_sans_balise() -> None:
    hellofresh = {
        "@type": "HowToStep",
        "text": "<ul>\n<li>Ciselez l’<strong>échalote</strong>.</li>\n"
        "<li>Faites-y revenir l’<strong>échalote </strong>3-5 min en remuant. </li>\n</ul>",
    }
    assert steps([hellofresh]) == ("Ciselez l’échalote.", "Faites-y revenir l’échalote 3-5 min en remuant.")


def test_les_balises_echappees_d_une_etape_s_otent_comme_les_autres() -> None:
    assert steps(["&lt;p&gt;Émincez.&lt;br/&gt;Enfournez à 180&deg;C.&lt;/p&gt;"]) == (
        "Émincez.",
        "Enfournez à 180°C.",
    )


def test_un_chevron_qui_n_ouvre_pas_de_balise_reste_dans_l_etape() -> None:
    assert steps(["Cuire < 5 min, puis servir."]) == ("Cuire < 5 min, puis servir.",)


def test_une_liste_de_chaines() -> None:
    assert steps(["Émincez.", "Enfournez."]) == ("Émincez.", "Enfournez.")


def test_un_morceau_de_deux_caracteres_n_est_pas_une_etape() -> None:
    assert steps(["ok", "Émincez."]) == ("Émincez.",)


def test_un_howtostep_sans_texte_prend_son_nom() -> None:
    assert steps([{"@type": "HowToStep", "name": "Servez chaud."}]) == ("Servez chaud.",)


def test_une_section_sans_liste_d_etapes_prend_son_nom() -> None:
    section = {"@type": "HowToSection", "name": "Servez chaud.", "itemListElement": None}
    assert steps([section]) == ("Servez chaud.",)


@pytest.mark.parametrize("instructions", [None, {}, 42])
def test_des_etapes_illisibles_ne_font_pas_planter(instructions: object) -> None:
    assert steps(instructions) == ()


def test_une_etape_tres_imbriquee_ne_fait_pas_deborder_la_pile() -> None:
    found = read(
        script(recipe_with_raw("recipeInstructions", nested("Émincez.", "itemListElement", 1_000)))
    ).recipe
    assert found is not None and found.steps == ("Émincez.",)


def test_un_texte_tres_imbrique_ne_fait_pas_deborder_la_pile() -> None:
    found = read(script(recipe_with_raw("name", "[" * 1_000 + '"Tarte"' + "]" * 1_000))).recipe
    assert found is not None and found.title == "Tarte"


def test_une_etape_est_decodee_une_seule_fois_quelle_que_soit_sa_forme() -> None:
    raw = "Mélanger &amp;amp;amp;amp; cuire"
    assert steps([raw]) == ("Mélanger &amp;amp; cuire",)
    assert steps([{"@type": "HowToStep", "text": raw}]) == steps([raw])
    assert steps({"@type": "HowToSection", "itemListElement": [{"text": raw}]}) == steps(raw)


# Les ingrédients


def test_les_entrees_vides_ne_sont_pas_des_ingredients() -> None:
    assert recipe(recipeIngredient=["500 g de poulet", "", "  ", "x"]).ingredients == ("500 g de poulet",)


def test_un_ingredient_seul() -> None:
    assert recipe(recipeIngredient="500 g de poulet").ingredients == ("500 g de poulet",)


def test_les_ingredients_a_l_ancienne() -> None:
    old = {k: v for k, v in RECIPE.items() if k != "recipeIngredient"}
    found = read(html({**old, "ingredients": ["2 œufs", "1 citron"]})).recipe
    assert found is not None and found.ingredients == ("2 œufs", "1 citron")


def test_un_texte_dans_un_objet_ou_une_liste() -> None:
    found = recipe(recipeIngredient=[{"name": "2 œufs"}, ["1 citron", "ignoré"], {"text": "du sel"}, 3])
    assert found.ingredients == ("2 œufs", "1 citron", "du sel")


# La source, le titre, la licence


@pytest.mark.parametrize(
    ("url", "source"),
    [
        ("https://www.cuisine-de-sam.example/r/42", "cuisine-de-sam.example"),
        ("https://cuisine.journal.example/r/1", "cuisine.journal.example"),
    ],
)
def test_la_source_est_le_domaine_jamais_l_editeur_declare(url: str, source: str) -> None:
    found = read(html({**RECIPE, "author": {"name": "Sam"}}), url).recipe
    assert found is not None and found.source_name == source


def test_la_recette_complete() -> None:
    found = read(html({**RECIPE, "license": "CC-BY 4.0"}), "https://lea.example/r/42").recipe
    assert found == WebRecipe(
        url="https://lea.example/r/42",
        title="Poulet basquaise de Léa",
        source_name="lea.example",
        servings=4,
        total_minutes=75,
        preparation_minutes=25,
        cooking_minutes=50,
        ingredients=("500 g de poulet", "2 poivrons", "1 oignon"),
        steps=("Émincez les oignons.", "Faites revenir le poulet."),
        license="CC-BY 4.0",
    )


@pytest.mark.parametrize(
    ("written", "license"),
    [
        (
            {"@id": "https://creativecommons.org/licenses/by/4.0/"},
            "https://creativecommons.org/licenses/by/4.0/",
        ),
        ({"name": "CC BY 4.0", "@id": "https://creativecommons.org/licenses/by/4.0/"}, "CC BY 4.0"),
    ],
)
def test_une_licence_ecrite_en_objet(written: object, license: str) -> None:
    assert recipe(license=written).license == license


def test_le_titre_et_la_licence_absents() -> None:
    found = recipe(name="  ", license=None)
    assert (found.title, found.license) == (None, None)


def test_le_titre_perd_ce_que_le_site_y_a_colle() -> None:
    assert recipe(name="Quiche lorraine maison : la meilleure recette").title == "Quiche lorraine maison"


def test_les_entites_sont_decodees_a_l_extraction() -> None:
    found = recipe(
        name="Fish &amp; chips",
        recipeIngredient=["200 g d&#039;huile", "1 kg de poisson"],
        recipeInstructions=["Faites chauffer l&#039;huile.", "Plongez le poisson."],
    )
    assert found.title == "Fish & chips"
    assert found.ingredients[0] == "200 g d'huile"
    assert found.steps[0] == "Faites chauffer l'huile."


# Les entités


@pytest.mark.parametrize(
    ("raw", "decoded"),
    [
        ("Fish &amp; chips", "Fish & chips"),
        ("&amp;amp;", "&"),
        ("&amp;amp;amp;", "&amp;"),
        ("d&#039;huile", "d'huile"),
        ("&#x2019;&#X2019;", "\u2019\u2019"),
        ("&EACUTE;t&eacute;", "été"),
        ("&zz;", "&zz;"),
        ("&#0;", "&#0;"),
        ("&#xD800;", "&#xD800;"),
        ("&#xDFFF;", "&#xDFFF;"),
        ("&#x110000;", "&#x110000;"),
        ("&#000000000233;&#x0000000000E9;", "éé"),
        ("&#" + "9" * 5_000 + ";", "&#" + "9" * 5_000 + ";"),
        ("&#\uff11\uff12;", "&#\uff11\uff12;"),
    ],
)
def test_decode_entities(raw: str, decoded: str) -> None:
    assert decode_entities(raw) == decoded


# La photo


@pytest.mark.parametrize(
    ("value", "url"),
    [
        ("https://img.lea.example/p.jpg", "https://img.lea.example/p.jpg"),
        (["https://a.example/1.jpg", "https://a.example/2.jpg"], "https://a.example/1.jpg"),
        (
            {"@type": "ImageObject", "url": "https://a.example/o.webp", "width": 1200},
            "https://a.example/o.webp",
        ),
        ({"@type": "ImageObject", "contentUrl": "https://a.example/c.webp"}, "https://a.example/c.webp"),
        ({"url": "", "contentUrl": "https://a.example/c.jpg"}, "https://a.example/c.jpg"),
        (
            {"url": "data:image/png;base64,AA", "contentUrl": "https://a.example/c.jpg"},
            "https://a.example/c.jpg",
        ),
        (
            {"url": "https://a.example/u.jpg", "contentUrl": "https://a.example/c.jpg"},
            "https://a.example/u.jpg",
        ),
        (
            [{"url": "https://a.example/1x1.jpg"}, {"url": "https://a.example/16x9.jpg"}],
            "https://a.example/1x1.jpg",
        ),
        ("/img/poulet.jpg", "https://www.cuisine-de-lea.example/img/poulet.jpg"),
        ("//cdn.lea.example/p.jpg", "https://cdn.lea.example/p.jpg"),
        ("http://a.example/p.jpg", "https://a.example/p.jpg"),
        ("https://a.example/i.jpg?w=400&amp;h=300", "https://a.example/i.jpg?w=400&h=300"),
        ({"@id": "https://a.example/photo.JPG?v=2"}, "https://a.example/photo.JPG?v=2"),
        ({"url": "  ", "@id": "https://a.example/p.jpg"}, "https://a.example/p.jpg"),
        (
            {"@type": "ImageObject", "@id": "https://a.example/p.jpg", "caption": "Tarte"},
            "https://a.example/p.jpg",
        ),
        ({"url": "https://a.example/i.jpg?w=1&amp;h=2"}, "https://a.example/i.jpg?w=1&h=2"),
        ("https://A.Example/p.jpg#haut", "https://a.example/p.jpg"),
        ("https://a.example/crème brûlée.jpg", "https://a.example/cr%C3%A8me%20br%C3%BBl%C3%A9e.jpg"),
    ],
)
def test_la_photo_de_la_recette(value: object, url: str) -> None:
    assert image(value) == url


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        "   ",
        "data:image/png;base64,AAAA",
        "javascript:alert(1)",
        {"@id": "https://www.cuisine-de-lea.example/#primaryimage"},
        [[[["https://a.example/trop-profond.jpg"]]]],
        "https://a.example/" + "p" * 2048 + ".jpg",
        "https://a.example?" + "q" * (2048 - len("https://a.example?")),
    ],
)
def test_pas_de_photo(value: object) -> None:
    assert image(value) is None


@pytest.mark.parametrize(
    "value",
    [
        "https://127.0.0.1/p.jpg",
        "https://169.254.169.254/latest/meta-data/x.jpg",
        "https://localhost/p.jpg",
        "https://photos.internal/p.jpg",
        "https://a.example:8443/p.jpg",
        "https://sam@a.example/p.jpg",
        "https://a.example/p&#10;.jpg",
        "https://[::1]/p.jpg",
    ],
)
def test_une_photo_vers_une_adresse_que_le_lien_refuserait_n_est_pas_gardee(value: str) -> None:
    assert image(value) is None


def test_la_premiere_photo_utilisable_l_emporte() -> None:
    assert image(["https://127.0.0.1/p.jpg", "https://a.example/p.jpg"]) == "https://a.example/p.jpg"


def test_la_photo_suit_un_renvoi_dans_le_graphe() -> None:
    graph = {
        "@graph": [
            {
                "@type": "ImageObject",
                "@id": "https://www.lea.example/#img",
                "url": "https://www.lea.example/wp/p.jpg",
            },
            {**RECIPE, "image": {"@id": "https://www.lea.example/#img"}},
        ]
    }
    assert read(html(graph)).image_url == "https://www.lea.example/wp/p.jpg"


def test_la_photo_suit_le_renvoi_meme_quand_un_autre_noeud_y_renvoie_avant() -> None:
    reference = {"@id": "https://www.lea.example/#primaryimage"}
    graph = {
        "@graph": [
            {"@type": "Article", "@id": "https://www.lea.example/#article", "image": reference},
            {**RECIPE, "image": reference},
            {"@type": "ImageObject", **reference, "url": "https://www.lea.example/wp/p.jpg"},
        ]
    }
    assert read(html(graph)).image_url == "https://www.lea.example/wp/p.jpg"


def test_la_photo_suit_un_renvoi_vers_un_autre_bloc() -> None:
    photo = {"@type": "ImageObject", "@id": "#i", "url": "https://a.example/x.jpg"}
    assert read(html(photo, {**RECIPE, "image": {"@id": "#i"}})).image_url == "https://a.example/x.jpg"


def test_la_photo_garde_le_noeud_complet_pas_le_premier_renvoi_vide() -> None:
    text = html(
        {"@type": "Article", "image": {"@id": "#i"}},
        {"@type": "ImageObject", "@id": "#i", "url": "https://a.example/x.jpg"},
        {**RECIPE, "image": {"@id": "#i"}},
    )
    assert read(text).image_url == "https://a.example/x.jpg"


def test_la_photo_garde_le_premier_noeud_complet_d_un_meme_id() -> None:
    first = {"@type": "ImageObject", "@id": "#i", "url": "https://a.example/1.jpg"}
    second = {**first, "url": "https://a.example/2.jpg"}
    assert (
        read(html(first, second, {**RECIPE, "image": {"@id": "#i"}})).image_url == "https://a.example/1.jpg"
    )


def test_un_noeud_qui_renvoie_a_lui_meme_n_est_pas_une_photo() -> None:
    loop = {"@type": "ImageObject", "@id": "#a", "image": {"@id": "#a"}}
    assert read(html(loop, {**RECIPE, "image": {"@id": "#a"}})).image_url is None


OG_IMAGE = '<meta property="og:image" content="https://a.example/og.jpg?w=1&amp;h=2">'


def test_la_photo_de_la_page_quand_la_recette_n_en_donne_pas() -> None:
    assert image(None, head=OG_IMAGE) == "https://a.example/og.jpg?w=1&h=2"


def test_la_photo_de_la_recette_passe_avant_celle_de_la_page() -> None:
    assert image("https://a.example/r.jpg", head=OG_IMAGE) == "https://a.example/r.jpg"


def test_la_photo_de_la_page_quand_celle_de_la_recette_est_refusee() -> None:
    assert image("https://10.0.0.5/r.jpg", head=OG_IMAGE) == "https://a.example/og.jpg?w=1&h=2"


def test_la_photo_de_la_page_sans_recette() -> None:
    meta = '<meta name="OG:IMAGE" content="/og.jpg"><meta property="og:image" content="/autre.jpg">'
    assert read(html(head=meta)).image_url == "https://www.cuisine-de-lea.example/og.jpg"


def test_une_longue_liste_de_photos_refusees_n_est_verifiee_qu_en_tete_et_laisse_la_photo_de_la_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Compter plutôt que chronométrer : sur la CI chargée, lire une page de 2 Mo dépasse parfois la seconde.
    checked: list[str] = []

    def counted(url: str) -> CheckedAddress:
        checked.append(url)
        return check_address(url)

    monkeypatch.setattr(web_page, "check_address", counted)

    assert image(["https://10.0.0.5/r.jpg"] * 300_000, head=OG_IMAGE) == "https://a.example/og.jpg?w=1&h=2"

    assert len(checked) == MAX_IMAGE_CANDIDATES + 1


def test_la_photo_de_la_page_vers_une_adresse_interne_n_est_pas_gardee() -> None:
    assert read(html(head='<meta property="og:image" content="https://10.0.0.5/og.jpg">')).image_url is None


# Le texte de la page, quand elle ne publie pas de recette


def test_le_texte_de_la_page_sans_script_ni_style() -> None:
    body = """
      <h1>La tarte de Sam</h1>
      <style>h1 { color: red }</style>
      <script>window.suivi = "ne pas lire";</script>
      <noscript><img src="pixel.gif">Activez JavaScript</noscript>
      <template><p>Gabarit</p></template>
      <svg><text>Logo</text></svg>
      <ul><li>200 g de farine</li><li>3&nbsp;œufs &amp; du sel</li></ul>
      <p>Mélangez,<br>puis   enfournez.</p>
    """
    assert read(html(head="<title>Tartes</title>", body=body)).text == (
        "Tartes\nLa tarte de Sam\n200 g de farine\n3 œufs & du sel\nMélangez,\npuis enfournez."
    )


def test_un_bloc_ferme_finit_sa_ligne() -> None:
    assert read("<p>Sam</p>Léa").text == "Sam\nLéa"


def test_une_balise_masquee_fermee_sans_avoir_ete_ouverte_ne_cache_pas_la_suite() -> None:
    assert read("Sam</svg> et Léa").text == "Sam et Léa"


def test_le_texte_n_inclut_pas_le_bloc_json_ld() -> None:
    assert "Poulet" not in read(html(RECIPE, body="<p>Bonjour Léa</p>")).text


def test_un_script_jamais_ferme_ne_rend_que_le_texte_d_avant() -> None:
    assert read("<p>Bonjour Sam</p><script>var x = '<p>caché</p>'").text == "Bonjour Sam"
