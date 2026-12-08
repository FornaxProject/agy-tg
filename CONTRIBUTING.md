# Contributing to `agy-tg`

Thank you for your interest in **`FornaxProject/agy-tg`**!

## Development Setup

```bash
git clone https://github.com/FornaxProject/agy-tg.git
cd agy-tg
uv sync                 # core + dev dependencies
# uv sync --extra voice # optional: faster-whisper STT
```

## Quality Gates

Every Pull Request must pass all local quality gates before merge:

```bash
task check   # ruff check, ruff format --check, mypy --strict, config smoke, pytest
task ci      # gitleaks + uv lock --check + task check
```

## Coding Standards

- **Python 3.13+** with strict typing (`mypy --strict`, zero `# type: ignore`).
- **Modular files:** keep new modules under 250 lines (target `< 200`).
- **Hermetic tests:** all unit tests must use `tmp_path` and in-memory doubles without live network or host mutations.
- **Conventional Commits:** `feat(scope): ...`, `fix(scope): ...`, `docs(scope): ...`, `refactor(scope): ...`.

## Adding a Translation (`i18n`)

1. Copy `src/agy_tg/locales/en.toml` to `src/agy_tg/locales/<code>.toml`.
2. Add `<code>` to `SUPPORTED_LOCALES` in `src/agy_tg/i18n.py`.
3. Run `uv run pytest tests/test_i18n.py` to verify 100% key and `{placeholder}` parity.

## License

By contributing, you agree that your contributions will be licensed under **GNU AGPL-3.0-only** (see [LICENSE](LICENSE)).
