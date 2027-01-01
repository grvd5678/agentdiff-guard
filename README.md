# AgentDiff Guard

**Catch AI coding-agent mistakes and supply-chain traps before they reach `main`.**

Built for **Checkmate: The Chainguard Checks Hackathon** (**Track 02 / The Rook — Keep Your Agent in Check**).

---

## Why AgentDiff Guard?

AI coding agents ship fast, but often introduce silent regressions or supply-chain risks in pull requests. **AgentDiff Guard** runs inside isolated Chainguard Checks microVMs and inspects **only the PR diff** (added lines and newly added dependencies)—so it drops into any repository with **zero legacy false positives** and **zero external installs**.

| Check | Network Egress | What It Catches |
| --- | --- | --- |
| **`agentdiff-hygiene`** | None (airgapped) | `@ts-ignore` / `@ts-expect-error` / `@ts-nocheck`, `eslint-disable`, `# type: ignore` / `# noqa`, skipped tests (`it.skip`, `@pytest.mark.skip`, etc.), leftover `TODO` / `FIXME` / `NotImplementedError` stubs, and oversized PR blast radius (`MAX_CHANGED_FILES`). |
| **`agentdiff-slopsquat`** | `registry.npmjs.org`, `pypi.org` only | Hallucinated 404 npm/PyPI packages, brand-new packages (`< MIN_PACKAGE_AGE_DAYS`), typosquatted popular packages (Levenshtein distance), new `preinstall`/`postinstall` scripts in `package.json`, and insecure `http://` dependency URLs. |

- Reports exact **`file:line`** locations for every finding.
- **Passes quietly** when a PR has no violations or no dependency changes.
- Skips monorepo/local specs (`workspace:`, `file:`, `link:`, `git+`, `https://`).

---

## Quick Start (Copy One Folder)

Copy `.chainguard/` into any GitHub repository—no `pip install` or `npm install` needed:

```bash
cp -r .chainguard /path/to/your-repo/
```

### Configuration (Optional)

Edit `vars` in [`.chainguard/ci.yaml`](.chainguard/ci.yaml):

| Variable | Default | Description |
| --- | --- | --- |
| `MAX_CHANGED_FILES` | `25` | Max non-ignored files allowed per PR (`0` disables) |
| `MIN_PACKAGE_AGE_DAYS` | `14` | Minimum registry age in days for new npm/PyPI packages (`0` disables) |

---

## Best Save PR

- **PR #1:** https://github.com/grvd5678/agentdiff-guard/pull/1
  - **Caught (`27a3277`):** `agentdiff-hygiene` flagged `examples/sample-pr/index.ts:2` (`BYPASS-TS-IGNORE`) & `:6` (`AI-STUB-TODO`), and `agentdiff-slopsquat` flagged `examples/sample-pr/package.json:6` (`SLOPSQUAT-NOT-FOUND` for `ai-hallucinated-utils-9999`).
  - **Fixed (`cd452d8`):** Replaced `@ts-ignore` + `TODO` with proper TypeScript validation and removed the hallucinated dependency — both Chainguard Checks passed in **7s**.

---

## Local Testing & Validation

```bash
python -m unittest discover -s tests -v
chainctl checks validate .
```

## License

MIT — see [LICENSE](LICENSE).
