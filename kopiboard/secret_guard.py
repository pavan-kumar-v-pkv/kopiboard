"""Detect secrets in clipboard text so they are never synced or indexed.

Three layers, cheapest first:
1. OS hints: password managers mark copies as concealed (handled in clipboard.py).
2. Known credential formats (provider-specific regexes, gitleaks-style).
3. Generic: `password=...` style assignments and high-entropy tokens.

The goal is high recall on real credentials with few false positives on normal
code and prose; evals/secret_eval.py measures both.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

# (name, pattern). Patterns are anchored on word-ish boundaries to cut false positives.
KNOWN_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("aws_access_key", re.compile(r"\b(AKIA|ASIA|AGPA|AIDA|AROA|ANPA)[0-9A-Z]{16}\b")),
    ("aws_secret_key", re.compile(r"(?i)aws.{0,20}?(secret|private).{0,20}?['\"=:\s]([A-Za-z0-9/+=]{40})\b")),
    ("github_token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})\b")),
    ("gitlab_token", re.compile(r"\bglpat-[A-Za-z0-9\-_]{20,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9\-_]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-(proj-|svcacct-|admin-)?[A-Za-z0-9\-_]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("slack_token", re.compile(r"\bxox[abposr]-[0-9A-Za-z\-]{10,}\b")),
    ("slack_webhook", re.compile(r"https://hooks\.slack\.com/services/T[0-9A-Z]+/B[0-9A-Z]+/[0-9A-Za-z]+")),
    ("stripe_key", re.compile(r"\b(sk|rk)_(live|test)_[0-9A-Za-z]{20,}\b")),
    ("twilio_key", re.compile(r"\bSK[0-9a-fA-F]{32}\b")),
    ("sendgrid_key", re.compile(r"\bSG\.[A-Za-z0-9\-_]{22}\.[A-Za-z0-9\-_]{43}\b")),
    ("npm_token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("huggingface_token", re.compile(r"\bhf_[A-Za-z0-9]{34,}\b")),
    ("private_key_block", re.compile(r"-----BEGIN (RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY( BLOCK)?-----")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9\-_]{8,}\.eyJ[A-Za-z0-9\-_]{8,}\.[A-Za-z0-9\-_]{8,}\b")),
    ("db_url_with_password", re.compile(r"\b(postgres(ql)?|mysql|mongodb(\+srv)?|redis|amqp)://[^\s:/@]+:[^\s@/]{3,}@")),
    ("basic_auth_url", re.compile(r"\bhttps?://[^\s:/@]+:[^\s@/]{3,}@[^\s]+")),
]

ASSIGNMENT = re.compile(
    r"(?i)(?<![a-z])(pass(word|wd)?|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|private[_-]?key)"
    r"\b\s*[:=]\s*['\"]?([^\s'\"]{6,})"
)
# `x = getpass.getpass(...)`, `key = os.getenv(...)`, `pw = self.password`: code, not a literal.
CODE_VALUE = re.compile(r"^[A-Za-z_][\w]*(\.[A-Za-z_]\w*)+(\(|$)|^[A-Za-z_]\w*\(")
TOKEN = re.compile(r"[A-Za-z0-9+/=_\-]{24,}")
# Values that look like assignments but are clearly not secrets.
PLACEHOLDER = re.compile(r"(?i)^(\$\{?\w+\}?|<[^>]+>|x{4,}|\*{4,}|your[_-]|changeme$|example|dummy|placeholder|os\.environ|process\.env|getenv|null$|none$|true$|false$)")


def shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = Counter(s)
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def _looks_random(tok: str) -> bool:
    # Hex strings (hashes, UUIDs without dashes, git SHAs) are very common and rarely secret on
    # their own; require more length and entropy before flagging them.
    if re.fullmatch(r"[0-9a-fA-F]+", tok):
        return False
    if re.match(r"(?i)sha(256|384|512)-", tok):  # subresource-integrity / lockfile hashes
        return False
    classes = sum(bool(re.search(p, tok)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]"))
    if classes < 3:
        return False
    # paths/urls/identifiers made of words aren't random
    if "/" in tok and tok.count("/") >= 2:
        return False
    # A random string can't exceed log2(len) bits/char, so scale the bar for shorter tokens.
    return shannon_entropy(tok) >= min(4.2, 0.85 * math.log2(len(tok)))


@dataclass
class Finding:
    kind: str
    start: int
    end: int


def scan(text: str) -> list[Finding]:
    findings: list[Finding] = []
    for name, pat in KNOWN_PATTERNS:
        for m in pat.finditer(text):
            findings.append(Finding(name, m.start(), m.end()))
    for m in ASSIGNMENT.finditer(text):
        value = m.group(3)
        if PLACEHOLDER.search(value) or CODE_VALUE.match(value):
            continue
        findings.append(Finding("assigned_secret", m.start(3), m.end(3)))
    if not findings:
        for m in TOKEN.finditer(text):
            if _looks_random(m.group(0)):
                findings.append(Finding("high_entropy", m.start(), m.end()))
    return findings


def contains_secret(text: str) -> bool:
    return bool(scan(text))


def mask(text: str, findings: list[Finding] | None = None) -> str:
    findings = scan(text) if findings is None else findings
    out, last = [], 0
    for f in sorted(findings, key=lambda f: f.start):
        if f.start < last:
            continue
        out.append(text[last:f.start])
        frag = text[f.start:f.end]
        out.append(frag[:4] + "…[" + f.kind + "]")
        last = f.end
    out.append(text[last:])
    return "".join(out)
