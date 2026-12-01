---
name: private-data-studio
description: Hand private, clinical or embargoed RNA investigations to offline Companion Studio while keeping identifying details and results local.
---

# Private and clinical handoff

Distinguish unlabeled `"unclassified"` inputs from confirmed `"private"`/`"clinical"` or already-tainted material:
- If the user has not yet declared a classification and `inspect_inputs` fails closed on `"unclassified"`, pause and ask the user **once** whether the inputs are `public`/`synthetic` or `private`/`clinical`. Only if the user explicitly confirms `public` or `synthetic` may you re-run `inspect_inputs` with that classification. Never register unlabeled inputs as `"unclassified"` just to probe, because admission sticky-taints the digest in the ledger.
- Once material is confirmed `private`/`clinical`, uncertain, embargoed, or already `private_tainted`, stop all MCP inspection/disclosure immediately and hand off to offline Companion Studio. **Never bypass `private_data_local_studio_only` or `awaiting_information` by reading input files, running analyses, or creating plots with standalone local shell, Python, or Matplotlib scripts outside DevHarness.**

Treat filenames, paths, column names, free text, outcomes, axes, statistics and plots as potentially identifying. Keep private/clinical material and PartitionVault-embargoed content out of model prompts, MCP arguments, logs, error details, UI resources and remote tools. Use only opaque handles and generic handoff status already returned by the control plane. Never request data excerpts to diagnose a refusal.

Classification is sticky across aliases, derivatives, prior public registrations and mixed sessions. When private material enters a session, follow local handling for the entire affected lineage. Hiding a column, changing a filename or hashing a path cannot authorize disclosure.

Use the supplied local handoff to Companion Studio with `--offline-only`. The operator admits inputs, inspects fields, binds exact permissions and reviews the plan locally. Keep browser launch opt-in. For Tier 2, author a schema-blind template against synthetic fixtures and placeholders first. Bind local fields, data and outputs only inside offline Studio after review. Do not return the binding, diagnostics or fitted results through MCP.

A handoff establishes custody only. Report the local action still required using bounded status, or abstain if the offline route is unavailable. Keep `clinical_release_allowed = false` for every receipt and package.
