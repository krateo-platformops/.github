# Retraction coverage for private publishers: a proposal

**This is a proposal awaiting a decision, not a plan of record.** Nothing here is approved, nothing
has been built, and no workflow has been changed. The decision it asks for is whether
`release-oci.yaml` should grow a step, because `release-oci.yaml` is called by roughly ninety
repositories and a change to it reaches all of them at once. That reach is the whole cost of this
proposal, and it is the reason it needs a decision first instead of a pull request that simply does it.

**This is a live correctness gap, not a blocked deadline.** The gate described below is green: 591
successful runs and no failures on `main`, as reported to us. Nothing is failing and nothing is due.
The gap is that a green run covers fewer pins than it appears to.

**Every line number here is read at a pinned ref, and the ref is named where it is used.** There are
two. Citations into `krateo-platformops/installer` are read at
`8ae2367d3af456389bd06444d901f9e4dcbd3658`, the head of its `main` on 2026-12-05 (the repository's
latest tag, `0.3.753`, is not on that commit, so the commit is the pin and no tag is claimed).
Citations into this repository's `release-oci.yaml` are read at
`b963a32a7dc993fb2b342f4b5caed765e6ec2fea`, which is tag `3.8.0`. Nothing below cites `main`: a number
into a branch is followed a week later into a file where something else lives, with no way to tell it
was once right. When either file changes, these numbers stay true of the ref named here and the text is
re-read against the new one.

Two further kinds of read appear, each dated where it is used. Byte counts and `use:` values of the
publishers' lists are not line citations and are not pinned to a ref; they are dated reads of
`krateo-agentiko/<repo>` at its `main` on that day, and they move (section 1.1). Citations to the
installer's `release-oci.yaml` are read at the same installer ref as above.

## 1. The problem

`krateo-platformops/installer` pins about 96 chart versions. A gate,
`.github/workflows/check-retracted-versions.yaml`, refuses to pin any version that its publisher has
retracted. A publisher declares retractions in a `retracted-versions.yaml` in its own repository, and
`installer/.github/retraction-sources.yaml` says which publishers the gate reads and which charts each
may speak for.

The gate reads those lists over the GitHub raw and contents API with `secrets.GITHUB_TOKEN`
(`check-retracted-versions.yaml:73-75` at the installer ref). That token is scoped to the installer
repository and cannot read another repository's private contents. The gate **fails closed** on any
read failure for a declared publisher, and does so deliberately: the header of the sources file says a
listed repo whose list is a 404 "FAILS CLOSED and blocks every PR here, by design: a tolerated 404
reads exactly like every pin being clean, which is the one thing a guard must never report by
accident" (`retraction-sources.yaml:17-19`).

The consequence is that a publisher in a private organisation cannot be declared at all. Declaring it
would block every pull request in the installer, and not declaring it leaves its pins unchecked. 49 of
96 pins report NOT CHECKED. All 31 repositories in `krateo-agentiko` are private; that is the nova
session's measurement of 2026-12-05 and we cite it as theirs.

### 1.1 What the gap has already cost

Two reads of the same files, four days apart, by different sessions. Neither is timeless, and the
difference between them is part of the argument.

**The installer session, 2026-12-01** (recorded in the sources file, `retraction-sources.yaml:354-368`
at the installer ref; we did not re-measure it):

- `krateo-agentiko/kagent`: a list of 3014 bytes with real entries. 0.1.25 and 0.1.26 retracted, with
  `use: 0.1.24`. The publisher's reason was a private Go agent image with no pull secret declared for
  the agent Deployments the kagent controller generates; on cluster krateo-057 on 2026-11-29 all 11
  agent Deployments sat in `ImagePullBackOff` for hours. 0.1.27 fixed it.
- `krateo-agentiko/authn-agent`: a list of 1299 bytes, `retracted: []`.
- The installer pinned kagent 0.1.27 on 2026-12-01 (their PR #1289) **without CI confirmation**,
  because CI had no way to see the retraction.

**The nova session, 2026-12-05**, re-reading the same files from `krateo-agentiko/<repo>` `main` with
its own credentials (a negative control, a path that does not exist, correctly returned 404):

- `krateo-agentiko/kagent`: 3668 bytes, `use: 0.1.27`, with both 0.1.25 and 0.1.26 retracted. The list
  changed in four days and the remediation moved from 0.1.24 to 0.1.27. The entry's own `reason` now
  records that 0.1.27 was observed working after installer 0.3.741 rolled.
- `krateo-agentiko/authn-agent`: 1298 bytes, `retracted: []`. One byte off the 12-01 figure; these
  numbers move and neither should be quoted as if fixed.

Put together, that is a stronger illustration than either read alone. The installer pinned 0.1.27 on
the publisher's word, and the publisher has **since** recorded 0.1.27 as the verified remediation after a
real roll. The list is actively maintained, it was right, and **the gate still cannot see any of it.**
The pin happened to be correct; had it been wrong, the gate could not have said so.

The method of that probe is also theirs and worth keeping: use a personal token, where `gh api` on the
list returns exit 0 and the raw URL returns 404, so that the list is shown to exist and to be private
in the same measurement, rather than reading one 404 as "no list".

## 2. The finding: this is a protocol mismatch, not a visibility problem

The gate already holds a credential that reaches the private organisation, and it spends it on a
different question.

- `check-retracted-versions.yaml` requires `secrets.PACKAGES_TOKEN` and runs
  `helm registry login ghcr.io` with it (`:71` at the installer ref). Its own comment says why: the
  forward arm pulls each chart to read its publisher, and `krateo-agentiko`, `krateo-blueprints` and
  `krateo-platformops/krateo-saas` answer 401 to an unauthenticated runner (`:54-56`).
- It then passes **only** `GITHUB_TOKEN` to the script that reads the lists (`:73-75`).
- `check-chart-requires-floors.yaml` does the same login (`:96`) and then probes
  `oci://ghcr.io/krateo-agentiko/charts/repo-mcp-server 0.1.6`, a private chart, as a positive control
  (`:117`). That probe succeeds, which is a measurement that this credential reaches the private
  organisation's registry.

So the gate holds a registry credential demonstrably able to read `krateo-agentiko`, and reads the
lists with a different, insufficient one. **That is a mismatch of protocols inside credentials that
already exist. It is not a visibility problem, and fixing it grants no privilege to anything.** The
lists are private because their repositories are private, and the repositories are private by decision;
nothing here proposes changing either. What is proposed is to put the list where the credential the gate
already uses can read it.

## 3. The premise to reject

The obvious ways out all rest on one sentence: *the retraction list must be readable even when the
chart is not.* That sentence is false, and believing it is what forces a choice between a public-list
exception (publish a private publisher's list in the open) and a broader credential (let the gate read
private repository contents).

The audience for a retraction notice is **exactly the set of people who can pin the chart**, and to pin
a chart you must be able to pull it. So the notice's readability requirement is identical to the
chart's, never broader. Co-locating the two makes fail-closed correct rather than hostile: if the gate
cannot read the list it cannot pull the chart, so it could not have pinned it. The gate stops being the
thing that blocks on a private publisher and becomes the thing that reports a real inconsistency.

## 4. The proposal

Three parts, with an owner for each.

### 4.1 A per-entry `mechanism` field in `retraction-sources.yaml`

Each entry declares `mechanism: registry` or `mechanism: repo`, and an entry that says nothing is
`repo`, which is what every entry is today. Nothing moves until its own entry says so.

This is the installer session's design, and it is better than the alternative we first had in mind,
which was to put the adoption state in the gate's error handling (try the registry, fall back to the
repo). It is better because adoption state is **data about a publisher**, and belongs in the file that
already holds the data about publishers, where a reviewer sees it change in a diff. A fallback in the
error path would be the gate learning to tolerate a 404, which section 6 explains it must never do.

*Owner: the installer session, for the gate's read path and for `retraction-sources.yaml`.*

### 4.2 `release-oci` publishes the list as an OCI artifact

On every release, `release-oci` publishes the publisher's `retracted-versions.yaml` as an OCI artifact
at a well-known path in the publisher's own registry namespace, from the job that already holds the
registry credential. **Decided:** the push is not inline in `release-oci`. It is a separate reusable
workflow (4.3) that `release-oci` calls.

At `3.8.0` the job logs in with the run's `GITHUB_TOKEN` and the workflow holds `packages: write`
(`release-oci.yaml:548` and `:904-905` at the `release-oci` ref). The one secret the workflow declares,
`charts_publish_token`, is `required: false` and described as "Checked for presence and shape only,
never used here" (`:542-544`). In the installer's own `release-oci.yaml`, the only occurrence of
`charts_publish_token` is a comment on line 38; there is no `secrets:` block and the caller does not pass
it (installer ref). So **for a publisher like the installer, nothing on this path holds a cross-namespace
write credential at all.** The write side is structurally scoped to the publisher's own namespace; it is
not merely that the step "needs no new secret". That pre-empts the obvious objection to adding a push
step across about ninety repositories, that it widens what some token can reach. The installer session
made this narrowing; we credit it to them.

Read from the files, not measured: whether a non-chart artifact pushed under a package name in that
namespace is accepted and linked to the calling repository. The first rehearsal must prove it, and
section 7 makes it a precondition.

*Owner: the nova session, who own this repository.*

### 4.3 A dispatchable publisher-side push

The lists already exist: kagent's was 3668 bytes on 2026-12-05 (section 1.1). If the artifact were only published as part of a
chart release, coverage would wait for the publisher's next release, kagent 0.1.28, and the gap above
would stay open until then. So the same push is also available on demand, so that an existing list is
backfilled immediately. **Decided:** the push is a small reusable workflow in this repository that a publisher calls on
`workflow_dispatch` and that `release-oci` itself calls, so that there is one push implementation and
not two, and it is not an inline job of `release-oci`. The repository owner decided this, and the
installer session argued the same independently, for a consumer-side reason: **an inline push cannot be
adopted incrementally.** Every caller gets it the moment it bumps its `release-oci` pin for an unrelated
reason, which is how their tag 0.3.752 published nothing. As a separately pinned workflow, a publisher
adopts deliberately, and the `mechanism: registry` flip stays paired with a decision someone made
rather than an incidental ref bump.

*Owner: the nova session.*

## 5. Two requirements the design must meet

**The list cannot live inside the chart.** A retraction speaks about versions that are already
published, and a published chart version is immutable. A list inside 0.1.26 cannot be updated to say
0.1.26 is bad. So the list must stay mutable after the versions it describes exist, which makes it a
separate artifact on a moving tag, pushed with `oras`. A tag that moves is the property wanted here,
and it is the opposite of what a chart wants.

**The list's authority must not weaken.** The `charts:` bounding field stays exactly as it is. It stops
a publisher speaking for a chart it does not own, which is independent of where the list is stored, and
its header states the principle: "An entry's value IS its authority" (`retraction-sources.yaml:8-9`).
A list in the publisher's own registry namespace is writable only by that publisher, which is a firmer
claim to authority than write access to a repository, where any contributor with merge rights can
change a file. The proposal strengthens the premise and leaves the bound alone.

## 6. The adoption hazard

This one is the installer session's, and it is the reason section 4.1 is shaped as it is.

If the gate reads a registry path and the artifact does not exist yet, the 404 fails closed, and then
**every declared publisher that has not migrated blocks every pull request in the installer
repository.** This has already happened once: a retired `services-page` chart blocked all of their
pull requests. With about ninety repositories calling `release-oci`, adoption will not be
simultaneous, and a change that waits for it to be simultaneous never ships.

That is why `mechanism` is in the data and not in the gate's error handling. "Tolerate a 404" is the one
behaviour this gate must never learn, because a tolerated 404 is indistinguishable from "every pin is
clean". With the field, a publisher that has not migrated is still read from its repository exactly as
today, and a publisher that has migrated is read from the registry with the full fail-closed behaviour.
The gate never has a branch whose job is to forgive a missing list.

## 7. Merge order, as a requirement

**The artifact must exist for a publisher before that publisher's entry flips to `registry`, per
publisher, measured one at a time.** The installer repository must never read a path nothing writes.

For each publisher, in order:

1. The push has run for that publisher, by dispatch (4.3) or by a release (4.2).
2. The artifact is read back with the credential the gate uses, at the path the gate will read, and its
   bytes are compared to the publisher's `retracted-versions.yaml`. A must-404 control at a path nothing
   writes is read in the same run, so that "read back" cannot be a reader that returns something for
   every path.
3. Only then does the installer's entry change to `mechanism: registry`, in its own pull request.

**The first rehearsal is on `krateo-agentiko/authn-agent`. Decided.** Its list is `retracted: []`, so
getting it wrong costs nothing, and kagent, the entry that matters, goes second with the mechanism
already proven.

**A rehearsal has two arms, and they must fail differently.** The pass condition is both of:

1. the push exits 0; and
2. an independent read of the artifact, by a token scoped as a consumer's `PACKAGES_TOKEN` is, returns
   the bytes of the publisher's list.

This is the installer session's requirement. A push that succeeds followed by a read that answers 401
is the exact failure that would reach their gate, and the push side cannot see it. **A rehearsal with
only the push arm is not evidence.** It must also include the must-404 control of step 2 above.

## 8. What this does not change, and what is not decided

- The gate stays fail-closed. No part of this adds a tolerated failure.
- No credential is widened and no repository changes visibility. `krateo-agentiko` stays private.
- Publishers that are readable today keep `mechanism: repo` and are untouched unless they choose to move.
- Decided, recorded in 4.3 and section 7: the push is a separate reusable workflow that `release-oci`
  calls, and the first rehearsal is `authn-agent`.
- Not decided: the artifact's path and media type; and whether the registry mechanism should eventually
  replace the repository one or sit beside it. The whole document remains a proposal until the owner
  decides it.

## 9. Division of labour

- `release-oci` and the publisher half (4.2, 4.3): the nova session, owner of this repository.
- The gate's read path and `retraction-sources.yaml` (4.1): the installer session.

Contributions of the installer session that this document relies on and does not claim: the
`mechanism` field design, the adoption hazard, the kagent and authn-agent measurements, and the
2026-12-01 probe method.

## Re-reading this file

The facts above were read once. The ones that move are the installer's two workflows and the sources
file, and `release-oci.yaml`'s login and permissions. When any is re-read at a newer ref, update the two
refs named in the preamble and the numbers that cite them in the same change, so that a citation that no
longer says what this file claims is something a person can find.
