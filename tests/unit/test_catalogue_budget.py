"""Le référentiel du Budget : le tableau de la spec § 5.2, des codes sûrs, une charge à cheval, des oublis."""

import re

import pytest

from popote_api.domain.budget.catalogue import OUBLIS, THEMES, oublis_a_rappeler, pastille, themes_de

CODE_DE_LA_BASE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")

# (code, libellé, période par défaut, nature par défaut), thème par thème, dans l'ordre de la spec.
SPEC = {
    (1, "Logement"): [
        ("rent", "Loyer ou crédit", "month", "fixed"),
        ("electricity", "Électricité", "month", "fixed"),
        ("gas", "Gaz", "month", "fixed"),
        ("water", "Eau", "quarter", "fixed"),
        ("internet", "Internet", "month", "fixed"),
        ("home_insurance", "Assurance habitation", "month", "fixed"),
        ("condo", "Copropriété", "quarter", "fixed"),
        ("property_tax", "Taxe foncière", "year", "fixed"),
    ],
    (2, "Crédits"): [
        ("home_loan", "Crédit du logement", "month", "fixed"),
        ("car_loan", "Crédit auto", "month", "fixed"),
        ("student_loan", "Prêt étudiant", "month", "fixed"),
        ("personal_loan", "Prêt personnel", "month", "fixed"),
        ("consumer_credit", "Crédit conso", "month", "fixed"),
        ("credit_insurance", "Assurance des crédits", "month", "fixed"),
    ],
    (3, "Voiture et transports"): [
        ("car_loan", "Crédit auto", "month", "fixed"),
        ("car_insurance", "Assurance auto", "month", "fixed"),
        ("fuel", "Essence", "month", "post"),
        ("car_maintenance", "Entretien", "year", "fixed"),
        ("tolls_parking", "Péages, parking", "month", "post"),
        ("public_transport", "Transports en commun", "month", "fixed"),
    ],
    (4, "Manger"): [
        ("groceries", "Courses", "month", "post"),
        ("restaurants", "Restaurants", "month", "post"),
        ("fast_food", "Fast-food à emporter", "month", "post"),
        ("work_lunch", "Déjeuners au travail", "month", "post"),
        ("canteen", "Cantine", "month", "post"),
        ("bakery_coffee", "Boulangerie, café", "month", "post"),
    ],
    (5, "Abonnements"): [
        ("mobile_plan", "Forfait mobile", "month", "fixed"),
        ("gym", "Salle de sport", "month", "fixed"),
        ("streaming", "Vidéo à la demande", "month", "fixed"),
        ("music", "Musique", "month", "fixed"),
        ("cloud_storage", "Stockage en ligne", "month", "fixed"),
        ("press", "Presse", "month", "fixed"),
    ],
    (6, "Santé et loisirs"): [
        ("health_insurance", "Mutuelle", "month", "fixed"),
        ("doctor", "Médecin", "month", "post"),
        ("pharmacy", "Pharmacie", "month", "post"),
        ("hairdresser_beauty", "Coiffeur, beauté", "month", "post"),
        ("shopping", "Shopping", "month", "post"),
        ("outings", "Sorties et culture", "month", "post"),
        ("holidays", "Vacances", "year", "post"),
    ],
    (7, "Enfants et animaux"): [
        ("childcare", "Garde", "month", "fixed"),
        ("school", "École, cantine", "month", "fixed"),
        ("activities", "Activités", "month", "fixed"),
        ("boarding", "Pension", "month", "fixed"),
        ("vet", "Vétérinaire", "month", "post"),
        ("pet_food", "Croquettes", "month", "post"),
    ],
}


@pytest.mark.parametrize("theme", THEMES, ids=lambda t: t.label)
def test_chaque_theme_montre_les_pastilles_de_la_spec_dans_l_ordre(theme: object) -> None:
    attendu = SPEC[(theme.number, theme.label)]  # type: ignore[attr-defined]
    obtenu = [(p.code, p.label, p.period, p.nature) for p in theme.pastilles]  # type: ignore[attr-defined]
    assert obtenu == attendu


def test_les_sept_themes_de_la_spec_dans_l_ordre() -> None:
    assert [(t.number, t.label) for t in THEMES] == list(SPEC)


def test_le_logement_montre_huit_pastilles_et_le_credit_du_logement_a_un_seul_code() -> None:
    assert len(THEMES[0].pastilles) == 8
    assert pastille("rent") is not None and pastille("rent").credit_code == "home_loan"  # type: ignore[union-attr]
    assert not [
        p.code for t in THEMES for p in t.pastilles if p.code in {"rent_or_loan", "home_loan_housing"}
    ]


def test_chaque_code_est_unique_et_accepte_par_la_base() -> None:
    codes = {p.code for t in THEMES for p in t.pastilles}
    sans_pastille = {o.code for o in OUBLIS if o.code not in codes}
    assert all(CODE_DE_LA_BASE.match(code) for code in codes | sans_pastille)
    assert len(codes) == sum(len(spec) for spec in SPEC.values()) - 1


def test_aucun_libelle_n_est_vide_ni_trop_long_pour_une_charge() -> None:
    libelles = [p.label for t in THEMES for p in t.pastilles] + [o.label for o in OUBLIS]
    assert all(libelle.strip() and len(libelle) <= 80 for libelle in libelles)


def test_deux_charges_seulement_se_retrouvent_dans_un_autre_theme() -> None:
    plusieurs = {p.code: themes_de(p.code) for t in THEMES for p in t.pastilles if len(themes_de(p.code)) > 1}
    assert plusieurs == {"car_loan": (2, 3)}
    assert themes_de("credit_insurance") == (2,)
    assert themes_de("inconnue") == ()


def test_l_assurance_des_credits_n_est_proposee_que_dans_les_credits() -> None:
    assert [t.number for t in THEMES if any(p.code == "credit_insurance" for p in t.pastilles)] == [2]


def test_une_pastille_inconnue_n_existe_pas() -> None:
    assert pastille("inconnue") is None and pastille("condo") is not None


def test_les_oublis_de_la_spec_annuels_en_tete() -> None:
    tout = [o.code for o in oublis_a_rappeler(frozenset())]
    assert tout == ["property_tax", "car_maintenance", "income_tax", "holidays", "gifts", "water"]
    assert {(o.code, o.theme, o.period) for o in OUBLIS} >= {
        ("property_tax", 1, "year"),
        ("car_maintenance", 3, "year"),
    }


def test_les_oublis_deja_poses_disparaissent() -> None:
    restants = [o.code for o in oublis_a_rappeler(frozenset({"property_tax", "water"}))]
    assert "property_tax" not in restants and "water" not in restants and restants[0] == "car_maintenance"


@pytest.mark.parametrize("oubli", OUBLIS, ids=lambda o: o.code)
def test_chaque_oubli_a_un_theme_et_une_periode_valides(oubli: object) -> None:
    assert 1 <= oubli.theme <= 7 and oubli.period in {"month", "quarter", "year"}  # type: ignore[attr-defined]
