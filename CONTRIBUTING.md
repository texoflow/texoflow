# Contributing

Bug reports, ideas and changes are welcome. For anything larger than a fix, please open an issue first.
Report security problems [privately](SECURITY.md).

## Set up

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/) and Node.js 22.12 or newer.

```bash
git clone https://github.com/texoflow/texoflow
cd texoflow
uv sync --all-extras
cd frontend
npm ci --ignore-scripts
npm run build
cd ..
uv run texo --version
```

The build puts the Studio into `src/texoflow/studio/static`, which is not in Git.

[How Texo Flow is built](guide/architecture.md) explains the parts, the rules that must stay true, and where
to add a step, a provider or a command. Start there.

## Check your change

```bash
uv run ruff check .
uv run ruff format .
uv run mypy
uv run python -m pytest -q -m "not live and not e2e"
```

For a change in `frontend/`, run this there:

```bash
npm run lint
npm run typecheck
npm run build
```

`bash scripts/check.sh` runs everything, with the browser tests, and takes some minutes. The browser tests
need `uv run playwright install chromium` once. On Windows, use Git Bash.

After a change to a command or a file format, run `uv run python scripts/make_reference.py`. It rewrites the
two reference pages of the guide. After a change to a template, run `uv run python scripts/record_demos.py`.

## What we look for

- A test that fails without the change.
- Error messages that say what went wrong and how to fix it.
- No new dependency without asking first. Texo Flow stays small on purpose.
- No `eval`, `exec`, `pickle`, unsafe YAML loading or shell commands.
- Tests outside `tests/live` never call a real model. Use `FakeProvider`.
- In the Studio, colours come from `frontend/src/theme/tokens.css`, and everything works with a keyboard.

Add a line to `CHANGELOG.md` if people who use Texo Flow would notice the change.

## Releases

For the lead maintainer. Set the version in `src/texoflow/_version.py`, give it a section in
`CHANGELOG.md`, and push. When the checks on GitHub pass, publish a release there with the tag
`v<version>`. A version such as `0.2.0rc1` has to be marked as a pre-release and goes to TestPyPI; `0.2.0`
goes to PyPI. The workflow builds the packages, tries them and uploads them without a stored token.

## Sign off your commits

We use the [Developer Certificate of Origin](https://developercertificate.org/). With it you say that you
wrote the change, or have the right to pass it on under the project's licence. Add it with `-s`:

```bash
git commit -s -m "Explain the change in one line"
```

This adds a line `Signed-off-by: Your Name <you@example.com>`. Please also follow the
[code of conduct](CODE_OF_CONDUCT.md).
