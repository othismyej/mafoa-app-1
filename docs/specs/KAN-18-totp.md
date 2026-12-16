# KAN-18 — Finaliser la double authentification (TOTP)

- **Ticket** : https://othmane-smyej.atlassian.net/browse/KAN-18
- **Epic** : à confirmer dans Jira (socle : comptes et sécurité)
- **Statut** : brouillon — décisions par défaut prises à la demande du Product Owner (« prendre
  les recommandations par défaut »), **toutes à confirmer** (voir « Questions ouvertes »).

## Contexte

La double authentification (TOTP, `allauth.mfa`) est obligatoire depuis le bootstrap :
`MFARequiredMiddleware` redirige tout utilisateur connecté sans TOTP actif vers
l'activation ; l'administration Django passe par la connexion allauth (`secure_admin_login`) ;
l'activation et la désactivation sont journalisées (`mfa_activated`, `mfa_deactivated`) ; les
codes erronés sont comptés comme des échecs de connexion (KAN-19).

Lors des premiers essais en local, des **codes valides ont été refusés**. Deux causes
identifiées dans django-allauth 65 :

1. `MFA_TOTP_TOLERANCE` vaut **0** par défaut : seul le code de la période de 30 s en cours est
   accepté. Un téléphone qui avance ou retarde de quelques secondes, ou un code saisi juste
   avant son renouvellement, est refusé.
2. La page d'activation **régénère le secret à chaque affichage** (`GET`). Si la page est
   rechargée (ou ouverte dans un second onglet, ou réaffichée par un retour arrière) après le
   scan du QR code, l'application d'authentification génère des codes pour un secret qui n'est
   plus celui de la session : tous les codes sont refusés.

Il manque aussi : un parcours d'activation guidé en français, l'accompagnement des codes de
récupération, et un moyen tracé de **réinitialiser le TOTP** d'un utilisateur qui a perdu son
téléphone. Les comptes sont gérés dans l'**administration Django** (`UserAdmin`,
`apps/accounts/admin.py`) : c'est là que se place l'action de réinitialisation.

## User story

En tant que membre de la direction, je veux activer et utiliser ma double authentification sans
codes refusés à tort, disposer de codes de récupération, et, si je perds mon téléphone, qu'un
administrateur puisse réinitialiser ma double authentification de façon tracée, afin d'accéder
à l'application en toute sécurité.

## Rôles et permissions

| Rôle | Accès |
|---|---|
| admin | Activation, codes de récupération pour son compte ; **réinitialisation du TOTP d'un autre utilisateur** (administration des comptes). |
| direction | Activation, codes de récupération pour son propre compte uniquement. Réinitialisation : 403 journalisé. |
| consultant, client (vague 2) | Réinitialisation : 403 journalisé. |
| non connecté | Redirection vers la connexion. |
| shell serveur (exploitation) | Commande `reinitialiser_totp`, journalisée. |

## Règles métier

### Tolérance et rejeu

1. `MFA_TOTP_TOLERANCE` vaut **1** par défaut (± 1 période de 30 s, recommandation de la
   RFC 6238 §5.2), configurable par la variable d'environnement `MFA_TOTP_TOLERANCE`. Valeurs
   admises : 0, 1 ou 2 ; toute autre valeur empêche le démarrage (`ImproperlyConfigured`).
2. Un code TOTP déjà accepté est refusé s'il est présenté à nouveau tant qu'il est dans la
   fenêtre de tolérance (anti-rejeu d'allauth, stocké dans le cache Redis). Le code saisi pour
   **activer** le TOTP est lui aussi marqué comme utilisé : il ne peut pas servir à la connexion
   suivante.
3. Les espaces et tirets saisis dans un code sont ignorés (« 123 456 » = « 123456 »).

### Activation

4. Le secret proposé à l'activation reste **le même pendant toute la session** tant que le TOTP
   n'est pas activé : recharger la page n'invalide plus le QR code déjà scanné. Il est effacé
   de la session dès l'activation.
5. La page d'activation, en français, présente trois étapes : installer une application
   d'authentification (Google Authenticator, Microsoft Authenticator, FreeOTP, 1Password…),
   scanner le QR code **ou** saisir la clé affichée en texte (avec un bouton « Copier »),
   saisir le code à 6 chiffres.
6. Un code refusé affiche un message clair : vérifier que la date et l'heure du téléphone sont
   réglées automatiquement, saisir le code actuellement affiché, un code déjà utilisé n'étant
   plus accepté. Le même message s'applique à la connexion.

### Codes de récupération

7. Les codes de récupération sont activés (`MFA_SUPPORTED_TYPES = ["totp", "recovery_codes"]`) :
   10 codes à 8 chiffres, générés automatiquement à l'activation du TOTP.
8. Juste après l'activation, l'utilisateur est conduit à la page des codes, qui l'invite à les
   conserver hors du téléphone (impression, gestionnaire de mots de passe) et propose
   « Télécharger » (fichier `text/plain; charset=utf-8`, jamais mis en cache : `no-store`) et
   « Imprimer ». Une fois l'activation **réussie**, la session reçoit un marqueur
   `{user_id, at}` : pendant 5 minutes, pour **ce même utilisateur dans cette même session**,
   la consultation et le téléchargement des codes ne redemandent pas d'authentification (la
   régénération, si). Le bouton « J'ai conservé mes codes » (POST) retire le marqueur. Toute
   autre session, ou après ce délai : nouvelle authentification. Les codes restent ensuite
   consultables depuis « Sécurité » après nouvelle authentification (comportement d'allauth,
   `MFA_RECOVERY_CODES_SHOW_ONCE = False`).
9. Chaque code de récupération n'est utilisable **qu'une fois**, à la place d'un code TOTP lors
   de la connexion. La page de saisie du code le rappelle.
10. L'utilisateur peut régénérer ses codes (après nouvelle authentification) : les anciens
    deviennent invalides.
11. Journalisation : utilisation d'un code de récupération (`mfa_recovery_code_used`, avec le
    nombre de codes restants), régénération (`mfa_recovery_codes_regenerated`), code de double
    authentification refusé (`mfa_failed`, type d'authentificateur, connexion ou
    ré-authentification). **Jamais** le code saisi.

### Réinitialisation par un administrateur

12. Action « Réinitialiser la double authentification » sur la fiche d'un utilisateur dans
    l'administration des comptes, **réservée au rôle admin** (contrôle côté serveur ; tout autre
    rôle reçoit un 403 journalisé `access_denied`).
13. L'admin doit s'être **ré-authentifié récemment** (mot de passe ou code, 5 minutes,
    mécanisme d'allauth) pour afficher ou soumettre le formulaire ; sinon il est redirigé vers
    la ré-authentification et sa soumission reprend ensuite. Le formulaire exige un **motif**
    (obligatoire, 500 caractères au plus) et une case « Je confirme… » cochée. Rien n'est
    modifié sur un simple affichage (`GET`).
14. La réinitialisation, en une transaction :
    - supprime tous les authentificateurs de l'utilisateur (TOTP et codes de récupération) ;
    - **invalide toutes ses sessions actives** (il est déconnecté partout) ;
    - journalise `mfa_reset` : acteur, utilisateur ciblé, motif, types supprimés, nombre de
      sessions invalidées, origine (`admin` ou `commande`) — **sans aucun secret ni code**.
15. À sa connexion suivante (mot de passe), l'utilisateur est redirigé vers l'activation du TOTP
    (middleware existant) ; aucune autre page ne lui est accessible avant.
16. Un administrateur **ne peut pas réinitialiser son propre TOTP** par cette voie : il passe par
    un autre administrateur. S'il est le **seul administrateur actif**, le refus le renvoie à la
    commande de gestion `reinitialiser_totp`.
17. Un utilisateur sans double authentification active : l'action est refusée avec un message
    (rien à réinitialiser).
18. Commande de secours (accès serveur) :
    `manage.py reinitialiser_totp --email <compte> --acteur <email d'un admin> --motif "<motif>"`,
    mêmes effets et même journalisation que la règle 14 (origine `commande`). `--acteur` doit
    être un **compte administrateur actif** (rattaché comme acteur de l'entrée) ; le journal
    ajoute l'utilisateur système et le nom de la machine. Un admin ne peut viser **son propre
    compte** que s'il est le **seul administrateur actif** ; ce cas est tracé
    (`auto_reinitialisation_seul_admin`), sinon la commande refuse. Même contrôle de
    `--acteur` et même contexte pour `rechiffrer_mfa` et `debloquer_connexions` (KAN-19). Erreur explicite si l'acteur n'est pas un admin actif, si le compte est inconnu,
    sans double authentification, ou si le motif est vide.

### Chiffrement des secrets en base

19. Le secret TOTP et la graine des codes de récupération (et d'éventuels codes importés) sont
    **chiffrés** dans `mfa_authenticator.data` (Fernet, préfixe `fernet:`), via l'adaptateur
    MFA. Aucune valeur en clair en base.
20. Clé dédiée `MFA_ENCRYPTION_KEY` (variable d'environnement) : **obligatoire en production**
    (démarrage refusé sinon) ; vide en développement et en test, une clé dérivée de
    `SECRET_KEY` est utilisée (documenté dans `.env.example`). Une clé mal formée empêche le
    démarrage.
21. Rotation : nouvelle clé dans `MFA_ENCRYPTION_KEY`, anciennes dans
    `MFA_ENCRYPTION_KEYS_ANCIENNES` (lisibles), puis `manage.py rechiffrer_mfa --acteur …`
    (journalisée) ; les anciennes clés peuvent ensuite être retirées. Une valeur indéchiffrable
    produit une erreur explicite (jamais une acceptation). `rechiffrer_mfa --verifier` (à
    lancer après chaque déploiement) compte les secrets encore en clair, n'écrit rien et sort
    avec le code 1 s'il y en a. La clé est sauvegardée hors de la base (gestionnaire de
    secrets) ; sa perte impose de réinitialiser le TOTP de tous les comptes.
22. Migration de données `accounts.0002` : chiffre les authentificateurs existants, sans
    rechiffrer ce qui l'est déjà (idempotente) ; réversible (retour en clair).

## Critères d'acceptation

- **CA1** — Avec la configuration par défaut, un code de la période précédente ou suivante
  (± 30 s) est accepté, à l'activation comme à la connexion ; un code décalé de ± 2 périodes
  est refusé. `MFA_TOTP_TOLERANCE` se règle par variable d'environnement (0 à 2).
- **CA2** — Un code TOTP accepté une fois est refusé à la seconde présentation ; le code
  d'activation est refusé s'il est réutilisé pour se connecter.
- **CA3** — Recharger la page d'activation conserve le même secret ; après activation, le secret
  n'est plus en session.
- **CA4** — La page d'activation est en français, affiche le QR code, la clé en texte, les
  applications conseillées ; un code refusé affiche le message sur l'heure du téléphone.
- **CA5** — Après activation, 10 codes de récupération sont générés et affichés avec
  l'invitation à les conserver, le téléchargement et l'impression.
- **CA6** — Un code de récupération permet de se connecter une seule fois ; son utilisation est
  journalisée sans le code ; la régénération est journalisée et invalide les anciens codes.
- **CA7** — Un utilisateur `direction` ou `consultant` qui ouvre ou soumet la réinitialisation
  reçoit un 403, journalisé `access_denied` ; rien n'est supprimé.
- **CA8** — Un admin qui soumet la réinitialisation sans motif ou sans confirmation voit une
  erreur ; rien n'est supprimé.
- **CA9** — Une réinitialisation valide supprime les authentificateurs de la cible, invalide ses
  sessions (sans toucher celles de l'admin), journalise `mfa_reset` (acteur, cible, motif) sans
  secret ni code ; à la connexion suivante la cible doit réactiver son TOTP.
- **CA10** — Un admin ne peut pas réinitialiser son propre TOTP ; s'il est le seul admin, le
  message renvoie à la commande `reinitialiser_totp`.
- **CA11** — La commande `reinitialiser_totp` produit les mêmes effets et la même trace
  (origine `commande`, acteur = compte admin, utilisateur système et machine) ; elle échoue
  proprement (acteur non admin, inactif ou inconnu, compte inconnu, sans TOTP, motif vide,
  auto-réinitialisation alors qu'un autre admin actif existe) ; l'auto-réinitialisation du seul
  admin est tracée. `rechiffrer_mfa` et `debloquer_connexions` exigent aussi un admin actif.
- **CA12** — Aucun journal ne contient de secret TOTP ni de code (TOTP ou de récupération).
- **CA13** — Un admin sans ré-authentification récente est redirigé vers la ré-authentification
  (affichage comme soumission) ; rien n'est supprimé avant.
- **CA14** — Après activation, `Authenticator.data` ne contient ni le secret TOTP ni les codes
  en clair ; activation, connexion par TOTP et par code de récupération fonctionnent ; la
  migration chiffre l'existant (idempotente, réversible) ; la rotation fonctionne ; la clé est
  exigée en production ; `rechiffrer_mfa --verifier` détecte les secrets en clair sans rien
  écrire (code de sortie 1).
- **CA15** — Le marqueur post-activation est propre à l'utilisateur et à la session, retiré par
  « J'ai conservé mes codes » ; une autre session du même utilisateur exige la
  ré-authentification ; le fichier téléchargé est en `text/plain; charset=utf-8` et
  `Cache-Control: no-store` ; activation et téléchargement sont bien servis par les vues
  ajustées de l'application (et non celles d'allauth).

## Cas limites et erreurs

- Utilisateur ciblé inexistant (URL forgée) : 404 pour un admin.
- Utilisateur ciblé désactivé : la réinitialisation reste possible (ménage avant réactivation).
- Redis indisponible : l'anti-rejeu et la limitation des tentatives échouent en erreur
  (« fail closed », KAN-19), jamais en acceptation silencieuse.
- Limitation des tentatives (KAN-19) inchangée : 5 codes erronés bloquent le compte 15 min ;
  `debloquer_connexions` lève le blocage.

## Traçabilité et conformité

- Journal d'audit : `mfa_activated` / `mfa_deactivated` (existants), `mfa_failed`,
  `mfa_recovery_code_used`, `mfa_recovery_codes_regenerated`, `mfa_reset`, `access_denied`.
  Aucun secret, code ou valeur chiffrée n'est journalisé.
- Données personnelles : seul l'email de l'utilisateur interne apparaît (libellé de l'objet).
- IA : non utilisée.
- Biais : sans objet.

## Hors périmètre

- Clés de sécurité / passkeys (WebAuthn), appareils de confiance (« se souvenir de cet
  appareil »).
- Notification par email de l'utilisateur lors d'une réinitialisation.
- Écran d'administration des comptes hors admin Django (vague ultérieure).

## Questions ouvertes

Décisions par défaut appliquées, **à confirmer** par le Product Owner :

- [ ] Tolérance ± 1 période (± 30 s), configurable (0 à 2).
- [ ] Codes de récupération consultables à nouveau après ré-authentification et
      téléchargeables (`MFA_RECOVERY_CODES_SHOW_ONCE = False`) plutôt qu'affichés une seule fois.
- [ ] Réinitialisation depuis l'administration Django (là où les comptes sont gérés).
- [ ] Auto-réinitialisation interdite, y compris pour le seul admin (commande serveur).
- [ ] Journalisation des codes refusés (`mfa_failed`) : utile au diagnostic et à la détection
      d'attaques, au prix d'un volume de journal un peu plus élevé.
- [ ] Pas d'email à l'utilisateur lors d'une réinitialisation (à prévoir avec l'envoi d'emails).
- [ ] **Réinitialiser aussi le mot de passe** de la cible lors d'une réinitialisation du TOTP
      (suggestion de la relecture conformité) : **non fait**. Le mécanisme d'invitation
      n'accepte que des comptes nouveaux, et la réinitialisation par email d'allauth suppose un
      envoi d'emails non encore mis en place ; rendre le mot de passe inutilisable bloquerait
      la personne sans canal pour en choisir un. À trancher (ex. invitation de « réactivation »
      sur le compte existant).
- [ ] Marqueur post-activation (5 minutes, même session) dispensant de ré-authentification pour
      voir les codes juste après l'activation.
- [ ] Ré-authentification de l'admin exigée avant toute réinitialisation (5 minutes).
