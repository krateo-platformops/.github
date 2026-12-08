#!/usr/bin/env python3
"""FIXTURE ONLY. Exists solely so .github/workflows/test-python-self-test.yaml can prove an empty `pip-packages`
skips the install step cleanly. Standard library only; `--self-test` exits 0. Nothing else should call it.
"""
import sys

if __name__ == "__main__":
    try:
        import yaml  # noqa: F401
    except ImportError:
        print("fixture ok: stdlib only, yaml correctly absent")
        sys.exit(0)
    print("fixture: yaml is importable but pip-packages was empty; the install step did not skip", file=sys.stderr)
    sys.exit(1)
