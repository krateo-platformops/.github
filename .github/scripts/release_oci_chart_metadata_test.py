#!/usr/bin/env python3
"""release-oci.yaml: the chart metadata warnings (icon, home, sources), run as written.

    python3 .github/scripts/release_oci_chart_metadata_test.py [repo-root]

The block between `# BEGIN chart metadata warnings` and `# END chart metadata warnings` is cut out of the packaging
step and run with bash and yq against throwaway charts, with `charts` set the way discovery sets it. In the shipped
(warn) mode every finding is a ::warning:: naming the chart and its Chart.yaml, and the block never fails. With
chart_metadata_enforce=true the same findings are errors and the block exits 1. Only the icon, home and sources
FIELDS are read: a comment or a description that cites the old name is not a finding. Then mutants of the block,
each of which must make at least one arm fail.

Needs bash and yq v4. Exits 2 when the block is not marked exactly once, yq is missing, a mutant's text is not found
exactly once, or the arm count is wrong: a broken instrument is not a failed check.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
TEXT = open(os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")).read()
m = re.findall(r"\n([ \t]*# BEGIN chart metadata warnings[^\n]*\n.*?\n[ \t]*# END chart metadata warnings)\n", TEXT, re.S)
YQ = shutil.which("yq")
if len(m) != 1 or not YQ:
    print("FAILED MEASUREMENT: the chart metadata block is not marked exactly once, or yq is not installed")
    sys.exit(2)
BLOCK = textwrap.dedent(m[0])
if not re.search(r'echo "First-class charts: \$\{charts\[\*\]\}"\n\n[ \t]*# BEGIN chart metadata warnings', TEXT):
    print("FAILED MEASUREMENT: the block does not sit right after chart discovery, before anything is packaged")
    sys.exit(2)
EXPECTED_ARMS = 23
SHA = "f3ec1b9a1b91c76c58a4957a17c19a72c1e852f1"
GOOD_ICON = "https://raw.githubusercontent.com/krateo-platformops/.github/%s/brand/logo.svg" % SHA
OLD = "krateo" + "platformops"   # assembled, so a scan of this file's text never finds the old name


def chart(name, icon=None, home=None, sources=None, extra=""):
    y = "apiVersion: v2\nname: %s\nversion: 0.1.0\n" % name
    if icon is not None:
        y += "icon: %s\n" % icon
    if home is not None:
        y += "home: %s\n" % home
    if isinstance(sources, list):
        y += "sources:\n" + "".join("  - %s\n" % s for s in sources)
    elif sources is not None:
        y += "sources: %s\n" % sources
    return y + extra


def run(block, charts):
    """charts: {dir: Chart.yaml text}. Returns (rc, warnings, errors, output)."""
    with tempfile.TemporaryDirectory() as w:
        for d, body in charts.items():
            os.makedirs(os.path.join(w, d), exist_ok=True)
            open(os.path.join(w, d, "Chart.yaml"), "w").write(body)
        dirs = " ".join("'./%s'" % d for d in sorted(charts))
        script = "set -euo pipefail\ncharts=(%s)\n%s\necho BLOCK-RAN-TO-END\n" % (dirs, block)
        p = subprocess.run(["bash", "-c", script], cwd=w, capture_output=True, text=True)
        out = p.stdout + p.stderr
        return (p.returncode, re.findall(r"^::warning (.*)$", out, re.M), re.findall(r"^::error (.*)$", out, re.M), out)


def enforce(block):
    return block.replace("chart_metadata_enforce=false", "chart_metadata_enforce=true")


ARMS = []


def arm(name):
    def deco(fn):
        ARMS.append((name, fn))
        return fn
    return deco


def one_warning(r, fragment, path="chart/Chart.yaml"):
    rc, warns, errs, out = r
    return (rc == 0 and not errs and len(warns) == 1 and warns[0].startswith("file=%s::" % path)
            and fragment in warns[0] and "BLOCK-RAN-TO-END" in out and "1 finding(s), reported as warnings only" in out)


def clean(r):
    rc, warns, errs, out = r
    return rc == 0 and not warns and not errs and "0 finding(s)" in out and "BLOCK-RAN-TO-END" in out


@arm("a compliant chart (pinned icon, org home and sources) has no finding")
def a_clean(b):
    return clean(run(b, {"chart": chart("ok", GOOD_ICON, "https://github.com/krateo-blueprints/x",
                                        ["https://github.com/krateo-platformops/y"])}))


@arm("an icon pinned to a commit of krateo-blueprints is accepted")
def a_blueprints(b):
    return clean(run(b, {"chart": chart("ok", "https://raw.githubusercontent.com/krateo-blueprints/charts/%s/icons/a.svg" % SHA)}))


@arm("the organisation and repository are matched case-insensitively, as GitHub resolves them")
def a_case(b):
    return clean(run(b, {"chart": chart("ok", "https://raw.githubusercontent.com/Krateo-Platformops/Charts/%s/Logo.svg" % SHA)}))


@arm("a chart without an icon is not a finding here")
def a_no_icon(b):
    return clean(run(b, {"chart": chart("ok")}))


@arm("the shipped icon of the old organisation on /main/ warns, naming the chart and its file")
def a_old_icon(b):
    return one_warning(run(b, {"chart": chart("web-app", "https://raw.githubusercontent.com/%s/krateo/main/docs/media/logo.svg" % OLD)}),
                       "web-app: icon ")


@arm("the right organisation on a branch (/main/) warns")
def a_branch(b):
    return one_warning(run(b, {"chart": chart("x", "https://raw.githubusercontent.com/krateo-platformops/krateo/main/docs/media/logo.svg")}),
                       "x: icon ")


@arm("an abbreviated commit warns")
def a_short_sha(b):
    return one_warning(run(b, {"chart": chart("x", "https://raw.githubusercontent.com/krateo-platformops/.github/f3ec1b9/brand/logo.svg")}),
                       "icon ")


@arm("a github.com blob page (not raw) warns")
def a_blob(b):
    return one_warning(run(b, {"chart": chart("x", "https://github.com/krateo-platformops/.github/blob/%s/brand/logo.svg" % SHA)}),
                       "icon ")


@arm("a third organisation, even at a commit, warns")
def a_other_org(b):
    return one_warning(run(b, {"chart": chart("x", "https://raw.githubusercontent.com/someone-else/r/%s/logo.svg" % SHA)}), "icon ")


@arm("an http (not https) icon warns")
def a_http(b):
    return one_warning(run(b, {"chart": chart("x", GOOD_ICON.replace("https:", "http:"))}), "icon ")


@arm("a commit with nothing after it warns")
def a_no_path(b):
    return one_warning(run(b, {"chart": chart("x", "https://raw.githubusercontent.com/krateo-platformops/.github/%s/" % SHA)}), "icon ")


@arm("home naming the old organisation warns")
def a_home(b):
    return one_warning(run(b, {"chart": chart("x", home="https://github.com/%s/oasgen-provider" % OLD)}), "x: home ")


@arm("the old name in another case still warns")
def a_home_case(b):
    return one_warning(run(b, {"chart": chart("x", home="https://github.com/KrateoPlatformOps/oasgen-provider")}), "home ")


@arm("one sources entry naming the old organisation warns, the others do not")
def a_sources(b):
    return one_warning(run(b, {"chart": chart("x", sources=["https://github.com/krateo-platformops/a", "https://github.com/%s/b" % OLD])}),
                       "sources entry 'https://github.com/%s/b'" % OLD)


@arm("sources written as a single string is read too")
def a_sources_scalar(b):
    return one_warning(run(b, {"chart": chart("x", sources="https://github.com/%s/b" % OLD)}), "sources entry ")


@arm("the hyphenated organisation is never a finding")
def a_hyphen(b):
    return clean(run(b, {"chart": chart("x", GOOD_ICON, "https://github.com/krateo-platformops/a", ["https://github.com/krateo-platformops/b"])}))


@arm("a comment and a description citing the old name are not findings (fields only)")
def a_comments(b):
    extra = "# Do NOT use raw.githubusercontent.com/%s/... (no hyphen)\ndescription: consumed by %s/oasgen-provider\n" % (OLD, OLD)
    return clean(run(b, {"chart": chart("x", GOOD_ICON, extra=extra)}))


@arm("an unreadable Chart.yaml is reported, not read as clean, and still does not fail")
def a_unreadable(b):
    return one_warning(run(b, {"chart": "name: [unclosed\n"}), "could not be read")


@arm("each chart is judged on its own: one finding among three charts, on the right file")
def a_many(b):
    r = run(b, {"a": chart("a", GOOD_ICON), "b": chart("b", "https://example.com/i.svg"), "c": chart("c")})
    return one_warning(r, "b: icon ", "b/Chart.yaml") and "3 chart(s) checked" in r[3]


@arm("every kind of finding at once still never fails in the shipped warn mode, and emits no error")
def a_warn_never_fails(b):
    rc, warns, errs, out = run(b, {"a": chart("a", "https://x/i.svg", "https://github.com/%s/h" % OLD, ["https://github.com/%s/s" % OLD]),
                                   "b": "{{ not yaml"})
    return rc == 0 and not errs and len(warns) == 4 and "BLOCK-RAN-TO-END" in out


@arm("enforce mode: the same findings are errors and the block exits 1")
def a_enforce_fails(b):
    rc, warns, errs, out = run(enforce(b), {"chart": chart("x", "https://x/i.svg", "https://github.com/%s/h" % OLD)})
    return rc == 1 and not warns and len(errs) == 2 and "BLOCK-RAN-TO-END" not in out


@arm("enforce mode: a compliant chart passes")
def a_enforce_clean(b):
    rc, warns, errs, out = run(enforce(b), {"chart": chart("ok", GOOD_ICON)})
    return rc == 0 and not warns and not errs and "BLOCK-RAN-TO-END" in out


@arm("the shipped block is in warn mode")
def a_shipped_warn(b):
    return b.count("chart_metadata_enforce=false") == 1 and "chart_metadata_enforce=true\n" not in b


# (name, text in the block, replacement): each must make at least one arm fail.
MUTANTS = [
    ("any ref is accepted, not only a commit", "/[0-9a-f]{40}/", "/[^/]+/"),
    ("any organisation is accepted", "(krateo-platformops|krateo-blueprints)", "[^/]+"),
    ("the icon is matched case-sensitively", '"${meta_icon,,}" =~', '"${meta_icon}" =~'),
    ("home is matched case-sensitively", '"${meta_home,,}" == *krateoplatformops*', '"${meta_home}" == *krateoplatformops*'),
    ("sources are not read", "(.sources // []) | .. | select(tag == \"!!str\")", "[] | .[]"),
    ("an unreadable Chart.yaml is skipped silently",
     'meta_report "${meta_cy}" "${d}: Chart.yaml could not be read', ': "${meta_cy}" "${d}: Chart.yaml could not be read'),
    ("enforce mode does not fail", 'if [ "${meta_found}" -ne 0 ]; then exit 1; fi', ":"),
    ("the shipped mode enforces", "chart_metadata_enforce=false", "chart_metadata_enforce=true"),
    ("a finding is an error even in warn mode", 'echo "::warning file=${1#./}::$2', 'echo "::error file=${1#./}::$2'),
    ("a commit with nothing after it is accepted", "[^[:space:]]+$'", "'"),
]


def run_all(block):
    return {name: bool(fn(block)) for name, fn in ARMS}


def main():
    if len(ARMS) != EXPECTED_ARMS:
        print("FAILED MEASUREMENT: %d arms, expected %d" % (len(ARMS), EXPECTED_ARMS))
        return 2
    real = run_all(BLOCK)
    bad = 0
    for name, ok in real.items():
        print("%s  %s" % ("ok  " if ok else "FAIL", name))
        bad += not ok
    if not real[ARMS[0][0]]:
        print(run(BLOCK, {"chart": chart("ok", GOOD_ICON)})[3])
    for name, old, new in MUTANTS:
        if BLOCK.count(old) != 1:
            print("FAILED MEASUREMENT: mutant %r: its text occurs %d times in the block" % (name, BLOCK.count(old)))
            return 2
        res = run_all(BLOCK.replace(old, new))
        killed = [a for a, ok in res.items() if not ok]
        print("%s  mutant: %s%s" % ("ok  " if killed else "FAIL", name,
                                    " (caught by: %s)" % killed[0] if killed else " SURVIVED"))
        bad += not killed
    print("release-oci chart metadata: %d arm(s), %d mutant(s), %d failure(s)" % (len(ARMS), len(MUTANTS), bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
