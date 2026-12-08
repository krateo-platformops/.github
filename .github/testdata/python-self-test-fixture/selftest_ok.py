#!/usr/bin/env python3
"""FIXTURE ONLY. Exists solely so .github/workflows/test-python-self-test.yaml can exercise the reusable
python-self-test.yaml workflow. It is not a tool and nothing else should call it.

`--self-test` imports a third-party module (yaml) and exits 0. Under `python3 -I` that import only succeeds when
pyyaml sits in the interpreter's PREFIX site-packages (not the user site), so this is the arm that catches a
`pip install --user` regression in the workflow.
"""
import sys

if __name__ == "__main__":
    if sys.argv[1:] != ["--self-test"]:
        print("fixture: expected exactly --self-test, got %r" % (sys.argv[1:],), file=sys.stderr)
        sys.exit(2)
    import yaml

    assert yaml.safe_load("a: 1") == {"a": 1}
    print("fixture ok: yaml %s imported from %s (isolated=%s)" % (yaml.__version__, yaml.__file__, sys.flags.isolated))
    sys.exit(0)
