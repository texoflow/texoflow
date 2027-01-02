"""Building blocks shared by flow and agent files: ids, references, limits, permissions."""

from __future__ import annotations

import keyword
import re
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from texoflow.security.redact import KEY_KINDS

MAX_ID_LENGTH = 64
MAX_NODES = 500
"""Nodes per graph (a flow or a loop body). Far beyond real flows; keeps checks fast."""
MAX_EDGES = 2_000
SECRET_PREFIX = "secret:"  # noqa: S105  # nosec B105
"""Marks the name of a stored secret in ``texo.toml``, like ``secret:openai``; never a value."""
_SECRET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
RESERVED_NAMES = frozenset({"inputs", "item", "loop", "true", "false", "null", "none"})
_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_REF_RE = re.compile(r"^\$([A-Za-z][A-Za-z0-9_]*)((?:\.[A-Za-z0-9_]+)*)$")


class SpecModel(BaseModel):
    """Base for every file model: unknown keys are errors, never silently ignored."""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        validate_assignment=True,
        str_strip_whitespace=False,
        hide_input_in_errors=True,  # never echo a value (it might be a pasted key) in errors
    )


def check_identifier(value: str, what: str = "id") -> str:
    """Validate a node, agent, input or field name."""
    if not _ID_RE.fullmatch(value):
        raise ValueError(
            f"{what} '{value}' must start with a letter and use only letters, digits and '_'; "
            "rename it, like support_reply"
        )
    if len(value) > MAX_ID_LENGTH:
        raise ValueError(f"{what} '{value}' is longer than {MAX_ID_LENGTH} characters; shorten it")
    if keyword.iskeyword(value) or value.lower() in RESERVED_NAMES:
        raise ValueError(f"{what} '{value}' is a reserved word; choose another name")
    return value


Identifier = Annotated[str, AfterValidator(check_identifier)]

SKILL_TOOL = "load_skill"
"""The built-in tool with which a model loads a skill of its agent."""
_SKILL_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def is_skill_name(name: str) -> bool:
    """Whether a name fits the format of Agent Skills, and so is no path either."""
    return len(name) <= MAX_ID_LENGTH and _SKILL_RE.fullmatch(name) is not None


def _check_skill_name(name: str) -> str:
    if not is_skill_name(name):
        raise ValueError(
            f"the skill name '{name}' must have up to {MAX_ID_LENGTH} lower-case letters, digits "
            "and single hyphens, like house-style, as its folder in .agents/skills/"
        )
    return name


SkillName = Annotated[str, AfterValidator(_check_skill_name)]


def _not_bool(value: object) -> object:
    if isinstance(value, bool):  # true == 1 in Python
        raise ValueError("the version is a number")  # noqa: TRY004 - pydantic reports ValueErrors
    return value


Version = Annotated[Literal[1], BeforeValidator(_not_bool)]


def names_text_file(text: str) -> bool:
    """Whether a prompt, system text or instructions names a project file, not the text itself.

    One rule for lint, for running and for the check that no tool writes such a file.
    """
    name = text.strip()
    return "\n" not in name and len(name) < 256 and name.endswith((".md", ".txt"))


def looks_like_key(value: str) -> bool:
    """Whether text looks like an API key or token rather than a name."""
    text = value.strip()
    # "gh" and the like begin ordinary names too: those count with the sign that follows.
    if text.startswith(tuple(p for p, _ in KEY_KINDS if p != "gh")) or re.match(r"gh[a-z]_", text):
        return True
    classes = sum(
        (
            any(c.islower() for c in text),
            any(c.isupper() for c in text),
            any(c.isdigit() for c in text),
        )
    )
    return len(text) >= 32 and " " not in text and classes == 3


def check_secret_name(name: str) -> str:
    """Validate the name of a stored secret. Never repeats the value in the error."""
    if looks_like_key(name):
        raise ValueError(
            "this looks like an API key, not a secret name; never put keys in files. "
            "Store it with 'texo secrets set <name>' and use the name here"
        )
    if not _SECRET_NAME_RE.fullmatch(name):
        raise ValueError(
            f"secret name is invalid ({len(name)} characters); use up to 64 letters, digits, "
            "'_', '-' or '.'"
        )
    return name


SecretName = Annotated[str, AfterValidator(check_secret_name)]


@dataclass(frozen=True)
class Ref:
    """A parsed value reference such as ``$classify.category``."""

    root: str
    path: tuple[str, ...] = ()

    def __str__(self) -> str:
        return "$" + ".".join((self.root, *self.path))


def parse_ref(value: str) -> Ref | None:
    """Return the reference in ``value``, or None if it is a literal.

    ``$$text`` is the escape for a literal string starting with ``$``.
    Raises ValueError for strings that start with ``$`` but are not valid references.
    """
    if not value.startswith("$") or value.startswith("$$"):
        return None
    match = _REF_RE.fullmatch(value)
    if match is None:
        raise ValueError(
            "starts with '$' but is not a valid reference; use $inputs.<name> or $<node>.<field> "
            "(write $$ for a literal dollar sign)"
        )
    root, rest = match.group(1), match.group(2)
    return Ref(root=root, path=tuple(p for p in rest.split(".") if p))


def iter_refs(value: Any) -> list[Ref]:
    """Every reference inside a (possibly nested) input value."""
    found: list[Ref] = []
    stack: list[Any] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            ref = parse_ref(item)
            if ref is not None:
                found.append(ref)
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return found


def _check_value(value: Any) -> Any:
    iter_refs(value)  # raises ValueError on malformed references
    return value


# A node input: a single reference, a literal, or a mapping/list mixing both.
InputValue = Annotated[Any, AfterValidator(_check_value)]


class Limits(SpecModel):
    """Caps on a run, a node or an agent. A smaller number is always stricter.

    On an agent, ``max_steps`` counts its own model calls and its delegates'. On a flow it counts
    every model call of the run (agents, routers and llm nodes), and ``max_delegations`` every
    hand-off between agents; both start again when a run is resumed.
    """

    max_steps: int | None = Field(default=None, ge=1, le=200)
    max_cost_usd: float | None = Field(default=None, ge=0)
    timeout_s: float | None = Field(default=None, gt=0, le=86_400)
    max_delegations: int | None = Field(default=None, ge=0, le=50)


_HOST_RE = re.compile(
    r"^(\*\.)?(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)


def check_host(value: str) -> str:
    """A ``permissions.network`` host: ``api.example.com``, ``127.0.0.1`` or ``*.example.com``."""
    if not _HOST_RE.fullmatch(value):
        raise ValueError(
            "this is not a host name; write it like api.example.com (no https:// "
            "or path), or *.example.com for its subdomains"
        )
    if value.startswith("*.") and "." not in value[2:]:
        raise ValueError(
            f"'{value}' would allow every host under a top-level domain; "
            "name the site, like *.example.com"
        )
    return value.lower()


NetworkHost = Annotated[str, AfterValidator(check_host)]


def check_file_pattern(value: str) -> str:
    """A project-relative path or glob (``data/``, ``reports/*.md``, ``notes/**``)."""
    clean = value.replace("\\", "/")
    if (
        not clean.strip()
        or clean.startswith(("/", "~"))
        or re.match(r"^[A-Za-z]:", clean)
        or ".." in clean.split("/")
    ):
        raise ValueError(
            "this must be a path inside the project; write it like data/ or "
            "reports/*.md (no leading /, drive letter, ~ or ..)"
        )
    return clean


FilePattern = Annotated[str, AfterValidator(check_file_pattern)]


class FilePermissions(SpecModel):
    """Project-relative paths or glob patterns a node may read or write (write implies read)."""

    read: list[FilePattern] = Field(default_factory=list)
    write: list[FilePattern] = Field(default_factory=list)


class Permissions(SpecModel):
    """What a flow, node or agent may reach. Anything not listed is blocked at run time."""

    network: list[NetworkHost] = Field(default_factory=list)
    private_network: bool = False
    """Let the hosts above resolve to private, loopback or link-local addresses (an office
    server, a local model). Cloud metadata addresses stay blocked."""
    files: FilePermissions = Field(default_factory=FilePermissions)
    secrets: list[SecretName] = Field(default_factory=list)


class Retry(SpecModel):
    """Retries with exponential backoff for one node."""

    attempts: int = Field(default=1, ge=1, le=10)
    backoff_s: float = Field(default=1.0, ge=0, le=300)
