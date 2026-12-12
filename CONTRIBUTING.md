# Contributing

Thanks for helping. This is an independent fork of
[Gustav-Proxi/cortex](https://github.com/Gustav-Proxi/cortex); please file issues
and pull requests for this fork here, not upstream.

## Workflow

1. Open an issue that describes the problem or the contract you want to change.
2. Branch from `main` (`feat/…`, `fix/…`, `docs/…`) and reference the issue in
   the PR description (`Closes #N`).
3. Keep behaviour changes reflected in [docs/SPEC.md](docs/SPEC.md) and
   [CHANGELOG.md](CHANGELOG.md).
4. CI must pass before merge.

## Development

```bash
python3 -m venv .venv
./.venv/bin/pip install -e .
./.venv/bin/python -m unittest discover -s tests -v
```

The tests need no Ollama and no vault. Each test gets a temporary vault and
index, plus a fake Ollama server on an ephemeral loopback port.

## Rules

- **Synthetic data only.** Never commit real notes, indexes (`*.db`), embeddings,
  tokens, personal paths or identities, including in tests, fixtures and issues.
- **Path safety.** Every vault path goes through `vault.resolve()`. New file
  operations must not widen access (no new roots, deletes or moves).
- **Embedding prefixes.** Documents use `search_document: `, queries
  `search_query: ` (see `cortex/embed.py`).
- **Logs.** No note names or note text in default logs.
- **Store changes** must be additive, or ship an explicit migration and
  rollback path. Never destroy an existing index.
