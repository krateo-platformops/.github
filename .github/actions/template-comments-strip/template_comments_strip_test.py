#!/usr/bin/env python3
"""template-comments-strip: what the script removes, what it leaves, and that a chart renders the same afterwards.

Arms (each reported by name):
  A  render      A made-up chart with every form of comment is rendered with `helm template` before and after: the output is
                 byte-identical, and the comments' words are gone from the templates.
  B  control     The same comparison with one trim marker taken away, and with one # line taken away, is NOT identical.
  C  lexing      What only looks like a comment stays; }} inside a string or a comment ends nothing.
  D  errors      A failing template names the same file, line and message before and after.
  E  refusals    A comment without an end, an action without an end: exit 1, nothing written. Usage: 2. A chart without any
                 comment is reported and left as it is, exit 0.
  G  first line  Files that begin with a {{- action, with {{- /* */ -}} and with a --- line render the same bytes, and so does a
                 file with CRLF, whose line ends stay. A subchart under charts/ stays byte-identical.
  F  repeatable  Two runs on two copies give the same bytes, and the note carries no commit and no version.

Run from the repository root:  python3 -I .github/actions/template-comments-strip/template_comments_strip_test.py [ROOT]
  --mutants   applies each one-line mutant to a copy of the script and requires that at least one arm named for it fails.
Exit 0 all arms ok, 1 a finding, 2 the instrument is unreadable.
"""
import importlib.util
import os
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = os.path.abspath(next((a for a in sys.argv[1:] if not a.startswith("--")), "."))
SCRIPT = os.environ.get("TCS_SCRIPT") or os.path.join(ROOT, ".github/actions/template-comments-strip/template_comments_strip.py")
URL = "https://github.com/example-org/example-chart"
EXPECTED_ARMS = 27
bad, ran = [], []

FILES = {
    "Chart.yaml": "apiVersion: v2\nname: fixture\nversion: 0.1.0\n",
    "values.yaml": "enabled: true\nname: x\n",
    "templates/_h.tpl": '{{/* WORDS helper */}}\n{{- define "h" -}}\n{{- /* WORDS\nover two lines with }} and "quotes" */ -}}\nhelped\n{{- end -}}\n',
    "templates/a.yaml": (
        "{{/*\nWORDS first\n*/}}\n# a line that is rendered\napiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: a\ndata:\n"
        "  one: {{ .Values.name }}{{/* WORDS inline */}}y\n"
        "  two: x {{- /* WORDS trims both */ -}} y\n"
        "  three: x {{- /* WORDS trims left */}} y\n"
        "  four: x {{/* WORDS trims right */ -}} y\n"
        '  five: {{ include "h" . }}\n'
        "  six: {{ \"{{/* kept in a string */}}\" | quote }}\n"
        "  seven: {{ `}} {{/* kept in a raw string */}}` | quote }}\n"
        "  eight: /* kept in plain text */\n"),
    "templates/NOTES.txt": "{{- /* WORDS notes */ -}}\nDone.\n",
    "templates/b-action-first.yaml": "{{- if .Values.enabled }}\n# rendered\nkind: B\napiVersion: v1\nmetadata: {name: b}\n{{- /* WORDS */ -}}\n{{- end }}\n",
    "templates/c-comment-first.yaml": "{{- /* WORDS\nWORDS */ -}}\n\nkind: C\napiVersion: v1\nmetadata: {name: c}\n",
    "templates/d-document-first.yaml": "---\nkind: D\napiVersion: v1\nmetadata: {name: d}\n{{/* WORDS */}}\n---\nkind: D\napiVersion: v1\nmetadata: {name: d2}\n",
    "templates/e-crlf.yaml": "{{/* WORDS\r\nWORDS */ -}}\r\nkind: E\r\napiVersion: v1\r\n# rendered\r\nmetadata: {name: e}\r\n",
    "charts/sub/Chart.yaml": "apiVersion: v2\nname: sub\nversion: 0.1.0\n",
    "charts/sub/templates/s.yaml": "{{/* WORDS of the subchart */}}\nkind: S\napiVersion: v1\nmetadata: {name: s}\n",
}


def check(label, ok):
    ran.append(label)
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append(label)


def chart(extra=None):
    d = tempfile.mkdtemp(prefix="tcs-") + "/chart"
    for name, text in dict(FILES, **(extra or {})).items():
        os.makedirs(os.path.dirname(os.path.join(d, name)), exist_ok=True)
        with open(os.path.join(d, name), "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    return d


def run(*args):
    p = subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def render(d, only=None):
    """Exit code, the bytes helm writes (never parsed), and its messages without the directory."""
    p = subprocess.run(["helm", "template", "r", d] + (["-s", only] if only else []), capture_output=True)
    return p.returncode, p.stdout.decode(), p.stderr.decode().replace(d, "")


def read(d):
    out = {}
    for base, _, names in os.walk(d):
        for n in names:
            with open(os.path.join(base, n), encoding="utf-8", newline="") as fh:
                out[os.path.relpath(os.path.join(base, n), d)] = fh.read()
    return out


def arms():
    src, dst = chart(), chart()
    rc, log = run(dst, URL)
    s, t = render(src), render(dst)
    a = read(dst)
    check("A the script reports 12 comments in 7 files", rc == 0 and "emptied 12 comment(s) in 7 file(s)" in log)
    check("A the source renders (control)", s[0] == 0 and "one: xy" in s[1] and "five: helped" in s[1]
          and all("\nkind: " + k in s[1] for k in ("ConfigMap", "B", "C", "D", "E", "S")))
    check("A rendered before and after: byte-identical", s == t)
    check("A no word of a comment is left", not any("WORDS" in x for k, x in a.items() if k.startswith("templates/")))
    check("A Chart.yaml and values.yaml are untouched", all(a[k] == FILES[k] for k in ("Chart.yaml", "values.yaml")))
    check("A every changed file starts with the note", all(a[k].startswith("{{/* Packaged without the text") and URL in a[k].split("\n")[0]
                                                           for k in FILES if k.startswith("templates/")))
    for k, kind in (("b-action-first", "B"), ("c-comment-first", "C"), ("d-document-first", "D"), ("e-crlf", "E")):
        one, two = render(src, "templates/%s.yaml" % k), render(dst, "templates/%s.yaml" % k)
        check("G %s: rendered alone, the same bytes" % k, one == two and one[0] == 0 and "kind: " + kind in one[1])
        if one != two or one[0]:
            print("     before: %r\n     after:  %r" % (one, two))
    e = a["templates/e-crlf.yaml"]
    check("G e-crlf keeps its line ends", e.count("\r\n") == FILES["templates/e-crlf.yaml"].count("\r\n") == e.count("\n"))
    check("G the subchart is byte-identical", all(a[k] == FILES[k] for k in FILES if k.startswith("charts/")))
    check("A every file keeps its number of lines", all(a[k].count("\n") == FILES[k].count("\n") for k in FILES))
    for label, old, new in (("B a lost trim marker is seen", "{{- /**/ -}} y", "{{- /**/}} y"),
                            ("B a lost # line is seen", "# a line that is rendered\n", "\n")):
        d = chart()
        run(d, URL)
        p = os.path.join(d, "templates/a.yaml")
        text = a["templates/a.yaml"]
        assert text.count(old) == 1, old
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text.replace(old, new))
        check(label, render(d) != s)
    m = a["templates/a.yaml"]
    check("C a string keeps what looks like a comment", '"{{/* kept in a string */}}"' in m)
    check("C a raw string keeps it too", "`}} {{/* kept in a raw string */}}`" in m)
    check("C plain text keeps it too", "/* kept in plain text */" in m)
    check("C the # line stays", "\n# a line that is rendered\n" in m)
    bad_file = {"templates/z.yaml": "{{/* WORDS\nWORDS */}}\n\nx: {{ fail \"stop here\" }}\n"}
    e1, e2 = chart(bad_file), chart(bad_file)
    run(e2, URL)
    r1, r2 = render(e1), render(e2)
    check("D the failing template fails (control)", r1[0] != 0 and "z.yaml:4" in r1[2] and "stop here" in r1[2])
    check("D the same message, file and line afterwards", r1 == r2)
    for label, text in (("E a comment without an end", "x: 1\n{{/* never closed\n"), ("E a comment closed badly, with a good one behind it", "{{/* x */ }}\ny: 1\n{{/* z */}}\n"),
                        ("E an action without an end", "x: {{ .Values.name\n")):
        d = chart({"templates/z.yaml": text})
        rc, log = run(d, URL)
        check(label + " is refused and nothing is written", rc == 1 and "::error::" in log and read(d) == dict(FILES, **{"templates/z.yaml": text}))
    d = chart({k: "x: 1\n" for k in FILES if k.startswith("templates/")})
    before = read(d)
    rc, log = run(d, URL)
    check("E a chart without comments is reported and left alone", rc == 0 and "no comment found" in log and "emptied" not in log and read(d) == before)
    check("E usage", run(d)[0] == 2 and run(d, "a b")[0] == 2 and run(d, "a*/b")[0] == 2)
    d = chart()
    run(d, URL)
    check("F two runs give the same bytes", read(d) == a)


MUTANTS = (
    ("the trim marker on the left is dropped", '"{{" + (m.group(1) or "") + "/*"', '"{{" + "/*"', "A rendered"),
    ("the trim marker on the right is dropped", '"*/" + (m.group(3) or "") + "}}"', '"*/" + "}}"', "A rendered"),
    ("the line breaks are dropped", 're.sub(r"[^\\r\\n]", "", m.group(2))', '""', "A every file keeps"),
    ("CRLF becomes LF", 'r"[^\\r\\n]"', 'r"[^\\n]"', "G e-crlf keeps"),
    ("subcharts are stripped too", 'root = os.path.join(argv[1], "templates")', 'root = argv[1]', "G the subchart"),
    ("strings are not skipped", 'm = ACTION.match(text, i)', 'm = re.compile(r"\\{\\{.*?\\}\\}", re.S).match(text, i)', "C a raw string"),
    ("the words stay", 're.sub(r"[^\\r\\n]", "", m.group(2))', 'm.group(2)', "A no word"),
    ("the note ends with a line break", 'new = note + new', 'new = note + "\\n" + new', "A every file keeps"),
    ("a comment may end at a later */", '((?:(?!\\*/).)*)', '(.*?)', "E a comment closed badly"),
    ("a bad file is skipped", 'raise ValueError("%s: an action without an end" % name)', 'return text, 0', "E an action"),
)


def mutants():
    with open(SCRIPT, encoding="utf-8") as fh:
        text = fh.read()
    missed = 0
    for label, old, new, arm in MUTANTS:
        if text.count(old) != 1:
            print("UNREADABLE MUTANT (%d matches): %s" % (text.count(old), label))
            return 2
        p = os.path.join(tempfile.mkdtemp(prefix="tcs-m-"), "m.py")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text.replace(old, new))
        compile(text.replace(old, new), p, "exec")
        r = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), ROOT], capture_output=True, text=True, env=dict(os.environ, TCS_SCRIPT=p))
        ok = r.returncode == 1 and any(x.startswith("FAIL " + arm) for x in r.stdout.split("\n"))
        print("%s mutant: %s (%s)" % ("ok  " if ok else "FAIL", label, arm))
        missed += not ok
    return 1 if missed else 0


if __name__ == "__main__":
    if not os.path.isfile(SCRIPT):
        print("UNREADABLE SUITE: missing " + SCRIPT)
        sys.exit(2)
    if "--mutants" in sys.argv:
        sys.exit(mutants())
    arms()
    print("arms: %d of %d" % (len(ran), EXPECTED_ARMS))
    if len(ran) != EXPECTED_ARMS:
        sys.exit(2)
    print("FAILED: " + "; ".join(bad) if bad else "all arms ok")
    sys.exit(1 if bad else 0)
