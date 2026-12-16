// Independent consumer of the public literal files. No Python, project imports or builder.
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {readFileSync} from 'node:fs'

const read = name => JSON.parse(readFileSync(new URL(name, import.meta.url)))
const spec = read('../../../../docs/v3/tasks/T13/01/formats.json')
const corpus = read('literal.json')
const originals = read('t00.json')
const catalog = read('../../../../contracts/v3/catalog.json')
const jcs = x => x === null || typeof x !== 'object' ? JSON.stringify(x) :
  Array.isArray(x) ? '[' + x.map(jcs).join(',') + ']' :
  '{' + Object.keys(x).sort().map(k => jcs(k) + ':' + jcs(x[k])).join(',') + '}'
function hash(...parts) {
  const ctx = createHash('sha256')
  for (const part of parts) ctx.update(part)
  return ctx.digest('hex')
}
const pin = Buffer.from(hash(jcs(spec)), 'hex')
function le(n) {
  const b = Buffer.alloc(8)
  b.writeBigUInt64LE(BigInt(n))
  return b
}
function root(role, rows) {
  const chunks = rows.map(x => Buffer.from(jcs(x)))
  return hash('devharness.qualification.rows/1/' + role + '\0', le(chunks.length),
    ...chunks.flatMap(b => [le(b.length), b]))
}
function canonical(data) {
  const value = JSON.parse(data)
  assert.deepEqual(data, Buffer.from(jcs(value)))
  return value
}
function page(data) {
  const rows = []
  const count = Number(data.readBigUInt64LE())
  assert(count <= 4096)
  let offset = 8
  while (rows.length < count) {
    const n = Number(data.readBigUInt64LE(offset))
    offset += 8
    assert(n <= 1048576 && n + offset <= data.length)
    rows.push(canonical(data.subarray(offset, offset + n)))
    offset += n
  }
  assert.equal(offset, data.length)
  return rows
}

function consume(scenario, cut, entry) {
  const objects = new Map()
  const seen = new Set()
  const active = new Set()
  const {E,V,F,P,N} = spec.layouts
  const first = entry === 'ObservationSeal'
  const common = first ? scenario.t00_pre_open : Object.keys(originals)
  for (const key of [...common, ...cut]) {
    const str = originals[key] ?? scenario.objects[key]
    const raw = str.startsWith('hex:') ? Buffer.from(str.slice(4),'hex') : Buffer.from(str)
    const role = scenario.roles[key]
    const row = role in P ? page(raw) : role in N ? raw : canonical(raw)
    const prefix = row?.schema_version ? row.schema_version + '\0' :
      row?.format ? 'devharness.' + row.format + '/' + row.kind + '\0' : ''
    assert.equal(hash(prefix,raw), key)
    objects.set(key,{raw,role,row})
  }
  function take(key) {
    assert(objects.has(key), 'absent ' + key)
    return objects.get(key).row
  }
  function checkValue(rule,x,child) {
    if (rule.endsWith('?') && x === null) return
    if (rule.endsWith('?')) rule = rule.slice(0,-1)
    if ('+*^'.includes(rule[0])) {
      for (const v of x) checkValue(rule.slice(1),v)
    } else if (rule[0] === '@') {
      follow(x,rule.slice(1))
    } else if (rule[0] === '%' || rule === 'File') {
      const role = child ?? rule.slice(1)
      assert.equal(x.schema,hash('devharness.qualification.file/1\0',pin,'\0',role))
      assert.equal(x.media,spec.files[role].media)
      assert.equal(x.bytes,objects.get(x.content)?.raw.length)
      follow(x.content,role)
    } else if (rule in V || rule in E || rule in F) {
      const fields = (V[rule] ?? E[rule] ?? F[rule]).split(/\s+/).map(s=>s.split(':'))
      assert.deepEqual(Object.keys(x).sort(),fields.map(([k])=>k).sort())
      for (const [k,t] of fields) checkValue(t,x[k],child)
    }
  }
  function t00(type,x) {
    if (x === null) return
    if (type.endsWith('?')) type=type.slice(0,-1)
    if ('+[{'.includes(type[0])) {
      const base = type.replace(/^\+?[\[{]/,'').slice(0,-1)
      for (const y of x) t00(base,y)
    } else if (type.startsWith('@')) follow(x,type.slice(1))
    else if (type.startsWith('!')) take(x)
    else if (type in catalog.records) {
      for (const [k,t] of Object.entries(catalog.records[type].fields)) t00(t,x[k])
    }
  }
  function follow(key,type) {
    if (first && type==='Plan') {
      assert.equal(key,scenario.view.plan)
      assert(!objects.has(key))
      return
    }
    assert(!active.has(key))
    const x=take(key)
    const role=objects.get(key).role
    assert.equal(role ?? x.kind ?? x.schema_version.split(':')[3],type)
    if (seen.has(key)) return
    active.add(key)
    if (x.schema_version) t00(type,x.payload)
    else if (role && type in P) {
      const [row,child]=P[type].split(':')
      for (const r of x) checkValue(row,r,child)
    } else if (type in F) checkValue(type,x)
    else if (type in E) checkValue(type,x.payload)
    else assert(type in N)
    active.delete(key)
    seen.add(key)
  }
  const body = key => take(key).payload
  const file = d => take(d.content)
  if (first) {
    const standalone = read("pre_open.json")
    assert.deepEqual(standalone.view,scenario.view)
    assert.deepEqual(Object.keys(standalone.objects).sort(),[...objects.keys()].sort())
    for (const [key,value] of objects) {
      const x=standalone.objects[key]
      assert.deepEqual(value.raw,x.startsWith("hex:") ? Buffer.from(x.slice(4),"hex") : Buffer.from(x))
    }
    const view=scenario.view
    assert.equal(hash(jcs([view.plan,view.projected,view.scope])),scenario.policy.attempts[0].public)
    assert.equal(hash(jcs(scenario.view)),scenario.seal_floor.freeze)
    assert.equal(hash(jcs(scenario.policy)),scenario.view.policy)
    checkValue("Freeze",scenario.view)
  }
  follow(scenario.ids[entry],entry)
  if (scenario.roots) {
    const inv = body(scenario.ids.CaseInventory)
    const inventory = file(inv.page_index).flatMap(range =>
      file(range.data).map(opportunity => ({plan:inv.plan, opportunity})))
    assert.equal(root('inventory',inventory),inv.root)
    const seal=body(scenario.ids.ObservationSeal)
    const observations=[], history=[]
    for (const range of file(seal.shard_index)) {
      const [key]=file(range.data)
      const shard=body(key)
      const offset=history.length
      for (const item of file(shard.items)) {
        const exec=body(item.execution)
        const start=body(exec.start)
        const value=file(item.evidence)
        const logical={plan:inv.plan, cell:start.cell, index:start.index}
        assert.equal(item.opportunity, inventory[history.length].opportunity.id)
        history.push({...logical,item})
        assert.equal(value.design,null)
        observations.push({...logical,input:file(value.input),design:null,
          outcome:exec.outcome,rows:value.rows})
      }
      assert.equal(shard.observation_root,root('observations',observations.slice(offset)))
      assert.equal(shard.history_root,root('history',history.slice(offset)))
    }
    assert.equal(root('observations',observations),seal.observations_root)
    assert.equal(root('history',history),seal.history_root)
    assert.equal(history.length,6)
    if (entry === 'ObservationSeal') {
      assert(![...objects.values()].some(x => x.role==='Truth'))
    } else {
      const j = body(scenario.ids.Judgment)
      const checks = file(j.checks).flatMap(range=>file(range.data))
      const judgments = checks.map((check,i)=>{
        const truth=file(check.truth)
        const opportunity=inventory[i].opportunity
        assert.equal(hash('devharness.qualification.truth/1\0',Buffer.from(truth.nonce,'hex'),
          jcs(truth)),opportunity.truth_commitment)
        assert.equal(hash('devharness.qualification.realization/1\0',
          Buffer.from(truth.realization_nonce,'hex'),jcs(opportunity.blind_input)),
          opportunity.realization_commitment)
        const logical=hash(jcs([inv.plan,opportunity.cell,opportunity.index,opportunity.id]))
        return {observations_root:seal.observations_root,opening:check.truth.content,
          check:{...check,execution:logical}}
      })
      assert.equal(root('adjudication',judgments),j.adjudication_root)
    }
  }
  console.log(entry, objects.size, 'byte identities,',seen.size,'reachable typed objects')
}
consume(corpus,corpus.pre_open,'ObservationSeal')
consume(corpus,[...corpus.pre_open,...corpus.openings],'Judgment')
consume(corpus,Object.keys(corpus.objects),'Hold')
consume(corpus.aborted,Object.keys(corpus.aborted.objects),'Plan')
