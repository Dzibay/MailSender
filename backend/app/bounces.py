"""Классификация отказов по ответу сервера получателя.

Классы:
  no_mailbox   — адреса нет (5.1.1, 550 user unknown)        → подавить навсегда
  bad_domain   — домена/MX нет (5.1.2, 5.4.4)               → подавить навсегда
  mailbox_full — ящик переполнен (5.2.2, 4.2.2)             → не подавляем (временное)
  spam         — письмо сочли спамом (5.7.1 + spam/content)  → проблема контента
  block        — блок IP/домена отправителя (5.7.x, RBL)     → проблема репутации, не получателя
  soft         — временная ошибка 4xx
  hard         — прочие постоянные 5xx
"""
import re

# Классы KumoMTA (bounce_classification) → наши
_KUMO = {
    "InvalidRecipient": "no_mailbox",
    "BadDomain": "bad_domain",
    "QuotaIssues": "mailbox_full",
    "SpamContent": "spam",
    "VirusRelated": "spam",
    "ContentRelated": "spam",
    "SpamBlock": "block",
    "PolicyRelated": "block",
    "AuthFailure": "block",
    "RelayingIssues": "block",
    "BadConnection": "soft",
    "InvalidData": "hard",
    "ProtocolErrors": "hard",
    "MessageExpired": "soft",
    "NoAnswerFromHost": "soft",
    "RoutingErrors": "bad_domain",
    "TransientFailure": "soft",
}

_PATTERNS = [
    ("no_mailbox", re.compile(r"5\.1\.1|user unknown|unknown user|no such user|does not exist|mailbox unavailable"
                              r"|recipient (address )?rejected|invalid recipient|нет такого|не существует|"
                              r"address rejected|mailbox not found|no mailbox", re.I)),
    ("bad_domain", re.compile(r"5\.1\.2|5\.4\.4|host not found|domain not found|no mx|nxdomain", re.I)),
    ("mailbox_full", re.compile(r"5\.2\.2|4\.2\.2|quota|mailbox (is )?full|over ?quota|переполнен", re.I)),
    ("spam", re.compile(r"spam|content|virus|suspicious|looks like|message rejected", re.I)),
    ("block", re.compile(r"block|blacklist|blocklist|listed|rbl|dnsbl|reputation|too many|rate limit|throttl"
                         r"|policy|5\.7\.\d|not authorized|spf|dkim|dmarc|ptr|reverse", re.I)),
]

PERMANENT_SUPPRESS = {"no_mailbox", "bad_domain"}


def classify(smtp_code: int | None, text: str, kumo_class: str = "") -> str:
    text = text or ""
    for cls, rx in _PATTERNS:
        if rx.search(text):
            if cls == "mailbox_full" or (smtp_code or 500) >= 500:
                return cls
            break
    if kumo_class in _KUMO and (smtp_code is None or smtp_code >= 500 or _KUMO[kumo_class] == "soft"):
        return _KUMO[kumo_class]
    if smtp_code is not None and 400 <= smtp_code < 500:
        return "soft"
    return "hard"


def is_reputation_issue(cls: str) -> bool:
    """Отказ из-за нас (IP/домен), а не из-за адреса — считаем для тревог о блоках."""
    return cls in ("block", "spam")
