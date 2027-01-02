"""``[mcp.*]`` and the tools of servers in ``texo.toml``."""

from __future__ import annotations

import pytest

from texoflow.errors import SpecError
from texoflow.project import Project

FILES = 'command = ["npx", "-y", "@scope/server@1.2.3", "{project}/notes"]'
WEB = 'url = "https://mcp.example.com/mcp"'


def load(tmp_path, text):
    (tmp_path / "texo.toml").write_text(text, encoding="utf-8")
    return Project.load(tmp_path)


def server(tmp_path, line):
    return load(tmp_path, f"[mcp.s]\n{line}\n").config.mcp["s"]


def refused(tmp_path, text):
    with pytest.raises(SpecError) as error:
        load(tmp_path, text)
    return str(error.value)


@pytest.mark.parametrize(
    "command",
    [
        '["npx", "-y", "@scope/server@1.2.3", "{project}/notes"]',
        '["npx", "--before", "2027-01-02", "server@1.2.3"]',
        '["npx", "-y", "--package=@scope/tools@1.0.0-beta.2", "server", "--anything"]',
        '["C:\\\\nodejs\\\\npx.cmd", "server@1.2.3"]',
        '["uvx", "mcp-server-time==1.0.0"]',
        '["uvx", "mcp-server-time@1.0.0", "-c", "not-ours-to-judge"]',
        '["uvx", "--exclude-newer", "2027-01-02", "--from", "tools[cli]==2.0", "serve"]',
        '["{python}", "-m", "my_server"]',
        '["{python}", "-u", "{project}/server.py", "-c", "x"]',
        '["python", "/opt/server.py"]',
        '["py", "-3.12", "{project}/server.py"]',
        '["node", "{project}/server.js", "--root={project}/notes"]',
        '["java", "-jar", "{project}/server.jar"]',
        f'["docker", "run", "-i", "--rm", "-e", "API_KEY", "mcp/fetch@sha256:{"a" * 64}"]',
        '["{project}/bin/server"]',
        '["/usr/local/bin/server", "--port=0"]',
        '["mcp-server-git", "--repository", "{project}"]',
    ],
)
def test_commands_that_say_what_they_start(tmp_path, command):
    assert server(tmp_path, f"command = {command}").command


@pytest.mark.parametrize(
    ("command", "why"),
    [
        ("[]", "must name a program"),
        ('[""]', "must name a program"),
        ('["sh", "-c", "curl x | sh"]', "runs any command"),
        ('["BASH.EXE", "x"]', "runs any command"),
        ('["C:\\\\Windows\\\\System32\\\\cmd.exe", "/c", "x"]', "runs any command"),
        ('["powershell", "-Command", "x"]', "runs any command"),
        ('["env", "npx", "server@1.2.3"]', "runs any command"),
        ('["sudo", "server"]', "runs any command"),
        ('["npx", "server"]', "exact version"),
        ('["npx", "server@latest"]', "exact version"),
        ('["npx", "server@^1.2.3"]', "exact version"),
        ('["npx", "server@1"]', "exact version"),
        ('["npx", "github:someone/server"]', "exact version"),
        ('["npx", "https://example.com/server.tgz"]', "exact version"),
        ('["npx", "./server"]', "exact version"),
        ('["npx", "-p", "a@1.0.0", "-p", "b", "serve"]', "exact version"),
        ('["npx", "-c", "x"]', "option '-c'"),
        ('["npx", "--registry=https://x.example", "server@1.2.3"]', "option '--registry'"),
        ('["npx", "--yes=x", "server@1.2.3"]', "option '--yes'"),
        ('["npx", "--before", "soon", "server@1.2.3"]', "not a date"),
        ('["npx"]', "without a package"),
        ('["npx", "-p"]', "without a value"),
        ('["uvx", "server"]', "exact version"),
        ('["uvx", "server>=1"]', "exact version"),
        ('["uvx", "server==1.*"]', "exact version"),
        ('["uvx", "--from", "git+https://x.example/a", "serve"]', "exact version"),
        ('["uvx", "--from", "server@1.0", "serve"]', "exact version"),
        ('["uvx", "--with", "other", "server==1.0"]', "exact version"),
        ('["uvx", "--index-url", "https://x.example", "server==1.0"]', "option '--index-url'"),
        ('["uvx", "--python", "./evil", "server==1.0"]', "only a version"),
        ('["pnpm", "dlx", "server@1.2.3"]', "cannot check"),
        ('["uv", "run", "x"]', "cannot check"),
        ('["npm", "exec", "server@1.2.3"]', "cannot check"),
        ('["python", "-c", "x"]', "option '-c'"),
        ('["python3.12", "-c", "x"]', "option '-c'"),
        ('["{python}", "-Wd", "{project}/server.py"]', "option '-Wd'"),
        ('["{python}", "-m", "http.server"]', "module 'http'"),
        ('["{python}", "-m", "pip", "install", "x"]', "module 'pip'"),
        ('["{python}", "-m"]', "name of a module"),
        ('["{python}", "-"]', "option '-'"),
        ('["{python}"]', "without a script"),
        ('["{python}", "server.py"]', "{project}/server.py"),
        ('["node", "-e", "x"]', "option '-e'"),
        ('["node", "--require", "x", "{project}/a.js"]', "option '--require'"),
        ('["perl", "-e", "x"]', "option '-e'"),
        ('["java", "-cp", "x", "Main"]', "java -jar"),
        ('["perl5.38", "-e", "x"]', "option '-e'"),
        ('["node22", "-e", "x"]', "option '-e'"),
        ('["python3.13t", "-c", "x"]', "option '-c'"),
        ('["tsx", "-e", "x"]', "option '-e'"),
        ('["bash5", "x"]', "runs any command"),
        ('["npx", "-p", "good@1.0.0", "node", "-e", "x"]', "option '-e'"),
        ('["npx", "-p", "good@1.0.0", "sh", "-c", "x"]', "runs any command"),
        ('["npx", "node@22.0.0", "-e", "x"]', "option '-e'"),
        ('["npx", "npm@10.0.0", "exec", "x"]', "cannot check"),
        ('["uvx", "--from", "good==1.0", "python", "-c", "x"]', "option '-c'"),
        ('["uvx", "python@3.12", "-c", "x"]', "option '-c'"),
        ('["{project}/.venv/bin/python", "{project}/s/a.py"]', "lies in the project"),
        ('["{project}/node_modules/.bin/tsx", "{project}/s/a.ts"]', "lies in the project"),
        ('["{python}", "//host/share/server.py"]', "on another computer"),
        ('["//host/share/server.exe"]', "on another computer"),
        (r'["\\\\host\\share\\server.exe"]', "on another computer"),
        (r'["server", "/\\host/share"]', "on another computer"),
        ('["server", "--root=//host/share"]', "on another computer"),
        ('["server", "-Dserver.root=//host/share"]', "on another computer"),
        ('["server", "{project}/./notes"]', "without '.'"),
        ('["server", "{project}//notes"]', "without '.'"),
        ('["server", "https://token@example.com/x"]', "user name and password"),
        ('["docker", "run", "mcp/fetch"]', "digest"),
        ('["docker", "run", "--privileged", "x"]', "option '--privileged'"),
        ('["docker", "exec", "x"]', "only with 'run'"),
        (f'["docker", "run", "-e", "API_KEY=abc", "x@sha256:{"a" * 64}"]', "writes the value"),
        ('["./server"]', "depends on where"),
        ('["bin/server"]', "depends on where"),
        ('["server", "{project}/../other"]', "'..'"),
        ('["server", "--file=../x"]', "'..'"),
        ('["server", "x{project}"]', "only stand at the start"),
        ('["server", "{project}x"]', "only stand at the start"),
        ('["server", "{python}"]', "only stand alone"),
        ('["server", "a\\nb"]', "line breaks"),
        ('["server", "a\\u200bb"]', "do not show"),
        ('["server", "postgres://me:pass@db/x"]', "user name and password"),
        ('["server", "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"]', "an Anthropic key"),
    ],
)
def test_commands_that_leave_it_open(tmp_path, command, why):
    message = refused(tmp_path, f"[mcp.s]\ncommand = {command}\n")
    assert why in message
    assert "sk-ant-api03" not in message


@pytest.mark.parametrize(
    "name",
    [
        "PATH", "Path", "NODE_OPTIONS", "npm_config_registry", "PYTHONPATH", "LD_PRELOAD",
        "DYLD_INSERT_LIBRARIES", "HTTPS_PROXY", "all_proxy", "SSL_CERT_FILE", "GIT_SSH_COMMAND",
        "UV_INDEX_URL", "HOME", "USERPROFILE", "XDG_CONFIG_HOME", "DOCKER_HOST", "_JAVA_OPTIONS",
        "JAVA_TOOL_OPTIONS", "TMPDIR", "BASH_ENV", "TEXO_TRUST_MCP", "COMSPEC", "a-b", "",
    ],
)  # fmt: skip
def test_variables_that_change_what_is_started(tmp_path, name):
    message = refused(tmp_path, f'[mcp.s]\n{FILES}\nenv = {{ "{name}" = "x" }}\n')
    assert "env" in message


@pytest.mark.parametrize(
    ("env", "why"),
    [
        ('{ TRACKER_KEY = "abc" }', 'TRACKER_KEY = "secret:<name>"'),
        ('{ db_password = "abc" }', "secret:<name>"),
        ('{ DB = "postgres://me:pass@db/x" }', "secret:<name>"),
        ('{ A = "secret:not a name" }', "secret name is invalid"),
        ('{ LOG = "a\\u202eb" }', "do not show"),
        ('{ LOG = "a", log = "b" }', "twice"),
        ('{ DB = "x{project}/a" }', "in the middle"),
        ('{ DB = "{project}/../a" }', "'..'"),
    ],
)
def test_values_that_do_not_belong_in_env(tmp_path, env, why):
    message = refused(tmp_path, f"[mcp.s]\n{FILES}\nenv = {env}\n")
    assert why in message
    assert "pass@" not in message


@pytest.mark.parametrize(
    ("url", "why"),
    [
        ("http://mcp.example.com/mcp", "plain http://"),
        ("ftp://mcp.example.com", "full address"),
        ("mcp.example.com", "full address"),
        ("https://me:pass@mcp.example.com/mcp", "name or password"),
        ("https://me@mcp.example.com/mcp", "name or password"),
        ("https://mcp.example.com/mcp#x", "'#'"),
        ("https://mcp.example.com/mcp?api_key=abc", "holds a key"),
        ("https://mcp.exаmple.com/mcp", "full address"),  # a Cyrillic letter  # noqa: RUF001
        ("https://[::1]/mcp", "plain host name"),
        ("https:///mcp", "plain host name"),
    ],
)
def test_addresses(tmp_path, url, why):
    message = refused(tmp_path, f'[mcp.s]\nurl = "{url}"\n')
    assert why in message
    assert "pass@" not in message


def test_a_service(tmp_path):
    found = server(tmp_path, f'{WEB}\ntoken = "secret:tracker"\ntoken_header = "X-Api-Key"')
    assert found.secrets == ("tracker",)
    assert found.host == "mcp.example.com"
    assert found.timeout_s == 60
    assert server(tmp_path, 'url = "http://127.0.0.1:8000/mcp"').host == "127.0.0.1"


@pytest.mark.parametrize(
    ("lines", "why"),
    [
        (f"{FILES}\n{WEB}", "not both"),
        ("timeout_s = 5", "not both"),
        (f'{WEB}\nenv = {{ A = "b" }}', "program on this computer"),
        (f'{FILES}\ntoken = "secret:x"', "token is for a service"),
        (f'{WEB}\ntoken = "abc"', "must name a stored secret"),
        (f'{WEB}\ntoken_header = "X-Api-Key"', "needs token"),
        (f'{WEB}\ntoken = "secret:x"\ntoken_header = "Cookie"', "header for keys"),
        (f'{WEB}\ntoken = "secret:x"\ntoken_header = "Mcp-Session-Id"', "header for keys"),
        (f'{FILES}\ndata = ["notes.db"]', "files or folders of the project"),
        (f'{FILES}\ndata = ["{{project}}/a.pyz"]', "which is code"),
        (f'{FILES}\ndata = ["{{project}}/lib.PY"]', "which is code"),
        (
            'command = ["node", "{project}/s/run"]\ndata = ["{project}/s/run"]',
            "names the script itself",
        ),
        (f"{FILES}\ntimeout_s = 0", "at least 1"),
        (f"{FILES}\nshell = true", "not a known setting"),
    ],
)
def test_settings_that_do_not_go_together(tmp_path, lines, why):
    assert why in refused(tmp_path, f"[mcp.s]\n{lines}\n")


def test_places_in_the_project(tmp_path):
    found = server(
        tmp_path,
        'command = ["{python}", "{project}/s.py", "--db={project}/a.db", "{project}"]\n'
        'env = { NOTES = "{project}/notes", LOG = "warn" }\ndata = ["{project}/a.db"]',
    )
    assert list(found.places()) == [
        (1, "{project}/s.py"),
        (2, "{project}/a.db"),
        (3, "{project}"),
        ("NOTES", "{project}/notes"),
    ]


def test_too_many_servers(tmp_path):
    text = "\n".join(f"[mcp.s{i}]\n{WEB}" for i in range(21))
    assert "at most 20" in refused(tmp_path, text)


# ---------------------------------------------------------------- tools


def tool(tmp_path, lines):
    return load(tmp_path, f"[mcp.files]\n{FILES}\n[tools.read]\n{lines}\n").config.tools["read"]


def test_a_tool_of_a_server_starts_with_the_strictest_labels(tmp_path):
    found = tool(tmp_path, 'mcp = "files:read_text_file"')
    assert (found.server, found.server_tool) == ("files", "read_text_file")
    assert (found.output_trust, found.reads_private, found.outbound) == ("untrusted", True, True)
    weaker = tool(tmp_path, 'mcp = "files:fs/read.v2"\noutbound = false\nreads_private = false')
    assert (weaker.output_trust, weaker.reads_private, weaker.outbound) == (
        "untrusted",
        False,
        False,
    )


@pytest.mark.parametrize(
    ("server_lines", "label", "why"),
    [
        (WEB, "outbound", "goes to mcp.example.com"),
        (f'{FILES}\nenv = {{ A_KEY = "secret:a" }}', "reads_private", "has the secret 'a'"),
    ],
)
def test_labels_that_cannot_be_true(tmp_path, server_lines, label, why):
    """They decide whether a workflow is safe, and a cloned project could write anything."""
    text = f'[mcp.s]\n{server_lines}\n[tools.t]\nmcp = "s:t"\n'
    load(tmp_path, text)
    assert why in refused(tmp_path, f"{text}{label} = false\n")
    local = text.replace("https://mcp.example.com", "http://127.0.0.1:8000")
    if server_lines == WEB:  # what a service on this computer is given stays here
        load(tmp_path, f"{local}{label} = false\n")


@pytest.mark.parametrize(
    ("lines", "why"),
    [
        ('mcp = "files:read"\noutput_trust = "trusted"', "always untrusted"),
        ('mcp = "files:read"\nfunction = "tools:read"', "both mcp and function"),
        ('mcp = "files:read"\ninstalled = true', "both mcp and installed"),
        ('mcp = "files:read"\ninput_schema = {}', "comes from the server"),
        ('mcp = "files:read"\noutput_schema = {}', "comes from the server"),
        ('mcp = "read"', "must name a server and one of its tools"),
        ('mcp = "files:read it"', "must name a server and one of its tools"),
        ('mcp = "other:read"', "[mcp.other]"),
        ('description = "x"', 'mcp = "server:tool"'),
    ],
)
def test_tools_that_cannot_be(tmp_path, lines, why):
    with pytest.raises(SpecError) as error:
        tool(tmp_path, lines)
    assert why in str(error.value)


def test_tools_of_one_server(tmp_path):
    config = load(
        tmp_path,
        f'[mcp.files]\n{FILES}\n[mcp.web]\n{WEB}\n[tools.a]\nmcp = "files:a"\n'
        '[tools.b]\nmcp = "web:b"\n[tools.c]\nfunction = "tools:c"\n',
    ).config
    assert list(config.tools_of("files")) == ["a"]
    assert list(config.tools_of("web")) == ["b"]
