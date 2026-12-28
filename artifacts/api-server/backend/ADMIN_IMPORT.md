# Administration importée — préparation de migration

Le propriétaire a choisi d'adopter l'administration fournie et ses règles.

## Conservation des données

- Ne jamais exécuter le `schema.sql` du ZIP sur la base existante.
- Conserver toutes les identités UUID, codes de parrainage et relations de parrainage.
- Conserver le registre `op_ledger`, les achats, les portefeuilles et les demandes.
- Ne pas recopier le backend concurrent `shineray_*`, ni ses sessions.
- Raccorder les contrats JSON de l'interface importée aux services existants.
- Réutiliser la session d'administration sécurisée et la protection intersite.
- `004_imported_admin.sql` ajoute uniquement l'état du calendrier des retraits.

## Règles pour les nouvelles demandes

La politique actuelle fixe le minimum à 1 500 FCFA,
les frais à 10 %, les horaires à 10 h–minuit, fuseau Africa/Lagos,
et exige un produit acheté encore valide ou un VIP administratif actif.
Les frais sont `montant × 10 // 100`, le net est `montant - frais`.
Les demandes déjà enregistrées gardent leur montant net et leurs frais initiaux.
Une répétition idempotente d'une ancienne demande reste possible hors horaires.

Les règles financières actuelles sont décrites dans `FINANCE.md` :
bonus d'inscription de 1 500 FCFA, dépôt minimum de 3 000 FCFA et commissions
de 36/3/1 % sur le premier dépôt approuvé uniquement. L'import ne modifie pas
les achats ni leurs revenus. Les fonctions de présence et
de tâches déjà actives sur Open-Ear sont conservées : le ZIP ne les remplace pas.
Les changements de politique sont aussi reflétés dans les instructions clientes.

## Limites du ZIP, conservées explicitement

À la demande explicite du propriétaire, l’onglet Utilisateurs permet désormais
la suppression définitive des comptes présents lors de l’aperçu et de leurs
activités liées. Mot de passe administrateur, phrase de confirmation, consentement
à la perte des soldes et aperçu signé valable dix minutes sont obligatoires.
Une transaction atomique et un identifiant de demande protègent les reprises.
Produits, canaux, réglages, session et journal de sécurité administrateur restent
conservés ; les codes cadeaux déjà utilisés sont désactivés pour éviter de
reconstituer leur quota après suppression des écritures. Aucun paiement externe
n’est annulé ou remboursé par cette opération. Aucune suppression automatique.

Le backend refuse les modules blogue et réception de support, la modification libre des paramètres financiers et
l'activation des prestataires. L'interface affiche ces refus sans faux succès.
SonaraPay reste désactivé conformément à la demande antérieure du propriétaire.
Les comptes Cameroun déjà pris en charge sont consultables avec leurs vrais totaux.
La console native reste disponible pour contenus publics, audit et fonctions
complémentaires qui n'existent pas dans cette interface.

## Application et vérification

Appliquer la migration versionnée uniquement en développement avec le mécanisme
existant. Vérifier les comptes, soldes et totaux du registre avant/après, sans
afficher de données personnelles. Les tests utilisent un schéma jetable.
La base publiée n'est pas modifiée ici : la publication applique le diff de schéma
géré par Replit. Aucun DDL au démarrage ou script de migration de production.
