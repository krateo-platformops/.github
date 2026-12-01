# Visibility decisions

Repositories whose visibility is a **standing decision** rather than a step in the migration to public.

**These are NOT `allowlist.json` entries, and adding them there would be a defect.** The allowlist
downgrades a **mismatch** between a repository's visibility and its packages'. A private repository
whose packages are private — or which has no packages — has **no mismatch**, so an entry would suppress
nothing it needs to and would stand as pre-authorisation for a **private repo serving a PUBLIC
package**: the LEAK case the audit exists to catch. An entry was added for `krateo-acmp` on 2026-12-01
and removed the same day for exactly this reason; measured, it had **0 packages**.

So: record the decision here, leave the allowlist to mismatches, and **if one of these repositories ever
publishes a public package, let the audit flag it.** That is a real finding, and agreeing to it a month
in advance is how a guard stops guarding.

| repository | visibility | decided |
|---|---|---|
| `krateo-blueprints/krateo-acmp` | permanently private | Diego, 2026-12-01 |
| `krateo-platformops/marketing` | permanently private | Diego, 2026-12-01 |

## `krateo-platformops/marketing`

Reason as recorded by `acmp`, who scanned it, verbatim:

> Internal marketing drafting workspace: flyer sources with real customer references, a planned-release
> date and unverified competitor material, plus an open branch with competitor prices and private
> product structure. The sensitive content is current, not historical, so a recut would not help;
> finished flyers are distributed as PDFs outside GitHub. Decided by Diego 2026-12-01.

**Why a recut was not the answer:** the sensitive content is on a **live branch**, not buried in history.
Rewriting history changes nothing about a file that is still checked out.

Measured 2026-12-01: `marketing` has **no container packages at all**, so it is compliant under the rule
the audit enforces and the audit will never flag it today.

## `krateo-blueprints/krateo-acmp`

The one named permanent exception to the migration target in `krateo-blueprints`: its history carries the
acmp requirements traced as an epic. Measured 2026-12-01: **0 packages linked to it.**
