"""Des numéros de ticket fabriqués avec leur clé (Luhn, GS1), jamais écrits d'un bloc : aucun n'est vrai."""


def avec_cle_luhn(debut: str) -> str:
    somme = 0
    for rang, chiffre in enumerate(reversed(debut)):
        valeur = int(chiffre) * (2 if rang % 2 == 0 else 1)
        somme += valeur - 9 if valeur > 9 else valeur
    return debut + str((10 - somme % 10) % 10)


def avec_cle_gs1(debut: str) -> str:
    somme = sum(int(chiffre) * (3 if rang % 2 == 0 else 1) for rang, chiffre in enumerate(reversed(debut)))
    return debut + str((10 - somme % 10) % 10)


CARTE = avec_cle_luhn("497010" + "123456789")
EAN_13 = avec_cle_gs1("20" + "0000000001")
EAN_8 = avec_cle_gs1("2" + "000001")
