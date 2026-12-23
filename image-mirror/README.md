# Image mirror

Our charts run images that other people publish. This directory holds the list of those images and the rules for
copying them to our own registry, `ghcr.io/krateo-platformops/mirror/`, with the digest unchanged and every
platform included. The aim is that a chart no longer depends on a pull limit, on one cloud provider's registry, or
on a publisher keeping an image online. The cost is that we become the distributor of each image we copy, so each
one needs a licence check first.

**Today nothing is approved, so nothing is copied.**

## The list

`images.yaml` has one entry per image version our charts run: the platform, its optional components, tenant clusters
and the blueprint charts. Its header says what is listed, what is left out and where the values come from. The fields are explained there; the ones that
matter most:

- `source`, `tag`, `digest`: the image as the chart names it, and the digest of its index. Unknown is `null`.
- `copy_from`: another registry that serves the same digest, checked. Preferred over Docker Hub, which limits pulls.
- `target`: where the copy goes. It is always the prefix, the source path and the tag; `validate` checks it.
- `licence`: the project's SPDX id, only where the project states it.
- `contents`: the base system and whether GPL software is inside, from published SBOMs and image history.
  `reviewed: false` until a person qualified in licensing has looked.

## Statuses

| Status | Meaning | Copied? |
|---|---|---|
| `waiting-licence` | Listed, with the facts we have. Nobody has approved the copy. Every entry starts here. | No |
| `approved` | A person has approved the copy. Needs a licence, reviewed contents and a digest. | Yes |
| `exception` | We do not copy it. The chart keeps using the publisher's registry. A reason is required. | No |

## Adding an image

1. Add an entry to `images.yaml` with status `waiting-licence`: source, tag, digest read from the registry (the
   digest of the index, not of one platform), target, the licence if the project states it, `used_by`, `scope`
   and `runs`. Use `null` for what you do not know.
2. Run `python3 -I .github/scripts/image_mirror.py validate` (needs PyYAML). The pull request runs it too.
3. Approval is a later change that sets `status: approved`, fills in `licence`, and sets `contents.reviewed: true`.
   It goes through the usual review of this repository. `validate` refuses `approved` without those.

If an image may not be copied, use `exception` and write the reason.

## How a copy runs

`image-mirror.yaml` runs on a pull request that touches this directory (validate and plan, read-only) and by hand
(`workflow_dispatch`). By hand, `dry_run` is true unless you change it. A dry run validates, plans and reads the
digest at every source of an approved entry, and copies nothing.

A real copy runs only from `main`, only for `approved` entries, and only when the plan is not empty. For each
entry it:

1. reads the digest at the source and stops the whole run, before any write, if one differs from the list;
2. copies the index by digest with `crane`, which keeps the digest and copies every platform and attestation entry;
3. reads the target back: its digest must equal the list and every child manifest must resolve.

The copy job is the only job with `packages: write`.

**The first copy of an image also needs a person.** GitHub creates each new package as private, and there is no API
to change that. An organisation admin makes the package public once per image, in its package settings. Charts
must not use a copy before that is done.

## Not built yet

- The daily check for a newer upstream version and the pull request it would open.
- Scanning each digest for known vulnerabilities.
- Changes to the charts to use the copies by default, and the shared check that requires them.
- Adding the mirror's packages to the visibility audit.
- Images a chart builds at render time from a template value, and defaults compiled into an operator that no chart
  or document names. The list covers the charts of the public repositories scanned on 2026-12-23; it is not refreshed
  automatically.
- Signatures and attestations stored outside the index (cosign tags, OCI referrers) are not copied. Attestation
  entries inside the index are.
- A schedule.

## Tests

`.github/scripts/image_mirror_test.py` runs offline with a fake registry (`test-image-mirror.yaml`).
