// Independent RFC 8785 and Ed25519 verification over the checked-in synthetic corpus.
// JSON.parse here consumes trusted fixture files. Raw ingress needs duplicate detection.
import assert from 'node:assert/strict'
import { createHash, createPublicKey, verify } from 'node:crypto'
import { readFileSync } from 'node:fs'

const input = process.argv[2] ?? new URL('../../../contracts/v3/vectors.json', import.meta.url)
const corpus = JSON.parse(readFileSync(input, 'utf8'))
const { records, raw } = corpus
const sha = bytes => createHash('sha256').update(bytes).digest('hex')
const urn = name => 'urn:devharness:v3:' + name + ':1'
const digest = wire => sha(wire.schema_version + '\0' + jcs(wire))
const payload = label => records[label].envelope.payload
const id = label => records[label].digest

function jcs(value) {
  if (Array.isArray(value)) return '[' + value.map(jcs).join(',') + ']'
  if (value !== null && typeof value === 'object') {
    const fields = Object.keys(value).sort().map(key => jcs(key) + ':' + jcs(value[key]))
    return '{' + fields.join(',') + '}'
  }
  if (typeof value === 'number') assert.ok(Number.isFinite(value))
  if (typeof value === 'string') assert.ok(value.isWellFormed())
  return JSON.stringify(value)
}

assert.equal(sha(Buffer.from(raw.hex, 'hex')), raw.sha256)
for (const item of corpus.jcs) assert.equal(jcs(JSON.parse(item.json)), item.canonical)
for (const record of Object.values(records)) {
  assert.equal(jcs(record.envelope), record.canonical)
  assert.equal(digest(record.envelope), record.digest)
  assert.equal(record.envelope.clinical_release_allowed, false)
}
const unsignedName = {
  [urn('Approval')]: urn('UnsignedApproval'),
  [urn('Attestation')]: urn('UnsignedAttestation'),
  [urn('WitnessReceipt')]: urn('UnsignedWitness'),
  [urn('AssessorSignature')]: urn('UnsignedAssessment')
}
for (const [label, entry] of Object.entries(corpus.signatures)) {
  const signed = records[label].envelope
  const { signature, ...body } = signed.payload
  const schema = unsignedName[signed.schema_version]
  const unsigned = { ...signed, schema_version: schema, payload: body }
  assert.deepEqual(unsigned, records[entry.unsigned].envelope)
  const msg = Buffer.concat([
    Buffer.from('devharness.ed25519/3\0' + schema + '\0'),
    Buffer.from(digest(unsigned), 'hex')
  ])
  assert.equal(msg.toString('hex'), entry.preimage_hex)
  assert.equal(body.public_key_id, id(entry.key))
  const key = createPublicKey({
    key: { kty: 'OKP', crv: 'Ed25519', x: Buffer.from(payload(entry.key).key, 'hex').toString('base64url') },
    format: 'jwk'
  })
  const sig = Buffer.from(signature, 'hex')
  assert.ok(verify(null, msg, key, sig))
  msg[0] ^= 1
  assert.ok(!verify(null, msg, key, sig))
}

function projected(source, omit, target) {
  const { [omit]: unused, ...fields } = payload(source)
  const value = { ...records[source].envelope, schema_version: urn(target), payload: fields }
  return digest(value)
}
assert.equal(projected('family', 'plan_digest', 'FamilyDefinition'), payload('plan').testing_family)
assert.equal(payload('family').plan_digest, id('plan'))
assert.equal(projected('method', 'qualification_manifests', 'MethodIdentity'), payload('qualification').method_digest)
assert.deepEqual(payload('method').qualification_manifests, [id('qualification')])
assert.equal(payload('qualification').environment_digest, payload('method').environment_digest)
assert.deepEqual(payload('qualification').assessor_signatures, [id('assessor1'), id('assessor2')].sort())
for (const signer of ['assessor1', 'assessor2']) {
  assert.equal(projected('qualification', 'assessor_signatures', 'UnsignedQualification'),
               payload(signer).qualification_digest)
}
assert.equal(payload('commitment').commitment, id('opening'))
assert.equal(payload('design').assignment_commitment, id('commitment'))
assert.equal(payload('plan').design, id('design'))
assert.equal(payload('opening').assignment, sha(Buffer.from([2])))
assert.equal(payload('opening').intent_id, payload('intent').id)
assert.equal(payload('opening').partition_id, payload('intent').partition_id)
assert.equal(payload('opening').assignment_law, payload('family').assignment_law)
assert.equal(payload('author').plan, id('plan'))
assert.equal(payload('reviewer').plan, id('plan'))
assert.deepEqual(payload('intent').approvals, [id('author'), id('reviewer')].sort())
assert.equal(payload('event').previous_event_sha256, id('events_genesis'))
assert.equal(payload('event2').previous_event_sha256, id('event'))
assert.equal(payload('event').command_sha256, id('command'))
assert.equal(payload('event2').command_sha256, id('command2'))
assert.equal(payload('cursor_body').event_prefix, id('event2'))
assert.equal(payload('cursor_grant').purpose, 'cursor')
assert.equal(payload('cursor_grant').subject, id('cursor_body'))
assert.equal(payload('cursor').body, id('cursor_body'))
assert.equal(payload('cursor').signature, id('cursor_grant'))
for (const k of ['principal_id', 'scope_id', 'idempotency_key']) {
  assert.equal(payload('command')[k], payload('conflict')[k])
}
assert.notEqual(id('command'), id('conflict'))
assert.equal(payload('append').intent_digest, id('intent'))
assert.equal(payload('append').expected_previous_digest, id('witness_genesis'))
assert.equal(payload('append').event_history_digest, id('event2'))
assert.equal(payload('witness').append_digest, id('append'))
assert.equal(payload('prefix').event_head, id('event2'))
assert.equal(payload('migration').destination_root, id('prefix'))
assert.equal(payload('cursor_body').scope, id('cursor_scope'))
assert.equal(payload('cursor_scope').query, id('cursor_query'))
assert.equal(payload('cursor_scope').branch_id, payload('cursor_query').branch_id)
assert.equal(payload('cursor_query').cursor, null)
assert.equal(payload('curator').subject, id('source'))
assert.equal(payload('curator').purpose, 'source')
assert.equal(payload('source_proof').attestation, id('curator'))
assert.equal(payload('source_proof').statement, id('source'))
assert.equal(payload('raw_measurement').source_attestation, id('source_proof'))
assert.equal(payload('signed_migration').attestation, id('import_verifier'))
assert.equal(payload('import_verifier').purpose, 'migration')
assert.equal(payload('import_verifier').subject, id('migration'))
assert.equal(payload('signed_migration').receipt, id('migration'))
assert.equal(payload('opening').assignment_law, id('law'))
assert.equal(payload('design').observation_mapping, id('blind'))
assert.equal(payload('design').cohort, id('cohort'))
assert.equal(payload('cohort').observations, id('blind'))
assert.equal(payload('law').pairing_map, id('roster'))
assert.equal(payload('law').units, id('unit_axis'))
assert.deepEqual(payload('law').arms, ['control', 'active'])
const active = payload('roster').pairs.map((p,i) => (2 >> i) & 1 ? p.second : p.first)
assert.deepEqual(active, ['K11','K03','K02','K04','K14','K06','K08','K10'])
console.log('Verified', Object.keys(records).length, 'typed digests,',
            Object.keys(corpus.signatures).length, 'signatures and', corpus.jcs.length, 'JCS cases')
