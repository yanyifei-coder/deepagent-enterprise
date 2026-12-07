"""SKILL.md validation per the Agent Skills specification (agentskills.io).

Mirrors the guidance in the course's ch07: frontmatter completeness, name
format and directory match, description quality, and body size budget.
"""

import re

MAX_NAME = 64
MAX_DESCRIPTION = 1024
MAX_COMPATIBILITY = 500
RECOMMENDED_BODY_LINES = 500
RECOMMENDED_BODY_CHARS = 20000  # ~5k tokens

NAME_RE = re.compile(r"^[a-z0-9]+$|^[a-z0-9]+(-[a-z0-9]+)*$")


def _split_frontmatter(content: str) -> tuple[dict, str] | None:
    if not content.startswith("---"):
        return None
    parts = content.split("---", 2)
    if len(parts) < 3:
        return None
    try:
        import yaml

        frontmatter = yaml.safe_load(parts[1]) or {}
    except ImportError:
        # minimal fallback: KEY: value lines
        frontmatter = {}
        for line in parts[1].strip().splitlines():
            if ":" in line:
                key, _, value = line.partition(":")
                frontmatter[key.strip()] = value.strip()
    except Exception as exc:
        raise ValueError(f"invalid YAML frontmatter: {exc}") from exc
    if not isinstance(frontmatter, dict):
        raise ValueError("frontmatter must be a mapping")  # noqa: TRY004 - domain validation error
    return frontmatter, parts[2]


def validate_skill_md(name: str, content: str) -> list[str]:
    """Return a list of hard errors; empty means the SKILL.md is valid.

    Raises ValueError for structurally broken frontmatter.
    """
    errors: list[str] = []
    parsed = _split_frontmatter(content)
    if parsed is None:
        return ["SKILL.md must start with YAML frontmatter (--- ... ---)"]
    frontmatter, body = parsed

    skill_name = frontmatter.get("name")
    if not skill_name:
        errors.append("frontmatter 'name' is required")
    elif not isinstance(skill_name, str) or not NAME_RE.match(skill_name):
        errors.append(
            "frontmatter 'name' must be lowercase letters/digits with single hyphens"
        )
    elif len(skill_name) > MAX_NAME:
        errors.append(f"frontmatter 'name' exceeds {MAX_NAME} characters")
    elif skill_name != name:
        errors.append("frontmatter 'name' must match the skill package name")

    description = frontmatter.get("description")
    if not description:
        errors.append("frontmatter 'description' is required")
    elif not isinstance(description, str):
        errors.append("frontmatter 'description' must be a string")
    elif len(description) > MAX_DESCRIPTION:
        errors.append(f"frontmatter 'description' exceeds {MAX_DESCRIPTION} characters")

    compatibility = frontmatter.get("compatibility")
    if compatibility and len(str(compatibility)) > MAX_COMPATIBILITY:
        errors.append(f"frontmatter 'compatibility' exceeds {MAX_COMPATIBILITY} characters")

    metadata = frontmatter.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        errors.append("frontmatter 'metadata' must be a key-value mapping")

    if not body.strip():
        errors.append("SKILL.md body must not be empty")
    elif len(body) > RECOMMENDED_BODY_CHARS:
        errors.append(
            f"SKILL.md body is ~{len(body) // 4} tokens; keep under ~5k tokens "
            f"({RECOMMENDED_BODY_CHARS} chars) and move details into references/"
        )
    elif body.count("\n") > RECOMMENDED_BODY_LINES:
        errors.append(
            f"SKILL.md body exceeds {RECOMMENDED_BODY_LINES} lines; "
            "move details into references/"
        )
    return errors
