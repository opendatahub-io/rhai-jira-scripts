# Integrating into the GitLab `RHAI-Jira-scripts` repository

This project is one independently installable tool in the future GitLab `RHAI-Jira-scripts` repository. Do not copy its files into the monorepo root.

## Target layout

```text
RHAI-Jira-scripts/
├── LICENSE
├── README.md
├── CONTRIBUTING.md
├── SECURITY.md
├── .gitlab-ci.yml
├── .gitlab/CODEOWNERS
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

Do not create a nested `.gitlab-ci.yml`; GitLab discovers CI configuration at the repository root. Merge a dedicated job into the monorepo root `.gitlab-ci.yml`:

```yaml
rhaistrat-onboarding:test:
  stage: test
  image: python:3.12
  rules:
    - changes:
        - "rhaistrat-onboarding/**/*"
        - ".gitlab-ci.yml"
  before_script:
    - python -m pip install --upgrade pip
    - python -m pip install -e './rhaistrat-onboarding[test]'
  script:
    - python -m pytest rhaistrat-onboarding/tests -v --tb=short -W ignore::DeprecationWarning
    - rhaistrat-onboarding-validate --config rhaistrat-onboarding/config/onboarding-policy.example.yaml
```

Add Python 3.11/3.12 matrix jobs if the monorepo uses a matrix.

### Root documentation

Add this tool to the monorepo README with:

- purpose
- entry-point command
- required environment variables
- policy/config path
- owner/contact
- link to `rhaistrat-onboarding/README.md`

### Ownership

Add the subproject path to the monorepo GitLab code-ownership file:

```text
[RAI Jira Scripts][rhaistrat-onboarding]
^[RAI Jira Scripts] @REPLACE_GITLAB_GROUP
/rhaistrat-onboarding/ @REPLACE_GITLAB_GROUP
```

GitLab supports either root `CODEOWNERS`, `docs/CODEOWNERS`, or `.gitlab/CODEOWNERS`. Follow the chaibot-created repository convention and use the actual approved GitLab group or reviewers.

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

## GitLab merge request workflow

After chaibot creates the project and the initial `main` branch:

```bash
git clone git@gitlab.cee.redhat.com:<approved-group>/RHAI-Jira-scripts.git
cd RHAI-Jira-scripts
git switch -c add/rhaistrat-onboarding
```

Copy the project into the `rhaistrat-onboarding/` directory, merge the root-level files, run the compatibility checks, then push:

```bash
git push -u origin add/rhaistrat-onboarding
```

Open a merge request in GitLab from `add/rhaistrat-onboarding` to `main`. Use the project’s approved merge-request template and reviewers from the chaibot-generated ownership configuration.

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
