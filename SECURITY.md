# Security Policy

This policy applies to every repository in this organisation unless a repository publishes its
own `SECURITY.md`, which takes precedence.

## Reporting a vulnerability

**Please do not open a public issue or pull request for a suspected vulnerability.**

Report it privately, in either of two ways:

- on the affected repository, **Security → Advisories → Report a vulnerability** (GitHub private
  vulnerability reporting), or
- by e-mail to **security@krateo.io**.

You can write in English or Italian.

### What to include

- What is affected: the repository or product, the version or image tag, and how you installed it.
- What you found and what an attacker could do with it. This is most useful when it says what an
  actor who holds a given permission can end up doing: the permission they start from, the
  resource they reach, and what leaves the cluster.
- Steps to reproduce, or a proof of concept. A short one is enough; a runnable manifest is welcome
  but never required. Please hold it back from anywhere public.
- Whether you know of it being used against real systems.
- How we can reach you, and whether you want to be named when we publish the fix.

Please do not send passwords, keys or personal data of other people. If you came across such
data, tell us what kind it is and stop there.

If the affected component is vendored from an upstream project, report it to that project's own
security channel as well as here. Fixing it in our chart does not fix it for their other users.

### What you can expect from us

- We confirm receipt within **3 working days**.
- We give a first assessment (accepted, more information needed, or not a vulnerability) within
  **10 working days**.
- We aim to fix the problem, or give a mitigation, within **90 days**, and sooner when it is
  serious or already being used by attackers. We agree the publication date with you; if you wish
  to publish before we are ready, tell us and we will discuss it.
- When we publish a fix we describe the problem, the affected versions, its severity and how to
  update, and we credit you if you wish.
- We do not offer rewards. We will thank you publicly if you agree.

### Safe harbour

We will not take legal action against, and will not ask law enforcement to pursue, a person who
acts in good faith: who tests only what they are allowed to reach, does not read, change or keep
other people's data beyond what is needed to show the problem, does not disrupt the service (no
denial of service, no spam, no social engineering of our staff or customers), does not publish
the details before the agreed date, and reports to us promptly.

This promise covers our own systems and our own software. We cannot speak for our customers or
our suppliers: test only against your own installation, not against someone else's. If you are
unsure whether something is allowed, ask us first.

## Supported versions

Fixes land on `main` and ship in the next tagged release. Only the latest minor is supported.

## What tends to matter in this codebase

Krateo components reconcile custom resources, and two properties shape most interesting reports:

- **Components act with their own identity.** A controller's reads and writes use its
  ServiceAccount, not the identity of whoever authored the custom resource. Several hold
  cluster-wide `get` because a custom resource may reference arbitrary kinds.
- **Several are egress paths.** A resource that names a remote — a git repository, a registry, an
  OTLP endpoint — means anything the component can read and serialise can leave the cluster.

Together those make "who may create resource X in namespace Y" a meaningful security question, and
usually the most useful thing a report can pin down.

## Secret scanning

Every repository runs gitleaks through the shared security workflow. It uses a **shared config**
passed with `--config`, which **overrides** any repo-local `.gitleaks.toml` — a repo-local
`.gitleaks.toml` is silently ignored in CI. Per-repository accepted findings belong in a
**`.gitleaksignore`** (fingerprints), which is honoured. Add an entry only for a finding you have
audited, and say in a comment why it is not a credential.
