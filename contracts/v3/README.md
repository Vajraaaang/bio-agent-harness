# DevHarness V3 contracts · 3.0.0

T00 freezes wire revision 1 of [R2.1](../../docs/v3/SPECIFICATION.md). This directory supplies versioned data and a standard-library schema builder. It grants no capability. V2 behavior and published evidence retain their original readers.

## Consume the freeze

- [catalog.json](catalog.json) lists record fields, owners, invariants, enum values, exact raw targets and the request/result pairs for client, internal and provider operations.
- [materialize.py](materialize.py) emits one self-contained JSON Schema Draft 2020-12 document. Its root accepts an envelope. Each named payload has a closed definition under `$defs`. Select the declared type before processing. Never infer a type from field overlap.
- [transitions.json](transitions.json) supplies guards, effects, refusal codes, invalidation and study precedence. [vectors.json](vectors.json) supplies synthetic canonical bytes, digest links, keys and signatures. All its secret material is intentionally public and unsafe.
- [Wire and reference decisions](../../docs/v3/decisions/wire.md), [encoding](../../docs/v3/decisions/encoding.md), [architecture and threat model](../../docs/v3/decisions/threat-model.md), [transitions](../../docs/v3/decisions/states.md) and [science](../../docs/v3/decisions/science.md) are normative alongside the sources. [Traceability](../../docs/v3/decisions/traceability.md) distinguishes fixture evidence from outstanding acceptance trials.

From the checkout, with Python 3.13, Node 24 or later and the staged locked development environment, run the following. The builder writes to stdout and performs no network or installation.

```bash
checkout="$(git rev-parse --show-toplevel)"
export UV_OFFLINE=1
mkdir -p "$checkout/tmp"
uv run --frozen python "$checkout/contracts/v3/materialize.py" > "$checkout/tmp/v3.schema.json"
uv run --frozen python -m pytest "$checkout/tests/v3/contracts" "$checkout/tests/test_architecture_invariants.py" -W error::RuntimeWarning
node "$checkout/tests/v3/contracts/vectors.mjs" "$checkout/contracts/v3/vectors.json"
```

At build time generate the schema from a pinned checkout. Pin the hashes of the four sources, the emitted bytes and the reviewed decisions with the consumer. Compare regenerated output byte for byte. Bundle schema, transitions and dispatch tables as read-only build assets or derive equivalent static types. Do not load mutable workspace schemas or import this builder, tests, evaluators or examples in production. The V2 wheel intentionally carries no T00 package.

JSON Schema checks shape, including required nulls, command vocabulary and conditional field combinations. A conforming reader must also enforce the strict lexical profile, real UTC calendar dates, canonical sets, exact digest domains, signed context, referential closure and current guards. Standard validators can ignore annotation keywords and formats. Include the independent checks even if a structural validator succeeds.

## Executable evidence

- [Inventory and negative shapes](../../tests/v3/contracts/test_catalog.py) compare the reviewed 39 layouts with all 433 fields, 63 nullable fields, 217 digest fields and 18 explicit typed references. The suite checks closed objects, finite construction order, wrong domains, golden envelopes, required fields and the emitted metaschema.
- [Signed workflow](../../tests/v3/contracts/test_workflow.py) builds an exploratory three-step software fixture, signs before output creation, and checks each invocation, immutable port, publication and the complete typed and raw graph. It has no kernels. [Scientific cases](../../tests/v3/contracts/test_science.py) use a separate eight-pair design and hand-calculated probabilities.
- [State tests](../../tests/v3/contracts/test_transitions.py), [message and disclosure tests](../../tests/v3/contracts/test_relations.py) and [boundary tests](../../tests/v3/contracts/test_boundaries.py) challenge allowed edges, denied edges, lost replies, scope and privilege changes. [Byte tests](../../tests/v3/contracts/test_vectors.py) independently reproduce the golden corpus. The corpus contains external digest placeholders for named leaves. It is a set of byte examples only.
- [Traceability test](../../tests/v3/contracts/test_traceability.py) reconciles IDs and cited evidence with the frozen documents. Tests that assume verified facts are checking the contract under those premises. No storage, service, estimator, backend, migration, policy deployment or live scientific gate follows.
