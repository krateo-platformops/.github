# Third-party images

`images.yaml` is an overview of the third-party images our charts run: the platform, its optional components,
tenant clusters and the blueprint charts. It was read from the charts on 2026-12-23 and is **not refreshed
automatically**. It is **not** a statement that an image may be redistributed: the `licence` and `contents` fields
only record what the projects publish.

**We do not publish copies of these images.** Each chart keeps pulling from the publisher's registry.

## When Docker Hub limits downloads

An installation can:

- log in to the registry (an image pull secret, or a login on the nodes) so the limit is the account's, not the
  anonymous one;
- point the charts at its own registry through `global.imageRegistry`, where a chart offers it, and fill that
  registry itself;
- pull the same image from `same_digest_at`: another registry that serves the same digest, checked on the date
  in `digest_read`.

## The list

One entry per image version. The header of `images.yaml` explains every field. The main ones:
`source`, `tag` and `digest` (the digest of the index; unknown is `null`), `same_digest_at`, `licence` (SPDX id,
only where the project states it), `contents` (base system and whether GPL software is inside, from published
SBOMs and image history), `used_by`, `scope`, `runs`, and `note` for what is worth knowing about an entry.

## Adding or correcting an entry

1. Edit `images.yaml`. Read the digest from the registry (the digest of the index, not of one platform). Use
   `null` for what you do not know.
2. Run `python3 -I .github/scripts/third_party_images.py validate` (needs PyYAML). The pull request runs it too.

## Tests

`.github/scripts/third_party_images_test.py` runs offline (`third-party-images.yaml`).
