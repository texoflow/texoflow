"""Where an exported file may be written, and what it may replace there."""

from __future__ import annotations

import contextlib
import sys
from importlib.machinery import all_suffixes
from importlib.util import find_spec
from pathlib import Path

from texoflow.errors import TexoError
from texoflow.export.file import MARK, Exported
from texoflow.spec.yamlio import atomic_write


def check_place(path: Path, *, replace: bool = False) -> None:
    """Raise ``TexoError`` if an exported file cannot be written to ``path``.

    Only files that an export wrote are ever replaced: a slip in the name must not cost anyone
    a file of their own.
    """
    name = path.name
    if path.suffix != ".py":
        raise TexoError(
            f"'{name}' is not a name for a Python file.",
            "Use a name that ends in .py.",
            code="export_place",
        )
    if path.is_symlink():
        raise TexoError(
            f"'{name}' is a link to another place.",
            "Remove the link, or choose another name with --out.",
            code="export_place",
        )
    if path.is_dir():
        raise TexoError(
            f"'{name}' is a folder.", "Name a file inside it, ending in .py.", code="export_place"
        )
    if _hides_a_module(path):
        raise TexoError(
            f"A file named '{name}' would hide the Python module '{path.stem}' from itself and "
            "from every program next to it.",
            "Choose another name with --out.",
            code="export_place",
        )
    if not path.exists():
        return
    if not is_exported(path):
        raise TexoError(
            f"'{name}' already exists, and it was not written by an export.",
            "Choose another name with --out.",
            code="export_exists",
        )
    if not replace:
        raise TexoError(
            f"'{name}' already exists. You may have changed it since it was exported.",
            "Choose another name with --out, or add --force to replace it.",
            code="export_exists",
        )


def check_neighbours(exported: Exported) -> None:
    """Raise ``TexoError`` if the file would import something else than it should.

    The file itself has Python look next to it last, as Texo Flow does. This is for the time
    before that, for other programs that import the file, and for files somebody changes.
    """
    wanted = (sys.stdlib_module_names - _NEVER_LOADED) | _OF_SDKS | exported.modules
    with contextlib.suppress(OSError):  # the folder may not be there yet
        for entry in sorted(exported.path.parent.iterdir()):
            name = entry.name.partition(".")[0]
            is_module = entry.suffix in _MODULE_FILES or any(
                (entry / f"__init__{suffix}").is_file() for suffix in _MODULE_FILES
            )
            if name in wanted and is_module and entry != exported.path:
                raise TexoError(
                    f"'{entry.name}' lies next to the file. Python would load it in place of the "
                    f"module '{name}'.",
                    "Choose a folder of its own for the file with --out, like --out "
                    f"exports/{exported.path.name}.",
                    code="export_neighbour",
                )


_MODULE_FILES = frozenset({*all_suffixes(), ".py", ".pyw", ".pyc", ".pyd", ".so"})
_NEVER_LOADED = frozenset(
    {"antigravity", "idlelib", "lib2to3", "test", "this", "tkinter", "turtle", "turtledemo"}
)
"""Parts of Python that no exported file needs: a folder named ``test`` is fine."""
_OF_SDKS = frozenset(
    {
        "aiohttp", "annotated_types", "anyio", "backports", "brotli", "brotlicffi", "certifi",
        "click", "distro", "docstring_parser", "google", "h11", "h2", "hpack", "httpcore",
        "httpcore2", "httpx", "httpx2", "idna", "jiter", "markupsafe", "mcp", "opentelemetry",
        "PIL", "pydantic", "pydantic_core", "pygments", "requests", "rich", "sniffio", "socksio",
        "tenacity", "tqdm", "trio", "truststore", "typing_extensions", "typing_inspection",
        "urllib3", "uvloop", "websockets", "zstandard",
    }
)  # fmt: skip
"""What the SDKs import themselves, some of it only where it is installed."""


def write_exported(exported: Exported, *, replace: bool = False) -> None:
    """Write the file to its place."""
    check_place(exported.path, replace=replace)
    check_neighbours(exported)
    exported.path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(exported.path, exported.text)


def is_exported(path: Path) -> bool:
    """Whether an export wrote this file. Only such a file is ever replaced."""
    try:
        with path.open(encoding="utf-8") as file:
            text = file.read()
    except (OSError, UnicodeDecodeError):
        return False
    before, _, rest = text.partition('"""')
    about = rest.partition('"""')[0]
    comments = all(not line.strip() or line.startswith("#") for line in before.splitlines())
    return comments and any(line.startswith(MARK) for line in about.splitlines())


def _hides_a_module(path: Path) -> bool:
    """Whether Python would find this file where it looks for an installed module."""
    if not path.stem.isidentifier():
        return False
    try:
        found = find_spec(path.stem)
    except (ImportError, ValueError):  # a module that is loaded, but not from a file
        return True
    if found is None:
        return False
    return found.origin is None or Path(found.origin).resolve() != path.resolve()


__all__ = ["check_neighbours", "check_place", "is_exported", "write_exported"]
