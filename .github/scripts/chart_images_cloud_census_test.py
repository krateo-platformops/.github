#!/usr/bin/env python3
"""chart-images.yaml: the cloud census (#229), run as written.

    python3 -I .github/scripts/chart_images_cloud_census_test.py [repo-root]     (needs bash, awk and yq on PATH)

The block between `# BEGIN cloud census` and `# END cloud census` of the step "Verify chart-referenced images exist" is
lifted out and run over renders written HERE, under the step's own `set -euo pipefail`. Arms:

  must find   a render naming one cloud in every class is reported, one warning per class (the must-fail control:
              a census that reports nothing for it is broken, not clean);
  silent      a neutral render, the same lines in YAML comments only, neutral registries (ghcr.io, quay.io,
              registry.k8s.io, mirror.gcr.io) and region-shaped substrings inside other words print NOTHING, which is
              what keeps every existing caller's log unchanged;
  allow-list  an entry with a reason turns a warning into a notice naming the entry; `*` matches any chart or class;
              an entry with no reason is not honoured; an entry naming this chart that matches nothing is reported;
  never fails the block exits 0 for an unreadable render, an unreadable allow-list and a missing yq, and a mutant
              whose subshell fails shows that `|| true` is what keeps the job alive;
  summary     a finding is written to the step summary, and nothing is when there is none.
"""
import os
import re
import subprocess
import sys
import tempfile

import yaml

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
WF = os.path.join(ROOT, ".github", "workflows", "chart-images.yaml")
STEP = "Verify chart-referenced images exist"
EXPECTED_ARMS = 22
ran, bad = 0, []


def check(label, cond, detail=""):
    global ran
    ran += 1
    print(("ok   " if cond else "FAIL ") + label + ("" if cond else "\n    " + detail.replace("\n", "\n    ")))
    if not cond:
        bad.append(label)


steps = yaml.safe_load(open(WF))["jobs"]["chart-images"]["steps"]
texts = [s["run"] for s in steps if s.get("name") == STEP]
m = re.search(r"# BEGIN cloud census.*?# END cloud census", texts[0] if len(texts) == 1 else "", re.S)
if not m:
    print("VOID: no `# BEGIN cloud census` block in the step %r" % STEP)
    sys.exit(2)
BLOCK = m.group(0)
tmp = tempfile.mkdtemp()
N = [0]


def census(render, allow=None, chart_name="fixture", block=None, path=None, render_path=None):
    N[0] += 1
    work = os.path.join(tmp, "w%d" % N[0])
    os.makedirs(os.path.join(work, "c"))
    open(os.path.join(work, "c", "Chart.yaml"), "w").write("apiVersion: v2\nname: %s\nversion: 1.0.0\n" % chart_name)
    rendered = render_path or os.path.join(work, "c.rendered.yaml")
    if render is not None:
        open(rendered, "w").write(render)
    allow_path = os.path.join(work, "allow.txt")
    if allow is not None:
        open(allow_path, "w").write(allow)
    summ = os.path.join(work, "summary.md")
    open(summ, "w").close()
    script = os.path.join(work, "run.sh")
    open(script, "w").write('set -euo pipefail\nwork="%s"; name=c; rendered="%s"\n%s\necho "AFTER-BLOCK"\n'
                            % (work, rendered, block or BLOCK))
    env = dict(os.environ, GITHUB_STEP_SUMMARY=summ, CLOUD_CENSUS_ALLOW=allow_path)
    if path is not None:
        env["PATH"] = path
    p = subprocess.run(["bash", script], env=env, capture_output=True, text=True)
    out = p.stdout + p.stderr
    return p.returncode, out.replace("AFTER-BLOCK\n", ""), "AFTER-BLOCK" in out, open(summ).read()


PROVIDER = """apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata:
  name: fast
provisioner: ebs.csi.aws.com
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: data
spec:
  storageClassName: gp3
---
apiVersion: v1
kind: Service
metadata:
  name: lb
  annotations:
    service.beta.kubernetes.io/aws-load-balancer-type: nlb
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: cfg
data:
  region: eu-west-1
  endpoint: https://bedrock-runtime.eu-west-1.amazonaws.com
  metadata: http://169.254.169.254/latest/meta-data/
  image: 123456789012.dkr.ecr.eu-west-1.amazonaws.com/team/app:1.0.0
"""
CLASSES = ("storage", "registry", "region", "loadbalancer", "endpoint", "credentials")

rc, out, after, summ = census(PROVIDER)
warn = [l for l in out.splitlines() if l.startswith("::warning::fixture: cloud census")]
check("MUST FIND: a render naming one cloud is reported in every class",
      rc == 0 and after and all(any(" names %s '" % c in l for l in warn) for c in CLASSES), out)
check("must find: the storage class name and the CSI provisioner are both reported",
      "names storage 'ebs.csi.aws.com'" in out and "storageClassName: gp3" in out, out)
check("must find: each finding names its rendered line", re.search(r"names region 'eu-west-1' \(rendered line \d+", out) is not None, out)
check("must find: every finding is in the step summary", all(("names %s" % c) in summ for c in CLASSES), summ)

NEUTRAL = ("apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: app\nspec:\n  template:\n    spec:\n      containers:\n"
           "      - image: ghcr.io/example/app:1.0.0\n      - image: quay.io/org/tool:2.0\n"
           "      - image: registry.k8s.io/pause:3.10\n      - image: mirror.gcr.io/library/busybox:1.36\n")
rc, out, after, summ = census(NEUTRAL)
check("silent: a neutral render prints nothing and writes no summary", rc == 0 and after and out == "" and summ == "", out)
commented = "\n".join("# " + l for l in PROVIDER.splitlines()) + "\n" + NEUTRAL
rc, out, after, _ = census(commented)
check("silent: the same cloud names in YAML comments only are not defaults", rc == 0 and out == "", out)
rc, out, _, _ = census("kind: ConfigMap\ndata:\n  bucket: my-eu-west-1-logs\n  name: prefix-us-east-1x\n  v: europe-west1a2\n")
check("silent: region-shaped text inside another word is not a region", out == "", out)
rc, out, _, _ = census("kind: ConfigMap\ndata:\n  zone: europe-west1-b\n")
check("must find: a Google Cloud zone is a region finding", "names region 'europe-west1-b'" in out, out)
rc, out, _, _ = census("kind: Deployment\nspec:\n  image: europe-docker.pkg.dev/proj/repo/app:1\n  b: gcr.io/proj/app:1\n")
check("must find: Artifact Registry and gcr.io are registry findings", out.count("names registry") == 2, out)

# allow-list
rc, out, _, summ = census(PROVIDER, allow="# comment\n\nfixture storage this chart manages EBS volumes by design\n")
check("allow-list: an entry with a reason turns that class into a notice naming the entry",
      rc == 0 and re.search(r"::notice::fixture: cloud census \(report-only\): storage 'ebs\.csi\.aws\.com' is allowed by .*:3 \(this chart manages EBS volumes by design\)", out) is not None
      and "names storage" not in out and "names region" in out, out)
check("allow-list: an allowed finding is not in the step summary", "names storage" not in summ and "names region" in summ, summ)
rc, out, _, _ = census(PROVIDER, allow="* * a single-cloud test chart\n")
check("allow-list: `* *` allows everything, with its reason", "::warning::" not in out and out.count("is allowed by") >= 6, out)
rc, out, _, _ = census(PROVIDER, allow="fixture storage\n")
check("allow-list: an entry with no reason is not honoured, and says so",
      "names storage 'ebs.csi.aws.com'" in out and re.search(r"::warning::fixture: .*:1 has no reason, so it is not honoured", out) is not None, out)
rc, out, _, _ = census(PROVIDER, allow="otherchart storage some reason\n")
check("allow-list: an entry for another chart does not apply", "names storage" in out and "is allowed" not in out, out)
rc, out, _, _ = census(NEUTRAL, allow="fixture region we used to run in one region\n")
check("allow-list: an entry naming this chart that matches nothing is reported as unused",
      re.search(r"::notice::fixture: .*:1 allows something this render does not name", out) is not None, out)

# never fails
rc, out, after, _ = census(None, render_path=os.path.join(tmp, "does-not-exist.yaml"))
check("never fails: an unreadable render exits 0, reaches the next line, and warns", rc == 0 and after and "could not read the render" in out, out)
rc, out, after, _ = census(PROVIDER, allow=None)
check("never fails: no allow-list file at all is normal", rc == 0 and after and "names storage" in out, out)
bindir = os.path.join(tmp, "bin")
os.makedirs(bindir, exist_ok=True)
for tool in ("awk", "bash", "cat", "grep", "sed", "mkdir"):
    src = subprocess.run(["bash", "-c", "command -v " + tool], capture_output=True, text=True).stdout.strip()
    if src and not os.path.exists(os.path.join(bindir, tool)):
        os.symlink(src, os.path.join(bindir, tool))
rc, out, after, _ = census(PROVIDER, path=bindir)
check("never fails: with no yq on PATH the census still runs (chart named by its directory) and exits 0",
      rc == 0 and after and "::warning::c: cloud census" in out, out)
mut = BLOCK.replace("                exit 0\n              ) || true", "                exit 3\n              ) || true")
check("VOID guard: the end-of-block mutation applied", mut != BLOCK, "")
rc, _, after, _ = census(PROVIDER, block=mut)
check("never fails: a subshell that fails is absorbed by `|| true`", rc == 0 and after, "rc=%s" % rc)
rc, _, after, _ = census(PROVIDER, block=mut.replace("              ) || true", "              )"))
check("MUTATION, `|| true` removed: the same failure then kills the step (so the guard is load-bearing)", rc == 3 and not after, "rc=%s" % rc)
check("the block sits in the step exactly once", texts[0].count("# BEGIN cloud census") == 1, "")

print("arms: %d of %d" % (ran, EXPECTED_ARMS))
if ran != EXPECTED_ARMS:
    print("UNREADABLE SUITE: it ran %d arms but declares %d." % (ran, EXPECTED_ARMS))
    sys.exit(2)
sys.exit(1 if bad else 0)
