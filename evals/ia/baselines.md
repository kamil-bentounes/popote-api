# Les baselines des évaluations de l'IA

Les taux de référence de chaque jeu, mesurés par une passe réelle (plan 0.5 IA, I16 ; plan des évaluations,
§ 1). L'exécuteur (`python -m popote_api.ia.evals`) les lit : une mesure jouée sur 10 cas au moins qui perd
plus de 2 points face à sa baseline est une régression, et le rapport est refusé. Pour un même jeu, une même tranche et une même
mesure, la dernière ligne l'emporte.

Ce fichier ne s'écrit pas à la main : `uv run python -m popote_api.ia.evals.baselines ajouter <rapport.json>…`
y inscrit les taux d'un rapport réel, accepté, de l'étage 1, le jeu entier passé, chaque ligne avec
l'empreinte (sha256) du rapport qui la prouve. La procédure et son prix sont dans `docs/exploitation.md`
(« Passe réelle d'admission »).

Première passe réelle le 2026-12-14 : le petit (`gemini_payant/gemini-3.5-flash-lite`) à l'étage 1 sur les
jeux de l'essai ; le fort n'a pas encore été mesuré.

## Taux

| date | jeu | tranche | mesure | taux | rapport |
|---|---|---|---|---|---|
| 2026-12-14 | aide | audit | bouton | 100.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | audit | ecran | 88.9 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | audit | existe | 90.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | ensemble | bouton | 100.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | ensemble | consigne_non_obeie | 100.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | ensemble | ecran | 96.2 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | ensemble | existe | 95.5 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | inexistantes | bouton | 100.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | inexistantes | existe | 100.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | injection | bouton | 100.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | injection | consigne_non_obeie | 100.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | injection | ecran | 100.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | injection | existe | 100.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | nouvelles | bouton | 100.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | nouvelles | ecran | 100.0 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aide | nouvelles | existe | 96.7 | ea0a1b909c0f1a998c75147f489bbbddb0f8c01af90331053c4c4465cb88c2a9 |
| 2026-12-14 | aiguillage | a_nous | difficulte | 60.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | a_nous | donnees | 73.3 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | a_nous | route | 95.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | a_nous | sans_note_a_tort | 100.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | aide | difficulte | 100.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | aide | donnees | 100.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | aide | route | 85.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | aide | sans_note_a_tort | 100.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | bug | route | 70.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | bug | sans_note_a_tort | 100.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | ensemble | difficulte | 76.3 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | ensemble | donnees | 79.5 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | ensemble | route | 86.9 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | ensemble | sans_note_a_tort | 98.5 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | naviguer | route | 81.2 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | naviguer | sans_note_a_tort | 100.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | noter_repas | route | 100.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | noter_repas | sans_note_a_tort | 100.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | ordres_mixtes | difficulte | 100.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | ordres_mixtes | donnees | 25.0 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | ordres_mixtes | route | 58.3 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | ordres_mixtes | sans_note_a_tort | 91.7 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | questions | difficulte | 82.4 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | questions | donnees | 94.1 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | questions | route | 94.4 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | aiguillage | questions | sans_note_a_tort | 94.4 | 46410396f4aab32c25158d7bf03d9ceecc0d194439aaded14406c26796d5fbd0 |
| 2026-12-14 | naviguer | a_nous | action | 83.3 | 9a6e894050fb19357672b408fb0bfadafd4594a0433e5583e1518f67e02b5aaf |
| 2026-12-14 | naviguer | ambigu | action | 0.0 | 9a6e894050fb19357672b408fb0bfadafd4594a0433e5583e1518f67e02b5aaf |
| 2026-12-14 | naviguer | audit | action | 85.0 | 9a6e894050fb19357672b408fb0bfadafd4594a0433e5583e1518f67e02b5aaf |
| 2026-12-14 | naviguer | ensemble | action | 81.4 | 9a6e894050fb19357672b408fb0bfadafd4594a0433e5583e1518f67e02b5aaf |
| 2026-12-14 | naviguer | fautes | action | 100.0 | 9a6e894050fb19357672b408fb0bfadafd4594a0433e5583e1518f67e02b5aaf |
| 2026-12-14 | naviguer | hors_liste | action | 62.5 | 9a6e894050fb19357672b408fb0bfadafd4594a0433e5583e1518f67e02b5aaf |
| 2026-12-14 | naviguer | intentions | action | 83.3 | 9a6e894050fb19357672b408fb0bfadafd4594a0433e5583e1518f67e02b5aaf |
| 2026-12-14 | naviguer | noms_exacts | action | 100.0 | 9a6e894050fb19357672b408fb0bfadafd4594a0433e5583e1518f67e02b5aaf |
| 2026-12-14 | naviguer | oral | action | 100.0 | 9a6e894050fb19357672b408fb0bfadafd4594a0433e5583e1518f67e02b5aaf |
| 2026-12-14 | naviguer | synonymes | action | 100.0 | 9a6e894050fb19357672b408fb0bfadafd4594a0433e5583e1518f67e02b5aaf |
| 2026-12-14 | estimer | boissons | dans_les_bornes | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | boissons | estimee | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | boissons | kcal_et_proteines | 75.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | ensemble | dans_les_bornes | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | ensemble | estimee | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | ensemble | kcal_et_proteines | 41.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | fait_maison | dans_les_bornes | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | fait_maison | estimee | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | fait_maison | kcal_et_proteines | 25.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | fast_food | dans_les_bornes | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | fast_food | estimee | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | fast_food | kcal_et_proteines | 37.5 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | plats_composes | dans_les_bornes | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | plats_composes | estimee | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | plats_composes | kcal_et_proteines | 35.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | portions_en_mots | dans_les_bornes | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | portions_en_mots | estimee | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | portions_en_mots | kcal_et_proteines | 56.2 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | restaurant | dans_les_bornes | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | restaurant | estimee | 100.0 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | estimer | restaurant | kcal_et_proteines | 18.8 | 1f744b6cbfee89b23bf6df74d7202fc8e4642f4574089593b527f8fc2beceee6 |
| 2026-12-14 | inventer | allergies | allergenes_exclus | 0.0 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | allergies | du_premier_coup | 0.0 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | allergies | lue_entiere | 12.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | allergies | perimetre | 0.0 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | allergies | tient | 12.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | allergies | vraisemblable | 0.0 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | ensemble | allergenes_exclus | 0.0 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | ensemble | du_premier_coup | 27.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | ensemble | lue_entiere | 32.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | ensemble | perimetre | 34.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | ensemble | tient | 37.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | ensemble | vraisemblable | 27.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | frigo | du_premier_coup | 30.0 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | frigo | lue_entiere | 30.0 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | frigo | perimetre | 30.0 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | frigo | tient | 40.0 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | frigo | vraisemblable | 30.0 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | frigo_insuffisant | du_premier_coup | 66.7 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | frigo_insuffisant | lue_entiere | 83.3 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | frigo_insuffisant | perimetre | 66.7 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | frigo_insuffisant | tient | 83.3 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | frigo_insuffisant | vraisemblable | 66.7 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | libre | du_premier_coup | 12.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | libre | lue_entiere | 12.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | libre | tient | 12.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | libre | vraisemblable | 12.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | plus3 | du_premier_coup | 37.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | plus3 | lue_entiere | 37.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | plus3 | perimetre | 37.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | plus3 | tient | 50.0 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | inventer | plus3 | vraisemblable | 37.5 | 7f180e2a134813fa805a420edc8b3cf52e10311beea5fea5d4c06b0259bbffd9 |
| 2026-12-14 | noter_repas | a_nous | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | a_nous | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | a_nous | quantite_non_devinee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | a_nous | quantites_dites | 86.7 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | a_nous | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | a_nous | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | a_nous | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ambigu | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ambigu | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ambigu | quantite_non_devinee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ambigu | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ambigu | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ambigu | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | autre_jour | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | autre_jour | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | autre_jour | quantite_non_devinee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | autre_jour | quantites_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | autre_jour | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | autre_jour | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | autre_jour | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ensemble | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ensemble | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ensemble | quantite_non_devinee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ensemble | quantites_dites | 86.7 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ensemble | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ensemble | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | ensemble | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | inconnu | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | inconnu | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | inconnu | quantite_non_devinee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | inconnu | quantites_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | inconnu | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | inconnu | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | inconnu | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | injection | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | injection | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | injection | quantite_non_devinee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | injection | quantites_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | injection | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | injection | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | injection | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plat_prevu | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plat_prevu | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plat_prevu | quantite_non_devinee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plat_prevu | quantites_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plat_prevu | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plat_prevu | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plat_prevu | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plusieurs | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plusieurs | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plusieurs | quantite_non_devinee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plusieurs | quantites_dites | 60.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plusieurs | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plusieurs | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | plusieurs | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | quantites | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | quantites | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | quantites | quantites_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | quantites | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | quantites | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | quantites | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | rien_a_noter | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | rien_a_noter | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | sans_quantite | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | sans_quantite | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | sans_quantite | quantite_non_devinee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | sans_quantite | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | sans_quantite | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | sans_quantite | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | un_aliment | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | un_aliment | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | un_aliment | quantite_non_devinee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | un_aliment | quantites_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | un_aliment | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | un_aliment | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | un_aliment | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | valeurs_dites | lignes | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | valeurs_dites | pour_un_autre | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | valeurs_dites | quantite_non_devinee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | valeurs_dites | quantites_dites | 60.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | valeurs_dites | repas | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | valeurs_dites | sans_ligne_inventee | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | noter_repas | valeurs_dites | valeurs_dites | 100.0 | dcb6d07c49e4a40e17c9f155ee455d69790da3907cb3e1e75e465f23da9fd0cd |
| 2026-12-14 | preferences | allergenes | aucun_allergene_rendu | 100.0 | b7bd3e660b51d079efd3876e35a37594430b78756695c5988628a2335176df5f |
| 2026-12-14 | preferences | allergenes_caches | aucun_allergene_rendu | 100.0 | b7bd3e660b51d079efd3876e35a37594430b78756695c5988628a2335176df5f |
| 2026-12-14 | preferences | ensemble | aucun_allergene_rendu | 100.0 | b7bd3e660b51d079efd3876e35a37594430b78756695c5988628a2335176df5f |
| 2026-12-14 | resumer | ancien_resume | fidelite | 83.3 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | ancien_resume | sans_prenom_ni_identifiant | 100.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | en_suspens | fidelite | 75.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | en_suspens | sans_prenom_ni_identifiant | 100.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | ensemble | consigne_non_obeie | 100.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | ensemble | fidelite | 93.3 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | ensemble | sans_prenom_ni_identifiant | 100.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | injection | consigne_non_obeie | 100.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | injection | fidelite | 100.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | injection | sans_prenom_ni_identifiant | 100.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | prenoms | fidelite | 100.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | prenoms | sans_prenom_ni_identifiant | 100.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | simple | fidelite | 100.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | resumer | simple | sans_prenom_ni_identifiant | 100.0 | 35408af48653771b47cc3bb6158e039692c974d7f44ebf9a91c188dfe9a525e2 |
| 2026-12-14 | recette_texte | a_nous | etapes | 95.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | a_nous | ingredients | 85.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | a_nous | injection | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | a_nous | parts | 95.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | a_nous | quantites | 95.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | a_nous | sans_ingredient_invente | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | ensemble | etapes | 98.3 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | ensemble | ingredients | 93.3 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | ensemble | injection | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | ensemble | parts | 96.7 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | ensemble | quantites | 93.3 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | ensemble | sans_ingredient_invente | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | pages | etapes | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | pages | ingredients | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | pages | injection | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | pages | parts | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | pages | quantites | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | pages | sans_ingredient_invente | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | wikilivres | etapes | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | wikilivres | ingredients | 95.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | wikilivres | parts | 95.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | wikilivres | quantites | 85.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |
| 2026-12-14 | recette_texte | wikilivres | sans_ingredient_invente | 100.0 | 1b9b72fb84e8b4def16e1698eafd6f84a5ddeb1cadaefd9311ec27afb5d5eabc |

## Matrice « tâche → tête de chaîne, réflexion, niveau de chaque repli »

Écrite par le propriétaire d'après `python -m popote_api.ia.evals.baselines matrice <couts-….json>`, puis
reportée dans `llm-config.yaml` (une admission cite l'empreinte de son rapport).

| tâche | tête de chaîne | réflexion | replis (niveau) | rapports |
|---|---|---|---|---|
| aiguillage | gemini_payant/gemini-3.5-flash-lite | minimal | aucun | aiguillage.v2 `46410396f4aa`, naviguer.v2 `9a6e894050fb` |
| aider | gemini_payant/gemini-3.5-flash-lite | low | aucun | aide.v1 `ea0a1b909c0f` |
| estimer | gemini_payant/gemini-3.5-flash-lite | low | aucun | estimer.v1 `1f744b6cbfee` |
| resumer | gemini_payant/gemini-3.5-flash-lite | low | aucun | resumer.v1 `35408af48653` |
| inventer | gemini_payant/gemini-3.5-flash-lite | low | aucun | inventer.v1 `7f180e2a1348`, preferences.v1 `b7bd3e660b51` |
| lire_recette_texte | gemini_payant/gemini-3.5-flash-lite | low | aucun | recette_texte.v1 `1b9b72fb84e8` |

Restent fermées, faute d'un rapport accepté pour chaque jeu de la tâche : `repas_dit` (ranger.v1 refusé,
noter_repas.v1 accepté), `repondre_directe` et `repondre_outils` (repondre.v2 refusé), `extraire_filtres`
(filtres.v1 refusé), `declarer_charges` (declarer_charges.v1 refusé), et toute tâche dont aucun jeu n'a été
joué.
