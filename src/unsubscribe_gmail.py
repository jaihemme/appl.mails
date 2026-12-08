import argparse
import base64
import email
import logging
import os
import re
import sys
from email.message import EmailMessage
from urllib.parse import parse_qs, unquote, urlparse

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


def setup_logger(log_file: str) -> logging.Logger:
    """Configure la journalisation vers la console et un fichier texte."""
    logger = logging.getLogger("unsubscribe_gmail")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger


def get_gmail_service(account: str, credentials_path: str = "credentials.json"):
    """Authentifie l'utilisateur et retourne un client Gmail API."""
    safe_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", account)
    token_path = f"token_{safe_name}.json"
    creds = None

    if os.path.exists(token_path):
        creds = Credentials.from_authorized_user_file(token_path, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(credentials_path):
                raise FileNotFoundError(
                    f"Fichier '{credentials_path}' introuvable. Téléchargez-le depuis Google Cloud Console."
                )
            flow = InstalledAppFlow.from_client_secrets_file(credentials_path, SCOPES)
            creds = flow.run_local_server(host="127.0.0.1", port=0, login_hint=account)

        with open(token_path, "w", encoding="utf-8") as token_file:
            token_file.write(creds.to_json())

    return build("gmail", "v1", credentials=creds)


def parse_list_unsubscribe(raw_header: str) -> tuple[list[str], list[str]]:
    """Extrait les URLs HTTP(S) et les adresses mailto: depuis l'en-tête List-Unsubscribe."""
    urls = []
    mailtos = []
    matches = re.findall(r"<([^>]+)>", raw_header or "")
    for item in matches:
        item = item.strip()
        if item.lower().startswith(("http://", "https://")):
            urls.append(item)
        elif item.lower().startswith("mailto:"):
            mailtos.append(item)
    return urls, mailtos


def send_mailto_unsubscribe(service, mailto_uri: str) -> bool:
    """Envoie un e-mail de désabonnement via l'API Gmail à partir d'une URI mailto:."""
    parsed = urlparse(mailto_uri)
    recipient = parsed.path
    if not recipient:
        return False

    query_params = parse_qs(parsed.query)
    subject = query_params.get("subject", ["Unsubscribe"])[0]
    body = query_params.get("body", ["Please unsubscribe me from this mailing list."])[0]

    msg = EmailMessage()
    msg["To"] = recipient
    msg["Subject"] = unquote(subject)
    msg.set_content(unquote(body))

    encoded_message = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    service.users().messages().send(
        userId="me", body={"raw": encoded_message}
    ).execute()
    return True


def perform_unsubscribe(service, info: dict, logger: logging.Logger) -> str:
    """
    Exécute la requête de désabonnement.
    Retourne 'reussi', 'echoue' ou 'ignore'.
    """
    one_click = "list-unsubscribe=one-click" in (info.get("list_unsubscribe_post") or "").lower()
    urls = info["urls"]
    mailtos = info["mailtos"]

    try:
        if one_click and urls:
            target_url = urls[0]
            resp = requests.post(
                target_url,
                data={"List-Unsubscribe": "One-Click"},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=15,
            )
            resp.raise_for_status()
            logger.info(f"Désabonnement réussi (One-Click POST) vers {target_url} [HTTP {resp.status_code}]")
            return "reussi"

        if urls:
            target_url = urls[0]
            resp = requests.get(target_url, timeout=15, allow_redirects=True)
            resp.raise_for_status()
            logger.info(f"Désabonnement réussi (HTTP GET) vers {target_url} [HTTP {resp.status_code}]")
            return "reussi"

        if mailtos:
            target_mailto = mailtos[0]
            if send_mailto_unsubscribe(service, target_mailto):
                logger.info(f"Désabonnement réussi (Mailto) envoyé à {target_mailto}")
                return "reussi"
            logger.warning(f"Désabonnement échoué : adresse mailto invalide ({target_mailto})")
            return "echoue"

        logger.info("Désabonnement ignoré : aucun mécanisme HTTP ou mailto exploitable.")
        return "ignore"

    except requests.RequestException as exc:
        logger.error(f"Désabonnement échoué (erreur HTTP) : {exc}")
        return "echoue"
    except Exception as exc:
        logger.error(f"Désabonnement échoué : {exc}")
        return "echoue"


def delete_sender_emails(service, sender_addr: str, period: str, logger: logging.Logger) -> int:
    """Déplace tous les e-mails de l'expéditeur sur la période donnée vers la corbeille."""
    query = f"from:{sender_addr} newer_than:{period}"
    message_ids = []
    page_token = None

    while True:
        results = (
            service.users()
            .messages()
            .list(userId="me", q=query, pageToken=page_token, maxResults=100)
            .execute()
        )
        for msg in results.get("messages", []):
            message_ids.append(msg["id"])
        page_token = results.get("nextPageToken")
        if not page_token:
            break

    deleted_count = 0
    for msg_id in message_ids:
        service.users().messages().trash(userId="me", id=msg_id).execute()
        deleted_count += 1

    logger.info(f"{deleted_count} mail(s) supprimé(s) (mis à la corbeille) pour {sender_addr}.")
    return deleted_count


def find_subscriptions(service, period: str) -> dict[str, dict]:
    """Recherche les messages sur la période donnée et regroupe par expéditeur."""
    query = f'newer_than:{period} (unsubscribe OR désabonner OR "se désinscrire")'
    subscriptions: dict[str, dict] = {}
    page_token = None

    while True:
        results = (
            service.users()
            .messages()
            .list(userId="me", q=query, pageToken=page_token, maxResults=100)
            .execute()
        )
        messages = results.get("messages", [])

        for msg_meta in messages:
            msg = (
                service.users()
                .messages()
                .get(
                    userId="me",
                    id=msg_meta["id"],
                    format="metadata",
                    metadataHeaders=["From", "Subject", "List-Unsubscribe", "List-Unsubscribe-Post"],
                )
                .execute()
            )
            headers = {
                h["name"].lower(): h["value"]
                for h in msg.get("payload", {}).get("headers", [])
            }

            list_unsub = headers.get("list-unsubscribe")
            if not list_unsub:
                continue

            sender_raw = headers.get("from", "Inconnu")
            sender_addr = email.utils.parseaddr(sender_raw)[1].lower() or sender_raw
            urls, mailtos = parse_list_unsubscribe(list_unsub)

            if sender_addr not in subscriptions:
                subscriptions[sender_addr] = {
                    "from": sender_raw,
                    "subject": headers.get("subject", "(Sans objet)"),
                    "list_unsubscribe": list_unsub,
                    "list_unsubscribe_post": headers.get("list-unsubscribe-post", ""),
                    "urls": urls,
                    "mailtos": mailtos,
                    "count": 1,
                }
            else:
                subscriptions[sender_addr]["count"] += 1

        page_token = results.get("nextPageToken")
        if not page_token:
            break

    return subscriptions


def ask_yes_no(prompt_text: str) -> bool:
    """Pose une question fermée oui/non dans la console."""
    while True:
        choice = input(f"{prompt_text} [o/N] : ").strip().lower()
        if choice in ("o", "oui", "y", "yes"):
            return True
        if choice in ("", "n", "non", "no"):
            return False
        print("Répondez par 'o' (oui) ou 'n' (non).")


def prompt_unsubscribe_confirmation(sender_addr: str, info: dict) -> bool:
    """Demande confirmation pour le désabonnement d'un expéditeur."""
    mode = (
        "One-Click POST (RFC 8058)"
        if "list-unsubscribe=one-click" in info["list_unsubscribe_post"].lower()
        else ("HTTP GET" if info["urls"] else ("Mailto" if info["mailtos"] else "Aucun"))
    )
    print("\n" + "-" * 60)
    print(f"Expéditeur : {info['from']} <{sender_addr}>")
    print(f"Messages   : {info['count']} sur la période | Dernier objet : {info['subject']}")
    print(f"Méthode    : {mode}")
    if info["urls"]:
        print(f"URL        : {info['urls'][0]}")
    if info["mailtos"]:
        print(f"Mailto     : {info['mailtos'][0]}")

    return ask_yes_no("Confirmer le désabonnement ?")


def main():
    parser = argparse.ArgumentParser(
        description="Désabonnement automatique des mailing lists Gmail avec confirmation et journalisation."
    )
    parser.add_argument(
        "--account",
        required=True,
        help="Adresse e-mail du compte Gmail (ex: utilisateur@gmail.com)",
    )
    parser.add_argument(
        "--period",
        required=True,
        help="Période au format Gmail newer_than (ex: 1y, 6m, 30d, 7d)",
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="Propose de supprimer (mettre à la corbeille) tous les mails de l'expéditeur sur la période.",
    )
    parser.add_argument(
        "--credentials",
        default="credentials.json",
        help="Chemin vers le fichier credentials.json (défaut: credentials.json)",
    )
    parser.add_argument(
        "--log-file",
        default="unsubscribe_log.txt",
        help="Fichier de journalisation (défaut: unsubscribe_log.txt)",
    )
    args = parser.parse_args()
    logger = setup_logger(args.log_file)

    stats = {
        "trouves": 0,
        "reussi": 0,
        "echoue": 0,
        "ignore": 0,
        "supprimes": 0,
    }

    try:
        service = get_gmail_service(args.account, args.credentials)
        logger.info(f"Démarrage de l'analyse pour '{args.account}' (période: {args.period}, --delete={args.delete})")

        subs = find_subscriptions(service, args.period)
        stats["trouves"] = len(subs)
        logger.info(f"{stats['trouves']} abonnement(s) trouvé(s).")

        if stats["trouves"] == 0:
            logger.info(
                f"Bilan : {stats['trouves']} abonnements trouvés, "
                f"désabonnement réussi: {stats['reussi']} / échoué: {stats['echoue']} / ignoré: {stats['ignore']}, "
                f"{stats['supprimes']} mails supprimés."
            )
            return

        for sender_addr, info in subs.items():
            if prompt_unsubscribe_confirmation(sender_addr, info):
                status = perform_unsubscribe(service, info, logger)
                stats[status] += 1
            else:
                stats["ignore"] += 1
                logger.info(f"Désabonnement ignoré par l'utilisateur pour {sender_addr}.")

            if args.delete:
                if ask_yes_no(f"Supprimer (mettre à la corbeille) tous les mails de {sender_addr} sur '{args.period}' ?"):
                    deleted = delete_sender_emails(service, sender_addr, args.period, logger)
                    stats["supprimes"] += deleted
                else:
                    logger.info(f"Suppression ignorée pour {sender_addr}.")

        logger.info(
            f"Bilan : {stats['trouves']} abonnements trouvés, "
            f"désabonnement réussi: {stats['reussi']} / échoué: {stats['echoue']} / ignoré: {stats['ignore']}, "
            f"{stats['supprimes']} mails supprimés."
        )

    except KeyboardInterrupt:
        logger.warning("Interruption par l'utilisateur.")
        sys.exit(1)
    except Exception as exc:
        logger.error(f"Erreur critique : {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
