# Develop

```
python3.12 -m venv .venv && .venv/bin/pip install -e './plugin[dev]'
cd plugin && ../.venv/bin/python -m pytest
```

CI runs the same suite from the repository root (`python -m pytest plugin/tests`) on Linux and macOS, Python 3.11
and 3.12. The full suite takes about 13 minutes; run the tests for what you change while working, and the full suite
before a pull request.

The plugin lives in `plugin/`: the Python package in `plugin/assay`, the skills in `plugin/skills`, the helper agents
in `plugin/agents`, the hooks in `plugin/hooks`. The GitHub Action is in `.github/actions/pr-check`.

Where the project is heading: [Roadmap](../ROADMAP.md) · [Integrations](integrations.md)

## License

Assay is fair source under the [Functional Source License 1.1, Apache 2.0 future license](../LICENSE)
(FSL-1.1-ALv2). You may use, modify and share it, including at work and inside your company, for any purpose except
offering a competing commercial product or service. Each release becomes available under the Apache License 2.0 two
years after it is published. The bundled copy of PyYAML in `plugin/assay/_vendor/yaml` keeps its own MIT license.
