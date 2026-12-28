# Paynora — dépôts automatiques et choix administrateur

## Portée

Par défaut, les **nouvelles** demandes du Bénin (`BJ`), du Togo (`TG`), du
Burkina Faso (`BF`) et du Cameroun (`CM`) utilisent Paynora. La Côte d’Ivoire
conserve SasPay. Niger et Wave Côte d’Ivoire restent manuels dans tous les modes.
Une demande déjà enregistrée garde son prestataire d’origine, dans tous les pays.
Aucun retrait n’est envoyé à Paynora.

La variable secrète `PAYNORA_SECRET_KEY` est utilisée exclusivement par le serveur.
En son absence, les dépôts routés vers Paynora sont explicitement indisponibles :
aucun basculement silencieux vers un autre prestataire.

## Choix depuis l’administration

Administration originale : **Paramètres → Agrégateur des dépôts par pays**.
Console native : **Canaux → Agrégateur des dépôts par pays**.
Chaque pays éligible possède sa propre ligne avec **SasPay** et **Paynora**.
Le choix enregistré est marqué « actif ». Seules les nouvelles demandes du
pays choisi changent de prestataire. Niger est affiché en lecture seule, manuel ;
Wave Côte d’Ivoire reste toujours manuel.

Les choix globaux enregistrés avant ce réglage par pays sont conservés comme
configuration de départ, sans réinitialisation. Chaque modification par pays
prend ensuite priorité sur cet ancien choix, sans modifier les autres pays.
Les anciens clients administrateur peuvent encore envoyer une sélection globale ;
les deux interfaces actuelles envoient toujours le pays avec leur modification.

Le réglage est privé, persistant, audité et partagé entre les deux consoles.
L’absence de ligne signifie la configuration initiale ; aucune donnée de
développement n’a besoin d’être copiée en production.
Un changement requiert une session administrateur, la protection des mutations
et la dernière révision du réglage. Une version périmée est refusée (409).
Il est impossible de sélectionner un agrégateur dont la clé est absente.

Le changement s’applique sans redémarrage, uniquement à la création d’une nouvelle
demande. La sélection est revérifiée sous verrou avant son enregistrement ;
une modification concurrente ne peut pas déclencher une collecte sur deux prestataires.
Ce mécanisme est un choix administrateur, **pas** un basculement automatique après
un échec ou un débit incertain. Les anciennes demandes restent vérifiables
sur leur agrégateur d’origine.

## Contrat utilisé

Équivalent REST du SDK serveur officiel `https://paynora.online/sdk/paynora.mjs` :

- `POST /api/public/v1/payments/create` : montant et devise serveur, pays du compte,
  `customer_pays_fees: false`, clé d’idempotence immuable de la demande locale.
- `POST /api/public/v1/payments/confirm/:id` : pays, opérateur, téléphone national
  (commençant par `01` au Bénin), alias technique client et e-mail générés côté serveur.
  Aucun nouveau champ d’identité sur le frontend.
- `GET /api/public/v1/payments/verify/:id` : seule preuve autorisant le crédit.

Réseaux vérifiés dans le catalogue public Paynora :

| Pays | Devise | Opérateurs |
| --- | --- | --- |
| Bénin | XOF | `mtn_momo`, `moov_money`, `celtiis_cash` |
| Togo | XOF | `moov_money`, `togocel` |
| Burkina Faso | XOF | `moov_money`, `orange_money` |
| Cameroun | XAF | `mtn_momo`, `orange_money` |
| Côte d’Ivoire, sur sélection explicite | XOF | `mtn_momo`, `moov_money`, `orange_money` |

Mixx Togo et Wave Côte d’Ivoire ne sont pas proposés en automatique.
Le compte marchand doit être validé,
les tarifs négociés lorsque nécessaire et les réseaux réellement activés.
Le serveur affiche une erreur explicite si le prestataire refuse l’activation,
les coordonnées ou le tarif ; il ne simule jamais un paiement réussi.

Une clé Test valide seulement les paramètres : **ni débit, ni paiement simulé,
ni crédit**. Un résultat `validated` est affiché comme mode test, pas comme succès.

## Reprise et crédit

La réponse de création ne déclenche pas une navigation vers `checkout_url`.
La confirmation directe est privilégiée ; seule l’action `redirect` peut fournir
une URL HTTPS de continuation. Les parcours OTP ne sont pas disponibles.

Une marque durable est écrite **avant** l’envoi de la confirmation. Une interruption
pendant cette étape conduit uniquement à une vérification, jamais à une seconde
confirmation. Si la réponse de création est perdue, seul un nouvel essai explicite
réutilise la même clé et le même contenu. Une lecture ne crée pas de demande.
Une clé API modifiée ne permet jamais de recréer une demande incertaine.

Le crédit nécessite une transaction `success` dans `payments`, avec montant et
devise identiques à la demande et une référence non vide et non déjà utilisée.
Un statut global `success`, une redirection ou un POST « success » ne suffisent pas.
Plusieurs succès sur une page réutilisable ou une incohérence passent en vérification
manuelle. Le crédit et le statut final sont enregistrés dans la même transaction.

## Notifications et publication

La documentation fournie indique que les webhooks marchands ne sont pas encore
connectés. Aucun secret ni endpoint de webhook Paynora fictif n’a été ajouté.
Le serveur vérifie les demandes connues toutes les dix secondes, même si le client
ferme sa page ; le navigateur utilise aussi un intervalle de dix secondes.

Appliquer les migrations de développement avec le mécanisme existant : autorisation
du prestataire Paynora, puis table privée de choix d’agrégateur. Elles ne réécrivent
ni les transactions ni les soldes.
Avant la publication, vérifier que la contrainte de production autorisera
`sonarapay`, `saspay` et `paynora` ; ne pas lancer de DDL au démarrage du serveur.

Tests : schémas PostgreSQL jetables et transports simulés. **Aucun encaissement
réel** ne doit être déclenché pour vérifier cette intégration.
