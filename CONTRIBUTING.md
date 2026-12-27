# Contributing

Use a new Python 3.11 or 3.12 environment. From the repository root, run the local tests.

```bash
python -m pip install -e '.[test]'
python -m pytest -q
```

Use synthetic inputs and local fixtures. Tests must work without a Dorbit account, API keys or rented GPUs. Keep credentials, account identifiers, downloaded results and billing records out of commits and issue reports.

For a bug, include the affected version and a minimal reproduction. For changes, include a test that exercises the behavior and update the relevant examples or documentation. See [SECURITY.md](SECURITY.md) for confidential reports.
