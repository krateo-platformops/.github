#!/usr/bin/env python3
"""FIXTURE ONLY. Exists solely so .github/workflows/test-python-self-test.yaml can prove the reusable
python-self-test.yaml workflow can say NO: `--self-test` here always exits 1. Nothing else should call it.
"""
import sys

if __name__ == "__main__":
    print("fixture: deliberate self-test failure", file=sys.stderr)
    sys.exit(1)
