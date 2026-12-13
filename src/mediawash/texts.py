"""Messages for people, one file per language in i18n/<code>.json (BCP 47, e.g. en.json, pt-BR.json).

The API answers machine codes (reason: too_large); next to a rejection it adds `message` in the language the client
asks for with Accept-Language, English when none matches. Files are ours, read once at import and checked: a bad file
stops the API at startup (fail closed). Adding a language = adding a file; nothing else changes.
"""
import json
import os
import re

_DIR = os.path.join(os.path.dirname(__file__), "i18n")
_CODE = re.compile(r"\A[a-z]{2,3}(-[A-Z]{2})?\Z")
_TAG = re.compile(r"\A[A-Za-z]{1,8}(-[A-Za-z0-9]{1,8})*\Z")
_REASONS = ("unsupported_format", "too_large", "multi_frame", "decode_failed", "timeout", "memory",
            "invalid_output", "internal")
DEFAULT = "en"


def _load() -> dict:
    out = {}
    for name in sorted(os.listdir(_DIR)):
        code = name[:-5]
        if not name.endswith(".json") or not _CODE.match(code):
            continue
        with open(os.path.join(_DIR, name), encoding="utf-8") as f:
            data = json.load(f)
        reasons = data.get("reason") if isinstance(data, dict) else None
        if not isinstance(reasons, dict) or set(reasons) != set(_REASONS) or \
                not all(isinstance(v, str) and 0 < len(v) <= 300 for v in reasons.values()):
            raise SystemExit(f"i18n/{name}: every reason needs a short text, and nothing else")
        out[code] = reasons
    if DEFAULT not in out:
        raise SystemExit("i18n/en.json is missing")
    return out


MESSAGES = _load()
_LOWER = {c.lower(): c for c in MESSAGES}


def pick(accept_language) -> str:
    """Best language we have for an Accept-Language header (q values honoured, at most 20 entries), else English."""
    if not accept_language or len(accept_language) > 512:
        return DEFAULT
    best, best_q = DEFAULT, 0.0
    for part in accept_language.split(",")[:20]:
        tag, _, params = part.strip().partition(";")
        tag = tag.strip()
        if not _TAG.match(tag):
            continue
        q = 1.0
        m = re.match(r"\s*q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?)\s*\Z", params) if params else None
        if params and not m:
            continue
        if m:
            q = float(m.group(1))
        tag = tag.lower()
        code = _LOWER.get(tag) or _LOWER.get(tag.split("-")[0]) or \
            next((c for low, c in _LOWER.items() if low.split("-")[0] == tag.split("-")[0]), None)
        if code and q > best_q:
            best, best_q = code, q
    return best


def reason(code: str, accept_language) -> tuple:
    """(language, message) for a rejection reason."""
    lang = pick(accept_language)
    return lang, MESSAGES[lang].get(code) or MESSAGES[DEFAULT][code]
