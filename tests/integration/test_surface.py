"""La surface de droits des objets de 0.4 (B3, B17, B19) : qui lit une table neuve, qui exécute quoi.

Chaque migration de 0.4 ajoute ici ses tables et ses fonctions : une fonction `security definer` qui n'est pas
listée est un échec (le défaut de Postgres l'ouvre à `public`). Les rôles se lisent par `set local role` quand
l'administrateur peut les emprunter (`anon`, `authenticated`, `service_role` : le rôle COURANT, B3), et par le
catalogue pour les deux rôles de connexion, qui ne s'empruntent pas depuis l'administrateur.
"""

import psycopg
import pytest
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]
EMPRUNTABLES = ["anon", "authenticated", "service_role"]
ROLES = [*EMPRUNTABLES, "popote_api", "popote_internal"]
PRIVILEGES_DE_TABLE = ["select", "insert", "update", "delete", "truncate", "references", "trigger"]

# Les tables de 0.4 : aucun droit aux rôles applicatifs, RLS forcée, sans politique. Une migration en ajoute.
TABLES = [
    "public.security_event",
    "public.login_throttle",
    "public.invite_link",
    "public.reprise_en_cours",
    "public.login_code",
    "public.webauthn_user",
    "public.webauthn_credential",
    "public.webauthn_challenge",
    "public.mail_outbox",
    "public.compte_a_supprimer",
    "public.account_departure",
    "public.account_departure_archive",
    "public.depart_passe",
    # Les compteurs de maillon de l'assistant (0312, I4c) : lus et écrits par des fonctions seulement.
    "public.ia_config_miroir",
    "public.ia_chaine_maillon",
    "public.ia_maillon_limite",
    "public.ia_maillon_etat",
    "public.ia_maillon_conso",
    "public.ia_maillon_reservation",
    # Le cache de résultats (0314, I17c) : lu et écrit par des fonctions qui vérifient le foyer.
    "public.ia_cache_resultat",
    # Le réglage de modèle et son journal (0315, I17d) : par des fonctions, sous la connexion de l'API.
    "public.ia_reglage_modele",
    "public.ia_reglage_journal",
    # Les alertes de l'assistant (0316, I17g) : par des fonctions, sous la connexion de l'API ou de l'admin.
    "public.ia_alerte",
    # Le chemin d'un tour (0560, I14c) : écrit par sa fonction, lu par la vue sous la connexion de l'admin.
    "public.ia_trace",
    # « Ce n'est pas ça » (0561, I14c) : écrit par sa fonction, sous la connexion de l'API.
    "public.ia_retour",
    "public.ia_retour_phrase",
    # Le registre du jeu privé (0562, I14c) : écrit par ses fonctions, sous l'API ou l'admin.
    "public.ia_phrase_sortie",
    "public.person_setting",
    # 0350 (« Ce que je mange ») : les goûts et les allergies, lus et écrits par leurs fonctions.
    "public.person_food_preference",
    "public.person_allergy",
    "private.retenu_genre",
    "private.retenu_oubli",
    "private.export_tables",
    "private.push_passe",
    # 0283 (Semaine et Frigo, W15a) : les gestes de la fiche d'un plat, lus et écrits par leurs fonctions.
    "public.portion_gesture",
    "public.portion_gesture_item",
    "private.budget_reveil_passe",
    "private.push_registre_sql",
    # 0450 (W14b) : les parts mangées en plus par une saisie, que l'annulation rend.
    "public.meal_entry_portion",
    "public.goal_change",
    # 0453 (W16b) : les « Fini » d'un produit, gardés 24 h pour « Annuler », lus et écrits par leurs
    # fonctions.
    "public.product_finish",
    # 0454 (W16c) : ce que les lignes de repas ont pris au stock, rendu à l'annulation, lu et écrit par
    # leurs fonctions.
    "public.meal_line_stock",
    "public.bug_report_image",
    "private.proprietaire",
    # 0606 (E8 n° 11) : l'empreinte des sessions ouvertes d'un compte supprimé, lue par sa fonction.
    "private.jeton_de_compte_supprime",
]

I7 = ", integer" * 7
# Les fonctions de 0.4 et les rôles qui peuvent les exécuter (rôle COURANT). Une migration en ajoute.
EXECUTABLES_PAR: dict[str, set[str]] = {
    "public.journalise(text, uuid, uuid, uuid, bytea, bytea, text)": {"popote_api", "service_role"},
    "private.ecrit_evenement(text, uuid, uuid, uuid, bytea, bytea, text, uuid)": set(),
    "public.session_courante(bytea)": {"popote_api", "service_role"},
    "public.fait_tourner_session(bytea, bytea)": {"popote_api", "service_role"},
    "public.ferme_session(bytea)": {"popote_api", "service_role"},
    "public.marque_reauth(uuid, uuid)": {"popote_api", "service_role"},
    "public.session_personne(bytea)": {"popote_api"},
    "private.session_valide(bytea, timestamptz)": set(),
    "private.fait_tourner_session(bytea, bytea, timestamptz)": set(),
    "private.purge_login_session(timestamptz, integer)": set(),
    "private.purge_journal_securite(timestamp with time zone, integer)": set(),
    "public.prend_les_creneaux(bytea, bytea, integer, integer, integer, integer)": {
        "popote_api",
        "service_role",
    },
    "public.libere_compte(bytea)": {"popote_api", "service_role"},
    f"public.prend_les_creneaux_de_connexion(bytea, bytea, bytea{I7})": {"popote_api", "service_role"},
    "public.libere_le_couple(bytea, bytea)": {"popote_api", "service_role"},
    f"private.prend_les_creneaux_de_connexion(bytea, bytea, bytea{I7}, timestamptz)": set(),
    f"private.prend_un_creneau_du_compte_entier(bytea{', integer' * 4}, timestamptz)": set(),
    "private.prend_les_creneaux(bytea, bytea, integer, integer, integer, integer, timestamptz)": set(),
    "private.prend_un_creneau(text, bytea, integer, integer, integer, boolean, timestamptz)": set(),
    "private.purge_login_throttle(timestamptz, integer)": set(),
    "public.mes_sessions(integer, timestamptz, uuid)": {"authenticated"},
    "public.ferme_un_appareil(uuid, uuid)": {"authenticated"},
    "private.efface_les_donnees_push(uuid)": set(),
    "public.mes_reglages_push()": {"authenticated"},
    "public.regle_mon_push(text, boolean)": {"authenticated"},
    "private.retire_les_abonnements_de_la_session()": set(),
    "public.enregistre_mon_abonnement_push(text, text, text, uuid)": {"authenticated"},
    "public.mes_abonnements_push(integer, timestamptz, uuid)": {"authenticated"},
    "public.retire_mon_abonnement_push(uuid)": {"authenticated"},
    "public.mon_etat_d_appareil(uuid)": {"authenticated"},
    "public.mes_derniers_envois(uuid)": {"authenticated"},
    "private.met_en_file_push(text, uuid, text, timestamptz, integer, uuid)": set(),
    "private.cle_du_jour(timestamptz)": set(),
    "private.push_deja_du_jour(uuid, text)": set(),
    "public.met_en_file_mon_essai_push(uuid)": {"authenticated"},
    "public.met_en_file_une_notification(text, uuid, text, timestamptz, integer)": {"popote_api"},
    "public.prend_les_pushs(integer)": {"popote_api"},
    "public.prend_la_demonstration_budget(uuid, uuid)": {"popote_api"},
    "public.classe_le_push(uuid, smallint, text, smallint, integer)": {"popote_api"},
    "public.rend_le_push(uuid, smallint)": {"popote_api"},
    "public.differe_le_push(uuid, smallint, timestamptz)": {"popote_api"},
    "public.efface_l_abonnement_push(uuid)": {"popote_api"},
    "private.fonction_de_push_inscrite(text, regtype)": set(),
    "private.tg_push_registre_valide()": set(),
    "public.push_condition_vraie(uuid)": {"popote_api"},
    "private.borne_les_parametres_push(jsonb)": set(),
    "public.push_parametres(uuid)": {"popote_api"},
    "private.tg_arrivee_dans_le_foyer()": set(),
    "private.jours_vides(uuid, date)": set(),
    "private.jour_de_la_cle(text)": set(),
    "private.push_condition_relance_des_journees(uuid, text)": set(),
    "private.push_parametres_relance_des_journees(uuid, text)": set(),
    "private.envoi_de_la_relance(timestamptz)": set(),
    "private.planifie_la_relance_des_journees(timestamptz)": set(),
    # 0461 (Semaine et Frigo, W20) : les rappels du frigo et de la semaine.
    "private.heure_pile_a_paris(timestamptz, integer)": set(),
    "private.a_des_parts_a_sortir(uuid, timestamptz)": set(),
    "private.a_une_part_a_son_dernier_jour(uuid, timestamptz)": set(),
    "private.a_une_semaine_vide(uuid, timestamptz)": set(),
    "private.push_condition_rappel_a_sortir(uuid, text)": set(),
    "private.push_parametres_rappel_a_sortir(uuid, text)": set(),
    "private.push_condition_rappel_du_dernier_jour(uuid, text)": set(),
    "private.push_parametres_rappel_du_dernier_jour(uuid, text)": set(),
    "private.push_condition_rappel_de_la_semaine_vide(uuid, text)": set(),
    "private.push_parametres_rappel_de_la_semaine_vide(uuid, text)": set(),
    "private.planifie_le_rappel_a_sortir(timestamptz)": set(),
    "private.planifie_le_rappel_du_dernier_jour(timestamptz)": set(),
    "private.planifie_le_rappel_de_la_semaine_vide(timestamptz)": set(),
    "private.budget_notifie(text, uuid, text, integer)": set(),
    "private.budget_etats_des_virements(uuid, date, timestamptz)": set(),
    "private.budget_etat_du_virement_de(uuid, date)": set(),
    "private.budget_mois_des_virements(uuid, timestamptz)": set(),
    "private.budget_mois_de_la_cle(text)": set(),
    "private.budget_attendent_leur_virement(uuid, date, timestamptz)": set(),
    "private.push_condition_budget_virement_a_faire(uuid, text)": set(),
    "private.push_condition_budget_virement_en_retard(uuid, text)": set(),
    "private.push_condition_budget_virement_non_recu(uuid, text)": set(),
    "private.push_condition_budget_l_autre_a_vire(uuid, text)": set(),
    "private.push_parametres_budget_l_autre(uuid, text)": set(),
    "private.budget_notifie_les_virements(text, date, text, timestamptz, integer)": set(),
    "private.budget_rappel_virement_a_preparer(timestamptz)": set(),
    "private.budget_rappel_virement_en_retard(timestamptz)": set(),
    "private.budget_rappel_l_autre_a_vire(timestamptz)": set(),
    "private.budget_notifie_la_part_a_confirmer()": set(),
    "private.push_condition_budget_a_confirmer(uuid, text)": set(),
    "private.budget_a_ranger_de(uuid, uuid)": set(),
    "private.push_condition_budget_a_ranger(uuid, text)": set(),
    "private.push_condition_budget_acces_a_renouveler(uuid, text)": set(),
    "private.budget_rappel_acces_banque(timestamptz)": set(),
    "private.push_condition_budget_point_a_faire(uuid, text)": set(),
    "private.budget_rappel_point_du_mois(timestamptz)": set(),
    "private.budget_notifie_la_proposition()": set(),
    "private.push_condition_budget_proposition_ouverte(uuid, text)": set(),
    "public.push_en_retard()": {"popote_api"},
    "private.purge_push_outbox()": set(),
    "private.push_echue_depuis()": set(),
    "private.signe_un_appel_interne(text, text)": set(),
    "private.reveille_le_push()": set(),
    "public.etat_du_reveil_push()": {"popote_api"},
    "public.ferme_les_autres_appareils(uuid)": {"authenticated"},
    "private.ferme_les_sessions_auth(uuid)": set(),
    "public.cree_invitation_par_mail(bytea, text, text)": {"authenticated"},
    "private.cree_invitation_par_mail(uuid, bytea, text, text, timestamptz)": set(),
    "private.places_du_foyer()": set(),
    "public.note_l_envoi(uuid, text)": {"authenticated"},
    "public.ouvre_une_invitation(bytea)": {"popote_api", "service_role"},
    "public.liste_les_invitations(integer, timestamptz, uuid)": {"authenticated"},
    "public.renvoie_une_invitation(uuid, bytea)": {"authenticated"},
    "public.donne_un_lien(uuid, bytea)": {"authenticated"},
    "public.retire_une_invitation(uuid)": {"authenticated"},
    "public.demande_un_renouvellement(bytea, bytea, bytea, integer, integer, integer)": {"popote_api"},
    "private.renvoie_une_invitation(uuid, uuid, bytea, timestamptz)": set(),
    "private.donne_un_lien(uuid, uuid, bytea, timestamptz)": set(),
    "private.verrouille_une_invitation(uuid, uuid, timestamptz)": set(),
    "private.purge_invite_link(timestamptz, integer)": set(),
    "public.prend_un_creneau_invitation(text, bytea, integer, integer)": {"popote_api", "service_role"},
    "public.consomme_invitation(bytea)": {"service_role"},
    "public.rend_invitation(uuid)": {"service_role"},
    "public.termine_invitation(uuid, uuid)": {"service_role"},
    "public.reserve_reprise(bytea)": {"service_role"},
    "public.libere_reprise(bytea, uuid)": {"service_role"},
    "public.efface_mes_donnees()": {"authenticated"},
    "public.efface_mes_donnees_avec_bilan()": {"authenticated"},
    "public.quitte_le_foyer()": {"authenticated"},
    "public.ma_sortie()": {"authenticated"},
    "public.retire_un_membre(bytea, uuid)": {"authenticated"},
    "public.arc_corrigible(uuid, uuid)": {"authenticated"},
    "public.tg_recipe_proprietaire()": set(),
    "public.places_du_foyer()": {"authenticated"},
    "private.revoque_les_liens_de(uuid)": set(),
    "private.ferme_toutes_les_sessions_de(uuid)": set(),
    "private.sort_du_foyer(uuid)": set(),
    "private.efface_le_compte(uuid, boolean)": set(),
    "private.export_de_la_personne(uuid)": set(),
    "private.qui_exporte()": set(),
    "private.limite_d_export(integer)": set(),
    "private.cle_d_export(text, jsonb)": set(),
    "private.mes_donnees(uuid)": set(),
    "public.mon_export_donnees(text, text, integer)": {"authenticated"},
    "public.mon_export_sessions(timestamptz, uuid, integer)": {"authenticated"},
    "public.mon_export_evenements(bigint, integer)": {"authenticated"},
    "public.mon_export_cles(timestamptz, uuid, integer)": {"authenticated"},
    "public.mon_export_mails(timestamptz, uuid, integer)": {"authenticated"},
    "public.mon_export_sortie()": {"authenticated"},
    "public.mon_export_compte()": {"authenticated"},
    "public.mon_export_index()": {"authenticated"},
    "public.mon_export_assistant_fils(timestamptz, uuid, integer)": {"authenticated"},
    "public.mon_export_assistant_faits(timestamptz, uuid, integer)": {"authenticated"},
    "public.mon_export_assistant_usage(timestamptz, uuid, integer)": {"authenticated"},
    "public.mon_export_assistant_retours(timestamptz, uuid, integer)": {"authenticated"},
    "public.mon_export_assistant_phrases(timestamptz, uuid, integer)": {"authenticated"},
    "public.mon_export_assistant_index()": {"authenticated"},
    "private.inscrit_a_export(regclass, text, name[], text)": set(),
    "private.requete_d_export(text, integer)": {"authenticated"},
    "private.comptes_d_export()": {"authenticated"},
    "public.mon_export_table(text, text, integer)": {"authenticated"},
    "public.mon_export_index_du_foyer()": {"authenticated"},
    "public.mon_export_reglages()": {"authenticated"},
    "private.tg_profil_avant_deplacement()": set(),
    "private.tg_profil_avant_insertion()": set(),
    "private.tg_profil_avant_suppression()": set(),
    "private.tg_profil_garde_le_role()": set(),
    "private.tg_profil_promeut_le_suivant()": set(),
    "private.tg_profil_controle_un_owner()": set(),
    "public.comptes_a_supprimer(integer)": {"service_role"},
    "public.departs_a_traiter(integer)": {"service_role"},
    "public.met_en_file_le_rappel_de_depart(uuid)": {"service_role"},
    "public.efface_un_compte_expire(uuid)": {"service_role"},
    "public.etat_des_departs()": {"service_role"},
    "public.etat_de_la_file()": {"service_role"},
    "public.appelle_les_departs()": set(),
    "private.efface_les_departs_arme()": set(),
    "private.signe_interne(text, text, bytea, text, bigint)": set(),
    "private.releve_les_departs()": set(),
    "public.lit_une_invitation(bytea)": {"service_role"},
    "private.lit_une_invitation(bytea, timestamptz)": set(),
    "public.demande_un_code_d_invitation(bytea, uuid, bytea, bytea)": {"service_role"},
    "private.demande_un_code_d_invitation(bytea, uuid, bytea, bytea, timestamptz)": set(),
    "public.verifie_un_code_d_invitation(bytea, uuid, bytea, bytea)": {"service_role"},
    "private.verifie_un_code_d_invitation(bytea, uuid, bytea, bytea, timestamptz)": set(),
    "public.compte_pour_acceptation(text)": {"service_role"},
    "public.adresse_d_une_invitation(bytea)": {"service_role"},
    (
        "public.accepte_invitation"
        "(bytea, uuid, text, bytea, text, text, bytea, uuid, bytea, bytea, boolean, text)"
    ): {"service_role"},
    (
        "private.accepte_invitation"
        "(bytea, uuid, text, bytea, text, text, bytea, uuid, bytea, bytea, boolean, text, timestamptz)"
    ): set(),
    (
        "public.prend_les_creneaux_de_demande"
        "(bytea, bytea, bytea, integer, integer, integer, integer, integer)"
    ): {"popote_api"},
    "public.prend_un_envoi(integer, integer)": {"popote_api"},
    "public.demande_un_code(text, bytea, uuid, bytea, bytea, text)": {"popote_api"},
    (
        "private.prend_les_creneaux_de_demande"
        "(bytea, bytea, bytea, integer, integer, integer, integer, integer, timestamptz)"
    ): set(),
    "private.prend_un_envoi(integer, integer, timestamptz)": set(),
    "private.purge_login_code(timestamptz, integer)": set(),
    "public.verrouille_la_personne(uuid, bytea)": {"popote_api", "service_role"},
    "private.verrouille_la_personne(uuid, bytea, timestamptz)": set(),
    "public.lit_la_session(bytea)": {"popote_api", "service_role"},
    "private.lit_la_session(bytea, timestamptz)": set(),
    "public.la_session_est_fermee(bytea)": {"popote_api"},
    "public.raison_du_refus_de_session(bytea)": {"popote_api"},
    "public.note_l_activite_de_la_session(bytea)": {"popote_api"},
    "private.note_l_activite_de_la_session(bytea, timestamptz)": set(),
    "public.ouvre_la_session(uuid, bytea, text, text, bytea, text)": {"popote_api"},
    "public.ouvre_une_session_par_code(uuid, bytea, bytea, bytea, text, text, bytea, text)": {"popote_api"},
    "private.ouvre_la_session(uuid, bytea, text, text, bytea, text, timestamptz)": set(),
    (
        "private.ouvre_une_session_par_code(uuid, bytea, bytea, bytea, text, text, bytea, timestamptz, text)"
    ): set(),
    "private.personne_peut_entrer(uuid)": set(),
    "public.mon_identifiant_webauthn(bytea)": {"authenticated"},
    "public.mes_identifiants_de_cle()": {"authenticated"},
    "public.cree_un_defi(bytea, text, bytea)": {"authenticated"},
    "public.consomme_un_defi(bytea, text, bytea)": {"authenticated"},
    "private.session_du_jeton(uuid, bytea)": set(),
    (
        "public.enregistre_une_cle"
        "(bytea, bytea, bytea, bigint, text[], boolean, boolean, boolean, uuid, text, text)"
    ): {"authenticated"},
    "private.cree_un_defi(uuid, uuid, text, bytea, timestamptz)": set(),
    "private.consomme_un_defi(uuid, uuid, text, bytea, timestamptz)": set(),
    (
        "private.enregistre_une_cle"
        "(uuid, uuid, bytea, bytea, bigint, text[], boolean, boolean, boolean, uuid, text, text, timestamptz)"
    ): set(),
    "private.purge_webauthn_challenge(timestamptz, integer)": set(),
    "public.mes_appareils(integer, timestamptz, uuid)": {"authenticated"},
    "public.mes_cles()": {"authenticated"},
    "public.cle_de_ma_session(bytea)": {"authenticated"},
    "public.renomme_ma_cle(uuid, text)": {"authenticated"},
    "public.supprime_ma_cle(bytea, uuid, text)": {"authenticated"},
    "private.supprime_ma_cle(uuid, uuid, uuid, text, timestamptz)": set(),
    "public.cree_un_defi_anonyme(bytea, integer)": {"popote_api"},
    "public.consomme_un_defi_anonyme(bytea)": {"popote_api"},
    "public.prend_un_creneau_de_cle(text, bytea, integer, integer, integer)": {"popote_api"},
    "public.cle_pour_connexion(bytea, bytea)": {"popote_api"},
    (
        "public.ouvre_une_session_par_cle"
        "(uuid, bigint, bigint, boolean, boolean, bytea, text, text, bytea, text)"
    ): {"popote_api"},
    "private.cree_un_defi_anonyme(bytea, integer, timestamptz)": set(),
    "private.consomme_un_defi_anonyme(bytea, timestamptz)": set(),
    "private.cle_pour_connexion(bytea, bytea, timestamptz)": set(),
    (
        "private.ouvre_une_session_par_cle"
        "(uuid, bigint, bigint, boolean, boolean, bytea, text, text, bytea, timestamptz, text)"
    ): set(),
    "private.budget_garde_le_plan()": set(),
    "private.budget_garde_la_place()": set(),
    "private.budget_garde_la_charge()": set(),
    "private.budget_avance_la_version()": set(),
    "private.budget_avance_la_version_d_une_charge()": set(),
    "private.budget_peut_dire_le_revenu(uuid, uuid, timestamptz, uuid)": set(),
    "private.budget_accord(boolean)": set(),
    "private.budget_lie_les_membres(uuid, uuid)": set(),
    "private.budget_etat_banque(uuid, uuid, timestamptz)": set(),
    "private.budget_acces_remplace(uuid)": set(),
    "private.budget_etat_operations(uuid, uuid, date)": set(),
    "private.budget_etat_avances(uuid, uuid, date)": set(),
    "private.budget_etat_du_point(uuid, date, timestamptz)": set(),
    "private.budget_etat_du_reste(uuid, uuid, timestamptz)": set(),
    "private.budget_etat_du_perso(uuid, uuid)": set(),
    "private.budget_jours_d_acces(timestamptz, timestamptz)": set(),
    "private.budget_etat_de_l_acces(text, timestamptz, timestamptz)": set(),
    "private.budget_fraicheur(timestamptz, timestamptz)": set(),
    "private.budget_montant(bigint)": set(),
    "private.budget_prenom_de_place(uuid)": set(),
    "private.budget_uuids(jsonb)": set(),
    "private.budget_la_bulle(jsonb)": set(),
    "private.budget_la_tuile(jsonb)": set(),
    "private.budget_virement_a_dire(jsonb)": set(),
    "private.budget_lignes_lues(uuid, date, uuid[])": set(),
    # 0916 : la dépense d'un poste sur son cycle, pour le gardé d'un poste qui ne tombe pas chaque mois.
    "private.budget_depense_du_poste(uuid, uuid, date, date)": set(),
    "private.budget_oublie_les_comptes_laisses()": set(),
    "private.budget_cree_la_lecture(uuid, uuid, uuid, uuid, text, boolean, timestamptz)": set(),
    "private.budget_apres_une_lecture(uuid, uuid, uuid[])": set(),
    "private.budget_garde_l_operation()": set(),
    "private.budget_garde_le_rattachement()": set(),
    "private.budget_garde_le_solde()": set(),
    "private.budget_debranche_la_connexion(uuid, boolean)": set(),
    "private.budget_efface_les_donnees_lues(uuid, boolean)": set(),
    "private.budget_coupe_l_acces_de(uuid)": set(),
    "private.budget_apres_un_depart(uuid)": set(),
    "private.budget_egaux_en_temps_constant(bytea, bytea)": set(),
    "private.budget_expire_les_demandes(uuid, timestamptz)": set(),
    "private.budget_ferme_la_session(uuid)": set(),
    "private.budget_ferme_une_session_recue(uuid, smallint, bytea)": set(),
    "private.budget_resultat_du_choix(budget_bank_connection, boolean)": set(),
    "private.budget_garde_la_connexion()": set(),
    "private.budget_garde_le_compte()": set(),
    "private.budget_garde_le_demandeur()": set(),
    "private.budget_garde_le_donneur()": set(),
    "private.budget_garde_le_titulaire()": set(),
    "private.budget_virements_lus(uuid, date, uuid, date, date)": set(),
    # 0917 : les virements des mois passés encore dus, et ceux dont le point d'un mois attend l'arrivée.
    "private.budget_virements_en_retard(uuid, uuid, date, date, boolean)": set(),
    "private.budget_virements_qui_manquent(uuid, date, uuid, timestamptz)": set(),
    "private.budget_etat_calcule(uuid, uuid, timestamptz)": set(),
    # 0915 : sans banque, un virement annoncé tient lieu de reçu dans les lectures de `budget_etat_calcule`.
    "private.budget_tenu_pour_recu(jsonb, boolean)": set(),
    # 1253 : sans banque, le reste d'un mois fini encore sur le joint compte dans `budget_etat_calcule`.
    "private.budget_reste_sur_le_joint(uuid, date)": set(),
    # Les lectures planifiées et la file de fermeture (0204) : la passe les appelle en service.
    "private.budget_creneau(timestamptz)": set(),
    "private.budget_lectures_dues(timestamptz)": set(),
    "private.budget_travail_du_depuis(timestamptz)": set(),
    "private.budget_reveille_la_lecture()": set(),
    "private.budget_purge_la_banque()": set(),
    "public.budget_lectures_du_jour(timestamptz, integer)": {"service_role"},
    "public.budget_prend_les_fermetures(timestamptz, integer)": {"service_role"},
    "public.budget_note_la_fermeture(uuid, boolean, timestamptz)": {"service_role"},
    "public.budget_bilan_des_lectures(timestamptz)": {"service_role"},
    "public.budget_etat_du_reveil(timestamptz)": {"service_role"},
    "private.etat_monde_budget(uuid, uuid, timestamptz, date, text)": set(),
    "private.budget_change_l_autre(uuid, jsonb, jsonb, uuid)": set(),
    "public.budget_etat()": {"authenticated"},
    "private.budget_garde_la_regle()": set(),
    "private.budget_retient_une_regle(uuid, text, text, uuid, uuid, text, uuid)": set(),
    "public.budget_oublie_une_regle(uuid)": {"authenticated"},
    "private.budget_ops_du_foyer(uuid)": set(),
    "private.budget_normalise(text)": set(),
    "private.budget_motif(text)": set(),
    "private.budget_motif_valide(text)": set(),
    "private.budget_mots_utiles(text)": set(),
    "private.budget_contient(text, text)": set(),
    "private.budget_enseignes()": set(),
    "private.budget_est_un_virement(text)": set(),
    "private.budget_classe(text, bigint, jsonb, jsonb, jsonb)": set(),
    "private.budget_point_valide(uuid, date)": set(),
    "private.budget_reconnait_un_virement(uuid, uuid[])": set(),
    "private.budget_apres_classement(uuid, uuid, text, timestamptz)": set(),
    "private.budget_mois_compte(uuid, date)": set(),
    "private.budget_classe_les_operations(uuid, uuid[])": set(),
    "private.budget_etiquettes_permises(uuid, bigint)": set(),
    "public.budget_choix_d_etiquette(uuid)": {"authenticated"},
    "public.budget_etiquette_une_operation(uuid, text, uuid, boolean, integer)": {"authenticated"},
    "public.budget_valide_les_operations(jsonb)": {"authenticated"},
    "private.budget_garde_la_charge_du_perimetre()": set(),
    "private.budget_ops_perso_de(uuid, uuid)": set(),
    "private.budget_classe_perso(text, bigint, jsonb, jsonb, jsonb, jsonb)": set(),
    "private.budget_retient_une_regle_perso(uuid, uuid, text, text, uuid, text)": set(),
    "private.budget_extrait_les_regles_perso(uuid, uuid, uuid)": set(),
    "private.budget_classe_le_perso(uuid, uuid, uuid[])": set(),
    "private.budget_etiquettes_perso(uuid, uuid, bigint)": set(),
    "public.budget_corrige_une_operation_perso(uuid, text, uuid, boolean, integer)": {"authenticated"},
    "public.budget_mon_compte(uuid, date)": {"authenticated"},
    "private.budget_theme_de_pastille(text)": set(),
    "private.budget_code_d_enseigne(text)": set(),
    "private.budget_classe_pour_le_foyer(uuid, text, bigint)": set(),
    "private.budget_classe_pour_soi(uuid, uuid, text, bigint)": set(),
    "public.budget_propose_une_charge_perso(uuid, uuid)": {"authenticated"},
    "public.budget_valide_une_suggestion(uuid, text, bigint, text, smallint, smallint)": {"authenticated"},
    "public.budget_ecarte_une_suggestion(uuid)": {"authenticated"},
    "public.budget_repond_pour_le_foyer(uuid, text)": {"authenticated"},
    "public.budget_note_une_avance(uuid, uuid, date, jsonb, text, uuid)": {"authenticated"},
    "private.budget_virement_du_montant(uuid, date, bigint)": set(),
    "private.budget_virement_vise(uuid, date, bigint)": set(),
    "private.budget_compte_un_credit(uuid, bigint, date)": set(),
    "private.budget_compte_le_virement()": set(),
    "public.budget_attribue_un_virement(uuid, uuid)": {"authenticated"},
    "private.budget_garde_le_rappel()": set(),
    "private.budget_virement_lu(uuid, uuid, uuid, timestamptz)": set(),
    "public.budget_annonce_le_virement(uuid, integer)": {"authenticated"},
    "public.budget_retire_l_annonce(uuid, integer)": {"authenticated"},
    "private.budget_marque_annonce(uuid, text)": set(),
    "private.budget_rend_au_classement(uuid, uuid, uuid[])": set(),
    "private.budget_mois_du_virement_perso(date)": set(),
    "private.budget_rapprochement_par_libelle()": set(),
    "private.budget_rapproche_un_virement_perso(uuid, uuid, uuid[])": set(),
    "public.budget_attend_le_credit(text, date)": {"authenticated"},
    "public.budget_repond_au_lien(uuid, text)": {"authenticated"},
    "public.budget_rappelle_le_virement(uuid)": {"authenticated"},
    "public.budget_demarre()": {"authenticated"},
    "public.budget_pose_une_place(uuid, text)": {"authenticated"},
    "public.budget_lie_mon_siege()": {"authenticated"},
    "public.budget_pose_un_revenu(uuid, bigint, integer)": {"authenticated"},
    "public.budget_avance_le_brouillon(integer, jsonb)": {"authenticated"},
    "public.budget_accepte(integer)": {"authenticated"},
    "private.budget_charge_en_json(public.budget_charge)": set(),
    "private.budget_prochain_virement_de(uuid, uuid, date)": set(),
    "private.budget_recalcule_un_virement(uuid, uuid, date)": set(),
    "private.budget_rattache_l_avance(uuid, timestamp with time zone)": set(),
    "private.budget_rend_l_avance(public.budget_advance)": set(),
    "private.budget_lignes_valides(jsonb)": set(),
    "private.budget_lignes_d_avance(jsonb)": set(),
    "private.budget_avance_en_json(public.budget_advance)": set(),
    "private.budget_repete_les_avances(uuid, date, timestamp with time zone)": set(),
    "public.budget_note_une_avance(uuid, uuid, date, jsonb, text)": {"authenticated"},
    "public.budget_note_une_depense(uuid, uuid, date, uuid, bigint)": {"authenticated"},
    "public.budget_confirme_une_avance(uuid)": {"authenticated"},
    "public.budget_annule_une_avance(uuid)": {"authenticated"},
    "public.budget_rembourse_une_avance(uuid)": {"authenticated"},
    "public.budget_regle_une_avance(uuid, boolean, integer)": {"authenticated"},
    "private.budget_reconnait_un_double_paiement(uuid, uuid[])": set(),
    "public.budget_tranche_un_double_paiement(uuid, text, integer)": {"authenticated"},
    "private.budget_le_joint(uuid, timestamp with time zone)": set(),
    "private.budget_point_du(uuid, timestamp with time zone)": set(),
    "private.budget_ouvre_le_point(uuid, date, timestamp with time zone)": set(),
    "private.budget_parts_du_manque(public.budget_month, bigint, uuid)": set(),
    "public.budget_lit_le_point(date)": {"authenticated"},
    "private.budget_hausse_engagee(uuid)": set(),
    "private.budget_leve_la_decision(uuid, uuid, timestamp with time zone)": set(),
    "public.budget_decide_le_manque(date, text, integer)": {"authenticated"},
    "public.budget_valide_le_point(date, integer)": {"authenticated"},
    "private.budget_hausses_au_dela_du_manque(uuid, date)": set(),
    "private.budget_depenses_du_mois(uuid, date)": set(),
    "public.budget_purge_les_operations(timestamp with time zone, integer)": {"service_role"},
    "public.budget_efface_le_foyer_d_essai(uuid)": {"service_role"},
    "private.budget_garde_le_reste()": set(),
    "private.budget_parts_du_reste_du_mois(public.budget_month, bigint)": set(),
    "private.budget_reste_en_json(public.budget_leftover, uuid)": set(),
    "private.budget_ouvre_le_reste(uuid, date, bigint, timestamp with time zone)": set(),
    "private.budget_parts_non_reprises(uuid, date)": set(),
    "public.budget_reste_courant()": {"authenticated"},
    "private.budget_garde_la_part()": set(),
    "private.budget_decide_le_reste(uuid, text, boolean, timestamp with time zone)": set(),
    "public.budget_propose_un_reste(uuid, text, boolean, integer)": {"authenticated"},
    "private.budget_reponse_au_reste(public.budget_proposal, text, uuid, timestamp with time zone)": set(),
    "private.budget_reste_en_cours(uuid, timestamp with time zone)": set(),
    "public.budget_propose_la_regle_du_reste(text)": {"authenticated"},
    "private.budget_reprise_du_reste()": set(),
    "private.budget_refus_de_charge(text, text, smallint, bigint, text, smallint, text)": set(),
    "private.budget_ferme_les_propositions(uuid, uuid, timestamp with time zone)": set(),
    "private.budget_part_en_bps(bigint[], integer)": set(),
    "public.budget_reglages()": {"authenticated"},
    "private.budget_libelle_pour_popote(uuid, text)": set(),
    "private.budget_operations_pour_popote(uuid, uuid, date, uuid, integer)": set(),
    "public.budget_lit_etat()": {"authenticated"},
    "public.budget_lit_postes(date)": {"authenticated"},
    "public.budget_lit_operations(date, uuid, integer)": {"authenticated"},
    "public.budget_lit_virements()": {"authenticated"},
    "public.budget_lit_avances()": {"authenticated"},
    "public.budget_lit_charges()": {"authenticated"},
    "public.budget_lit_perso(uuid, date, integer)": {"authenticated"},
    "public.budget_etiquette_une_operation(uuid, uuid, text, uuid, boolean, integer)": {"authenticated"},
    "public.budget_corrige_une_operation_perso(uuid, uuid, text, uuid, boolean, integer)": {"authenticated"},
    "public.budget_propose_un_reste(uuid, uuid, text, boolean, integer)": {"authenticated"},
    (
        "public.budget_pose_une_charge(uuid, text, uuid, text, text, smallint, bigint, text, smallint, text,"
        " boolean)"
    ): {"authenticated"},
    "public.budget_corrige_une_charge(uuid, integer, jsonb, uuid)": {"authenticated"},
    "public.budget_modifie_une_charge(uuid, uuid, integer, jsonb)": {"authenticated"},
    "public.budget_retire_une_charge(uuid, integer)": {"authenticated"},
    "public.budget_totaux()": {"authenticated"},
    "private.budget_prenom_valide(text)": set(),
    "private.budget_instantane(uuid)": set(),
    "private.budget_poids(text, bigint[], bigint[])": set(),
    "private.budget_extrait_les_regles(uuid, date)": set(),
    "private.budget_ce_qui_manque(uuid)": set(),
    "private.budget_decale_le_debut(uuid, date)": set(),
    "public.budget_options_de_partage(integer)": {"authenticated"},
    "public.budget_choisit_le_partage(integer, text, integer)": {"authenticated"},
    "public.budget_valide_le_budget(integer)": {"authenticated"},
    "public.budget_mois_courant()": {"authenticated"},
    "private.budget_garde_l_echeance()": set(),
    "private.budget_garde_les_echeances_du_plan()": set(),
    "private.budget_theme_de_l_ancien(text)": set(),
    "public.budget_reprend_l_ancien()": {"authenticated"},
    "private.budget_autorise(text, boolean)": set(),
    "private.budget_garde_le_mois()": set(),
    "private.budget_garde_la_ligne()": set(),
    "private.budget_garde_le_virement()": set(),
    "private.budget_garde_la_deduction()": set(),
    "private.budget_applique_les_avances(uuid, uuid, date)": set(),
    "private.budget_decision_du_point(uuid, uuid, date)": set(),
    "private.budget_clot_le_mois(uuid, date, timestamp with time zone)": set(),
    "private.budget_poids_de(jsonb)": set(),
    "private.budget_lignes_du_mois(uuid, date, jsonb, boolean)": set(),
    "private.budget_collecte(uuid, uuid, bigint, date, date)": set(),
    "private.budget_virements_du_mois(uuid, date, jsonb, bigint, bigint)": set(),
    "private.budget_peut_virer(uuid, date)": set(),
    "private.budget_fige_le_mois(uuid, date, timestamp with time zone, boolean)": set(),
    "private.budget_prepare_les_virements(uuid, date, timestamp with time zone)": set(),
    "private.budget_prepare_si_du(uuid, timestamp with time zone)": set(),
    "private.budget_prevision(uuid, date, jsonb)": set(),
    "private.budget_apres_la_baseline()": set(),
    "private.budget_efface_les_revenus_des_mois()": set(),
    "private.budget_garde_le_coussin()": set(),
    "private.budget_garde_la_proposition()": set(),
    "private.budget_efface_les_revenus_des_propositions()": set(),
    "private.budget_mois_d_effet(uuid)": set(),
    "private.budget_parts_du(jsonb)": set(),
    "private.budget_a_une_proposition(uuid)": set(),
    "private.budget_signature_des_charges(jsonb)": set(),
    "private.budget_adopte_le_plan(uuid)": set(),
    "private.budget_restaure_la_baseline(uuid)": set(),
    "private.budget_pose_un_changement(uuid, uuid, jsonb)": set(),
    "private.budget_ma_place(uuid, uuid)": set(),
    "private.budget_reponse_du_point(uuid, text, uuid)": set(),
    "private.budget_proposition_en_json(public.budget_proposal, uuid)": set(),
    "public.budget_repond_a_une_proposition(uuid, text)": {"authenticated"},
    "public.budget_retire_une_proposition(uuid)": {"authenticated"},
    "public.budget_proposition_courante()": {"authenticated"},
    "private.budget_refus_a_lire(uuid, uuid)": set(),
    "private.budget_refus_a_lire_parmi(uuid, uuid, text[], text[])": set(),
    "private.budget_refus_de_la_regle(uuid, uuid)": set(),
    "public.budget_prend_acte_du_refus(uuid)": {"authenticated"},
    "private.budget_ouvre_le_mois(uuid, date, timestamp with time zone)": set(),
    "private.budget_tourne_le_calendrier(timestamp with time zone)": set(),
    "public.budget_virements_prevus(date)": {"authenticated"},
    "public.budget_prochain_virement(uuid, date)": {"authenticated"},
    "private.purge_defis_anonymes(timestamptz, integer)": set(),
    "public.demande_un_code_de_reauth(bytea, uuid, bytea, bytea, text)": {"popote_api"},
    "public.consomme_un_code_de_reauth(bytea, uuid, bytea, bytea, text)": {"popote_api"},
    "public.consomme_un_defi_de_reauth(bytea, bytea)": {"popote_api"},
    "public.marque_la_reauth_par_cle(bytea, uuid, bigint, bigint, boolean, boolean, text)": {"popote_api"},
    "private.demande_un_code_de_reauth(bytea, uuid, bytea, bytea, timestamptz, text)": set(),
    "private.consomme_un_code_de_reauth(bytea, uuid, bytea, bytea, timestamptz, text)": set(),
    "private.consomme_un_defi_de_reauth(bytea, bytea, timestamptz)": set(),
    (
        "private.marque_la_reauth_par_cle(bytea, uuid, bigint, bigint, boolean, boolean, timestamptz, text)"
    ): set(),
    "public.prend_les_mails(integer, uuid[])": {"popote_api"},
    "public.confirme_l_envoi(uuid, uuid, text)": {"popote_api"},
    "public.echec_d_envoi(uuid, uuid)": {"popote_api"},
    "public.remet_en_file(uuid)": {"popote_api"},
    "public.remet_en_file_les_abandonnes(timestamptz)": {"popote_api"},
    "private.met_en_file(text, uuid, uuid[], jsonb, text, timestamptz)": set(),
    "private.prend_les_mails(integer, uuid[], timestamptz)": set(),
    "private.echec_d_envoi(uuid, uuid, timestamptz)": set(),
    "private.remet_en_file(uuid, timestamptz)": set(),
    "private.remet_en_file_les_abandonnes(timestamptz, timestamptz, integer)": set(),
    "private.efface_les_mails_de(uuid)": set(),
    "private.tg_efface_les_mails()": set(),
    "private.purge_mail_outbox(timestamptz, integer)": set(),
    "private.purge_mail_outbox()": set(),
    # Le quota de l'assistant (0310, I4a) : réserver et régler à `popote_api` seul ; l'expiration à pg_cron.
    "private.ia_taux_change_ajout_seulement()": set(),
    "private.ia_taux_courant(timestamptz)": set(),
    "private.ia_fenetres(timestamptz)": set(),
    "private.ia_reserve(uuid, uuid, bigint)": {"popote_api"},
    "private.ia_impute(ia_reservation, bigint, text)": set(),
    "private.ia_regle(uuid, bigint)": {"popote_api"},
    "private.ia_reserve_expirees()": set(),
    "private.efface_ia_quota(uuid)": set(),
    # La trace des appels (0311, I4d) : écrire à `popote_api` seul ; le départ et la purge, à personne.
    "private.ia_trace_appel(uuid, text, text, text, text, text, text, text, boolean, integer, text, integer,"
    " integer, integer, integer, bigint, bigint, bigint, integer, text)": {"popote_api"},
    "private.efface_ia_appel(uuid)": set(),
    "private.ia_appel_purge()": set(),
    # Le chemin d'un tour (0560, I14c) : la trace qui nomme son tour et chaque pas, à `popote_api` seul.
    "private.ia_trace_appel(uuid, text, text, text, text, text, text, text, boolean, integer, text, integer,"
    " integer, integer, integer, bigint, bigint, bigint, integer, text, uuid)": {"popote_api"},
    "private.ia_trace_le_pas(uuid, text, text, integer, integer, integer)": {"popote_api"},
    # « Ce n'est pas ça » (0561, I14c) : noter à `popote_api` seul ; la purge, à personne.
    "private.ia_note_un_retour(uuid, uuid, uuid, uuid, text, boolean, text, text)": {"popote_api"},
    "private.ia_purge_les_retours()": set(),
    # Le jeu privé (0562, I14c) : retirer son accord à `popote_api` seul ; la sortie et le ménage, à personne.
    "private.ia_retire_mon_accord(uuid, uuid)": {"popote_api"},
    "private.ia_verrouille_le_jeu_prive()": set(),
    "private.ia_sort_les_phrases(integer)": set(),
    "private.ia_retire_les_phrases()": set(),
    "private.ia_phrase_gardee(uuid, uuid)": set(),
    # Les compteurs de maillon (0312, I4c) : publier, réserver, régler, recaler et marquer à `popote_api`
    # seul ; les fenêtres, les quantités, l'imputation et l'expiration, à personne.
    "private.ia_publie_les_chaines(text, text, jsonb, jsonb)": {"popote_api"},
    "private.ia_maillon_reserve(text, jsonb)": {"popote_api"},
    "private.ia_maillon_regle(text, uuid, jsonb)": {"popote_api"},
    "private.ia_maillon_recale(text, text, text, bigint, timestamptz, text)": {"popote_api"},
    "private.ia_maillon_marque(text, text, timestamptz, text)": {"popote_api"},
    "private.ia_maillon_fenetre(text, text, timestamptz)": set(),
    "private.ia_maillon_quantites(jsonb)": set(),
    "private.ia_maillon_impute(uuid[], jsonb)": set(),
    "private.ia_maillon_expire()": set(),
    # Le routeur (0313, I17b) : lire l'état de la route, rétablir un maillon, solder à zéro (`popote_api`).
    "private.ia_route_etat(text[], text[])": {"popote_api"},
    "private.ia_maillon_retablit(text)": {"popote_api"},
    "private.ia_solde_nul()": {"popote_api"},
    # Le cache de résultats (0314, I17c) : lire, garder et valider à `popote_api` seul ; l'appartenance, le
    # départ et la purge, à personne.
    "private.ia_cache_lit(uuid, uuid, text)": {"popote_api"},
    "private.ia_cache_garde(uuid, uuid, text, text, text, text, jsonb, text, text)": {"popote_api"},
    "private.ia_cache_valide(uuid, uuid, text, text)": {"popote_api"},
    "private.ia_cache_membre(uuid, uuid)": set(),
    "private.efface_ia_cache(uuid)": set(),
    "private.ia_cache_purge()": set(),
    # Le réglage de modèle (0315, I17d) : les membres le lisent et le changent, sous la connexion de l'API
    # seulement (la fonction refuse toute autre) ; le routeur le lit (`popote_api`).
    "public.ia_reglage_du_foyer()": {"authenticated"},
    "public.ia_choisis_le_prereglage(text)": {"authenticated"},
    "public.ia_choisis_le_premier(text, text)": {"authenticated"},
    "private.ia_reglage_lit(uuid, uuid)": {"popote_api"},
    "private.ia_reglage_qui()": set(),
    "private.ia_reglage_tient(uuid)": set(),
    "private.ia_reglage_ecrit(uuid, uuid, text, jsonb)": set(),
    # Les alertes (0316, I17g) : le routeur les lève et surveille ; le propriétaire seul recharge et remet.
    "private.ia_alerte_leve(text, text, text)": {"popote_api"},
    "private.ia_surveille(text)": {"popote_api"},
    "private.ia_surveille(text, text)": {"popote_api"},
    "private.ia_derive_evalue(text)": set(),
    "private.tg_ia_alerte_previent_le_proprietaire()": set(),
    "private.ia_solde_evalue()": set(),
    "private.ia_cout_evalue(text)": set(),
    "private.ia_recharge(bigint)": set(),
    "private.ia_remet_le_maillon(text)": set(),
    # Le rapport de la semaine (0563, I14c) : le compte administrateur seul ouvre et résout ses alertes.
    "private.ia_alertes_de_la_semaine(boolean, boolean, text[])": set(),
    # L'état de l'assistant (0317, I2a) : le fil, ses tours et ses blocs ne s'écrivent que par l'API, avec la
    # personne et le foyer de la session ; l'aide qui tient le fil, à personne.
    "private.ia_fil_du_membre(uuid, uuid, uuid)": set(),
    "private.ia_cree_le_fil(uuid, uuid)": {"popote_api"},
    "private.ia_ouvre_tour(uuid, uuid, uuid, uuid, text, text)": {"popote_api"},
    "private.ia_renouvelle_le_bail(uuid, uuid, uuid, uuid)": {"popote_api"},
    "private.ia_cree_le_bloc(uuid, uuid, uuid, uuid, text, jsonb, boolean)": {"popote_api"},
    "private.ia_modifie_le_bloc(uuid, uuid, uuid, uuid, integer, jsonb, boolean, text)": {"popote_api"},
    "private.ia_prend_la_conclusion(uuid, uuid, uuid)": {"popote_api"},
    "private.ia_ferme_le_tour(uuid, uuid, uuid, uuid, uuid, text, text, jsonb, uuid)": {"popote_api"},
    "private.ia_expire_les_blocs()": {"popote_api"},
    # L'effacement et la purge de l'assistant (0318, I2b) : le départ, la nuit et la restauration, à personne.
    "private.ia_efface_les_fils(uuid[])": set(),
    "private.efface_l_ia_de(uuid)": set(),
    "private.efface_l_ia_du_profil()": set(),
    "private.ia_reefface()": set(),
    "private.ia_purge()": set(),
    # L'effacement d'un fil demandé par la personne (0319, I9a) : par l'API, avec la personne de la session.
    "private.ia_efface_le_fil(uuid, uuid, uuid)": {"popote_api"},
    # La limite de l'assistant (0323, I4b) : les membres lisent la leur (P9) ; l'état du foyer et le reste en
    # pourcentage, à personne (X1, plus bas, non plus : ses appelants sont `security definer`).
    "public.ia_limite()": {"authenticated"},
    "private.ia_etat_de_popote(uuid, timestamptz)": set(),
    "private.ia_reste_en_pourcentage(bigint, bigint)": set(),
    # Le plafond de la voix (0351, J2) : la route de la voix compte une réponse dite, par `base.connexion()`.
    "private.ia_dit_une_reponse(uuid)": {"popote_api"},
    # La mémoire longue (0324, I11a) : un fait ne s'écrit que par la validation d'un bloc (`security definer`,
    # I13b) ; l'API le corrige et le supprime avec la personne et le foyer de la session ; la revue, à
    # personne.
    "private.ia_fait_admis(text, uuid, text)": set(),
    "private.ia_fait_plafond()": set(),
    "private.ia_tient_le_membre(uuid, uuid)": set(),
    "private.ia_objet_du_fait(text, jsonb)": set(),
    "private.ia_enregistre_le_fait(uuid, uuid, uuid)": set(),
    "private.ia_corrige_un_fait(uuid, uuid, uuid, integer, jsonb, text)": {"popote_api"},
    "private.ia_supprime_un_fait(uuid, uuid, uuid)": {"popote_api"},
    "private.ia_purge_les_faits()": set(),
    # 0327 (I11d) : ce que la portée tient déjà, lu sous la session de la personne (`security invoker`).
    "public.ia_lit_le_fait(text, text, uuid, text)": {"authenticated"},
    # 0329 (I17f) : les allergies du foyer de la personne, sans paramètre de foyer.
    "private.ia_allergies_du_contexte()": {"authenticated"},
    # 0582 (I5c) : la journée de `moi` ou de `l_autre`, prise des projections de l'écran « Aujourd'hui ».
    "private.ia_journee_lue(date, text)": {"authenticated"},
    # La validation d'un bloc (0326, I13b1) : sous la session de la personne ; la traduction des lignes, à
    # personne (la validation, `security definer`, l'appelle en propriétaire).
    "public.ia_valide_le_bloc(uuid, uuid, integer, text, date, text)": {"authenticated"},
    "private.ia_lignes_du_recapitulatif(jsonb)": set(),
    # 0470 (I20) : le brouillon des charges, lu sous la session ; la pose des charges, à personne (la
    # validation l'appelle en propriétaire).
    "public.budget_lit_brouillon()": {"authenticated"},
    "private.ia_charge_de_la_ligne(uuid, bigint)": set(),
    "private.ia_pose_les_charges(uuid, jsonb)": set(),
    # Le reste du jour du maillon qui sert en mode réduit (0328, I17e) : lu par l'API sous la personne.
    "public.ia_reste_du_maillon(text, text)": {"authenticated"},
    "private.inscrit_a_efface(regclass, name)": set(),
    "private.efface_les_donnees_reglages(uuid)": set(),
    "public.mes_preferences(uuid)": {"authenticated"},
    "public.regle_ma_preference(uuid, text, boolean)": {"authenticated"},
    "public.regle_la_preference_de_l_appareil(uuid, text, boolean)": {"authenticated"},
    "private.tg_monte_la_version()": set(),
    "private.tg_complement_change()": set(),
    "private.appareils_du_foyer(uuid)": set(),
    "private.verrouille_mon_foyer()": set(),
    "private.cree_la_cuisine(uuid)": set(),
    "public.ma_cuisine()": {"authenticated"},
    "public.regle_un_appareil(text, boolean, integer, integer)": {"authenticated"},
    "public.regle_le_complement(uuid, integer)": {"authenticated"},
    "public.corrige_un_produit(uuid, jsonb, integer)": {"authenticated"},
    "public.retire_un_produit(uuid, integer)": {"authenticated"},
    "private.declare_un_genre_retenu(text, boolean, integer, text)": set(),
    "private.contenants()": set(),
    "private.unite_est_un_contenant(text)": set(),
    **{
        signature: set()
        # 0540 : les faits (`les_faits`, partagé par `household_fact` et `fact`) et les habitudes.
        for genre in (
            "unit_weight",
            "ingredient_word",
            "step_duration",
            "aisle_order",
            "les_faits",
            "household_fact",
            "fact",
            "habit",
        )
        for signature in (
            f"private.retenu_lit_{genre}(uuid, uuid, text, integer)",
            f"private.retenu_oublie_{genre}(uuid, uuid, uuid)",
            f"private.retenu_restaure_{genre}(uuid, uuid, jsonb)",
        )
    },
    "private.purge_les_oublis_de(uuid)": set(),
    "private.purge_retenu_oubli()": set(),
    "public.retenu_resume()": {"authenticated"},
    "public.retenu_page(text, text, integer)": {"authenticated"},
    "public.retenu_oublie(uuid, text, uuid, boolean)": {"authenticated"},
    "public.retenu_annule_l_oubli(uuid)": {"authenticated"},
    "private.retenu_compte_tout_de_moi(jsonb)": set(),
    "private.retenu_restaure_tout_de_moi(uuid, uuid, jsonb)": set(),
    "public.retenu_oublie_tout_de_moi(uuid)": {"authenticated"},
    "private.allergies_du_foyer(uuid)": set(),
    "private.allergies_connues(uuid)": set(),
    "private.allergenes()": set(),
    "private.ce_que_mange(uuid)": set(),
    "private.verrouille_ma_session(uuid, uuid)": set(),
    "public.ce_que_mange_le_foyer()": {"authenticated"},
    "public.ce_que_je_mange()": {"authenticated"},
    "public.regle_mon_gout(uuid, text, boolean)": {"authenticated"},
    "public.enregistre_mes_allergies(uuid, text[], boolean)": {"authenticated"},
    "public.retire_mes_allergies(uuid)": {"authenticated"},
    # 0270 (Semaine et Frigo, MS1) : les jours d'une part et ses déclencheurs, sous leur propriétaire.
    "private.jour_de_paris(timestamptz)": set(),
    "private.durees_de_garde()": set(),
    "private.jour_limite(text, text, date, date, date)": set(),
    "private.plat_par_defaut(uuid, uuid, uuid, text, date)": set(),
    "private.cuisson_acceptable(date)": set(),
    "private.recette_se_congele(uuid)": set(),
    "private.congelabilite_du_plat(uuid, date, date)": set(),
    "private.tg_portion_a_avant_le_donnee()": set(),
    "private.tg_portion_z_avant_le()": set(),
    "private.tg_portion_zz_version()": set(),
    # 0271 (Semaine et Frigo, MS3) : la case, ses versions, la réservation d'une part, sous leur propriétaire.
    "private.tg_meal_slot_garde_neuf()": set(),
    "private.tg_meal_slot_reservation()": set(),
    "private.tg_meal_extra_version_de_la_case()": set(),
    # 0272 (Semaine et Frigo, MS2) : les états d'une part, ses réservations, « Sors… ».
    "private.etat_de_la_part(text, text, date, date)": set(),
    "private.urgence_de_la_part(text, text, date, date)": set(),
    "private.fin_du_repas(date, text)": set(),
    "private.verrouille_le_repas(uuid, date, text)": set(),
    "private.peut_voir_les_valeurs_de(uuid)": set(),
    "private.parts_reservees(uuid, timestamptz)": set(),
    "private.parts_a_jeter_liees(uuid, timestamptz)": set(),
    "private.parts_a_sortir(uuid, timestamptz)": set(),
    "private.parts_a_manger_aujourdhui(uuid, timestamptz)": set(),
    # 0273 (Semaine et Frigo, MS4a1) : les repas de la semaine, le rattrapage, les repas à remplir.
    "private.repas_effectifs(uuid, date, date, timestamptz)": set(),
    "private.repas_a_rattraper(uuid, timestamptz)": set(),
    "private.repas_vides(uuid, date, integer, timestamptz)": set(),
    # 0274 (Semaine et Frigo, MS4a2) : la semaine en une lecture.
    "public.semaine_etat()": {"authenticated"},
    # 0455 (Semaine et Frigo, MS9) : le bilan, de soi ou de l'autre membre.
    "public.bilan_jours(uuid, text)": {"authenticated"},
    # 0275 (Semaine et Frigo, MS4b1) : la porte du frigo, la chose à faire du foyer, le refus de congeler.
    "private.etat_du_frigo(uuid, timestamptz)": set(),
    "private.refus_de_congeler(text, text, date, uuid, date, date)": set(),
    "private.chose_a_faire_du_foyer(uuid, timestamptz)": set(),
    # 0276 (Semaine et Frigo, MS4b2) : le frigo, la fiche d'un plat, les parts choisies.
    "private.parts_du_plat(uuid, uuid, timestamptz)": set(),
    "public.frigo_etat(text)": {"authenticated"},
    "public.plat_detail(uuid)": {"authenticated"},
    "public.selection_de_parts(uuid, text, integer)": {"authenticated"},
    # 0277 (Semaine et Frigo, W11a) : les repas qu'une personne remplit.
    "public.regle_mes_repas_a_remplir(boolean, boolean)": {"authenticated"},
    # 0278 (Semaine et Frigo, W11b) : les faits du placement.
    "private.donnees_de_placement(uuid, timestamptz, uuid)": set(),
    "public.placement_etat(uuid)": {"authenticated"},
    # 0279 (Semaine et Frigo, W11c) : poser un placement, répondre à la bulle.
    "private.empreinte_d_envoi(jsonb)": set(),
    "private.affectations(jsonb)": set(),
    "private.repond_aux_parts_neuves(uuid, timestamptz, timestamptz)": set(),
    "public.pose_un_placement(uuid, jsonb, timestamptz)": {"authenticated"},
    "public.repond_au_placement(uuid, text, timestamptz)": {"authenticated"},
    # 0280 (Semaine et Frigo, W12a) : les plats qu'on peut poser sur un repas.
    "private.plats_pour_un_repas(uuid, uuid, date, text, timestamptz)": set(),
    "public.plats_pour_un_repas(date, text, uuid)": {"authenticated"},
    # 0281 (Semaine et Frigo, W12b) : changer un repas.
    "private.convives_du_repas(jsonb)": set(),
    "public.change_un_repas(uuid, date, text, jsonb)": {"authenticated"},
    # 0282 (Semaine et Frigo, W12c) : déplacer un repas.
    "private.convives_du_deplacement(jsonb, jsonb)": set(),
    "public.deplace_un_repas(uuid, jsonb, jsonb)": {"authenticated"},
    # 0283 (Semaine et Frigo, W15a) : jeter des parts choisies, annuler un geste.
    "private.fenetre_annuler_un_geste()": set(),
    "private.parts_du_geste(jsonb)": set(),
    "private.identifiants_du_geste(jsonb)": set(),
    "private.ouvre_un_geste(uuid, uuid, uuid, text, bytea, timestamptz)": set(),
    "private.verrouille_les_parts(uuid, uuid[])": set(),
    "private.avant_des_parts(uuid[])": set(),
    "private.note_les_parts(uuid, uuid[], jsonb)": set(),
    "private.lache_les_cases(uuid, uuid[])": set(),
    "private.lache_les_cases(uuid, uuid[], date)": set(),
    "private.lache_les_cases_a_jeter(uuid, uuid[])": set(),
    "private.jette_les_parts(uuid, uuid, uuid, uuid, jsonb, timestamptz)": set(),
    "private.annule_un_geste_core(uuid, uuid, timestamptz)": set(),
    "private.purge_des_gestes(timestamptz)": set(),
    # 0458 : la purge horaire de la semaine, que seul le job appelle.
    "private.purge_de_la_semaine(timestamptz, integer)": set(),
    "public.jette_des_parts(uuid, uuid, jsonb)": {"authenticated"},
    "public.annule_un_geste(uuid)": {"authenticated"},
    # 0284 (Semaine et Frigo, W15b) : sortir et congeler des parts choisies.
    "private.parts_ont_change(uuid, uuid, jsonb)": set(),
    "private.refus_de_sortir(text, text, date, date)": set(),
    "private.offres_de_repas(uuid, uuid, uuid[], timestamptz)": set(),
    "private.sort_les_parts(uuid, uuid, uuid, uuid, jsonb, timestamptz)": set(),
    "private.congele_les_parts(uuid, uuid, uuid, uuid, jsonb, boolean, timestamptz)": set(),
    "public.sort_des_parts(uuid, uuid, jsonb)": {"authenticated"},
    "public.congele_des_parts(uuid, uuid, jsonb, boolean)": {"authenticated"},
    # 0285 (Semaine et Frigo, W15c) : corriger et retirer des parts choisies.
    "private.corrige_les_parts(uuid, uuid, jsonb, jsonb, timestamptz)": set(),
    "private.retire_les_parts(uuid, uuid, jsonb, text, timestamptz)": set(),
    "public.corrige_des_parts(uuid, jsonb, jsonb)": {"authenticated"},
    "public.retire_des_parts(uuid, jsonb, text)": {"authenticated"},
    # 0958 : ce que corriger le jour de cuisson ferait, sans rien écrire.
    "public.apercu_d_une_correction(uuid, uuid[], date)": {"authenticated"},
    "private.tg_recette_nouvelle_version()": set(),
    "private.tg_recette_version_par_ses_lignes()": set(),
    "private.tg_recette_version_par_ses_arcs()": set(),
    "private.tg_remplacement_garde_ses_recettes()": set(),
    "public.cuisiner_prefere_une_recette(uuid, text, integer)": {"authenticated"},
    "public.cuisiner_recettes(text, text[], jsonb, integer)": {"authenticated"},
    "public.cuisiner_supprime_une_recette(uuid, integer)": {"authenticated"},
    "public.cuisiner_cree_une_session(uuid, integer, date, boolean)": {"authenticated"},
    "public.cuisiner_regle_la_session(uuid, integer, integer, date)": {"authenticated"},
    "public.cuisiner_annule_la_session(uuid)": {"authenticated"},
    "public.cuisiner_retient_une_recette(uuid, uuid, uuid, integer)": {"authenticated"},
    "public.cuisiner_regle_les_parts(uuid, integer, uuid, integer)": {"authenticated"},
    "public.cuisiner_retire_une_recette(uuid, integer, uuid)": {"authenticated"},
    "public.cuisiner_lit_la_liste()": {"authenticated"},
    "public.cuisiner_coche(text, jsonb, integer)": {"authenticated"},
    "public.cuisiner_coche_rejouee(text, jsonb, integer)": {"authenticated"},
    "public.cuisiner_decoche(text, integer)": {"authenticated"},
    "public.cuisiner_ajoute_un_article(uuid, text, jsonb)": {"authenticated"},
    "public.cuisiner_change_le_rayon(text, text, integer)": {"authenticated"},
    "public.cuisiner_retire_une_ligne(text, integer)": {"authenticated"},
    "public.cuisiner_remet_a_chaque_fois(text, boolean, integer)": {"authenticated"},
    "public.cuisiner_sort_du_placard(text, integer)": {"authenticated"},
    "public.cuisiner_pas_trouve(text, text, integer)": {"authenticated"},
    "public.cuisiner_remplace(text, uuid, integer)": {"authenticated"},
    "public.cuisiner_finit_les_courses(uuid, text)": {"authenticated"},
    "public.cuisiner_en_ai(text, integer)": {"authenticated"},
    "public.cuisiner_ajuste_un_brouillon(uuid, integer, uuid, jsonb, jsonb)": {"authenticated"},
    "private.cuisiner_oublie_l_ajustement()": set(),
    "private.operations_de_courses_candidates(uuid, timestamp with time zone, integer)": set(),
    "private.operation_de_courses_existe(uuid, uuid)": set(),
    "private.cuisiner_aliments_de_la_session(uuid)": set(),
    "private.cuisiner_sessions_du_jour(uuid, date)": set(),
    "private.cuisiner_cout(uuid)": set(),
    "public.cuisiner_candidats_au_cout(uuid)": {"authenticated"},
    "public.cuisiner_rattache_une_operation(uuid, uuid, uuid)": {"authenticated"},
    "public.cuisiner_refuse_une_operation(uuid, uuid)": {"authenticated"},
    "public.cuisiner_cout_de_la_session(uuid)": {"authenticated"},
    "private.cuisiner_garde_la_session()": set(),
    "private.cuisiner_garde_une_recette_retenue()": set(),
    "private.cuisiner_garde_un_cuisinier()": set(),
    "private.cuisiner_statut_de_session(text, uuid)": set(),
    "private.cuisiner_derniere_activite(timestamp with time zone)": set(),
    "private.cuisiner_demarre_les_minuteurs(uuid, timestamp with time zone, uuid)": set(),
    "private.cuisiner_etapes_finies(uuid, timestamp with time zone)": set(),
    "private.cuisiner_cartes_en_cours(uuid, timestamp with time zone)": set(),
    "private.cuisiner_cartes_montrees(uuid, timestamp with time zone)": set(),
    "private.cuisiner_attend_un_appareil(cook_step_state)": set(),
    "private.cuisiner_carte(cook_step_state)": set(),
    "private.cuisiner_cuisine(uuid, integer, uuid, timestamp with time zone)": set(),
    "private.cuisiner_rang_du_cuisinier(uuid, uuid, uuid)": set(),
    "private.cuisiner_est_en_cuisine(uuid, integer, timestamp with time zone)": set(),
    "private.cuisiner_l_ecoute(uuid, uuid, timestamp with time zone)": set(),
    "private.cuisiner_annule_le_fait(uuid, text, timestamp with time zone)": set(),
    "private.cuisiner_etapes_dependantes(uuid, text)": set(),
    "private.cuisiner_fait_annulable(uuid, text, text[])": set(),
    "private.cuisiner_fait(uuid, integer, text, uuid, timestamp with time zone, boolean)": set(),
    "private.cuisiner_libere_les_besoins(uuid)": set(),
    "private.cuisiner_besoins_couverts(uuid)": set(),
    "private.cuisiner_recalcule_l_etat(uuid)": set(),
    "private.cuisiner_menu_change(uuid)": set(),
    "public.cuisiner_demande_un_plan(uuid, uuid, bigint)": {"authenticated"},
    "public.cuisiner_prend_un_travail(uuid, integer)": {"popote_api"},
    "public.cuisiner_renouvelle_le_bail(uuid, integer, integer)": {"popote_api"},
    "public.cuisiner_abandonne_le_travail(uuid, integer, text)": {"popote_api"},
    "private.cuisiner_statut_du_travail(text, uuid)": set(),
    "public.cuisiner_lit_les_entrees(uuid, integer)": {"popote_api"},
    "public.cuisiner_pose_le_plan(uuid, integer, jsonb)": {"popote_api"},
    "private.cuisiner_reveille_les_travaux()": set(),
    "private.cuisiner_purge_les_travaux()": set(),
    "public.cuisiner_pose_l_equipage(uuid, integer, jsonb, jsonb)": {"authenticated"},
    "private.cuisiner_equipage_lu(jsonb, jsonb)": set(),
    "private.cuisiner_equipage_de(uuid)": set(),
    "public.cuisiner_entrees_de_la_session(uuid)": {"authenticated"},
    "public.cuisiner_menu_a_planifier(uuid, jsonb)": {"authenticated"},
    "public.cuisiner_lance_la_session(uuid, text, text)": {"authenticated"},
    "public.cuisiner_cuisine(uuid, uuid)": {"authenticated"},
    "public.cuisiner_annule_un_fait(uuid, uuid)": {"authenticated"},
    "public.cuisiner_faits_annulables(uuid)": {"authenticated"},
    "public.cuisiner_fait(uuid, uuid, uuid, text)": {"authenticated"},
    "public.cuisiner_prend_une_etape(uuid, text, uuid, uuid)": {"authenticated"},
    "private.cuisiner_prepare_le_dressage(uuid)": set(),
    "public.cuisiner_cibles_du_dressage(uuid, uuid)": {"popote_api"},
    "public.cuisiner_dresse(uuid, integer, jsonb)": {"authenticated"},
    "public.cuisiner_pese(uuid, uuid, integer)": {"authenticated"},
    "public.cuisiner_place_les_barquettes(uuid, integer, jsonb)": {"authenticated"},
    "private.cuisiner_oublie_les_places()": set(),
    "private.cuisiner_note_qui_change_le_dressage()": set(),
    "public.cuisiner_range_la_session(uuid, uuid, uuid, integer, date, jsonb, jsonb)": {"popote_api"},
    "private.cuisiner_debite_le_placard(uuid, uuid, jsonb)": set(),
    "private.cuisiner_par_mesure(text, text, text)": set(),
    "private.cuisiner_unite_comparable(text)": set(),
    "private.cuisiner_contenants()": set(),
    "private.cuisiner_bilan(uuid)": set(),
    "private.cuisiner_finit_la_cuisson(uuid, timestamp with time zone)": set(),
    "private.cuisiner_finit_les_cuissons(timestamp with time zone)": set(),
    "public.cuisiner_ouvre_un_brouillon(uuid, text)": {"authenticated"},
    "public.cuisiner_ecrit_un_brouillon(uuid, integer, text, jsonb)": {"authenticated"},
    "public.cuisiner_allergies_du_foyer()": {"authenticated"},
    "private.cuisiner_purge_les_brouillons()": set(),
    "private.cuisiner_purge_la_cuisine()": set(),
    # Le ticket lu (0352, C8c) : la purge nocturne des brouillons échus, à personne.
    "private.cuisiner_purge_les_tickets_lus()": set(),
    "private.cuisiner_prend_un_quota(uuid, text, integer, date)": {"popote_api"},
    "private.cuisiner_rend_un_quota(uuid, text, date)": {"popote_api"},
    "public.cuisiner_garde_une_recette(uuid, integer, jsonb)": {"authenticated"},
    "public.cuisiner_ouvre_une_correction(uuid, uuid, integer, jsonb)": {"authenticated"},
    "public.cuisiner_garde_une_correction(uuid, integer, jsonb)": {"authenticated"},
    "private.minutes_ecrites(numeric)": set(),
    "public.cuisiner_apprend_un_contenant(uuid, text, numeric)": {"authenticated"},
    "public.cuisiner_dit_le_poids_d_une_piece(uuid, numeric)": {"authenticated"},
    "public.cuisiner_choisit_un_aliment(text, uuid)": {"authenticated"},
    "private.poids_de_piece(uuid, uuid)": set(),
    # La saisie (0230) : les gardes, déclencheurs seulement.
    "private.garde_la_saisie()": set(),
    "private.garde_la_ligne_de_saisie()": set(),
    "private.tg_meal_entry_lieu_de_la_part_prevue()": set(),
    # La journée, la série et le moment d'un repas (0231) : la composition de l'écran les lit en propriétaire.
    "private.journee_de(uuid, date)": set(),
    "private.serie_de(uuid, date)": set(),
    "private.serie_calculee(uuid, uuid, date)": set(),
    "private.moment_du_repas(date, text)": set(),
    # L'état des mondes (0232) : la composition de l'écran les lit en propriétaire.
    "private.repas_de_l_api(text)": set(),
    "private.repas_de_la_base(text)": set(),
    "private.nom_court(text)": set(),
    "private.etat_monde_semaine(uuid, uuid, timestamptz, date, text)": set(),
    "private.etat_monde_frigo(uuid, uuid, timestamptz, date, text)": set(),
    "private.chose_a_faire(uuid, uuid, timestamptz, date, text)": set(),
    "private.etats_de_session_en_cours()": set(),
    "private.etat_monde_cuisine(uuid, uuid, timestamptz, date, text)": set(),
    "private.cuisiner_choses_a_faire(uuid, timestamptz)": set(),
    "private.disponibilite_de_popote(uuid, timestamptz)": set(),
    "private.popote_disponible(uuid, timestamptz)": set(),
    "public.aujourdhui_etat(date, text)": {"authenticated"},
    "private.nettoie_le_texte(text)": set(),
    "public.cree_un_signalement(uuid, text, text, text, text[], uuid)": {"authenticated"},
    "public.mes_signalements(integer, timestamptz, uuid)": {"authenticated"},
    "public.un_signalement(uuid)": {"authenticated"},
    "private.tg_signalement_garde()": set(),
    "private.tg_mot_garde()": set(),
    "private.purge_signalements()": set(),
    "public.ajoute_un_mot(uuid, uuid, text)": {"authenticated"},
    "public.marque_les_signalements_vus()": {"authenticated"},
    "private.morceau_d_aujourdhui(date, text)": set(),
    "private.ligne_de_repas(jsonb)": set(),
    "private.extra_d_un_aliment(jsonb, aliment)": set(),
    "private.lignes_rendues(uuid, uuid, jsonb, text, text, uuid)": set(),
    "public.note_un_repas(uuid, date, text, date, text, uuid, jsonb)": {"authenticated"},
    # Les objectifs datés (0301) : la personne règle et lit les siens par deux fonctions, rien d'autre.
    "private.bornes_des_objectifs()": set(),
    "private.jour_d_effet(timestamptz, boolean)": set(),
    "private.objectif_de(uuid, date)": set(),
    "public.mes_objectifs()": {"authenticated"},
    "public.regle_mes_objectifs(uuid, integer, integer, date)": {"authenticated"},
    # Le journal part avec le profil (0933) : un déclencheur, que personne n'appelle.
    "private.oublie_les_objectifs_du_profil()": set(),
    # L'autre membre (0302) : une lecture seule, gardée par le foyer ; les calculs sans garde restent fermés.
    "private.objectif_en_vigueur(uuid, uuid, date)": set(),
    "private.objectif_en_attente(uuid, uuid, date)": set(),
    "private.journee_calculee(uuid, uuid, date)": set(),
    "private.est_l_autre_membre(uuid)": set(),
    "private.objectif_de_membre(uuid, date)": set(),
    "private.journee_du_membre(uuid, date)": set(),
    "public.objectifs_de_l_autre(uuid)": {"authenticated"},
    "public.annule_une_saisie(uuid, integer, date, text)": {"authenticated"},
    # Noter et annuler pour un membre du foyer (0286) : les cœurs sont appelés par les fonctions `definer`.
    "public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb)": {"authenticated"},
    "private.rend_le_repas_mange(uuid)": set(),
    "public.annule_mange(uuid)": {"authenticated"},
    # Rattraper un repas (0287) ; la carte d'un seul repas (0887).
    "private.jour_complet(uuid, uuid, date, timestamptz)": set(),
    "public.repas_a_rattraper_de(uuid, date, text)": {"authenticated"},
    "public.rattrape_un_repas(uuid, uuid, date, text, integer, text)": {"authenticated"},
    # Le devenir d'une part prévue qu'on ne mange pas (0288, D20).
    "private.decide_du_devenir(uuid, uuid, date, text, text, timestamptz)": set(),
    "public.note_un_repas_pour(uuid, uuid, date, text, date, text, uuid, jsonb, text)": {"authenticated"},
    "public.rattrape_un_repas(uuid, uuid, date, text, integer, text, text)": {"authenticated"},
    "public.repond_a_une_part(uuid, uuid, integer, text)": {"authenticated"},
    # « Je ne note pas ce jour » (D22) et les parts prises (D21) (0289).
    "public.marque_un_jour(date, boolean)": {"authenticated"},
    "private.jours_a_renseigner(uuid, timestamptz)": set(),
    "private.prend_la_part_des_autres(uuid, uuid, uuid, timestamptz)": set(),
    "public.lit_les_parts_prises(uuid[])": {"authenticated"},
    # Les parts mangées en plus et les repas qui les perdent (0450, D23).
    "private.offres_de_remplacement(uuid, jsonb, timestamptz)": set(),
    # Leurs repas d'avant, rendus à l'annulation s'ils sont encore libres (0953).
    "private.repas_quittes(uuid, uuid)": set(),
    "private.verrouille_la_saisie(public.meal_entry, jsonb)": set(),
    "private.rend_les_repas_quittes(uuid, jsonb, uuid)": set(),
    # « En manger une » depuis la fiche (0451) : le cœur d'écriture gagne le drapeau qui remplace le prévu.
    "private.ecrit_un_repas(uuid, uuid, uuid, date, text, uuid, jsonb, text, boolean)": set(),
    "public.mange_des_parts(uuid, uuid, date, text, jsonb, boolean, text, date, text)": {"authenticated"},
    # 0452 (Semaine et Frigo, W16a) : la version et l'aliment d'un produit, les trois lieux, le lot.
    "private.tg_stock_item_zz_version()": set(),
    "private.aliment_du_produit(uuid, text)": set(),
    "private.tg_stock_item_aliment()": set(),
    "private.tg_aliment_lie_les_produits()": set(),
    "private.lieux_du_frigo(uuid, timestamptz)": set(),
    "private.article_de_rangement(jsonb)": set(),
    "public.range_des_produits(uuid, jsonb)": {"authenticated"},
    # 0453 (W16b) : la feuille d'un produit, le changer, « Fini » et son « Annuler », la purge à 24 h.
    "private.fiche_du_produit(uuid, uuid, date)": set(),
    "public.produit_detail(uuid)": {"authenticated"},
    "private.changement_de_produit(jsonb)": set(),
    "public.change_un_produit(uuid, integer, jsonb)": {"authenticated"},
    "private.fini_deja_la(uuid, uuid, uuid, uuid, timestamptz)": set(),
    "public.fini_un_produit(uuid, uuid)": {"authenticated"},
    "public.annule_un_fini(uuid)": {"authenticated"},
    "private.purge_des_fins(timestamptz)": set(),
    # 0454 (W16c) : le stock suit la saisie, l'annulation le rend, la purge à 8 jours.
    "private.convertit(numeric, text, text)": set(),
    "private.suit_le_stock(uuid, numeric, text)": set(),
    "private.rend_le_stock(uuid)": set(),
    "private.purge_des_prises_de_stock(timestamptz)": set(),
    # 0456 (W10) : le détail d'un jour.
    "public.jour_detail(uuid, date)": {"authenticated"},
    # 0457 (W14) : changer ou retirer une ligne du jour.
    "private.quantite_dite(numeric, text)": set(),
    "private.ligne_hors_saisie(uuid, uuid)": set(),
    "public.change_une_ligne(uuid, integer, numeric, text, date, text)": {"authenticated"},
    "public.retire_une_ligne(uuid, integer, date, text)": {"authenticated"},
    # 0790 : « Je les donne », les vraies valeurs d'une ligne estimée.
    "public.donne_les_valeurs(uuid, integer, numeric, numeric, date, text)": {"authenticated"},
    # 0462 (W19) : Popote dans la Semaine et le Frigo, ses lectures et ses écritures de bloc.
    "private.semaine_pour_popote(jsonb)": set(),
    "public.ia_lit_semaine()": {"authenticated"},
    "public.ia_lit_frigo(text)": {"authenticated"},
    "public.ia_lit_jour(date)": {"authenticated"},
    "private.ia_ecrit_un_repas(uuid, date, text, jsonb)": set(),
    "private.ia_ecrit_un_rangement(uuid, jsonb)": set(),
    # 0464 (W18b) : « Ranger » en une phrase, avant et après la lecture du modèle.
    "public.popote_disponible_pour_moi()": {"authenticated"},
    "public.rapproche_un_rangement(text[])": {"authenticated"},
    # Régler une chose : le morceau d'écran rendu (0239), les règlements par les gestes du frigo (0459).
    "private.morceau_des_choses(uuid, uuid, timestamptz, date, text)": set(),
    "public.regle_une_chose(text, uuid[], boolean, date, text)": {"authenticated"},
    "public.annule_un_reglement(uuid, date, text)": {"authenticated"},
    # Apprendre un aliment (0240).
    "public.apprend_un_aliment(uuid, text, text, numeric, numeric, numeric, numeric, numeric, numeric, text,"
    " text)": {"authenticated"},
    # Les habitudes (0241).
    "public.enregistre_une_habitude(uuid, text, uuid[], numeric[])": {"authenticated"},
    # Le dosage d'une habitude (0242).
    "public.dosage_d_une_habitude(uuid, date)": {"authenticated"},
    # Corriger et supprimer une habitude (0304).
    "private.juge_les_lignes_d_une_habitude(uuid, uuid[], numeric[])": set(),
    "public.corrige_une_habitude(uuid, integer, text, uuid[], numeric[])": {"authenticated"},
    "public.supprime_une_habitude(uuid, integer)": {"authenticated"},
    # 0320 : les lectures de l'assistant (`security invoker`) et ce qu'elles appellent.
    "private.ia_nom_du_repas(text)": {"authenticated"},
    "private.ia_jour_lisible(date)": {"authenticated"},
    "public.ia_lit_ma_journee(date, text)": {"authenticated"},
    "public.ia_lit_la_semaine(date, text)": {"authenticated"},
    "private.ia_personne_lue(text)": {"authenticated"},
    "public.ia_lit_contexte()": {"authenticated"},
    "public.joint_une_image(uuid, text, bytea, bytea)": {"authenticated"},
    "public.l_image_d_un_signalement(uuid)": {"authenticated"},
    "private.tg_signalement_efface_l_image()": set(),
    "private.verifie_le_proprietaire(uuid)": set(),
    "private.owner_liste(uuid, boolean)": {"popote_internal"},
    "private.owner_lit(uuid, uuid)": {"popote_internal"},
    "private.owner_passe(uuid, uuid, text, integer)": {"popote_internal"},
    "private.owner_repond(uuid, uuid, uuid, text)": {"popote_internal"},
    # 0321 : la suite des lectures de l'assistant, au foyer.
    "private.ia_lieu_lisible(text)": {"authenticated"},
    "private.ia_recherche_lisible(text)": {"authenticated"},
    "public.ia_lit_le_frigo(text)": {"authenticated"},
    "public.ia_lit_les_courses()": {"authenticated"},
    "public.ia_lit_recettes(text)": {"authenticated"},
    "public.ia_lit_aliment(text)": {"authenticated"},
    # 0581 : le budget que lit l'assistant, une projection des lectures du Budget pour Popote (0226).
    "public.ia_lit_le_budget()": {"authenticated"},
    # 0620 : les goûts du foyer que lit l'assistant, et la chair qu'un foyer végétarien refuse.
    "private.aliment_avec_chair(text, text)": {"authenticated"},
    "private.gouts_du_foyer(uuid)": set(),
    "private.ia_gouts_du_contexte()": {"authenticated"},
    # 0662 : l'aliment d'une ligne est-il sûr ? La recherche de l'assistant, `security invoker`, la lit.
    "private.aliment_sur(text, numeric)": {"authenticated"},
    # Le nom du foyer et la couleur de chacun (0303) : deux écritures gardées par le foyer, le reste fermé.
    "private.tg_household_version()": set(),
    "private.premiere_couleur_libre(uuid, uuid)": set(),
    "private.tg_couleur_garde()": set(),
    "public.renomme_le_foyer(text, integer)": {"authenticated"},
    "public.regle_la_couleur(uuid, integer, integer)": {"authenticated"},
    # L'état des réglages (0307) : l'assemblage seul est ouvert, ses fournisseurs ne s'exécutent que par lui.
    "public.etat_des_reglages(uuid)": {"authenticated"},
    "private.carte_objectifs(timestamptz)": set(),
    "private.carte_notifications(uuid)": set(),
    "private.carte_cuisine()": set(),
    "private.carte_foyer()": set(),
    "private.carte_popote(timestamptz)": set(),
    "private.carte_aide()": set(),
    "public.cuisiner_etat()": {"authenticated"},
    "private.cuisiner_etat(uuid, timestamp with time zone)": set(),
    "private.cuisiner_articles_a_prendre(uuid)": set(),
    "private.cuisiner_barquettes_a_ranger(uuid)": set(),
    "private.cuisiner_pause_les_oubliees(timestamp with time zone)": set(),
    "private.cuisiner_garde_une_ligne()": set(),
    "private.cuisiner_garde_la_session_d_une_barquette()": set(),
    "private.cuisiner_besoins(uuid, jsonb)": set(),
    "private.cuisiner_en_unite_de_liste(numeric, text)": set(),
    "private.cuisiner_reste_au_placard(uuid, uuid)": set(),
    "private.cuisiner_rayon(text, text, text)": set(),
    "private.cuisiner_repartit(jsonb, jsonb, jsonb, jsonb, jsonb, jsonb)": set(),
    "private.cuisiner_liste(uuid)": set(),
    "private.cuisiner_estimation(uuid, jsonb)": set(),
    "private.cuisiner_estimation_du_menu(uuid, uuid, jsonb)": set(),
    "public.cuisiner_estime_un_menu(uuid, text)": {"authenticated"},
    "private.cuisiner_quantite_prise(jsonb)": set(),
    "private.cuisiner_devine_l_article(text)": set(),
    "private.cuisiner_cle_d_un_libelle(text)": set(),
    "private.cuisiner_remet_les_habituelles(timestamp with time zone)": set(),
    "private.cuisiner_reste_a_finir(uuid, timestamp with time zone)": set(),
    "private.cuisiner_clot_la_cuisine"
    "(uuid, timestamp with time zone, timestamp with time zone, jsonb)": set(),
    "public.cuisiner_termine_quand_meme(uuid, jsonb)": {"authenticated"},
    "private.cuisiner_recettes_a_demander(uuid, timestamp with time zone)": set(),
    "public.cuisiner_avant_l_arret(uuid)": {"authenticated"},
    "public.cuisiner_arrete_la_session(uuid, uuid, jsonb, uuid[], jsonb)": {"popote_api"},
    "private.cuisiner_geste_de_minuteur(uuid, text, uuid, uuid, timestamp with time zone)": set(),
    "public.cuisiner_geste_de_minuteur(uuid, uuid, text, uuid)": {"authenticated"},
    "public.cuisiner_lance_un_minuteur(uuid, uuid, integer, text)": {"authenticated"},
    "private.cuisiner_geste_rejoue(uuid, uuid, uuid, text, text)": set(),
    "private.cuisiner_passe(uuid, integer, text, timestamp with time zone)": set(),
    "private.cuisiner_met_en_pause(uuid, timestamp with time zone)": set(),
    "public.cuisiner_passe(uuid, uuid, uuid, text)": {"authenticated"},
    "public.cuisiner_met_en_pause(uuid, uuid)": {"authenticated"},
    "public.cuisiner_reprend(uuid)": {"authenticated"},
    "public.cuisiner_change_de_presence(uuid, uuid, boolean)": {"authenticated"},
    "public.cuisiner_arrive(uuid)": {"authenticated"},
    "public.cuisiner_prend_l_ecoute(uuid, uuid)": {"authenticated"},
    "public.cuisiner_rend_l_ecoute(uuid, uuid)": {"authenticated"},
    "public.cuisiner_qui_ecoute(uuid, uuid)": {"authenticated"},
    "public.cuisiner_signale_une_panne(uuid, text)": {"authenticated"},
    "public.cuisiner_rend_un_appareil(uuid, text)": {"authenticated"},
    "public.cuisiner_appareils_pris(uuid)": {"authenticated"},
    "private.cuisiner_rate(uuid, text, text, uuid, timestamp with time zone)": set(),
    "public.cuisiner_signale_un_rate(uuid, uuid, text, text)": {"authenticated"},
    "public.cuisiner_signale_un_manque(uuid, uuid, text, uuid, text, uuid)": {"authenticated"},
    "public.cuisiner_geste_hors_ligne(uuid, uuid, uuid, text, text, uuid, timestamp with time zone)": {
        "popote_api"
    },
    "private.cuisiner_rappelle(uuid, text, text, timestamp with time zone, integer, uuid)": set(),
    "private.cuisiner_retire_de_la_file(text[], text[])": set(),
    "private.tg_cuisiner_rappels_du_minuteur()": set(),
    "private.tg_cuisiner_rappels_de_la_session()": set(),
    "private.cuisiner_multiplicateur(text, numeric)": set(),
    "private.cuisiner_duree_apprise(uuid, uuid)": set(),
    "private.cuisiner_apprend(uuid, uuid)": set(),
    "private.cuisiner_mesure(uuid, text, timestamp with time zone, timestamp with time zone, boolean)": set(),
    "private.cuisiner_oublie_la_mesure()": set(),
    "private.cuisiner_entrees_du_recalcul(uuid, timestamp with time zone)": set(),
    "private.cuisiner_pose_le_recalcul(cook_session, cook_job, jsonb)": set(),
    "private.cuisiner_met_en_file_un_recalcul(uuid, text)": set(),
    "private.cuisiner_ecart_au_plan(uuid, text, timestamp with time zone)": set(),
    "private.tg_cuisiner_met_en_file_un_recalcul()": set(),
    "private.cuisiner_laisse_tomber(uuid, uuid[], timestamp with time zone)": set(),
    "private.cuisiner_cibles_du_menu(uuid)": set(),
    "private.cuisiner_entrees_d_un_apercu(uuid, text)": set(),
    "private.cuisiner_lien_meme_recette()": set(),
    "private.cuisiner_rallonge(uuid, text)": set(),
    "private.cuisiner_propositions_de_duree(uuid)": set(),
    "private.cuisiner_duree_du_foyer(uuid, uuid)": set(),
    "public.cuisiner_decide_d_une_duree(uuid, uuid, integer, boolean)": {"authenticated"},
    "public.cuisiner_donne_un_pouce(uuid, uuid, text, text)": {"authenticated"},
    "private.cuisiner_voisins()": set(),
    # 1251 : la carte du placard la lit sous la personne.
    "private.cuisiner_aliment_tenu(uuid, uuid[])": {"authenticated"},
    "private.cuisiner_besoins_par_recette(uuid, jsonb)": set(),
    "private.cuisiner_cle_a_confirmer(uuid)": set(),
    "private.cuisiner_a_remplacer(uuid, uuid, uuid[])": set(),
    "private.cuisiner_remplacants(uuid, uuid, uuid[])": set(),
    "private.cuisiner_remplacement(uuid, uuid, uuid[], uuid)": set(),
    # 0623 (« Remplacer » par Popote) : la question part au modèle et le serveur retient ce qu'il revérifie.
    "private.cuisiner_dans_la_table(uuid)": set(),
    "public.cuisiner_question_de_remplacement(text, integer)": {"authenticated"},
    "public.cuisiner_retient_un_remplacant(text, integer, uuid[], numeric[])": {"authenticated"},
    "private.cuisiner_ingredient_mineur(uuid, uuid)": set(),
    "private.cuisiner_prise_n_est_plus_a_reprendre()": set(),
    "private.apprend_le_rayon(uuid, text, integer)": set(),
    "private.cuisiner_magasin_du_foyer(uuid)": set(),
    "private.cuisiner_apprend_l_ordre_des_rayons()": set(),
    # 0751 (les noms de la liste, le rayon d'un cochage ; le nom d'une ligne avec ou sans son unité, 0981) :
    # internes à la liste et à son déclencheur. Le nom d'un aliment est aussi lu par la fiche d'une recette,
    # sous le rôle de la personne (0898) : une fonction pure du nom.
    "private.cuisiner_nom_d_un_aliment(text)": {"authenticated"},
    # 1320 : la carte du placard lit, sous la personne, le nom d'une ligne à confirmer.
    "private.cuisiner_nom_d_une_ligne(text, boolean)": {"authenticated"},
    "private.cuisiner_nom_a_confirmer(uuid)": {"authenticated"},
    "private.cuisiner_forme_d_un_nom(text)": set(),
    "private.cuisiner_garde_le_rayon_du_cochage()": set(),
    # 0782 : les mots dits, que `ia_lit_aliment` (invoker) compare à la tête du nom d'un aliment.
    "private.mots_sans_article(text)": {"authenticated"},
    "private.mots_sans_pluriel(text)": {"authenticated"},
    # 0541 (appliquer un réglage) : internes, appelées par `ia_valide_le_bloc` (`security definer`).
    "private.reglage_bien_forme(jsonb)": set(),
    "private.recapitule_un_reglage(uuid, jsonb)": set(),
    "private.applique_un_reglage(uuid, jsonb, jsonb)": set(),
    # 0542 (régler en parlant) : l'outil `proposer_reglage` récapitule sous la RLS de la personne.
    "public.ia_recapitule_un_reglage(jsonb)": {"authenticated"},
    # 0604 (avancer en parlant) : l'outil `proposer_avance` récapitule sous la personne de la session.
    "public.ia_recapitule_une_avance(jsonb)": {"authenticated"},
    "private.ia_virement_de_la_place(uuid, uuid, date)": set(),
    # 0660 : la réparation des recettes de l'ancienne appli, lancée par `postgres` (docs/exploitation.md).
    "private.repare_les_recettes_heritees()": set(),
    # 0721 : le temps « pour toi » de la liste, lu par le déclencheur des étapes.
    "private.temps_pour_toi(uuid)": set(),
    # 0723 : le temps « en tout » du menu, lu par les déclencheurs des étapes et de leurs arcs.
    "private.temps_en_tout(uuid)": set(),
    # 0770 : les ingrédients cherchables de la liste, que le déclencheur de la recette recalcule.
    "private.ingredients_comparables(uuid)": set(),
    "private.tg_recette_ingredients_comparables()": set(),
    # 0783, 0909 : « se congèle » déduit comme à l'ingestion, lu par la réparation des recettes héritées.
    "private.deduit_se_congele(text, text[])": set(),
    # 0943 : la chaîne d'arcs d'une recette gardée, écrite par les deux fonctions qui la gardent.
    "private.enchaine_les_etapes(uuid)": set(),
}
# Les tables que le foyer lit par sa RLS et n'écrit que par fonction : `select` à `authenticated` seul.
TABLES_LUES_PAR_LE_FOYER = ["public.household_kitchen", "public.household_appliance"]
# Les rôles qui ont `usage` sur `private` (0290) : une fonction `security invoker` des réglages appelle une
# fonction de `private` avec les droits de son appelant, et le script du propriétaire passe par
# `popote_internal`, et l'API y réserve le quota de l'assistant (0310). L'usage n'ouvre rien seul : chaque
# fonction de `private` est listée ci-dessus.
USAGE_DE_PRIVATE: set[str] = {"authenticated", "popote_api", "popote_internal"}


@pytest.fixture
def admin(fabrique: Fabrique) -> psycopg.Connection[Ligne]:
    return fabrique.admin


def vrai(admin: psycopg.Connection[Ligne], requete: str, *parametres: object) -> bool:
    ligne = admin.execute(requete, parametres).fetchone()
    assert ligne is not None
    assert isinstance(ligne[0], bool)
    return ligne[0]


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("role", ROLES)
def test_une_table_neuve_n_a_aucun_droit_pour_un_role_applicatif(
    table: str, role: str, admin: psycopg.Connection[Ligne]
) -> None:
    for privilege in PRIVILEGES_DE_TABLE:
        assert not vrai(admin, "select has_table_privilege(%s, %s::regclass, %s)", role, table, privilege), (
            f"{role} a {privilege} sur {table}"
        )


@pytest.mark.parametrize("table", TABLES)
def test_une_table_neuve_ne_donne_rien_a_public_et_force_la_rls_sans_politique(
    table: str, admin: psycopg.Connection[Ligne]
) -> None:
    grantees = admin.execute(
        "select distinct a.grantee from pg_class c, aclexplode(c.relacl) a where c.oid = %s::regclass",
        (table,),
    ).fetchall()
    assert (0,) not in grantees, "PUBLIC a un droit"
    assert vrai(
        admin, "select relrowsecurity and relforcerowsecurity from pg_class where oid = %s::regclass", table
    )
    politiques = admin.execute(
        "select count(*) from pg_policy where polrelid = %s::regclass", (table,)
    ).fetchone()
    assert politiques == (0,)


@pytest.mark.parametrize("table", TABLES_LUES_PAR_LE_FOYER)
@pytest.mark.parametrize("role", ROLES)
def test_une_table_lue_par_le_foyer_ne_donne_que_la_lecture_a_authenticated(
    table: str, role: str, admin: psycopg.Connection[Ligne]
) -> None:
    for privilege in PRIVILEGES_DE_TABLE:
        attendu = role == "authenticated" and privilege == "select"
        assert (
            vrai(admin, "select has_table_privilege(%s, %s::regclass, %s)", role, table, privilege) == attendu
        ), f"{role} et {privilege} sur {table}"


@pytest.mark.parametrize("table", TABLES_LUES_PAR_LE_FOYER)
def test_une_table_lue_par_le_foyer_force_la_rls_et_ne_lit_que_le_foyer(
    table: str, admin: psycopg.Connection[Ligne]
) -> None:
    assert vrai(
        admin, "select relrowsecurity and relforcerowsecurity from pg_class where oid = %s::regclass", table
    )
    politiques = admin.execute(
        "select polcmd, polroles::regrole[]::text[], pg_get_expr(polqual, polrelid) from pg_policy"
        " where polrelid = %s::regclass",
        (table,),
    ).fetchall()
    assert politiques == [("r", ["authenticated"], "(household_id = current_household())")]


@pytest.mark.parametrize("fonction", sorted(EXECUTABLES_PAR))
def test_une_fonction_n_est_executable_que_par_les_roles_listes(
    fonction: str, admin: psycopg.Connection[Ligne]
) -> None:
    attendus = EXECUTABLES_PAR[fonction]
    for role in ROLES:
        a_le_droit = vrai(
            admin, "select has_function_privilege(%s, %s::regprocedure, 'execute')", role, fonction
        )
        assert a_le_droit == (role in attendus), f"{role} sur {fonction}"
    # Les trois rôles empruntables, joués pour de vrai : c'est le rôle courant qui compte (B3).
    oid = admin.execute("select %s::regprocedure::oid", (fonction,)).fetchone()
    assert oid is not None
    for role in EMPRUNTABLES:
        with admin.transaction():
            admin.execute(f"set local role {role}")
            # Par l'oid : résoudre le nom d'une fonction de `private` demande `usage`, que le rôle n'a pas.
            courant = vrai(admin, "select has_function_privilege(current_user, %s::oid, 'execute')", oid[0])
        assert courant == (role in attendus), f"{role} (rôle courant) sur {fonction}"


@pytest.mark.parametrize("fonction", sorted(EXECUTABLES_PAR))
def test_une_fonction_neuve_ne_garde_pas_le_droit_par_defaut_de_public(
    fonction: str, admin: psycopg.Connection[Ligne]
) -> None:
    ligne = admin.execute(
        "select proacl is null, coalesce(bool_or(a.grantee = 0), false)"
        " from pg_proc p left join lateral aclexplode(p.proacl) a on true"
        " where p.oid = %s::regprocedure group by p.proacl",
        (fonction,),
    ).fetchone()
    assert ligne == (False, False)


def test_toute_fonction_du_schema_prive_est_declaree(admin: psycopg.Connection[Ligne]) -> None:
    presentes = {
        ligne[0]
        for ligne in admin.execute(
            "select p.oid::regprocedure::text from pg_proc p join pg_namespace n on n.oid = p.pronamespace"
            " where n.nspname = 'private'"
        ).fetchall()
    }
    declarees = {
        ligne[0]
        for nom in EXECUTABLES_PAR
        if nom.startswith("private.")
        for ligne in [admin.execute("select %s::regprocedure::text", (nom,)).fetchone() or ("",)]
    }
    assert presentes == declarees


@pytest.mark.parametrize("role", ROLES)
def test_le_schema_prive_n_est_ouvert_qu_aux_roles_listes(
    role: str, admin: psycopg.Connection[Ligne]
) -> None:
    usage = vrai(admin, "select has_schema_privilege(%s, 'private', 'usage')", role)
    creation = vrai(admin, "select has_schema_privilege(%s, 'private', 'create')", role)
    assert usage == (role in USAGE_DE_PRIVATE)
    assert creation is False


def test_le_schema_prive_ne_donne_rien_a_public(admin: psycopg.Connection[Ligne]) -> None:
    grantees = admin.execute(
        "select a.grantee from pg_namespace n, aclexplode(n.nspacl) a where n.nspname = 'private'"
    ).fetchall()
    assert (0,) not in grantees


def test_aucune_table_de_public_ne_donne_trigger_truncate_ni_references_aux_roles_de_l_api(
    admin: psycopg.Connection[Ligne],
) -> None:
    """`trigger` laisse un membre créer un déclencheur qui tourne en propriétaire (écriture par une fonction
    `security definer`) ; `truncate` vide sans RLS ; `references` pose des clés étrangères (0183). Les droits
    effectifs sont lus (`PUBLIC`, héritage et droits de colonne compris), pas seulement les listes nommées."""
    fautives = admin.execute(
        """
        select c.oid::regclass::text, r.rolname, p.droit
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
          cross join (values ('anon'), ('authenticated')) as r (rolname)
          cross join (values ('trigger'), ('truncate'), ('references')) as p (droit)
         where n.nspname = 'public' and c.relkind in ('r', 'p', 'v', 'm', 'f')
           and (has_table_privilege(r.rolname, c.oid, p.droit)
                or (p.droit = 'references' and exists (
                        select 1 from pg_attribute t
                         where t.attrelid = c.oid and t.attnum > 0 and not t.attisdropped
                           and has_column_privilege(r.rolname, c.oid, t.attnum, 'references'))))
         order by 1, 2, 3
        """
    ).fetchall()
    assert fautives == []


def test_une_table_creee_plus_tard_naitra_sans_ces_trois_droits(admin: psycopg.Connection[Ligne]) -> None:
    with admin.transaction(force_rollback=True):
        admin.execute("create table public.zz_table_neuve (id int)")
        droits = admin.execute(
            """
            select r.rolname, p.droit, has_table_privilege(r.rolname, 'public.zz_table_neuve', p.droit)
              from (values ('anon'), ('authenticated')) as r (rolname),
                   (values ('trigger'), ('truncate'), ('references')) as p (droit)
            """
        ).fetchall()
        assert [ligne for ligne in droits if ligne[2]] == []


def test_aucune_table_du_schema_prive_n_est_ouverte(admin: psycopg.Connection[Ligne]) -> None:
    """Depuis 0290, `authenticated` et `popote_internal` ont `usage` sur `private` : un droit oublié sur une
    table, une colonne ou une séquence y serait atteignable. Les droits effectifs sont lus (`PUBLIC`, héritage
    et droits de colonne compris), pas seulement les listes nommées."""
    ouvertes = admin.execute(
        """
        select c.oid::regclass::text, r.rolname
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
          cross join unnest(%s::text[]) as r (rolname)
         where n.nspname = 'private' and c.relkind in ('r', 'p', 'v', 'm', 'f', 'S')
           and case when c.relkind = 'S'
                    then has_sequence_privilege(r.rolname, c.oid, 'usage, select, update')
                    else has_table_privilege(r.rolname, c.oid,
                                             'select, insert, update, delete, truncate, references, trigger')
                         or has_any_column_privilege(r.rolname, c.oid, 'select, insert, update, references')
               end
         order by 1, 2
        """,
        (ROLES,),
    ).fetchall()
    assert ouvertes == []


def test_aucune_fonction_ouverte_a_authenticated_n_a_de_parametre_d_horloge(
    admin: psycopg.Connection[Ligne],
) -> None:
    """B19 : une personne ne choisit pas sa date. L'horloge ne vit que dans des variantes réservées."""
    fautives = admin.execute(
        """
        select p.oid::regprocedure::text
          from pg_proc p join pg_namespace n on n.oid = p.pronamespace
         where n.nspname in ('public', 'private')
           and (has_function_privilege('authenticated', p.oid, 'execute')
                or has_function_privilege('anon', p.oid, 'execute'))
           and exists (select 1 from generate_subscripts(p.proargtypes, 1) i
                        where p.proargtypes[i] = 'timestamptz'::regtype
                          and p.proargnames[i + 1] ~ '^p_(now|maintenant|horloge|clock|today)')
        """
    ).fetchall()
    assert fautives == []


# 0460 retire l'ancien règlement des choses (0239) et les lectures du frigo d'avant 0275 (0232, 0233) : une
# fonction encore exécutable par `authenticated` contournerait les gestes du frigo.
RETIRES = [
    ("function", "public.regle_une_chose(text, uuid[], date, text)"),
    ("function", "public.annule_un_jete(uuid, date, text)"),
    ("function", "private.oublie_le_jete()"),
    ("function", "private.case_du_repas(uuid, uuid, date, text)"),
    ("function", "private.parts_du_frigo(uuid, timestamptz, date)"),
    ("function", "private.seuils_du_frigo()"),
    ("table", "public.chore_resolution"),
    ("table", "public.chore_resolution_portion"),
    # 0521 retire le mot de passe (0.4bis S15) : sa vérification, sa réinitialisation, les invitations sans
    # adresse et la création de session d'avant le code.
    ("function", "public.verifie_mot_de_passe(text, text)"),
    ("function", "public.verifie_mot_de_passe_de(uuid, text)"),
    ("function", "private.mot_de_passe_correspond(text, text)"),
    ("function", "public.fait_tourner_et_ferme_les_autres(bytea, bytea)"),
    ("function", "private.fait_tourner_et_ferme_les_autres(bytea, bytea, timestamptz)"),
    ("function", "public.confirme_le_changement_de_mot_de_passe(uuid, uuid, text)"),
    ("function", "private.ferme_les_autres_sessions(uuid, uuid, timestamptz)"),
    ("function", "public.cree_reinitialisation(text, bytea)"),
    ("function", "private.purge_password_reset(timestamptz, integer)"),
    ("table", "public.password_reset"),
    ("function", "public.cree_invitation(bytea)"),
    ("function", "private.cree_invitation(uuid, bytea, timestamptz)"),
    ("function", "public.mes_invitations(integer, timestamptz, uuid)"),
    ("function", "public.revoque_invitation(uuid)"),
    ("function", "public.etat_invitation(bytea)"),
    ("function", "public.compte_pour_email(text)"),
    ("function", "public.cree_session(uuid, bytea, text, text, bytea)"),
    ("function", "private.cree_session(uuid, bytea, text, text, bytea, timestamptz)"),
    ("function", "public.prend_un_creneau_reinit(bytea, integer, integer)"),
    ("function", "private.prend_un_creneau_reinit(bytea, integer, integer, timestamptz)"),
    # 0887 donne aux cartes du rattrapage le jour et le repas d'une seule carte.
    ("function", "public.repas_a_rattraper_de(uuid)"),
]


@pytest.mark.parametrize(("genre", "objet"), RETIRES)
def test_un_objet_retire_n_existe_plus(genre: str, objet: str, admin: psycopg.Connection[Ligne]) -> None:
    resolution = "to_regprocedure" if genre == "function" else "to_regclass"
    assert vrai(admin, f"select {resolution}(%s) is null", objet)


def test_la_purge_des_liens_de_reinitialisation_n_est_plus_planifiee(
    admin: psycopg.Connection[Ligne],
) -> None:
    assert not vrai(admin, "select exists (select 1 from cron.job where jobname = 'password-reset-purge')")


def test_le_scope_de_la_reinitialisation_est_refuse(admin: psycopg.Connection[Ligne]) -> None:
    with admin.transaction(force_rollback=True), pytest.raises(psycopg.errors.CheckViolation):
        admin.execute(
            "insert into public.login_throttle (scope, key, window_start) values ('reset', %s, now())",
            (bytes(32),),
        )


def test_une_part_qui_quitte_jetee_ne_declenche_plus_l_oubli_d_un_jete(
    admin: psycopg.Connection[Ligne],
) -> None:
    assert not vrai(
        admin,
        "select exists (select 1 from pg_trigger where tgrelid = 'public.portion'::regclass"
        " and tgname = 'portion_quitte_jetee')",
    )
