#!/usr/bin/env python3
"""values-schema-strip: the script that release-oci.yaml's `values_schema_strip` input runs, and that other repositories vendor.

Arms (each reported by NAME; a failure lists names, never just a count):

  A  same output     The script and the inline statement it replaces (frozen from release-oci 3.7.0 in
                     testdata/inline_3_7_0.py) are run over the same schema, in separate directories, with the same
                     relative path. The files are byte-identical and the printed summary lines are identical, for four
                     key sets and two schemas (the committed fixture, and a generated one with non-ASCII text, a property
                     called `properties`, a compact layout and every JSON scalar). `A drift` proves the frozen copy IS the
                     statement still in release-oci.yaml (retire it, with the frozen copy, when that statement moves).
  B  control         A fixture where the two SHOULD differ does: the inline statement asked for `title` against the
                     script asked for `description`. Without it A passes when both paths are broken the same way.
  C  semantics       C1 a values property NAMED like a stripped key survives, with its `required` entry. C2 instance data
                     under default/const/enum/examples is untouched. C3 a `description` at depth >= 5 is removed. C4 a
                     property called `properties` does not turn its children into names.
  D  unreadable      A malformed file, an empty file and a missing file exit 1 with `::error::` naming the file, print
                     what the inline statement prints, and leave the file byte-for-byte as it was.
  E  usage           The wrong number of arguments exits 2 (the one deliberate difference from the inline statement,
                     which had no defined behaviour there).
  F  action          action.yml exports the script's path, and the file is where the output says.

Run from the repository root:  python3 -I .github/actions/values-schema-strip/values_schema_strip_test.py [ROOT]
VSS_SCRIPT=<path> runs the arms against another copy of the script (the mutation harness below does this).
  --mutants   applies each mutant to a copy of the script, requires it to compile, runs the arms against it, and requires
              the NAMED arms it is meant to break to fail. A mutant that does not compile, or is not caught, fails.
Exit 0 all arms ok, 1 a finding, 2 the instrument is unreadable (arm count mismatch, missing input).
"""
import json, os, re, shutil, subprocess, sys, tempfile, py_compile

ROOT = os.path.abspath(next((a for a in sys.argv[1:] if not a.startswith("--")), "."))
HERE = os.path.join(ROOT, ".github", "actions", "values-schema-strip")
SCRIPT = os.environ.get("VSS_SCRIPT") or os.path.join(HERE, "values_schema_strip.py")
INLINE = os.path.join(HERE, "testdata", "inline_3_7_0.py")
FIXTURE = os.path.join(ROOT, ".github", "scripts", "testdata", "release-oci-values-schema-strip", "chart", "values.schema.json")
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "release-oci.yaml")
EXPECTED_ARMS = 33
bad, ran = [], []

for p in (SCRIPT, INLINE, FIXTURE):
    if not os.path.isfile(p):
        print("UNREADABLE SUITE: missing input %s" % p)
        sys.exit(2)


def check(label, ok):
    ran.append(label)
    print("%s %s" % ("ok  " if ok else "FAIL", label))
    if not ok:
        bad.append(label)


def run(script, cwd, keys, name="values.schema.json"):
    env = {"PATH": os.environ["PATH"], "LC_ALL": "C"}
    p = subprocess.run([sys.executable, "-I", script, name, keys], cwd=cwd, env=env, capture_output=True)
    return p.returncode, p.stdout, p.stderr


def put(dirpath, data):
    os.makedirs(dirpath)
    with open(os.path.join(dirpath, "values.schema.json"), "wb") as f:
        f.write(data)
    return dirpath


def read(dirpath):
    with open(os.path.join(dirpath, "values.schema.json"), "rb") as f:
        return f.read()


NASTY = ('{"$schema":"http://json-schema.org/draft-07/schema#","zeta":1,"title":"café 中文 \U0001f600",'
         '"description":"root","required":["description","properties"],"properties":{'
         '"properties":{"description":"a PROPERTY named properties","title":"t","type":"object",'
         '"properties":{"inner":{"description":"depth 4","type":"string"}}},'
         '"description":{"description":"a PROPERTY named description","type":"string"},'
         '"flag":{"type":"boolean","default":{"description":"instance","nested":[{"title":"x"}]},"const":null,'
         '"enum":[{"description":"e"},1,2.5,true,null,"é"],"examples":[{"title":"ex"}]}},'
         '"patternProperties":{"^x-":{"description":"pattern","type":"string"}},'
         '"definitions":{"d":{"description":"def","type":"string"}},'
         '"dependentSchemas":{"a":{"description":"dep","properties":{"b":{"description":"depb"}}}},'
         '"$defs":{"description":{"description":"a DEF named description","type":"null"}},'
         '"items":[{"description":"in a list","oneOf":[{"title":"o1"},{"description":"o2"}]}],'
         '"empty":{},"emptyl":[],"n":1e3,"s":"a\\nb\\\\ \\u0007"}')

work = tempfile.mkdtemp(prefix="vss-test-")
SCHEMAS = {"fixture": open(FIXTURE, "rb").read(), "nasty": NASTY.encode("utf-8")}
KEYSETS = ["description", " title , description ", "description,$ref,type", "nonexistent"]

# ---- A ---------------------------------------------------------------------------------------------------------
n = 0
for sname, data in SCHEMAS.items():
    for keys in KEYSETS:
        n += 1
        a = put(os.path.join(work, "a-s%d" % n), data)
        b = put(os.path.join(work, "a-i%d" % n), data)
        rs, os_, es = run(SCRIPT, a, keys)
        ri, oi, ei = run(INLINE, b, keys)
        check("A same output: %s schema, keys %r: the files are byte-identical" % (sname, keys), read(a) == read(b) and rs == ri == 0)
        check("A same output: %s schema, keys %r: the summary line is identical (%r)" % (sname, keys, oi.decode().strip()[:60]),
              os_ == oi and es == ei and oi.startswith(b"values_schema_strip: values.schema.json removed "))
wf = open(WORKFLOW, encoding="utf-8").read() if os.path.isfile(WORKFLOW) else ""
body = open(INLINE, encoding="utf-8").read().strip("\n")
ind = "\n".join(l[10:] if l.startswith(" " * 10) else l for l in wf.split("\n"))
check("A drift: the frozen inline copy is the statement still in release-oci.yaml", body in ind)

# ---- B ---------------------------------------------------------------------------------------------------------
a = put(os.path.join(work, "b-s"), SCHEMAS["fixture"])
b = put(os.path.join(work, "b-i"), SCHEMAS["fixture"])
run(SCRIPT, a, "description")
run(INLINE, b, "title")
check("B control: the inline statement asked for `title` and the script for `description` DIFFER", read(a) != read(b))

# ---- C ---------------------------------------------------------------------------------------------------------
def walk_kw(node, key, is_names=False, out=None):
    out = [] if out is None else out
    if isinstance(node, list):
        for x in node:
            walk_kw(x, key, False, out)
    elif isinstance(node, dict):
        for k, v in node.items():
            if not is_names and k == key:
                out.append(v)
            if not is_names and k in ("default", "const", "enum", "examples"):
                continue
            walk_kw(v, key, (not is_names) and k in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"), out)
    return out


c = put(os.path.join(work, "c"), SCHEMAS["fixture"])
run(SCRIPT, c, "description")
out = json.loads(read(c))
check("C1 names survive: a property NAMED description is kept, and `required` still names it",
      out["properties"].get("description") == {"type": "string"} and "description" in out["required"])
check("C2 instance data untouched: a description under `default` is kept",
      out["properties"]["nested"]["properties"]["choice"]["default"] == {"description": "instance data, not a schema keyword"})
src = json.loads(SCHEMAS["fixture"])
check("C3 depth: no schema `description` remains, and the fixture had one at depth 7 (control: the counter finds it in the source)",
      walk_kw(out, "description") == [] and len(walk_kw(src, "description")) >= 8
      and "description" in src["properties"]["nested"]["properties"]["deep"]["items"]["properties"]["leaf"])
d = put(os.path.join(work, "c2"), SCHEMAS["nasty"])
run(SCRIPT, d, "description,title")
o2 = json.loads(read(d))
check("C4 a property called `properties` does not turn its children into names",
      "description" not in o2["properties"]["properties"] and "title" not in o2["properties"]["properties"]
      and "inner" in o2["properties"]["properties"]["properties"]
      and "description" not in o2["properties"]["properties"]["properties"]["inner"])
check("C2 instance data untouched: default, const, enum and examples of the generated schema are intact",
      o2["properties"]["flag"]["default"] == {"description": "instance", "nested": [{"title": "x"}]}
      and o2["properties"]["flag"]["enum"][0] == {"description": "e"} and o2["properties"]["flag"]["examples"] == [{"title": "ex"}])
check("C1 names survive: a $defs entry and a property named description are kept",
      "description" in o2["$defs"] and "description" in o2["properties"])

# ---- D ---------------------------------------------------------------------------------------------------------
for label, data in (("malformed JSON", b'{"description": '), ("empty file", b""), ("not UTF-8", b'{"a": "\xff\xfe"}')):
    a = put(os.path.join(work, "d-s-" + label[:3]), data)
    b = put(os.path.join(work, "d-i-" + label[:3]), data)
    rs, os_, es = run(SCRIPT, a, "description")
    ri, oi, ei = run(INLINE, b, "description")
    check("D unreadable: %s -> exit 1, `::error::` naming values.schema.json, nothing written" % label,
          rs == 1 and os_.startswith(b"::error::values_schema_strip: cannot read values.schema.json as JSON: ")
          and os_.endswith(b"Nothing is packaged or pushed.\n") and read(a) == data)
    check("D unreadable: %s -> same exit code and text as the inline statement" % label, (rs, os_) == (ri, oi) == (1, oi))
m = os.path.join(work, "d-missing")
os.makedirs(m)
rs, os_, es = run(SCRIPT, m, "description")
check("D unreadable: a missing file -> exit 1, `::error::` naming the file, and no file is created",
      rs == 1 and b"::error::values_schema_strip: cannot read values.schema.json as JSON" in os_ and os.listdir(m) == [])

# ---- E, F --------------------------------------------------------------------------------------------------------
rc = [subprocess.run([sys.executable, "-I", SCRIPT] + a, capture_output=True).returncode for a in ([], ["x"], ["x", "y", "z"])]
check("E usage: 0, 1 and 3 arguments exit 2", rc == [2, 2, 2])
act = open(os.path.join(HERE, "action.yml"), encoding="utf-8").read()
check("F action: action.yml exports `path` from GITHUB_ACTION_PATH to values_schema_strip.py, and that file exists",
      'echo "path=${here}/values_schema_strip.py" >> "$GITHUB_OUTPUT"' in act and "GITHUB_ACTION_PATH" in act
      and os.path.isfile(os.path.join(HERE, "values_schema_strip.py")))

shutil.rmtree(work, ignore_errors=True)

# ---- mutation harness --------------------------------------------------------------------------------------------
MUTANTS = [
    ("names-removed", "        if not is_names and k in keys:", "        if k in keys:", "C1 names survive"),
    ("data-walked", "(not is_names and k in DATA)", "(False)", "C2 instance data"),
    ("lists-not-walked", "        return [strip(x, keys, counter) for x in node]", "        return node", "C3 depth"),
    ("names-leak", "not is_names and k in NAMES)", "k in NAMES)", "C4 a property called"),
    ("exit-0-on-error", "Nothing is packaged or pushed.\" % (path, e))\n        return 1", "Nothing is packaged or pushed.\" % (path, e))\n        return 0", "D unreadable"),
    ("error-omits-file", "cannot read %s as JSON: %s. Nothing is packaged or pushed.\" % (path, e)", "cannot read the file as JSON: %s. Nothing is packaged or pushed.\" % (e,)", "D unreadable"),
    ("ascii-escapes", "text = json.dumps(new, indent=2, ensure_ascii=False)", "text = json.dumps(new, indent=2, ensure_ascii=True)", "A same output"),
    ("count-not-bumped", "            counter[0] += 1\n", "            pass\n", "A same output"),
    ("sorted-keys", "text = json.dumps(new, indent=2, ensure_ascii=False)", "text = json.dumps(new, indent=2, ensure_ascii=False, sort_keys=True)", "A same output"),
]
if "--mutants" in sys.argv:
    src = open(os.path.join(HERE, "values_schema_strip.py"), encoding="utf-8").read()
    tmp = tempfile.mkdtemp(prefix="vss-mut-")
    fail = 0
    for name, old, new, arms in MUTANTS:
        if src.count(old) != 1:
            print("FAIL mutant %s: its target text occurs %d times, not 1" % (name, src.count(old)))
            fail += 1
            continue
        p = os.path.join(tmp, name + ".py")
        open(p, "w", encoding="utf-8").write(src.replace(old, new))
        try:
            py_compile.compile(p, doraise=True, cfile=os.path.join(tmp, name + ".pyc"))
        except py_compile.PyCompileError as e:
            print("FAIL mutant %s does not compile, so it proves nothing: %s" % (name, e))
            fail += 1
            continue
        r = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), ROOT], env=dict(os.environ, VSS_SCRIPT=p), capture_output=True, text=True)
        failed = [l[5:] for l in r.stdout.splitlines() if l.startswith("FAIL ")]
        hit = [f for f in failed if f.startswith(arms)]
        print("%s mutant %-18s compiles; rc=%d; %d arms fail; expected family %r: %s" % ("ok  " if hit and r.returncode == 1 else "FAIL", name, r.returncode, len(failed), arms, "caught" if hit else "NOT CAUGHT"))
        for f in failed:
            print("       failed: " + f)
        if not (hit and r.returncode == 1):
            fail += 1
    shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(1 if fail else 0)

print("arms: %d of %d" % (len(ran), EXPECTED_ARMS))
if len(ran) != EXPECTED_ARMS:
    print("UNREADABLE SUITE: it ran %d arms but declares %d. An arm was skipped or added; change EXPECTED_ARMS on purpose." % (len(ran), EXPECTED_ARMS))
    sys.exit(2)
if bad:
    print("FAILED arms:\n  " + "\n  ".join(bad))
    sys.exit(1)
print("all arms passed")
