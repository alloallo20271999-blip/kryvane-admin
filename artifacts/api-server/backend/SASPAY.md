# Encaissements Saspay

Les nouvelles intentions du client passent par `/api/payments` et Saspay.
Les demandes SonaraPay historiques restent liées à SonaraPay ; leur historique,
leur identité et leurs crédits ne sont ni réécrits ni recréés chez Saspay.
Les anciennes routes SonaraPay demeurent compatibles pour ces demandes, mais
refusent de nouvelles intentions dès que Saspay est configuré.

## Configuration

`SASPAY_API_KEY` est un secret exclusivement serveur. Une clé `sk_test_…`
utilise `https://sandbox-api.saspay.me/api/v1`, une clé de production utilise
`https://api.saspay.me/api/v1`. Ne jamais mettre cette clé dans Vite, le dépôt,
une réponse API ou un journal.

La migration SQL additive `011_saspay_payments.sql` distingue explicitement les
prestataires. Le mécanisme SQL existant reste propriétaire du schéma ; ne pas
utiliser le schéma Drizzle vide du modèle. Appliquer en développement avec
`python -m backend.migrate_dev` ; intégrer le changement de schéma lors de la
publication avant de servir les nouvelles routes. Aucun DDL au démarrage.

## Réseaux et pays

L'intersection des pays d'inscription, des pays/réseaux actifs et de la
disponibilité **payin du marchand** détermine les opérateurs proposés.
Le catalogue est relu en serveur, mis en cache 60 secondes, avec cache d'échec
court. Wave Côte d'Ivoire est toujours exclu, même s'il est disponible chez
Saspay. Ses canaux manuels configurés dans l'administration restent inchangés.
Le Niger reste exclusivement manuel, même si Airtel Niger est disponible chez
Saspay. Seuls Bénin, Togo, Côte d'Ivoire hors Wave, Cameroun et Burkina Faso
peuvent créer de nouvelles demandes automatiques.

## Coordonnées client et confidentialité

Le serveur génère des alias techniques stables par compte : prénom `Client`,
nom `HONOR` avec identifiant opaque, et e-mail sous `customer.invalid`.
Ce domaine réservé empêche l'envoi accidentel de reçus à un tiers. Ce ne sont
pas des identités vérifiées ni un contournement du KYC ; si un gateway exige
des coordonnées réelles, son refus est signalé et nécessite une décision du
marchand. Aucun champ nom, prénom ou e-mail n'est ajouté au formulaire.
Le téléphone du payeur demeure le vrai numéro saisi et validé pour son pays.

## Initiation, OTP et redirection

- UUID et corps figé par intention ; les rejouements gardent le même
  `Idempotency-Key`. Un GET n'initie jamais un paiement.
- OTP avant paiement uniquement selon `payin.otp_required`/`otp_instructions`.
  Le code brut n'est ni journalisé ni conservé en base ou stockage du navigateur.
  Son empreinte lie une reprise à ce même code lorsque la réponse initiale a
  été perdue ; une référence déjà connue se vérifie sans réexpédier le code.
- Un code reçu après initiation utilise `/confirm-otp/`, jamais `/retry/` pour
  relancer un débit. Le bouton est explicite : le client doit avoir reçu un code.
- Une `checkout_url` HTTPS valide entraîne une redirection. Le brouillon reste
  récupérable, un marqueur par demande évite une boucle de retour, et un lien
  de continuation reste visible. Aucun message ne promet un push dans ce cas.
- Le champ `return_url` est évoqué dans la prose Saspay mais absent du schéma
  OpenAPI softpay consulté ; il n'est pas inventé dans le corps envoyé. Le
  client peut revenir au checkout sauvegardé pour vérifier le résultat.

## Crédit

Seul `GET /payments/{uuid}/verify/` authentifié peut autoriser le crédit.
Le serveur compare UUID prestataire, pays/réseau figés, montant demandé exact
(décimal), devise, description, référence, type PAIEMENT et sens INBOUND.
Une incohérence passe en revue, sans crédit. La création et la confirmation OTP
ne suffisent jamais, même si leur réponse annonce SUCCESS.

Le crédit unique et les commissions utilisent la transaction comptable
existante. Un réconciliateur vérifie les références connues sans nouveau POST.
Une rotation de clé ne recrée jamais une demande incertaine ; une référence
connue peut toujours être vérifiée en lecture seule avec la clé actuelle.

## Webhooks

Configurer depuis le tableau de bord Saspay uniquement (la clé API ne peut pas
créer ni modifier un webhook) :

- URL : `https://<domaine-public-publié>/api/webhooks/saspay`.
- Événements : `transaction.success`, `transaction.failed`,
  `transaction.cancelled` ; `transaction.created` est également accepté.
- Environnement identique à celui de la clé API (production ou sandbox).
- Enregistrer le `signing_secret` dans le secret serveur
  `SASPAY_WEBHOOK_SECRET`, jamais dans le chat, Git, Vite ou le navigateur.
  Il n'est affiché qu'à la création ou rotation dans Saspay.

Publier la nouvelle route et la configuration avant le test de livraison
`webhook.test` depuis Saspay. Le point de réception ne demande aucune session
utilisateur ni en-tête CSRF, mais refuse toute notification non signée, expirée
ou reçue sans secret configuré. La signature HMAC-SHA256 est vérifiée en temps
constant sur `timestamp + "." + corps brut`, avec une tolérance de 300 secondes.
L'en-tête d'événement doit correspondre à l'événement du corps signé.

Une notification ne peut ni choisir un compte utilisateur, ni créer un
paiement, ni autoriser seule un crédit. Seul un UUID Saspay déjà associé à une
demande locale peut déclencher un GET de vérification authentifié ; les
contrôles de montant/devise/réseau/pays/description/type et le verrou comptable
existants protègent le crédit. Les doublons ne créditent pas deux fois.
Un paiement en revue reste en revue ; une notification d'échec ne retire
jamais un crédit déjà confirmé.

Un échec réseau renvoie 503 pour que Saspay retente la livraison. Une
notification de succès dont la vérification est encore en attente renvoie
également 503. Si la notification arrive avant l'enregistrement local de
l'UUID prestataire, le réconciliateur existant assure la vérification ultérieure.
Les données du webhook, ses signatures et le secret ne sont pas journalisés.

## Vérifications sans débit réel

`backend.tests.test_saspay` couvre les cinq pays automatiques, le blocage du
Niger, les alias, OTP avant/après,
les rejouements, les coupures réseau, les références historiques, les écarts
de vérification, les rotations et le crédit unique. Les appels mutateurs
Saspay sont simulés. Les lectures authentifiées du catalogue réel n'encaissent
pas d'argent. Aucun paiement réel n'est nécessaire pour ces vérifications.
