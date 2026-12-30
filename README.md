# AgentDiff Guard

**Catch AI coding-agent mistakes before they reach `main`.**

Built for **Checkmate: The Chainguard Checks Hackathon** (**Track 02 / The Rook — Keep Your Agent in Check**).

## What It Catches

`agentdiff-guard` runs inside isolated Chainguard Checks microVMs on every pull request and inspects **only the PR diff** (added lines and newly added dependencies), so it drops cleanly into any existing repository without noisy legacy false positives:

1. **`agentdiff-hygiene`** *(zero network access)*
   - **Silent type & lint bypasses:** `@ts-ignore`, `@ts-expect-error`, `@ts-nocheck`, `eslint-disable`, `# type: ignore`, `# noqa`
   - **Skipped tests:** `it.skip(...)`, `test.skip(...)`, `describe.skip(...)`, `xit(...)`, `@pytest.mark.skip`, `@unittest.skip`
   - **Leftover AI stubs:** `TODO`, `FIXME`, `XXX`, `HACK`, `NotImplementedError`, `throw new Error("not implemented")`
   - **PR blast-radius guard:** Flags PRs touching more than `MAX_CHANGED_FILES` files (default: `25`)
   - Reports exact `file:line` locations and **passes quietly** when nothing applies.

2. **`agentdiff-slopsquat`** *(strict egress allowlist: `registry.npmjs.org`, `pypi.org` only)*
   - Inspects newly added packages in `package.json`, `requirements*.txt`, and `pyproject.toml`.
   - **Blocks hallucinated / non-existent packages (404)** before an attacker can slopsquat them.
   - **Flags brand-new packages** younger than `MIN_PACKAGE_AGE_DAYS` (default: `14` days).
   - **Passes quietly** if a PR does not add any npm or PyPI dependencies.

## Add to Any Repo in 30 Seconds

Because `agentdiff-guard` uses only Python 3's standard library + `git`, you only need to copy the `.chainguard/` folder:

```bash
cp -r .chainguard /path/to/your-repo/
```

No `pip install` or `npm install` required.

### Optional Configuration (`.chainguard/ci.yaml`)

| Variable | Default | Description |
| --- | --- | --- |
| `MAX_CHANGED_FILES` | `25` | Maximum non-ignored files allowed in a single PR (`0` disables) |
| `MIN_PACKAGE_AGE_DAYS` | `14` | Minimum registry age in days for newly added npm/PyPI packages (`0` disables) |

## Local Testing

Run the unit test suite:

```bash
python -m unittest discover -s tests -v
```

Validate the Chainguard Checks config:

```bash
chainctl checks validate .
```

## License

MIT License — see [LICENSE](LICENSE).
