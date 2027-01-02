"""Which commands may start an MCP server.

A person agrees to a command before it runs (``trust``). That only helps if the command says all
there is to know, so this refuses what would leave the decision to somebody else: a shell, code in
the command itself, a package whose version can move, or an option that loads something more. For
the programs known here, only the options on a short list may stand before the script or package;
what comes after it belongs to the server and is left alone.

These checks look at the text only. ``launch`` looks at the files.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Collection, Iterable, Sequence

PROJECT, PYTHON = "{project}", "{python}"
MAX_PARTS = 64
MAX_PART_CHARS = 4_000
PLACE = re.compile(r"(?P<flag>--?[\w-]+=)?\{project\}(?P<rest>/.*)?", re.DOTALL)
"""``{project}``, ``{project}/notes`` or ``--root={project}/notes``."""

_SHELLS = frozenset(
    {
        "sh", "bash", "zsh", "dash", "ash", "fish", "ksh", "csh", "tcsh", "nu", "busybox",
        "cmd", "command", "powershell", "pwsh", "powershell_ise", "wsl", "osascript",
        "cscript", "wscript", "mshta", "rundll32", "regsvr32", "env", "sudo", "doas", "su", "runas",
        "nohup", "xargs", "eval", "exec", "start", "script", "ssh",
    }
)  # fmt: skip
_OTHER_RUNNERS = frozenset(
    {
        "npm", "pnpm", "pnpx", "yarn", "bun", "bunx", "deno", "go", "uv", "pipx", "pip", "pip3",
        "cargo",
        "corepack", "poetry", "conda", "mamba", "pixi", "hatch", "nix", "brew",
    }
)  # fmt: skip
"""They can run packages too, each with rules of its own; npx and uvx do for all."""
CODE = (
    ".py", ".pyw", ".pyc", ".pyd", ".pyz", ".pth", ".whl", ".egg", ".js", ".mjs", ".cjs", ".jsx",
    ".ts", ".mts", ".cts", ".tsx", ".node", ".so", ".dll", ".dylib", ".exe", ".bat", ".cmd", ".com",
    ".ps1", ".psm1", ".vbs", ".sh", ".jar", ".class", ".rb", ".pl", ".pm", ".php", ".phar", ".lua",
    ".r", ".jl", ".wasm",
)  # fmt: skip
"""Endings of files that a program can run or load as code."""
_PYTHON_NAME = re.compile(r"(?:python|pypy)[\d.]*t?w?|pyw?")
_VERSION = re.compile(r"[-_.]?v?\d[\d.]*$")
_PYTHON_FLAGS = frozenset({"-u", "-I", "-E", "-s", "-S", "-B", "-P", "-O", "-OO"})
_NODE_FLAGS = frozenset({"--no-warnings", "--no-deprecation", "--enable-source-maps"})
_NPX_FLAGS = frozenset(
    {"-y", "--yes", "-q", "--quiet", "--offline", "--prefer-offline", "--ignore-scripts"}
)
_UVX_FLAGS = frozenset({"-q", "--quiet", "--isolated", "--no-progress", "--offline", "--no-config"})
_PACKAGE_OPTIONS = {
    "npx": (_NPX_FLAGS, frozenset({"-p", "--package", "--before"})),
    "uvx": (
        _UVX_FLAGS,
        frozenset({"--from", "-w", "--with", "-p", "--python", "--exclude-newer"}),
    ),
}
"""What may stand before the package: flags, and options with a value."""
_DOCKER_FLAGS = frozenset({"-i", "--interactive", "--rm", "--init", "--read-only"})
_DOCKER_VALUES = frozenset(
    {
        "-e", "--env", "-v", "--volume", "--mount", "--name", "--network", "-u", "--user",
        "--cap-drop", "-m", "--memory", "--pull", "--platform", "-w", "--workdir",
    }
)  # fmt: skip
_NPM_EXACT = re.compile(
    r"(?:@[a-z0-9~][\w.~-]*/)?[a-z0-9~][\w.~-]*@\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", re.ASCII
)
_PYPI_NAME = r"[A-Za-z0-9][\w.-]*(?:\[[\w,.-]+\])?"
_PYPI_EXACT = re.compile(rf"{_PYPI_NAME}==\d[\w.!+]*", re.ASCII)
_PYPI_FIRST = re.compile(rf"{_PYPI_NAME}(?:==|@)\d[\w.!+]*", re.ASCII)
_IMAGE_EXACT = re.compile(r"[\w./:-]+@sha256:[0-9a-f]{64}", re.ASCII)
_DATE = re.compile(r"\d{4}-\d\d-\d\d(?:T[\d:.]+Z?)?", re.ASCII)
_CREDENTIALS = re.compile(r"://[^/\s@]*:[^/\s@]*@|https?://[^/\s@]+@", re.IGNORECASE)
_NETWORK = re.compile(r"[\\/]{2}")
_UP = re.compile(r"(?:^|[\\/=:])\.\.(?:$|[\\/:])")


def program_name(program: str) -> str:
    """``npx`` for ``npx``, ``C:\\nodejs\\npx.cmd`` and ``NPX.CMD``."""
    name = re.split(r"[\\/]", program)[-1].lower()
    return re.sub(r"\.(?:exe|cmd|bat|com)$", "", name)


def _known_name(program: str) -> str:
    """The name these lists know a program by: ``node`` also for ``node22``."""
    name = program_name(program)
    plain = _VERSION.sub("", name)
    known = plain in _SHELLS or plain in _OTHER_RUNNERS or plain in _CHECKS
    return plain if known and name not in _SHELLS | _OTHER_RUNNERS else name


def is_code(name: str) -> bool:
    """Whether a file of this name can be run or loaded by a program."""
    return name.lower().endswith(CODE)


def is_python(program: str) -> bool:
    """Whether the first part of a command is a Python interpreter."""
    return program == PYTHON or _PYTHON_NAME.fullmatch(program_name(program)) is not None


def started_by(command: Sequence[str]) -> tuple[str, int]:
    """The program that runs the code in the end, and where what it is given begins.

    Of a checked command: ``npx`` and ``uvx`` start the program of a package, which can be Node.js
    or Python again.
    """
    program, first = command[0], 1
    while (name := _known_name(program)) in _PACKAGE_OPTIONS:
        _, rest = _options(list(command[first:]), name, *_PACKAGE_OPTIONS[name])
        program, first = _own_program(rest[0]), len(command) - len(rest) + 1
    return program, first


def script_of(command: Sequence[str]) -> int | None:
    """Which part of a checked command names the code: a script, or the project's own program.

    None for a package, a module and a program that is installed on the computer.
    """
    if _is_place(command[0]):
        return 0
    program, first = started_by(command)
    if not is_python(program) and _known_name(program) not in _INTERPRETERS:
        return None
    for position, part in enumerate(command[first:], start=first):
        if part == "-m":
            return None
        if not part.startswith("-"):
            return position
    return None


def module_of(command: Sequence[str]) -> str | None:
    """The module that a checked command starts with ``python -m``."""
    if not is_python(command[0]) or script_of(command) is not None or "-m" not in command:
        return None
    return command[command.index("-m") + 1]


def holds_credentials(text: str) -> bool:
    """Whether an address in ``text`` has a user name and a password in it."""
    return _CREDENTIALS.search(text) is not None


def option_value(part: str) -> str:
    """``x`` for ``--root=x``, and any other part as it is."""
    return part.partition("=")[2] if part.startswith("-") else part


def is_on_network(part: str) -> bool:
    """Whether a part names a place on another computer, such as ``//host/share``.

    Windows signs in there by itself as soon as it looks whether the place exists, which is before
    anybody was asked.
    """
    return _NETWORK.match(option_value(part)) is not None


def check_command(command: Sequence[str]) -> None:
    """Raise ``ValueError``, saying what to write instead, unless the command may be used."""
    if not command or not command[0]:
        raise ValueError('command must name a program, like ["uvx", "mcp-server-time==1.0.0"]')
    if len(command) > MAX_PARTS:
        raise ValueError(f"command has more than {MAX_PARTS} parts")
    for part in command:
        _check_part(part)
    program, args = command[0], list(command[1:])
    if PYTHON in "".join(args) or (PYTHON in program and program != PYTHON):
        raise ValueError(f"{PYTHON} can only stand alone, as the first part of command")
    _check_program(program, args)
    if "/" in program.replace("\\", "/") and not (_is_place(program) or _is_absolute(program)):
        raise ValueError(
            f"command names the program '{program}' by a path that depends on where it is started; "
            f"write {PROJECT}/... for a file of the project, or the full path"
        )


def _check_program(program: str, args: list[str]) -> None:
    """What a known program is given; also for one that npx or uvx starts."""
    name = _known_name(program)
    if name in _SHELLS:
        raise ValueError(
            f"command starts '{name}', which runs any command it is given; name the server's own "
            "program instead"
        )
    if name in _OTHER_RUNNERS:
        raise ValueError(
            f"command uses '{name}', which Texo Flow cannot check; use npx for a package from npm "
            "or uvx for one from PyPI, with an exact version"
        )
    if _is_place(program) and (is_python(program) or name in _CHECKS):
        raise ValueError(
            f"command starts a {name} that lies in the project; what it loads cannot be compared. "
            f"Use {PYTHON}, or one that is installed on the computer"
        )
    if is_python(program):
        _python(args, launcher=name in {"py", "pyw"})
    elif check := _CHECKS.get(name):
        check(args)


def _check_part(part: str) -> None:
    if not part.isprintable():
        raise ValueError("command has a part with line breaks or characters that do not show")
    if len(part) > MAX_PART_CHARS:
        raise ValueError(f"command has a part with more than {MAX_PART_CHARS:,} characters")
    if PROJECT in part and not PLACE.fullmatch(part):
        raise ValueError(
            f"{PROJECT} may only stand at the start of a part of command, or after an option's "
            f"'=', like {PROJECT}/notes or --root={PROJECT}/notes"
        )
    if is_on_network(part):
        raise ValueError(
            f"command has '{part}', a place on another computer; copy what is there to this one"
        )
    if _UP.search(part):
        raise ValueError(f"command has a part with '..'; write the path without it, from {PROJECT}")
    if not is_plain_place(part):
        raise ValueError(f"command has '{part}'; write the path without '.' and '//' in it")
    if holds_credentials(part):
        raise ValueError(
            "command holds an address with a user name and password, which everybody who can see "
            'the file could read; pass it in env as "secret:<name>"'
        )


def is_plain_place(text: str) -> bool:
    """Whether a path behind ``{project}`` has one spelling only; true for any other text."""
    found = PLACE.fullmatch(text)
    parts = (found["rest"] or "").removeprefix("/").removesuffix("/").split("/") if found else []
    return parts in ([], [""]) or not any(part in {"", ".", ".."} for part in parts)


def _is_place(part: str) -> bool:
    return part.startswith(f"{PROJECT}/")


def _is_absolute(part: str) -> bool:
    """Absolute on Windows or elsewhere: a project is read on both."""
    return part.startswith("/") or re.match(r"[A-Za-z]:[\\/]", part) is not None


def _check_script(args: Sequence[str], what: str) -> None:
    """The next part must be a file, named in full: the server starts in an empty folder."""
    if not args:
        raise ValueError(f"command starts {what} without a script")
    script = args[0]
    if script.startswith("-"):
        raise ValueError(
            f"command gives {what} the option '{script}', which is not on the list of those that "
            "cannot run or load other code; put the code into a file"
        )
    if not (_is_place(script) or _is_absolute(script)):
        raise ValueError(
            f"command gives {what} the script '{script}'; write {PROJECT}/{script.lstrip('./')} "
            "for a file of the project, or the full path"
        )


def _python(args: list[str], *, launcher: bool = False) -> None:
    while args and (args[0] in _PYTHON_FLAGS or (launcher and re.fullmatch(r"-3[\d.]*", args[0]))):
        args = args[1:]
    if not args or args[0] != "-m":
        _check_script(args, "Python")
        return
    module = args[1] if len(args) > 1 else ""
    if not re.fullmatch(r"[A-Za-z_]\w*(?:\.\w+)*", module, re.ASCII):
        raise ValueError("command gives Python '-m' without the name of a module")
    top = module.split(".", 1)[0]
    if top in sys.stdlib_module_names or top in {"test", "pip", "uv", "pipx"}:
        raise ValueError(
            f"command starts Python's module '{top}', which can run or install anything; name the "
            "server's own module"
        )


def _script_with(flags: Collection[str], what: str) -> Callable[[list[str]], None]:
    def check(args: list[str]) -> None:
        while args and args[0] in flags:
            args = args[1:]
        _check_script(args, what)

    return check


def _java(args: list[str]) -> None:
    if args[:1] != ["-jar"]:
        raise ValueError("command may start Java only as java -jar <file>")
    _check_script(args[1:], "Java")


def _options(
    args: list[str], what: str, flags: Collection[str], values: Collection[str]
) -> tuple[list[tuple[str, str]], list[str]]:
    """The options before the package, as (name, value), and the rest. Unknown ones are refused."""
    found: list[tuple[str, str]] = []
    while args and args[0].startswith("-"):
        if args[0] == "--":
            return found, args[1:]
        name, equals, value = args[0].partition("=")
        args = args[1:]
        if name in values:
            if not equals:
                if not args:
                    raise ValueError(f"command gives {what} the option '{name}' without a value")
                value, args = args[0], args[1:]
            found.append((name, value))
        elif name not in flags or equals:
            raise ValueError(
                f"command gives {what} the option '{name}', which is not on the list of those that "
                "cannot change what is run; leave it out"
            )
    return found, args


def _own_program(package: str) -> str:
    """The program that a package is started by, if it has the package's name."""
    return re.split(r"==|(?<!^)@|\[", package.rsplit("/", 1)[-1], maxsplit=1)[0]


def _npx(args: list[str]) -> None:
    options, rest = _options(args, "npx", *_PACKAGE_OPTIONS["npx"])
    if not rest:
        raise ValueError("command starts npx without a package")
    _check_program(_own_program(rest[0]), rest[1:])
    packages = [value for name, value in options if name != "--before"] or rest[:1]
    for package in packages:
        if not _NPM_EXACT.fullmatch(package):
            raise ValueError(
                f"command gives npx the package '{package}' without an exact version, so it could "
                f"change any day; write it like {package.rstrip('@') or 'name'}@1.2.3"
            )
    _check_dates(value for name, value in options if name == "--before")


def _uvx(args: list[str]) -> None:
    options, rest = _options(args, "uvx", *_PACKAGE_OPTIONS["uvx"])
    if not rest:
        raise ValueError("command starts uvx without a package")
    _check_program(_own_program(rest[0]), rest[1:])
    packages = [value for name, value in options if name in {"--from", "-w", "--with"}]
    if not any(name == "--from" for name, _ in options) and not _PYPI_FIRST.fullmatch(rest[0]):
        raise ValueError(
            f"command gives uvx the package '{rest[0]}' without an exact version, so it could "
            f"change any day; write it like {rest[0].split('@')[0] or 'name'}==1.2.3"
        )
    for package in packages:
        if not _PYPI_EXACT.fullmatch(package):
            raise ValueError(
                f"command gives uvx the package '{package}' without an exact version, so it could "
                "change any day; write it like name==1.2.3"
            )
    if any(
        name in {"-p", "--python"} and not re.fullmatch(r"[\w.]+", value, re.ASCII)
        for name, value in options
    ):
        raise ValueError("command may give uvx --python only a version, like 3.12")
    _check_dates(value for name, value in options if name == "--exclude-newer")


def _check_dates(values: Iterable[str]) -> None:
    for value in values:
        if not _DATE.fullmatch(value):
            raise ValueError(f"'{value}' in command is not a date like 2027-01-31")


def _docker(args: list[str]) -> None:
    if args[:1] != ["run"]:
        raise ValueError("command may use docker and podman only with 'run'")
    options, rest = _options(args[1:], "docker run", _DOCKER_FLAGS, _DOCKER_VALUES)
    if not rest or not _IMAGE_EXACT.fullmatch(rest[0]):
        raise ValueError(
            f"command gives docker the image '{rest[0] if rest else ''}' without its digest, so it "
            "could change any day; write it like name@sha256:<64 characters>"
        )
    for name, value in options:
        if name in {"-e", "--env"} and "=" in value and needs_secret(value.split("=", 1)[0]):
            raise ValueError(
                f"command writes the value of {value.split('=', 1)[0]} down; write only the name "
                'after -e, and the value in env as "secret:<name>"'
            )


_CHECKS: dict[str, Callable[[list[str]], None]] = {
    "node": _script_with(_NODE_FLAGS, "Node.js"),
    "nodejs": _script_with(_NODE_FLAGS, "Node.js"),
    "tsx": _script_with((), "tsx"),
    "ts-node": _script_with((), "ts-node"),
    "ruby": _script_with((), "Ruby"),
    "perl": _script_with((), "Perl"),
    "php": _script_with((), "PHP"),
    "lua": _script_with((), "Lua"),
    "rscript": _script_with((), "R"),
    "dotnet": _script_with((), ".NET"),
    "java": _java,
}
_INTERPRETERS = frozenset(_CHECKS)
_CHECKS |= {
    "npx": _npx,
    "uvx": _uvx,
    "docker": _docker,
    "podman": _docker,
}


# ------------------------------------------------------------------ environment variables

_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*", re.ASCII)
_SYSTEM_NAMES = frozenset(
    {
        "APPDATA", "COMSPEC", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "PATH", "PATHEXT",
        "PROCESSOR_ARCHITECTURE", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "PROGRAMW6432", "SYSTEMDRIVE", "SYSTEMROOT", "USERNAME", "USERPROFILE", "WINDIR", "HOME",
        "LOGNAME",
        "SHELL", "TERM", "USER", "ENV", "IFS", "CDPATH", "SHELLOPTS", "CLASSPATH", "PSMODULEPATH",
        "PERLLIB", "PROXY", "GOPROXY", "GOFLAGS", "GCONV_PATH", "LOCPATH", "AWS_CONFIG_FILE",
        "AWS_SHARED_CREDENTIALS_FILE", "KUBECONFIG",
    }
)  # fmt: skip
_SYSTEM_PREFIXES = (
    "PYTHON", "NODE_", "NPM", "UV_", "PIP_", "LD_", "DYLD_", "GIT_", "DOCKER_", "CONTAINER",
    "BUN_", "DENO_", "JAVA", "_JAVA", "JDK_", "DOTNET_", "CORECLR_", "COR_", "XDG_", "PERL5",
    "RUBY",
    "GEM_", "BUNDLE_", "SSL_", "CURL_", "REQUESTS_", "TMP", "TEMP", "YARN_", "COREPACK_",
    "ELECTRON_",
    "BASH_", "TEXO_", "PHP_", "LUA_", "R_", "OPENSSL_", "TS_NODE_", "TSX_",
)  # fmt: skip
"""These choose which program, package or certificate is used, or where settings are read from."""
_SECRET_ENDINGS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIALS")


def needs_secret(name: str) -> bool:
    """Whether a variable of this name holds something that may not stand in a file."""
    return name.upper().endswith(_SECRET_ENDINGS)


def check_env_name(name: str) -> None:
    """Raise ``ValueError`` if this variable could change what is started."""
    if not _ENV_NAME.fullmatch(name):
        raise ValueError(f"env has the name '{name}'; use letters, digits and '_'")
    upper = name.upper()
    if upper in _SYSTEM_NAMES or upper.startswith(_SYSTEM_PREFIXES) or upper.endswith("_PROXY"):
        raise ValueError(
            f"env sets {name}, which can change what is started or where it comes from; leave it "
            "out, and give the server its settings as arguments"
        )


__all__ = [
    "PLACE",
    "PROJECT",
    "PYTHON",
    "check_command",
    "check_env_name",
    "holds_credentials",
    "is_code",
    "is_on_network",
    "is_plain_place",
    "is_python",
    "module_of",
    "needs_secret",
    "option_value",
    "program_name",
    "script_of",
    "started_by",
]
