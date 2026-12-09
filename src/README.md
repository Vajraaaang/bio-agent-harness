# Source Root (`src/`)

Setuptools package directory (`[tool.setuptools.package-dir] "" = "src"`) containing the distributable [`devharness/`](devharness/README.md) Python 3.13 package.

Only `devharness*` and its declared package data (`py.typed`, `bio/calibration/*.json`, `runtime/seccomp/*.json`, `runtime/images.lock.json`, `interfaces/studio_static/**`, and `interfaces/studio_vendor/*`) are packaged into built wheels; `evals/`, `examples/`, and `tests/` are strictly excluded and verified by [`tests/test_architecture_invariants.py`](../tests/test_architecture_invariants.py).
