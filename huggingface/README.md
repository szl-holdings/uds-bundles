# Hugging Face dataset cards sourced from this repository

This repository is the canonical GitHub source for three Hugging Face datasets
(HF upgrade plan, P18). Each `datasets/<id>/README.md` began as a **verbatim import**
of the dated Hub revision below. Subsequent source edits are listed separately;
the import hashes preserve lineage and do not describe the current edited cards.
The original import was a read-only fetch; nothing was written to the Hub.

The table records the imported bytes, not the current source. All three cards have
been edited here since; see the next section.

| Hub dataset | Card imported from Hub revision | sha256 of the imported card |
|---|---|---|
| [`SZLHOLDINGS/uds-bundles-v1`](https://huggingface.co/datasets/SZLHOLDINGS/uds-bundles-v1) | `28c14086211944cfc2ceb6ece0f729153b545575` | `3c38e90b132bca761b32b0858fae0433e4f72d81d4abca22d070e62cf1256f7e` |
| [`SZLHOLDINGS/uds-spans-receipts`](https://huggingface.co/datasets/SZLHOLDINGS/uds-spans-receipts) | `6573c9e3c9cf990e5975a3f19685a083bb962dd3` | `5ed3604d0e0472c8c7e05b9e0ae448722a481fda59ec3889bacb2276f702979d` |
| [`SZLHOLDINGS/uds-governance-receipts`](https://huggingface.co/datasets/SZLHOLDINGS/uds-governance-receipts) | `b0f2631e8f3ade758acfcd70797096bdc0c5e922` | `a3123b5b6f0e05d90c69dd24b3b5ec6bf99e604f252a61fec767eb52aa1f66e1` |

All three cards declare `license: apache-2.0`, which matches this repository's
[`LICENSE`](../LICENSE).

## Hub copies behind this source

The `uds-bundles-v1`, `uds-spans-receipts` and `uds-governance-receipts` cards have been
edited here since the imports above. These source changes require a verified publication
before Hub alignment can be claimed.

- `uds-bundles-v1`: the Hub copy is **behind** at revision `28c14086211944cfc2ceb6ece0f729153b545575`.
  The source card now states the airgap status from the dataset's own evidence
  (`AIRGAP_TEST_REPORT.md`, `GAP_CHECK.md`, `STATUS.md`): image-free proof packages only, no
  air-gapped deploy demonstrated. It lists the five proof packages with the sha256 values in
  `uds-bundles/artifacts/SHA256SUMS_PROOF.txt`, names their signer as the uds-bundles key
  (`daa4aeca…7cb40b`, `bundles/v0.1.0/cosign_signing_key.pub`) rather than the org receipts
  key, limits the deploy preview to the one recorded run (`a11oy-runtime-proof` 0.3.1,
  cancelled before deployment), and admits a future air-gap claim only with a proof receipt
  whose package name, version and sha256 match each claimed package.
  `tests/test_hf_dataset_cards.py` checks all of this against the repository's evidence.
- `uds-spans-receipts`: the Hub copy is **behind** at revision `6573c9e3c9cf990e5975a3f19685a083bb962dd3`.
  The source card now labels the `spans` and `receipts` rows as synthetic (every Hub row carries
  `synthetic: true`), adds the `synthetic` tag, and lists the fields the rows actually have.
  `tests/test_hf_dataset_cards.py` checks the card text; the JSONL payload lives only on the Hub.
- `uds-governance-receipts`: the Hub copy is **behind** at revision `b0f2631e8f3ade758acfcd70797096bdc0c5e922`.
  The source card was imported from that Hub revision and then edited (commit e3d1b80, PR #97):
  the then-assigned DOI `10.5281/zenodo.24239896` appeared in the front matter, badge, citation block
  and DOI table. That DOI identifies the vsp-otel software. The corrected source card cites the
  Ouroboros thesis under `10.5281/zenodo.19944926` and keeps the dataset identity separate.
  `tests/test_hf_dataset_cards.py` checks the card text. The JSONL payload lives only on the Hub.

## Lineage (from Hub commit history, read 2026-09-29)

- `uds-bundles-v1`: created 2026-06-01. Its first payload upload was a local run with a
  founder token, not a workflow; see [`uds-bundles/HF_PUSH_LOG.md`](../uds-bundles/HF_PUSH_LOG.md).
  That log records only the first upload (Hub commit `bcfd121a0e56969c48a09045c282508d46fd0d81`,
  09:13 UTC), which excluded `artifacts/*`. Hub commit `ab5cc3ff7977b06083bc8114de0b79f419112d7c`
  (09:24 UTC the same day) added `uds_productionization/artifacts/`, including the five proof
  `.tar.zst` packages; no file in this repository records how that upload was made. A read-only
  listing on 2026-10-13 of Hub revision `28c14086211944cfc2ceb6ece0f729153b545575` showed the five
  packages with LFS sha256 object ids equal to `uds-bundles/artifacts/SHA256SUMS_PROOF.txt`.
- `uds-spans-receipts`: its history includes `sync: mirror szl-holdings/uds-mesh@08b77e4`
  (2026-05-29). `szl-holdings/uds-mesh` no longer exists.
- `uds-governance-receipts`: the HF inventory's only recorded reference to it is
  `szl-holdings/szl-uds-deployment` (`scripts/verify_signed_assets.sh`), which is archived.
- The three cards were last edited on the Hub on 2026-09-28 ("estate audit" Hub PRs); that
  content is what is imported here.

## Publishing status

The cards (only `README.md`, never the payloads) are published by
[`hf-dataset-cards-publish.yml`](../.github/workflows/hf-dataset-cards-publish.yml):

- it runs on a push to `main` that changes a card, publisher, publisher test, or workflow, and on
  `workflow_dispatch` (all cards, or a dry run of one or all);
- it first runs `tests/test_hf_dataset_cards.py` and refuses to publish if the card claim
  checks fail or are missing;
- it uploads a card only when its bytes differ from the Hub copy, with the Hub's current head
  as the parent commit and the GitHub commit SHA in the Hub commit message;
- it verifies the checkout SHA and tracked card bytes, and that current canonical `main` has
  the same card and publisher blobs, before publishing, again around each upload, and before
  reporting any outcome. A `main` commit outside those files does not stop the run. One that
  changes them stops the batch (`stale-source`, then `not-attempted`) instead of publishing
  old cards, and the push of that commit starts a newer run;
- it reads the card back at the new Hub revision and fails unless its sha256 equals the
  sha256 of the card in this repository;
- every outcome (`unchanged`, `would-upload`, `uploaded`) re-reads the Hub head after the last
  source check and fails unless it still equals the revision that outcome names;
- each dataset reports its own outcome, keeping what was observed (and any upload made)
  before a failure;
- writes share one queue and always cover all three cards, so a queued write that a newer one
  displaces is covered by it. Dry runs and PR validation run in their own groups and neither
  wait for, displace, nor are displaced by a write;
- it authenticates with the org-level `HF_TOKEN` secret (not `HF_ORG_TOKEN`).

The payloads are not published from here; they still come only from the uploads recorded in
the lineage above. Edit cards here, not on the Hub. If a publish run fails, note in this file
that the Hub copy is behind until a run succeeds.

The GitHub-main check and Hub compare-and-swap operate on separate services; nothing makes
them atomic together. A main advance after the last pre-upload check can still race an upload;
the post-upload check reports failure, and the run started by that push reconciles the card.
A successful result is a dated observation of the checked heads, not a permanent
synchronization guarantee. An in-flight run applies the claim checks of its own commit: a
later `main` commit that changes only `tests/test_hf_dataset_cards.py` or the evidence it reads
is gated by `hf-cards-check` on that push, not by the in-flight publish. Re-running an old
run whose card has since changed can displace a queued write and then stop as `stale-source`;
dispatch the workflow on `main` afterwards.
