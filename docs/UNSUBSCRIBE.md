# Documentation — `unsubscribe_gmail.py`

`unsubscribe_gmail.py` est un script Python permettant d'analyser une boîte Gmail sur une période donnée, de détecter les en-têtes de désabonnement (`List-Unsubscribe` et `List-Unsubscribe-Post`), d'exécuter les requêtes de désabonnement avec **confirmation explicite** pour chaque expéditeur, d'envoyer éventuellement les messages correspondants à la corbeille (`--delete`) et de journaliser l'ensemble des actions.

## Prérequis et installation

### 1. Dépendances Python

Installez les bibliothèques officielles Google et `requests` :

```bash
pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib requests
```

### 2. Création des identifiants OAuth (clé / client API) dans Google Cloud Console

Pour accéder à la boîte Gmail via l'API officielle avec le scope `https://www.googleapis.com/auth/gmail.modify`, le script utilise un client OAuth 2.0 de type **Application de bureau** (*Desktop app*). Créez votre projet et vos identifiants dans **Google Cloud Console** en activant d'abord la **Gmail API** (*APIs & Services > Library*), puis en configurant l'écran de consentement OAuth (*Google Auth platform*) en mode **Testing** en ajoutant votre adresse Gmail dans **Test users** (ce qui évite les procédures de validation liées aux scopes Gmail restreints pour un usage personnel). Rendez-vous ensuite dans **Clients** (ou *APIs & Services > Credentials*), cliquez sur **Create Client** / **+ Create Credentials > OAuth client ID**, sélectionnez le type **Desktop app** (indispensable pour les redirections locales sur port dynamique `127.0.0.1`), puis téléchargez le fichier JSON et enregistrez-le sous le nom `credentials.json` dans le répertoire du script. Lors de la première exécution, le flux local (`host="127.0.0.1"`, `port=0`) ouvre le navigateur, récupère l'autorisation et génère un fichier local `token_<adresse>.json` pour les exécutions suivantes.

## Utilisation en ligne de commande

```bash
python unsubscribe_gmail.py --account <adresse_gmail> --period <periode> [--delete] [--credentials <fichier>] [--log-file <fichier>]
```

### Arguments

* `--account` *(obligatoire)* : adresse e-mail du compte Gmail cible (ex. `utilisateur@gmail.com`). Elle sert à pré-remplir `login_hint` et à nommer le fichier de jeton local (`token_<adresse>.json`).
* `--period` *(obligatoire)* : période de recherche au format Gmail `newer_than:` (ex. `7d`, `30d`, `6m`, `1y`).
* `--delete` *(optionnel)* : après le traitement du désabonnement pour un expéditeur, demande confirmation pour déplacer vers la corbeille (`messages().trash()`) tous les messages reçus de cet expéditeur sur la période indiquée.
* `--credentials` *(optionnel, défaut : `credentials.json`)* : chemin vers le fichier JSON des identifiants OAuth téléchargé depuis Google Cloud Console.
* `--log-file` *(optionnel, défaut : `unsubscribe_log.txt`)* : chemin vers le fichier texte de journalisation.

### Exemples

Analyse sur 1 an avec confirmation de désabonnement uniquement :

```bash
python unsubscribe_gmail.py --account mon.adresse@gmail.com --period 1y
```

Analyse sur 6 mois avec proposition de mise à la corbeille et journal personnalisé :

```bash
python unsubscribe_gmail.py --account mon.adresse@gmail.com --period 6m --delete --log-file logs/desabonnement_6m.log
```

## Exemple d'interaction dans la console

Lors de l'exécution avec `--delete`, le script affiche les détails de chaque expéditeur détecté et demande une validation étape par étape :

```text
------------------------------------------------------------
Expéditeur : Tripadvisor <product@mp1.tripadvisor.com> <product@mp1.tripadvisor.com>
Messages   : 1 sur la période | Dernier objet : Votre newsletter du mois de juin
Méthode    : One-Click POST (RFC 8058)
URL        : https://05.emailinboundprocessing.com/enc_user/list_unsubscribe?d=<jeton_encodé>&1=1
Mailto     : mailto:unsubscribe@unsubscribe-05.emailinboundprocessing.com?subject=Unsubscribe...
Confirmer le désabonnement ? [o/N] : o
2026-12-08 19:33:52 | INFO | Désabonnement réussi (One-Click POST) vers https://05.emailinboundprocessing.com/enc_user/list_unsubscribe?d=<jeton_encodé>&1=1 [HTTP 200]
Supprimer (mettre à la corbeille) tous les mails de product@mp1.tripadvisor.com sur '1y' ? [o/N] : o
2026-12-08 19:33:53 | INFO | 1 mail(s) supprimé(s) (mis à la corbeille) pour product@mp1.tripadvisor.com.
```

## Fonctionnement et mécanismes de désabonnement

1. **Recherche et regroupement** : le script interroge l'API Gmail avec `newer_than:<periode>` et des mots-clés liés au désabonnement, lit les métadonnées (`From`, `Subject`, `List-Unsubscribe`, `List-Unsubscribe-Post`) et regroupe les résultats par adresse d'expéditeur.
2. **Confirmation interactive** : pour chaque expéditeur détecté, le script affiche l'expéditeur, le nombre de messages sur la période, le dernier objet, le mécanisme détecté et la cible (`URL` ou `mailto:`), puis demande une confirmation explicite (`o/N`).
3. **Ordre de priorité des requêtes** :
   * **One-Click POST (RFC 8058)** : si `List-Unsubscribe=one-click` est présent dans `List-Unsubscribe-Post` et qu'une URL HTTP(S) est disponible, envoie une requête `POST` avec `List-Unsubscribe=One-Click`.
   * **HTTP GET** : sinon, si une URL HTTP(S) est présente dans `List-Unsubscribe`, envoie une requête `GET`.
   * **Mailto** : sinon, si une URI `mailto:` est présente, envoie un e-mail via `users().messages().send()` avec l'objet et le corps extraits de l'URI.
   * **Aucun mécanisme** : si aucun lien HTTP(S) ou `mailto:` exploitable n'est trouvé, l'action est marquée comme ignorée.

## Journalisation et bilan

Toutes les opérations sont écrites simultanément dans la console et dans le fichier de log (par défaut `unsubscribe_log.txt`) avec horodatage et niveau de gravité.

En fin d'exécution, un bilan récapitule :

* le nombre d'abonnements trouvés ;
* le statut des désabonnements : **réussi**, **échoué** ou **ignoré** ;
* le nombre total de mails supprimés (mis à la corbeille).

## Limites connues

* Certains liens `https://` nécessitent une session web authentifiée ou l'exécution de JavaScript côté navigateur : une requête HTTP directe peut alors ne pas finaliser le désabonnement.
* La suppression effectuée par `--delete` déplace les messages vers la corbeille (`trash`) plutôt que de les effacer définitivement.

*Signé : Gemini (Assistant IA)*