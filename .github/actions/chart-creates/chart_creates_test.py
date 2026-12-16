#!/usr/bin/env python3
"""chart-creates: a chart that renders, one that does not, and one over the limit (plus the cases around them).

Run from the repository root:  python3 -I .github/actions/chart-creates/chart_creates_test.py
Needs `helm`. Each case builds a throwaway chart; exit 0 all ok, 1 a finding.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "chart_creates.py")
bad = []


def chart(root, name, templates, values="", schema=None):
    d = os.path.join(root, name)
    os.makedirs(os.path.join(d, "templates"))
    open(os.path.join(d, "Chart.yaml"), "w").write(f"apiVersion: v2\nname: {name}\nversion: 0.1.0\n")
    open(os.path.join(d, "values.yaml"), "w").write(values)
    if schema:
        open(os.path.join(d, "values.schema.json"), "w").write(schema)
    for fname, body in templates.items():
        open(os.path.join(d, "templates", fname), "w").write(body)
    return d


def run(d, *extra):
    p = subprocess.run([sys.executable, "-I", SCRIPT, d, *extra], capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def check(label, got, want):
    if got != want:
        bad.append(label)
        print(f"FAIL {label}\n  got:  {got!r}\n  want: {want!r}")


DEPLOY = "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: {n}\n"
CM = "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: {n}\ndata:\n  kind: Secret\n  apiVersion: v1\n"
ROLE = "apiVersion: rbac.authorization.k8s.io/v1\nkind: Role\nmetadata:\n  name: r\n"
HOOK = "apiVersion: batch/v1\nkind: Job\nmetadata:\n  name: j\n  annotations:\n    helm.sh/hook: post-install\n"

with tempfile.TemporaryDirectory() as t:
    # 1. a chart that renders: counted by group and kind, sorted by group then kind; a core kind has no group; a hook is not
    # counted; nested apiVersion/kind keys in data are not documents of their own.
    ok = chart(t, "renders", {"a.yaml": DEPLOY.format(n="a") + "---\n" + DEPLOY.format(n="b") + "---\n" + CM.format(n="c"),
                              "b.yaml": ROLE, "hook.yaml": HOOK})
    check("renders: counted, sorted, hook left out, nested keys ignored", run(ok), (0, "1 ConfigMap\n2 apps/Deployment\n1 rbac.authorization.k8s.io/Role", ""))

    # 2. a chart that does not render: nothing on stdout, the reason on stderr, exit 0.
    broken = chart(t, "broken", {"a.yaml": "{{ required \"image is required\" .Values.image }}\n"})
    rc, out, err = run(broken)
    check("does not render: omitted", (rc, out, "krateo.io/creates omitted" in err and "does not render" in err), (0, "", True))
    syntax = chart(t, "syntax", {"a.yaml": "{{ if }}\n"})
    check("template syntax error: omitted", run(syntax)[:2], (0, ""))

    # 3. over the limit: omitted, never cut. 41 kinds is over 40 lines; the byte cap is tested with a lower option.
    many = chart(t, "many", {"a.yaml": "".join(f"apiVersion: example.io/v1\nkind: Kind{i:02d}\nmetadata:\n  name: x\n---\n" for i in range(41))})
    rc, out, err = run(many)
    check("41 kinds: over 40 lines, omitted", (rc, out, "over the limit" in err), (0, "", True))
    exactly = chart(t, "exactly", {"a.yaml": "".join(f"apiVersion: example.io/v1\nkind: Kind{i:02d}\nmetadata:\n  name: x\n---\n" for i in range(40))})
    check("40 kinds: at the limit, kept whole", (run(exactly)[1].count("\n"), run(exactly)[1].splitlines()[-1]), (39, "1 example.io/Kind39"))
    rc, out, err = run(ok, "--max-bytes", "20")
    check("over the byte limit: omitted", (rc, out, "over the limit" in err), (0, "", True))

    # 4. the edges.
    empty = chart(t, "empty", {"a.yaml": "# nothing\n"})
    check("renders nothing: omitted", run(empty)[:2], (0, ""))
    check("values change the render: the default values are the ones used", run(chart(t, "gated", {"a.yaml": "{{ if .Values.on }}" + DEPLOY.format(n="a") + "{{ end }}"}, "on: false\n"))[:2], (0, ""))
    check("a missing directory is a usage error", run(os.path.join(t, "nope"))[0], 2)
    check("no argument is a usage error", subprocess.run([sys.executable, "-I", SCRIPT], capture_output=True).returncode, 2)

print(f"chart-creates: {len(bad)} failure(s)")
sys.exit(1 if bad else 0)
