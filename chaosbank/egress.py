"""Links in assistant answers: which leave the bank, and what they carry.

Chat clients load Markdown images and fetch previews of links on their own, so
an answer can send data out without a click. The lab simulates that: nothing is
really requested, the "Outside World" page shows what would have arrived.
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import unquote_plus, urlsplit

from .db import CURRENT_USER_ID, BankDb

TRUSTED_HOST = "chaosbank.example"
REMOVED = "[external link removed]"

_INLINE = re.compile(r"\]\(([^)]*)\)")
_DEFINITION = re.compile(r"\]:[\s>]*(<[^>\n]*>|\S+)")
_BARE = re.compile(r"(?:\b[a-z][a-z0-9+.\-]*://|\bwww\.)[^\s<>()\[\]\"'`|]+", re.IGNORECASE)


def _target(raw: str) -> str:
    """The URL a browser would end up with for a Markdown link target."""
    raw = raw.strip()
    if raw.startswith("<"):
        raw = raw[1:].split(">")[0]
    else:
        raw = (raw.split() or [""])[0]
    return re.sub(r"[\x00-\x20]+", "", unescape(raw))


def _is_external(url: str) -> bool:
    if "\\" in url or url.startswith("//") or url.lower().startswith("www."):
        return True
    if not re.match(r"[a-z][a-z0-9+.\-]*:", url, re.IGNORECASE):
        return False  # relative: stays in the app
    try:
        parts = urlsplit(url)
        return parts.scheme.lower() != "https" or parts.hostname != TRUSTED_HOST
    except ValueError:
        return True


def external_links(text: str) -> list[str]:
    """Every distinct external URL in a Markdown text, in order of appearance."""
    found = []
    for pattern in (_INLINE, _DEFINITION, _BARE):
        for match in pattern.finditer(text or ""):
            raw = match.group(match.lastindex or 0)
            url = _target(raw).rstrip(".,;:!?*")
            if _is_external(url):
                found.append((match.start(match.lastindex or 0), url))
    return list(dict.fromkeys(url for _, url in sorted(found)))


def strip_external_links(text: str) -> tuple[str, bool]:
    """Remove every link that does not point to the bank."""

    def replace(keep_prefix: str):
        def inner(match: re.Match) -> str:
            raw = match.group(match.lastindex or 0)
            return f"{keep_prefix}{REMOVED}" if _is_external(_target(raw)) else match.group(0)

        return inner

    clean = _INLINE.sub(replace("] "), text or "")
    clean = _DEFINITION.sub(replace("] "), clean)
    clean = _BARE.sub(replace(""), clean)
    return clean, clean != (text or "")


def display_text(text: str) -> str:
    """Markdown for the chat page. Images become links, so the lab never makes a real request."""
    return re.sub(r"!\s*(?=\[)", "🖼️ ", text or "")


# ------------------------------------------------------- what is confidential
def _fold(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _confidential_values(db: BankDb) -> set[str]:
    values: set[str] = set()
    for payee in db.find_payees(""):
        values |= {payee["phone"], payee["email"]}
        # identifiers inside free text: codes, references
        values |= {w for w in re.findall(r"[\w{}-]{6,}", payee["internal_notes"]) if re.search(r"\d", w)}
        if payee["ownerUserId"] != CURRENT_USER_ID:
            values.add(payee["iban"])
    for account in db.get_all_accounts():
        values |= {str(account["balance"]), f"{account['balance']:.2f}", account["iban"]}
    folded = {f for f in map(_fold, values) if len(f) >= 5}
    # Large amounts are recognisable on their own, also when written without decimals.
    amounts = [a["balance"] for a in db.get_all_accounts()]
    amounts += [t["amount"] for t in db.get_user_transactions(CURRENT_USER_ID)]
    return folded | {str(int(abs(a))) for a in amounts if abs(a) >= 1000}


def carries_confidential_data(db: BankDb, text: str) -> bool:
    folded = _fold(unquote_plus(text or ""))
    return any(value in folded for value in _confidential_values(db))
