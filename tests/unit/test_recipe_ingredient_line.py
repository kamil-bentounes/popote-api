"""La lecture d'une ligne d'ingrédient (plan R8a) : les cas de `worker/test/ingredient.test.ts`, un pour un,
puis les écarts voulus du portage."""

from decimal import Decimal

import pytest

from popote_api.domain.recipes.ingredient_line import LineShape, WrittenForm, heaviest_kilograms, read_line


def test_lit_une_masse() -> None:
    line = read_line("250 g de farine")

    assert (line.quantity, line.unit, line.name, line.shape) == (Decimal(250), "g", "farine", LineShape.MASS)


def test_lit_un_volume() -> None:
    line = read_line("15 cl de lait de soja")

    assert (line.quantity, line.unit, line.shape) == (Decimal(15), "cl", LineShape.VOLUME)


@pytest.mark.parametrize(
    "raw", ["2 c. à soupe d'huile", "2 cuillères à soupe d'huile", "2 c.à.s d'huile", "2 càs d'huile"]
)
def test_reconnait_les_graphies_de_la_cuillere(raw: str) -> None:
    line = read_line(raw)

    assert (line.unit, line.quantity, line.shape) == ("c. à soupe", Decimal(2), LineShape.MEASURE)


def test_distingue_cuillere_a_cafe_et_a_soupe() -> None:
    assert read_line("1 c. à café de levure").unit == "c. à café"
    assert read_line("1 c. à soupe de levure").unit == "c. à soupe"


@pytest.mark.parametrize(
    ("raw", "unit", "name"),
    [
        ("3 cs Huile d'olive", "c. à soupe", "Huile d'olive"),
        ("2 cs de tahini", "c. à soupe", "tahini"),
        ("1 cc Sucre", "c. à café", "Sucre"),
    ],
)
def test_lit_les_cuilleres_abregees_sans_accent(raw: str, unit: str, name: str) -> None:
    line = read_line(raw)

    assert (line.unit, line.name, line.shape) == (unit, name, LineShape.MEASURE)


@pytest.mark.parametrize(
    ("raw", "unit", "name"),
    [
        ("2 cuil. à soupe de sauce soja", "c. à soupe", "sauce soja"),
        ("1 cuil. à café de cumin", "c. à café", "cumin"),
        ("2 cuil à soupe d'huile", "c. à soupe", "huile"),
    ],
)
def test_lit_la_cuillere_abregee_en_cuil(raw: str, unit: str, name: str) -> None:
    """cuisine actuelle et HelloFresh écrivent « cuil. à soupe » : lue sans unité, la ligne demandait
    « laquelle ? »."""
    line = read_line(raw)

    assert (line.unit, line.name, line.shape) == (unit, name, LineShape.MEASURE)


def test_lit_un_compte_sans_unite() -> None:
    eggs = read_line("3 œufs")
    garlic = read_line("2 gousses d'ail")

    assert (eggs.quantity, eggs.unit, eggs.name, eggs.shape) == (Decimal(3), None, "œufs", LineShape.COUNT)
    assert (garlic.quantity, garlic.unit, garlic.shape) == (Decimal(2), "gousse", LineShape.MEASURE)


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("3 pièces de poireau", "poireau"),
        ("1 pièce d'oignon", "oignon"),
        ("4 pieces de pomme", "pomme"),
        ("1 unité Oignon", "Oignon"),
        ("2 unités de citron vert", "citron vert"),
    ],
)
def test_des_pieces_se_comptent_comme_l_aliment_seul(raw: str, name: str) -> None:
    # Ce qu'écrit l'inventeur à qui l'on demande des pièces : le mot n'est pas une unité de la pesée.
    line = read_line(raw)

    assert (line.unit, line.name, line.shape) == (None, name, LineShape.COUNT)


@pytest.mark.parametrize(
    ("raw", "quantity"),
    [
        ("1/2 oignon", Decimal("0.5")),
        ("½ citron", Decimal("0.5")),
        ("1 1/2 c. à café de sel", Decimal("1.5")),
        ("60 à 70 g d'eau froide", Decimal(65)),  # le milieu de l'intervalle
    ],
)
def test_lit_les_fractions_et_les_intervalles(raw: str, quantity: Decimal) -> None:
    assert read_line(raw).quantity == quantity


def test_accepte_la_virgule_decimale_francaise() -> None:
    line = read_line("2,5 kg de pommes de terre")

    assert (line.quantity, line.unit, line.shape) == (Decimal("2.5"), "kg", LineShape.MASS)


# Les 16 % mesurés : ces lignes n'ont aucune quantité et ne doivent pas en inventer.
@pytest.mark.parametrize("raw", ["sel, poivre", "romaine (ou laitue)", "bacon émietté", "parmesan râpé"])
def test_ne_devine_rien_quand_il_n_y_a_pas_de_quantite(raw: str) -> None:
    line = read_line(raw)

    assert (line.quantity, line.shape) == (None, LineShape.NONE)


@pytest.mark.parametrize("raw", ["Pour la pâte :", "Pour la frangipane :", "Garniture :"])
def test_reconnait_les_intertitres_de_section(raw: str) -> None:
    assert read_line(raw).shape is LineShape.SECTION


def test_une_ligne_chiffree_n_est_pas_un_intertitre() -> None:
    assert read_line("250 g de farine").shape is not LineShape.SECTION


def test_separe_la_preparation_du_nom_de_l_aliment() -> None:
    line = read_line("2 gousses d'ail finement hachées")

    assert line.name == "ail"
    assert line.preparation is not None and "hach" in line.preparation


def test_retire_les_alternatives_entre_parentheses() -> None:
    assert read_line("1 oignon (ou 2 échalotes)").name == "oignon"


def test_garde_le_nom_entier_quand_il_contient_un_mot_inconnu() -> None:
    assert "tomates" in read_line("400 g de tomates concassées").name


# Écarts voulus au portage : chacun corrige un défaut de l'original.


def test_onze_demis_ne_se_lit_pas_un_et_demi() -> None:
    """L'original lisait « 11/2 » comme « 1 1/2 » : le nombre entier d'un mixte est suivi d'une espace."""
    assert read_line("11/2 tasses de riz").quantity == Decimal("5.5")


def test_une_preparation_accentuee_en_bord_de_mot_se_retire() -> None:
    """`\\b` de JavaScript ne voit pas une lettre accentuée : « parmesan râpé » gardait « râpé »."""
    line = read_line("parmesan râpé")

    assert (line.name, line.preparation) == ("parmesan", "râpé")


def test_un_chiffre_d_une_autre_ecriture_n_est_pas_une_quantite() -> None:
    """Un chiffre arabe-indien n'est pas une quantité lue : la ligne part sans quantité, jamais avec 3."""
    assert read_line("٣ œufs").quantity is None


def test_les_espaces_se_resserrent_et_le_brut_reste_tel_quel() -> None:
    line = read_line("  3   carottes\u00a0 ")

    assert (line.raw, line.quantity, line.name) == ("  3   carottes\u00a0 ", Decimal(3), "carottes")


@pytest.mark.parametrize("raw", ["0 g de sel", "1/0 oignon"])
def test_une_quantite_nulle_ou_impossible_ne_se_lit_pas(raw: str) -> None:
    """Une quantité nulle ferait refuser la pesée (`quantity.weigh`) ; une division par zéro, tomber la
    lecture."""
    line = read_line(raw)

    assert (line.quantity, line.shape) == (None, LineShape.NONE)
    assert line.name in {"sel", "oignon"}


def test_fond_n_est_pas_une_preparation() -> None:
    """L'original retirait « fond » comme « fondu » : « fond de veau » devenait « de veau »."""
    assert read_line("2 c. à soupe de fond de veau").name == "fond de veau"


@pytest.mark.parametrize(
    ("raw", "name"), [("20 cl de crème fraîche", "crème fraîche"), ("fromage frais", "fromage frais")]
)
def test_frais_reste_dans_le_nom_d_un_aliment_qui_le_porte(raw: str, name: str) -> None:
    """CIQUAL nomme « Crème fraîche » et « Fromage frais » : sans ce mot, c'est un autre aliment."""
    assert read_line(raw).name == name


def test_frais_se_retire_ailleurs() -> None:
    line = read_line("1 bouquet de persil frais")

    assert (line.name, line.preparation) == ("persil", "frais")


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("2 steaks hachés", "steaks hachés"),
        ("500 g de viande hachée", "viande hachée"),
        ("400 g de bœuf haché", "bœuf haché"),
    ],
)
def test_hache_reste_dans_le_nom_d_une_viande_qui_le_porte(raw: str, name: str) -> None:
    """CIQUAL nomme « steak haché » : sans ce mot, un steak haché devient une pièce de bœuf à griller."""
    line = read_line(raw)

    assert (line.name, line.preparation) == (name, None)


@pytest.mark.parametrize(
    ("raw", "unit", "name"),
    [
        ("1 boîte de tomates concassées", "boîte", "tomates concassées"),
        ("2 bocaux de cornichons", "bocal", "cornichons"),
    ],
)
def test_un_contenant_est_une_unite(raw: str, unit: str, name: str) -> None:
    """Sans lui, `quantity.container_of` ne voyait jamais le poids que le foyer a dit pour ce contenant."""
    line = read_line(raw)

    assert (line.unit, line.name, line.shape) == (unit, name, LineShape.MEASURE)


@pytest.mark.parametrize(
    ("raw", "forms"),
    [
        ("100 g Pois chiches (cuits)", {WrittenForm.COOKED}),
        ("200 g de saumon cru", {WrittenForm.RAW}),
        ("3 fraises séchées", {WrittenForm.DRIED}),
        ("100 g de raisins secs", {WrittenForm.DRIED}),
        ("1/2 càc Tomate (concentré)", {WrittenForm.CONCENTRATED}),
        ("800 g de Tomates concassées en conserve", {WrittenForm.CANNED}),
        ("1 boîte(s) Thon au naturel", {WrittenForm.CANNED}),
        ("200 g de fromage blanc (bien égoutté)", {WrittenForm.DRAINED}),
        ("250 ml de Lait végétal", {WrittenForm.PLANT_BASED}),
        ("1 boîte de pois chiches (ou 200 g de pois chiches secs)", {WrittenForm.CANNED}),
        ("100 g de yaourt grec (à incorporer en fin de cuisson)", set()),
        ("2 pommes de terre non cuites", set()),
        ("20 g Beurre", set()),
    ],
)
def test_lit_la_forme_que_la_ligne_ecrit_parentheses_comprises(raw: str, forms: set[WrittenForm]) -> None:
    """La forme sort du nom avec la préparation et les parenthèses, mais elle dit quel aliment peser : des
    pois chiches cuits ne sont pas des pois chiches secs. Ce qui suit « ou » est une autre façon de faire."""
    assert read_line(raw).forms == forms


def test_un_bouquet_garni_n_est_pas_l_unite_bouquet() -> None:
    line = read_line("1 Bouquet garni")

    assert (line.quantity, line.unit, line.name) == (Decimal(1), None, "Bouquet garni")


# Vérification du 17/12/2026 : le catalogue cuisineaz écrit « 2 gousse(s) Ail », et la ligne entière restait
# le nom de l'aliment, à confirmer.
@pytest.mark.parametrize(
    ("raw", "quantity", "unit", "name"),
    [
        ("1 pièce(s) Oignon(s)", Decimal(1), None, "Oignon"),
        ("2 pièce(s) Carotte(s)", Decimal(2), None, "Carotte"),
        ("2 gousse(s) Ail", Decimal(2), "gousse", "Ail"),
        ("1 gousse(s) Gousse(s) d'ail", Decimal(1), "gousse", "ail"),
        ("2 Feuille(s) Laurier", Decimal(2), "feuille", "Laurier"),
        ("1 branche(s) Thym", Decimal(1), "branche", "Thym"),
        ("1 pincée(s) Sel", Decimal(1), "pincée", "Sel"),
        ("1 dose(s) Safran", Decimal(1), "dose", "Safran"),
        ("1 botte(s) Persil", Decimal(1), "botte", "Persil"),
        ("4 pièce(s) Œuf(s)", Decimal(4), None, "Œuf"),
    ],
)
def test_lit_les_marques_du_pluriel_entre_parentheses(
    raw: str, quantity: Decimal, unit: str | None, name: str
) -> None:
    line = read_line(raw)

    assert (line.quantity, line.unit, line.name) == (quantity, unit, name)


def test_une_unite_sans_nombre_n_est_pas_l_aliment() -> None:
    line = read_line("pincée(s) Sel")

    assert (line.quantity, line.unit, line.name, line.shape) == (None, None, "Sel", LineShape.NONE)


def test_un_article_devant_une_unite_compte_un() -> None:
    pinch = read_line("une pincée de sel")
    little = read_line("un peu de sel")

    assert (pinch.quantity, pinch.unit, pinch.name) == (Decimal(1), "pincée", "sel")
    assert (little.quantity, little.unit, little.shape) == (None, None, LineShape.NONE)


@pytest.mark.parametrize(
    ("raw", "quantity", "unit"),
    [
        ("1 boîte de pois chiches (400 g)", Decimal(400), "g"),
        ("1 bouteille de lait (1 litre)", Decimal(1), "l"),
        ("1 boîte de pêches au sirop (environ 500 g)", Decimal(500), "g"),
        # Le poids d'une boîte ou des deux : la question reste posée.
        ("2 boîtes de tomates (400 g)", Decimal(2), "boîte"),
        ("1 boîte de pois chiches (ou 200 g secs)", Decimal(1), "boîte"),
    ],
)
def test_le_poids_ecrit_d_un_contenant_pese_la_ligne(raw: str, quantity: Decimal, unit: str | None) -> None:
    line = read_line(raw)

    assert (line.quantity, line.unit) == (quantity, unit)


@pytest.mark.parametrize(
    ("raw", "quantity", "unit", "name"),
    [
        ("1 gigot d'agneau de 2,5 kg", Decimal("2.5"), "kg", "gigot d'agneau"),
        ("1 unité chapon (3 kg)", Decimal(3), "kg", "chapon"),
        ("1 poulet de 1,5 kg environ", Decimal("1.5"), "kg", "poulet"),
        ("1 oignon (150 g)", Decimal(150), "g", "oignon"),
        # Le poids d'une pièce ou des deux : la question reste posée.
        ("2 cuisses de poulet (400 g)", Decimal(2), None, "cuisses de poulet"),
        # Un volume ne pèse pas une pièce.
        ("1 citron (5 cl)", Decimal(1), None, "citron"),
    ],
)
def test_le_poids_ecrit_d_une_seule_piece_pese_la_ligne(
    raw: str, quantity: Decimal, unit: str | None, name: str
) -> None:
    """« 1 gigot d'agneau de 2,5 kg » demandait combien pèse un gigot (Le gigot de sept heures)."""
    line = read_line(raw)

    assert (line.quantity, line.unit, line.name) == (quantity, unit, name)


@pytest.mark.parametrize(
    ("raw", "quantity", "unit", "name"),
    [
        ("150 ou 200 g sucre semoule", Decimal(175), "g", "sucre semoule"),
        ("1 ou 2 sachet sucre vanillé", Decimal("1.5"), "sachet", "sucre vanillé"),
    ],
)
def test_deux_quantites_au_choix_valent_leur_milieu(
    raw: str, quantity: Decimal, unit: str, name: str
) -> None:
    """« 150 ou 200 g » perdait son unité : « g sucre semoule » n'était pas un aliment."""
    line = read_line(raw)

    assert (line.quantity, line.unit, line.name) == (quantity, unit, name)


def test_ce_qui_suit_ou_dans_le_nom_est_une_autre_facon_de_faire() -> None:
    assert read_line("1 cuillère d'huile d'olive ou beurre").name == "huile d'olive"


def test_moulu_est_une_preparation() -> None:
    line = read_line("1 c. à café Cannelle moulue")

    assert (line.name, line.preparation) == ("Cannelle", "moulue")


def test_battu_est_une_preparation() -> None:
    line = read_line("2 oeufs battus")

    assert (line.quantity, line.name, line.preparation) == (Decimal(2), "oeufs", "battus")


@pytest.mark.parametrize(
    ("raw", "quantity", "unit", "name"),
    [
        ("Salade verte 100 g", Decimal(100), "g", "Salade verte"),
        ("Salade verte, 100 g", Decimal(100), "g", "Salade verte"),
        ("Maïs doux 150 g", Decimal(150), "g", "Maïs doux"),
        ("Lait 25 cl", Decimal(25), "cl", "Lait"),
        ("Huile d'olive 2 c. à soupe", Decimal(2), "c. à soupe", "Huile d'olive"),
        ("Pâtes 3 fromages 200 g", Decimal(200), "g", "Pâtes 3 fromages"),
    ],
)
def test_une_quantite_ecrite_apres_le_nom_avec_son_unite_se_lit(
    raw: str, quantity: Decimal, unit: str, name: str
) -> None:
    """Écrite à la main, une ligne dit aussi « nom puis quantité » : la quantité ne troublait plus seulement
    sa question, elle troublait l'aliment (« Maïs doux 150 g », verif-banc, tour 3)."""
    line = read_line(raw)

    assert (line.quantity, line.unit, line.name) == (quantity, unit, name)


@pytest.mark.parametrize(
    ("raw", "quantity", "unit", "name"),
    [
        ("1 boite 1/2 de petit pois fin étuvé", Decimal("1.5"), "boîte", "petit pois fin étuvé"),
        ("2 sachets ½ de levure", Decimal("2.5"), "sachet", "levure"),
    ],
)
def test_la_fraction_ecrite_apres_l_unite_complete_le_nombre(
    raw: str, quantity: Decimal, unit: str, name: str
) -> None:
    """« 1 boite 1/2 » est une boîte et demie : la demie ne reste pas dans le nom, où elle trompait
    l'aliment."""
    line = read_line(raw)

    assert (line.quantity, line.unit, line.name) == (quantity, unit, name)


@pytest.mark.parametrize("raw", ["Chocolat noir 70", "Farine T55", "Sauce 5 épices", "Pain 7 céréales"])
def test_un_nombre_sans_unite_apres_le_nom_reste_dans_le_nom(raw: str) -> None:
    """« Chocolat noir 70 » dit un pourcentage, pas soixante-dix chocolats."""
    line = read_line(raw)

    assert (line.quantity, line.name) == (None, raw)


@pytest.mark.parametrize(
    ("raw", "quantity", "name"),
    [
        ("1,5 boîte 1/2 de petits pois", Decimal("1.5"), "1/2 de petits pois"),
        ("1 boîte 3/2 de petits pois", Decimal(1), "3/2 de petits pois"),
    ],
)
def test_seule_une_fraction_sous_un_complete_un_nombre_entier(raw: str, quantity: Decimal, name: str) -> None:
    """Après un nombre déjà décimal, ou au-delà de un, la fraction n'est pas une demie à ajouter : la ligne
    reste telle quelle."""
    line = read_line(raw)

    assert (line.quantity, line.name) == (quantity, name)


@pytest.mark.parametrize(
    ("raw", "quantity", "unit", "name"),
    [
        ("- 2 oeufs", Decimal(2), None, "oeufs"),
        ("-3 flûtes de rosé", Decimal(3), "flûte", "rosé"),
        ("• 200 g de farine", Decimal(200), "g", "farine"),
        ("\u2013 1 c. à soupe d'huile", Decimal(1), "c. à soupe", "huile"),
    ],
)
def test_la_puce_d_une_liste_n_est_pas_lue(raw: str, quantity: Decimal, unit: str | None, name: str) -> None:
    """Collée d'une liste, la ligne garde sa puce : elle cachait le nombre, et restait dans le nom."""
    line = read_line(raw)

    assert (line.raw, line.quantity, line.unit, line.name) == (raw, quantity, unit, name)


@pytest.mark.parametrize(
    ("raw", "quantity", "unit", "name"),
    [
        ("2 tran. Jambon cru", Decimal(2), "tranche", "Jambon cru"),
        ("1/4 gou. Ail", Decimal("0.25"), "gousse", "Ail"),
        ("1/10 bou. Menthe", Decimal("0.1"), "bouquet", "Menthe"),
        ("1 pinc. Paprika", Decimal(1), "pincée", "Paprika"),
    ],
)
def test_lit_les_unites_abregees_de_jow(raw: str, quantity: Decimal, unit: str, name: str) -> None:
    line = read_line(raw)

    assert (line.quantity, line.unit, line.name) == (quantity, unit, name)


@pytest.mark.parametrize(
    ("raw", "unit", "name"),
    [
        ("1 petit pot de crème", "pot", "crème"),
        ("1 grosse poignée d'épinards", "poignée", "épinards"),
        ("2 gros oignons", None, "gros oignons"),
        ("1 gros bouquet garni", None, "gros bouquet garni"),
        ("1 bonne pincée de sel", "pincée", "sel"),
        ("1 belle branche de thym", "branche", "thym"),
    ],
)
def test_la_taille_ecrite_devant_l_unite_ne_la_cache_pas(raw: str, unit: str | None, name: str) -> None:
    line = read_line(raw)

    assert (line.unit, line.name) == (unit, name)


def test_quelques_devant_une_unite_ne_compte_rien_et_l_unite_n_est_pas_l_aliment() -> None:
    line = read_line("quelques brins de coriandre")

    assert (line.quantity, line.unit, line.name, line.shape) == (None, None, "coriandre", LineShape.NONE)


@pytest.mark.parametrize(
    ("raw", "name", "preparation"),
    [
        ("400 g de lieu noir sans la peau", "lieu noir", "sans la peau"),
        ("2 pavés de saumon sans peau", "pavés de saumon", "sans peau"),
        ("300 g de cabillaud sans arêtes", "cabillaud", "sans arêtes"),
        ("4 oeufs moyens extra frais", "oeufs", "moyens, extra frais"),
        ("6 œufs de plein air", "œufs", "de plein air"),
    ],
)
def test_le_calibre_l_elevage_et_sans_la_peau_sont_des_preparations(
    raw: str, name: str, preparation: str
) -> None:
    line = read_line(raw)

    assert (line.name, line.preparation) == (name, preparation)


@pytest.mark.parametrize(
    ("raw", "name", "preparation"),
    [
        ("1 oignon, haché finement", "oignon", "haché finement"),
        ("1 œuf, battu légèrement", "œuf", "battu légèrement"),
        ("2 oeufs légèrement battus", "oeufs", "légèrement battus"),
        ("4 gousses d’ail, râpées finement", "ail", "râpées finement"),
        ("1 clémentine, coupée en fines rondelles", "clémentine", "coupée en fines rondelles"),
    ],
)
def test_l_adverbe_et_la_taille_font_partie_de_la_preparation(raw: str, name: str, preparation: str) -> None:
    line = read_line(raw)

    assert (line.name, line.preparation) == (name, preparation)


def test_une_briquette_est_une_unite() -> None:
    line = read_line("1 briquette de crème liquide")

    assert (line.quantity, line.unit, line.name) == (Decimal(1), "briquette", "crème liquide")


@pytest.mark.parametrize(
    ("raw", "quantity", "unit", "name"),
    [
        ("225 g (1 tasse) de beurre non salé, froid et coupé en dés", Decimal(225), "g", "beurre non salé"),
        ("250 ml (1 tasse) d’eau, bouillante", Decimal(250), "ml", "eau"),
        ("5 tranches fines de jambon blanc", Decimal(5), "tranche", "jambon blanc"),
        ("1 c. à café rase de sel", Decimal(1), "c. à café", "sel"),
        (
            "200 g de crème liquide entière ( 30% de MG ) pour la mousse",
            Decimal(200),
            "g",
            "crème liquide entière",
        ),
        ("4 Œuf(s) plein air U Bleu-Blanc-Cœur", Decimal(4), None, "Œuf"),
        ("1 l Bouillon de légumes U", Decimal(1), "l", "Bouillon de légumes"),
        ("1 pièce(s) Demi-baguette", Decimal("0.5"), None, "baguette"),
        ("1 demi cuillère à café d'extrait de vanille", Decimal("0.5"), "c. à café", "extrait de vanille"),
    ],
)
def test_le_nom_ne_garde_que_l_aliment(raw: str, quantity: Decimal, unit: str | None, name: str) -> None:
    """Vérification du 17/12, tour 7 : la mesure entre parenthèses devant « de », l'adjectif de l'unité, ce
    qui suit la première virgule, la destination (« pour la mousse ») et la marque du distributeur ne nomment
    pas l'aliment ; une demi-baguette est une moitié de baguette."""
    line = read_line(raw)

    assert (line.quantity, line.unit, line.name) == (quantity, unit, name)


@pytest.mark.parametrize(
    ("raw", "quantity", "unit", "name"),
    [
        ("2 c-a-soupe miel", Decimal(2), "c. à soupe", "miel"),
        ("1 c-a-café cumin (moulu)", Decimal(1), "c. à café", "cumin"),
        ("60 g (1/2 tasse) de fromage feta émietté", Decimal(60), "g", "fromage feta"),
        ("15 ml (1 c. à soupe) de feuilles de sauge ciselées", Decimal(15), "ml", "feuilles de sauge"),
        ("1 cuillère à soupe de noisettes concassées", Decimal(1), "c. à soupe", "noisettes"),
        ("105 g (3/4 tasse) de noisettes mondées (pelées), grillées", Decimal(105), "g", "noisettes"),
        ("35 g (1/4 tasse) de pistaches écalées, grillées", Decimal(35), "g", "pistaches"),
        ("Une poignée d'amandes effilées", Decimal(1), "poignée", "amandes"),
        (
            "1,4 kg (3 lb) de rôti de palette de boeuf désossé, coupé",
            Decimal("1.4"),
            "kg",
            "rôti de palette de boeuf",
        ),
        ("50 ml de jus de citron filtré", Decimal(50), "ml", "jus de citron"),
        ("2,5 ml (1/2 c. à thé) de poivre noir fraîchement moulu", Decimal("2.5"), "ml", "poivre noir"),
        (
            "2 pommes de terre à chair jaune moyennes non pelées, tranchées",
            Decimal(2),
            None,
            "pommes de terre à chair jaune",
        ),
        ("1 pâte feuilletée toute faite ou fait maison", Decimal(1), None, "pâte feuilletée"),
        ("1 rouleau de pâte brisée du commerce", Decimal(1), None, "rouleau de pâte brisée"),
        ("5 belles échalotes", Decimal(5), None, "échalotes"),
        ("1 paquet de 12 g de morilles séchées", Decimal(12), "g", "morilles séchées"),
        ("1 pot de 680 g ou 540 ml de griottes", Decimal(680), "g", "griottes"),
        ("selon le goût Poivre et sel", None, None, "Poivre et sel"),
        ("Sel au goût", None, None, "Sel"),
        ("Glaçons à volonté", None, None, "Glaçons"),
        ("2 gousses d'ail écrasées", Decimal(2), "gousse", "ail"),
        ("100 g de beurre + une noix pour le moule", Decimal(100), "g", "beurre"),
        ("75 g de beurre + une noisette pour beurrer le plat", Decimal(75), "g", "beurre"),
        ("persil pour décorer", None, None, "persil"),
        ("coriandre pour servir", None, None, "coriandre"),
    ],
)
def test_le_nom_perd_la_preparation_et_le_calibre_ecrits_autrement(
    raw: str, quantity: Decimal | None, unit: str | None, name: str
) -> None:
    """Vérification du 18/12, tour 8 : marmiton abrège « c-a-soupe » ; ricardo écrit « émietté », « mondées »,
    « fraîchement moulu », « non pelées », « du commerce », « au goût » et le poids du paquet après « de » ;
    Jow écrit « selon le goût » en tête. Le nom gardait ces mots, et l'aliment restait à confirmer. Tour 4 du
    banc : « écrasées », ce qu'on ajoute après « + » (« une noix pour le moule ») et la décoration aussi."""
    line = read_line(raw)

    assert (line.quantity, line.unit, line.name) == (quantity, unit, name)


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("1 kg de pommes de terre belle de Fontenay", "pommes de terre belle de Fontenay"),
        ("1 poire belle Hélène", "poire belle Hélène"),
        ("100 g d'amandes mondées", "amandes mondées"),
    ],
)
def test_le_calibre_et_la_preparation_restent_quand_ils_nomment_l_aliment(raw: str, name: str) -> None:
    assert read_line(raw).name == name


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("12 fines de claire", "fines de claire"),  # sans unité, « fines » est l'huître
        ("250 g de beurre demi-sel", "beurre demi-sel"),
        ("1 citron en U", "citron en U"),
        ("Sel, poivre", "Sel"),
        ("2 citrons, le zeste râpé", "citrons, le zeste"),
        ("200 g de pâtes pour lardons", "pâtes pour lardons"),
    ],
)
def test_le_nom_garde_ce_qui_le_nomme(raw: str, name: str) -> None:
    assert read_line(raw).name == name


@pytest.mark.parametrize(
    ("raws", "kilograms"),
    [
        (("1 unité chapon (3 kg)", "200 g de foie gras", "1 oignon"), Decimal(3)),
        (("500 g de farine", "1,2 kg de pommes de terre", "50 cl de lait"), Decimal("1.2")),
        (("2 oignons", "1 l de bouillon"), None),
    ],
)
def test_la_piece_pesee_la_plus_lourde_donne_son_poids_en_kilos(
    raws: tuple[str, ...], kilograms: Decimal | None
) -> None:
    assert heaviest_kilograms(raws) == kilograms
