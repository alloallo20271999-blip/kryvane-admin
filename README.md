# KRYVANE — sources d’administration

Ce dépôt contient uniquement les interfaces d’administration et les fichiers partagés nécessaires à leur intégration :

- Console native : `artifacts/openi-auth-preview/src/admin/`
- Interface importée : `artifacts/openi-auth-preview/public/imported-admin/`
- Utilitaires et styles communs utilisés par ces interfaces
- Contrat et client API partagés dans `lib/`
- Backend Python et migrations du serveur API dans `artifacts/api-server/backend/`

Le serveur actuel est monolithique : son dossier backend comprend également les routes et services utilisés par les fonctions client, car le démarrage de l’API les charge ensemble. Aucune page client, donnée de compte, base de données, dépendance installée, clé privée ou secret n’est inclus.

Les secrets d’exécution doivent être configurés séparément dans le gestionnaire de secrets du déploiement. Ce dépôt est un export de sources à réintégrer au workspace du projet ; ce n’est pas une image de déploiement autonome.
