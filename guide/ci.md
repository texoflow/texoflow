# Runs in CI

Two different things can run on a build server such as GitHub Actions:

- **Checks.** `texo lint` and `texo test` need no model and no key. Let them check
  [every pull request](workflows.md#in-github-actions).
- **Real runs**, such as a summary every morning. They need keys and cost money, so they deserve more care. This page is
  about them.

## A run every morning

```yaml
# .github/workflows/digest.yml
name: Digest
on:
  schedule:
    - cron: "17 5 * * 1-5"
  workflow_dispatch:
permissions:
  contents: read
concurrency: digest
jobs:
  run:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    environment: digest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2
        with:
          version: "0.14.0"
      - run: >-
          uvx --exclude-newer 2027-01-31 --from "texoflow[openai]==0.3.0"
          texo run digest --json > digest.json
        env:
          TEXO_ALLOW_ENV_SECRETS: "1"
          TEXO_SECRET_OPENAI: ${{ secrets.OPENAI_API_KEY }}
```

The job fails when the run fails: `texo run` ends with exit code 0 only if the run is completed.

- **Name the version** of Texo Flow, and a day with `--exclude-newer`. Without them, the job takes whatever is newest
  that morning, also of the packages that Texo Flow needs, and gives it your key. Use a day that has passed, but
  not one before that version came out.
- **Give the key to one step**, not to the whole job. `TEXO_SECRET_OPENAI` is the secret that the project calls
  `openai`, and it is read only with `TEXO_ALLOW_ENV_SECRETS=1`.
- **Keep the key in an environment** (here `digest`) that only your main branch may use. Otherwise everybody who can push
  a branch can use it.
- **Never do this for pull requests.** GitHub gives their jobs no secrets if they come from a fork, and that is
  good. Do not get around it with `pull_request_target`: the workflow files and tools of a stranger would run with your
  key.
- **Mind the log.** In a public repository everybody can read it. That is why the example writes the result to a file.

## Money

Set [`max_cost_usd`](file-format.md#limits) in every workflow that runs by itself.

`max_cost_usd_per_day` in `texo.toml` does not help here: what was spent is kept in the project's `.texo` folder, and
each job begins with a fresh copy of the project. Set a monthly limit with the model's provider as well.

## Approvals

With nobody to ask, a run that reaches an approval ends as `paused`, with exit code 3. Its history is in `.texo` and is
gone with the job, so it cannot go on. Keep workflows with approvals on a computer of your own, or
[in your program](python.md).

## MCP servers

A server starts only if [you have trusted it](mcp.md#on-a-server-or-in-ci). Do that on your own computer, in a fresh copy of
the project. Then run `texo mcp trust <name> --check` there, and give the job what it prints:

```yaml
        env:
          TEXO_TRUST_MCP: ${{ vars.TEXO_TRUST_MCP }}
```

Keep the value in the settings of the repository, not in the file. Then a change to the server cannot bring its own
permission with it.
