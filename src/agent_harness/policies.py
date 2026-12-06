import re

APPROVAL_PATTERNS = [
    re.compile(r"\brm\s+-rf\b"),
    re.compile(r"\bsudo\b"),
    re.compile(r"\bchmod\s+777\b"),
    re.compile(r"\bdd\s+if="),
    re.compile(r"\bgit\s+push\s+.*--force\b"),
    re.compile(r"\b(kubectl|helm)\s+delete\b"),
    re.compile(r"\bcurl\b.*-d\b|\bwget\b.*--post"),
]

DENY_PATTERNS = [
    re.compile(r"169\.254\.169\.254|metadata\.google\.internal"),
    re.compile(r"\bcat\b.{0,40}(\.env|id_rsa|\.aws/credentials)"),
]


def requires_approval(command: str) -> bool:
    return any(pattern.search(command) for pattern in APPROVAL_PATTERNS)


def is_denied(command: str) -> bool:
    return any(pattern.search(command) for pattern in DENY_PATTERNS)
