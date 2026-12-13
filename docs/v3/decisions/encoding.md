# T00 decision · Bytes, signatures and acyclic commitments

Revision 1 resolves the wire choices in [R2.1 §5–8](../CONTRACTS.md).
`custody` owns byte identity. The service must check the closed schema, context,
referents, authority and current eligibility separately. A valid signature
establishes none of the biological assumptions in [the science decision](science.md).

## Byte identity

1. Accept strictly decoded UTF-8 JSON without BOM. Reject duplicate keys after
   escape decoding at every depth, trailing content, nonfinite numbers, lone
   surrogates and out-of-profile values before accepting an identity. Preserve
   Unicode without normalization. Require explicit null where allowed. Missing
   fields and unknown fields fail, including unsigned extension fields.
2. Use the [RFC 8785](https://www.rfc-editor.org/rfc/rfc8785.html) JSON
   Canonicalization Scheme (JCS). Recursively order object keys by unsigned
   UTF-16 code units on unescaped strings. Preserve array order and require
   declared sets already sorted and unique. Use ECMAScript string escaping,
   binary64 nearest-even conversion and shortest round-tripping decimal
   output. Encode negative zero as `0`. Emit no layout whitespace or trailing LF.
3. The V3 numeric profile rejects exact lexical magnitudes above
   `9007199254740991` even in exponent form, nonzero decimals that round to
   zero, nonintegral literals rounding to an integer, and unsafe binary64 results. Validate integer fields as exact safe
   integers at ingress. Keep larger exact quantities in typed binary objects.
   The JCS-only stress vectors separately exercise the full finite binary64
   spelling rules. They confer no permission to import those larger numbers
   into V3 envelopes.
4. Each short record name `N` has type identifier `T = urn:devharness:v3:N:1`.
   Use the exact registered ASCII spelling. Require the same identifier in
   `Envelope.schema_version`. Hash the **whole** envelope including workspace,
   privacy domain, mode, permanent false clinical flag, schema and payload.
   Cross-context copies cannot reuse an old digest as their new identity.
   For an unsigned projection preserve every context field and replace only
   the type identifier and the indicated payload fields.
5. `D` is lowercase hex of exactly 32 bytes in byte order. The digest stays
   outside its own preimage. Raw byte identity uses SHA-256 over the bytes
   exactly as stored, independently of MIME type or location. A typed
   reference requires validated content of its declared type, even if raw
   bytes have already been checked.

```text
H(T, envelope) = SHA256(UTF8(T) || 00 || JCS_UTF8(envelope))
message(T, unsigned) =
    UTF8("devharness.ed25519/3") || 00 || UTF8(T) || 00 || H(T, unsigned)
```

Each `00` is one zero octet. The final operand of `message` is the 32 digest
bytes. There are no length fields, hex conversion of that operand or suffixes.

## Detached signatures

Use pure Ed25519 over `message` with the **unsigned** type identifier.
`PublicKey.key` encodes the raw 32-byte public key as 64 lowercase hex digits.
`public_key_id` is the typed `PublicKey` digest. Reject malformed, noncanonical,
identity or non-prime-order keys. Compare subject identity and raw key material
across registrations and workspace aliases. A second registration of the same
key cannot establish independence. Emit a 64-byte Ed25519 signature as 128
lowercase hex digits. Verify using the independently controlled registry,
checking purpose, role, subject, domain, key lifecycle and revocation. Caller
supplied keys cannot authorize a request.

| Signed record | Unsigned projection | What the signer commits |
|---|---|---|
| Approval | UnsignedApproval | All approval fields except `signature`, including scoped revision, exact plan, dependencies, preallocated intent, witnessed prefix, signer, key, role, nonce and expiry |
| AssessorSignature | UnsignedAssessment | All fields except `signature`. The qualification digest names UnsignedQualification, binding the assessment to the method, environment, regime, evidence and policy |
| WitnessReceipt | UnsignedWitness | All fields except `signature`. The append digest commits the complete predecessor, intent, sequence and prefix tuple |
| Attestation | UnsignedAttestation | All fields except `signature`. Require the designated subject type and signer for the exact purpose. For a cursor the coordinator signs the CursorBody digest and Cursor references that body and the complete Attestation |

After signing, hash the complete signed envelope in its own domain. Verify the
projection anew from the signed fields. Never trust a separately presented
unsigned body without exact equality. Distinct accountable author and
independent reviewer subjects, public keys and nonces are mandatory for
protected approval. Verify both signatures over identical scope at admission,
dispatch and publication. Authorizations expire at the stated instant. A
renewal needs new nonces and current scope and cannot mint a new spend.
Authenticate cursor users again and match the original principal, filter,
order, revision, tie key, prefix, query scope (operation, study, branch and full cursor-free request) and expiry. The client receives only an
opaque authorized handle, never a protected cursor body.

## Digest order

| Object | Construction and verification order |
|---|---|
| Method and qualification | Hash MethodIdentity, the MethodManifest payload without `qualification_manifests`. Hash UnsignedQualification over that identity and the identical environment, omitting only `assessor_signatures`. Independently sign each assessment as above. Require the complete authorized assessor set and unique subjects and keys. Hash QualificationManifest with the sorted signed assessment digests. Hash MethodManifest with the sorted signed qualification digests. Reconstruct both projections and check every reverse binding. The plan pins the identity and exact applicable qualification. Adding a catalog entry cannot change an earlier qualification's scope. |
| Family and plan | Allocate slot and intent IDs first. Hash FamilyDefinition, the TestingFamily payload without `plan_digest`. Set `FrozenPlan.testing_family` to that digest and hash the plan. Add this plan digest to complete TestingFamily. Recompute both links and check all fields before signing or use. A confirmatory plan with a null family fails. SpendIntent binds the completed family, plan, approved intent ID, signatures and exact scoped versions. |
| Command and event | Within the domain, look up the authenticated principal, scope and idempotency key. Compare the complete typed Command digest including the verb, study, expected revision and typed payload digest. A mismatch conflicts, equality permits only the original logical result after fresh authorization. Hash each Event with that command digest and the immediately previous Event digest. Sequence numbers start at one and advance without gaps. Keep computational parent edges separate. |
| Witness | Pin Genesis in the original authority workspace of each domain at sequence zero, separately by kind. Retain that genesis across workspace changes. The first Event uses kind `events`, the first WitnessAppend uses kind `witness`. Subsequent appends use the prior signed WitnessReceipt digest. The append ordinal advances by one independently of the event count. Bind the latest committed event digest, execution, exposure and budget roots and durable intent. The receipt itself enters only a later event prefix. |
| Migration | Hash MigrationPrefix over the already committed destination event count and head, execution root and inventory. Set `destination_root` to that typed prefix digest. A later activation event may reference the receipt. Preserve the original V2 bytes, roots, identifiers, codecs and historical signature domains. A V3 projection must never be used to verify a V2 signature. |

These orders fix the write dependencies. Preallocated IDs stand for one
immutable binding when consumed. The service must reject an unbound, rebound
or cross-domain reference and cycles among derivations. A witness append
requires serialized compare-and-set by domain. On lost reply look up the
original intent, verify the exact append, signed receipt and predecessor chain,
and commit once. A newer prefix needs verified ancestry including the approved
spend and unchanged relevant scope. Divergence, uncertainty or missing history
blocks access. Neither retry nor cancellation refunds an uncertain or witnessed
spend. See [the protected protocol](../SCIENCE.md).

## Assignment hiding

The vault samples an independent secret of 32 bytes from a cryptographically
secure generator for **each** opening, stored as 64 lowercase hex digits.
Inside the vault, hash the exact assignment bytes and place this raw digest
in AssignmentOpening alongside the intent ID, partition ID, assignment law
and secret. The typed AssignmentOpening digest is the sole payload field
`commitment` of AssignmentCommitment. The design pins the typed digest of
that latter envelope. The public part is a hiding value, never a permission
to publish the assignment, its raw digest or the opening. Prevent indirect
leakage through logs, cache keys, seeds, timestamps, result size and progress.
Default to neutral views. Even the hiding value requires an authorized view.

After verified spend, a fenced local verifier must reconstruct the legal law,
decode the assignment against the committed ordering, verify membership,
recompute its raw digest, check all scope and context bindings and compare
the recomputed commitment in constant time. Persist evidence only in
restricted custody. Refuse on mismatch, missing secret, unsupported format,
missing authorization or failed independent verification. The security
assumption is unpredictable unreused secret material and SHA-256 resistance
to guessing and collisions. An enumerable assignment alone supplies no
secrecy. Operational entropy, isolation and witness guarantees remain open.

### Preventing disclosure through signed ancestors

Before spend, **every** signer-visible ancestor of the plan, including a visible digest, must be independent of protected outcomes and the realized assignment, except through an approved randomized hiding commitment. Check the full graph, including measurement objects, observation and cohort maps, assignment evidence, selection, annotations, random state, logs and learned dependencies. Opaque identifiers alone cannot hide enumerable information. Refuse unknown lineage or a plain hash of any restricted value anywhere on that graph.

A protected DesignTemplate and its Cohort reference the same BlindedObservationMap. Protected artifact metadata must reference that permitted view as well. Its rows exclude treatment_group and assignment_evidence. Use pre-randomization, independently certified opaque identifiers, an arm-independent permutation and only blind identity evidence. No proxy fields or assignment-dependent names, joins or row order. Any derived representation used before opening needs an independent blind derivation proof. The realized ObservationMap stays inside the vault after access. Compare to the blind view plus the committed assignment during independent reconstruction. Realized designs and raw metadata are inaccessible to agents.

For a protected object, use an independently randomized 32-byte secret in ProtectedObjectOpening over partition ID and true vault ObjectReference. A public descriptor can bind only ProtectedObjectCommitment over that opening digest, encoded as canonical envelope bytes in a fixed-format ObjectReference. That descriptor is a commitment to bytes and metadata hidden in the vault. It must never enter a numerical worker as input data. Reconstruct the exact committed object after authorized spend and compare its opening before mount, with the actual consumption and verification evidence restricted. Use independent randomness per value. Enforce fixed, preapproved observable sizes and windows. Keep seeds, raw object hashes, openings and exposed suffixes out of authority-visible public paths. Verify this even when the receipt or decision appears to be a pure status read.

## Reproduction and limits

[The golden file](../../../contracts/v3/vectors.json) contains the exact
canonical strings and typed digests in `records`, plus each detached message
in `signatures.*.preimage_hex`. Keys and opening data are deliberately public
and unsafe for any other purpose. These synthetic partial graphs fix byte
bindings. Outgoing references to external evidence are opaque fixture digests,
so this corpus cannot satisfy runtime admission. A37 uses eight paired flips
in a single byte with pair zero in the least significant bit. The chosen
mask is `02`. The adverse fixture tests all 256 possible masks against the
authorized commitment view, without the secret. Separate tests exercise
changed scopes, wrong keys, signature replacement, stale prefixes,
idempotency conflicts, method and family substitution, denied openings,
invalid JSON, Unicode ordering and numeric boundaries.

From the verified worktree with the locked development environment and Node 24
or later, run the following offline checks.

```bash
checkout="$(git rev-parse --show-toplevel)"
export UV_OFFLINE=1
uv run --frozen python -m pytest "$checkout/tests/v3/contracts/test_vectors.py" -W error::RuntimeWarning
node "$checkout/tests/v3/contracts/vectors.mjs" "$checkout/contracts/v3/vectors.json"
shasum -a 256 "$checkout/contracts/v3/vectors.json"
```

Expected file SHA-256 is
`8ebe8d95a2893a24c7f4541714865d6e70e8e97e9f59464336d342bc83db04a2`.
[Python](../../../tests/v3/contracts/codec.py) uses shortest decimal digits
and explicit formatting. [Node](../../../tests/v3/contracts/vectors.mjs)
uses ECMAScript number serialization and independent signature verification.
Node reads trusted positive fixtures only. The Python parser also checks
duplicate keys and rejected input. The tests rebuild the corpus in memory
and require equality. Only a reviewed revision should regenerate the file
using `uv run --frozen python -m tests.v3.contracts.make_vectors`. No production
module should import either test implementation.
