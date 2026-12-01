# Integrating into `opendatahub-io/rhai-jira-scripts`

This project is one independently installable tool in the `opendatahub-io/rhai-jira-scripts` repository. Do not copy its files into the monorepo root.

## Target layout

```text
rhai-jira-scripts/
├── LICENSE
├── README.md
├── CONTRIBUTING.md
├── SECURITY.md
├── CODEOWNERS
├── .github/workflows/
├── rhaistrat-onboarding/
│   ├── README.md
│   ├── plugin.yaml
│   ├── pyproject.toml
│   ├── config/
│   ├── examples/
│   ├── scripts/
│   ├── src/rhaistrat_onboarding/
│   └── tests/
└── other-jira-script/
```

The `rhaistrat-onboarding/` directory remains a complete Python project with its own package, entry points, configuration examples, tests, and documentation.

## Files that move unchanged

Copy these under `rhaistrat-onboarding/`:

- `pyproject.toml`
- `plugin.yaml`
- `README.md`
- `requirements.txt`
- `requirements-test.txt`
- `config/`
- `docs/`
- `examples/`
- `scripts/`
- `src/`
- `tests/`

All runtime and test paths are relative to the project root, so no source-path changes are required.

## Files that require monorepo-level integration

### License

Use the monorepo root `LICENSE`. Do not maintain a second license file inside the subproject unless organization policy requires it.

### CI

Do not copy the subproject workflow into a nested `.github/workflows/` directory; GitHub only discovers workflows at the repository root. Merge a dedicated job into a root workflow such as `.github/workflows/rhaistrat-onboarding.yml`:

```yaml
name: rhaistrat-onboarding

on:
  pull_request:
    paths:
      - "rhaistrat-onboarding/**"
      - ".github/workflows/rhaistrat-onboarding.yml"
  push:
    branches: [main]
    paths:
      - "rhaistrat-onboarding/**"
      - ".github/workflows/rhaistrat-onboarding.yml"

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: python -m pip install -e './rhaistrat-onboarding[test]'
      - run: python -m pytest rhaistrat-onboarding/tests -v
      - run: rhaistrat-onboarding-validate \
          --config rhaistrat-onboarding/config/onboarding-policy.example.yaml
```

### Root documentation

Add this tool to the root `README.md` with:

- purpose
- entry-point command
- required environment variables
- policy/config path
- owner/contact
- link to `rhaistrat-onboarding/README.md`

### Ownership

Use the actual configured maintainer team in `CODEOWNERS`:

```text
* @opendatahub-io/rhai-jira-scripts-maintainers
/rhaistrat-onboarding/ @opendatahub-io/rhai-jira-scripts-maintainers
```

The members team has push access but is not the code-ownership team.

### Security and contribution policy

Use the monorepo root `SECURITY.md` and `CONTRIBUTING.md`. Keep plugin-specific operational details in `rhaistrat-onboarding/README.md`.

### Python workspace strategy

Two layouts are valid:

1. **Independent project** — keep the current `pyproject.toml` and install each Jira script independently:
   ```bash
   pip install -e './rhaistrat-onboarding[test]'
   ```
2. **Unified workspace** — if the monorepo adopts one shared `pyproject.toml` or workspace, move dependencies and the three console entry points into that shared project:
   ```toml
   rhaistrat-onboarding = "rhaistrat_onboarding.cli:main"
   rhaistrat-onboarding-preflight = "rhaistrat_onboarding.preflight:main"
   rhaistrat-onboarding-validate = "rhaistrat_onboarding.validate_config:main"
   ```

The Python package name `rhaistrat_onboarding` and CLI names are unique enough to coexist with other tools.

## GitHub pull-request workflow

After the empty repository and initial `main` branch exist:

```bash
git clone git@github.com:opendatahub-io/rhai-jira-scripts.git
cd rhai-jira-scripts
git switch -c add/rhaistrat-onboarding
```

Copy the project into `rhaistrat-onboarding/`, merge the root-level files and workflow, run the compatibility checks, then push:

```bash
git push -u origin add/rhaistrat-onboarding
```

Open a pull request in GitHub from `add/rhaistrat-onboarding` to `main`. Use the repository’s pull-request template and request review from `@opendatahub-io/rhai-jira-scripts-maintainers`.

## Compatibility checks after porting

Run from the monorepo root:

```bash
python -m pip install -e './rhaistrat-onboarding[test]'
python -m pytest rhaistrat-onboarding/tests -v
rhaistrat-onboarding --help
rhaistrat-onboarding-validate \
  --config rhaistrat-onboarding/config/onboarding-policy.example.yaml
```

Confirm the pipeline invokes the installed console command or:

```bash
python -m rhaistrat_onboarding
```

with `PYTHONPATH=rhaistrat-onboarding/src` if the package is not installed.
