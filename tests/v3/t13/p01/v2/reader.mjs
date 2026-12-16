// Independent frozen-vector consumer. Reads only original files, never candidate code.
import assert from 'node:assert/strict'
import {createHash, createPublicKey, verify} from 'node:crypto'
import {readFileSync} from 'node:fs'
import {gunzipSync} from 'node:zlib'

const read = name => readFileSync(new URL(name, import.meta.url))
const data = name => JSON.parse(read(name))
const table = data('../../../../../docs/v3/tasks/T13/01/v2/formats.json')
const t00 = data('../../../../../contracts/v3/catalog.json')
const {E,V,F,P,N} = table.layouts
const eq = assert.deepStrictEqual
const jcs = x => x === null || typeof x !== 'object' ? JSON.stringify(x) :
  Array.isArray(x) ? '['+x.map(jcs).join(',')+']' :
    '{'+Object.keys(x).sort().map(k=>jcs(k)+':'+jcs(x[k])).join(',')+'}'
function hash(...chunks) {
  const h=createHash('sha256')
  for (const chunk of chunks) h.update(chunk)
  return h.digest('hex')
}
function bytes(x) { return Buffer.from(x,'hex') }
function le(x) {
  const a=Buffer.alloc(8)
  a.writeBigUInt64LE(BigInt(x))
  return a
}
function frame(a) {return Buffer.concat([le(a.length),a])}
function page(rows) {
  return Buffer.concat([le(rows.length),...rows.map(x=>frame(Buffer.from(jcs(x))))])
}
function root(name,rows) {
  return hash('devharness.qualification.rows/2/'+name+'\0',page(rows))
}
const digest=hash(jcs(table))
eq(table.format,'qualification.development/2')
function canonical(raw) {
  assert(raw.length<=table.limits.record)
  const x=JSON.parse(raw)
  eq(raw,Buffer.from(jcs(x)))
  return x
}
function split(raw,offset=0) {
  const result=[]
  while(offset<raw.length){
    assert(offset+8<=raw.length && result.length<=table.limits.rows)
    const n=Number(raw.readBigUInt64LE(offset))
    offset+=8
    assert(n<=table.limits.record && offset+n<=raw.length)
    result.push(raw.subarray(offset,offset+n))
    offset+=n
  }
  return result
}
function decodePage(raw) {
  const count=Number(raw.readBigUInt64LE())
  assert(count<=table.limits.rows && count<=(raw.length-8)/9)
  const items=split(raw,8).map(canonical)
  eq(count,items.length)
  return items
}
function fraction(n,d) {
  assert(Number.isSafeInteger(n)&&Number.isSafeInteger(d)&&d>0)
  let a=Math.abs(n),b=d
  while(b) [a,b]=[b,a%b]
  return [n/a,d/a]
}
function rational(pair) {
  assert(Array.isArray(pair) && pair.length===2 && pair[0]>=0)
  eq(fraction(...pair),pair)
}
function order(x) {
  let prior=Buffer.alloc(0)
  for(const value of x) {
    const current=Buffer.from(jcs(value))
    assert(Buffer.compare(prior,current)<0)
    prior=current
  }
}
function fields(x,keys) {
  assert(x && typeof x==='object' && !Array.isArray(x))
  eq(Object.keys(x).sort(),[...keys].sort())
}
function primitive(t,x) {
  if(t==='R') return rational(x)
  if(t==='Q') {
    assert(typeof x==='string' && x.length<=64 && /^-?[0-9]+(\/[1-9][0-9]*)?$/.test(x))
    const [n,d=1n]=x.split('/').map(BigInt)
    let a=n,b=d
    while(b) [a,b]=[b,a%b]
    assert((a===1n||a===-1n) && x===String(n)+(d===1n?'':'/'+d))
  } else if(t==='D'||t==='Hex32') assert(typeof x==='string' && /^[0-9a-f]{64}$/.test(x))
  else if(t==='I') assert(typeof x==='string' && /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(x))
  else if(t==='S') assert(typeof x==='string' && x.length)
  else if(t==='T') assert(typeof x==='string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$/.test(x) && new Date(x).toISOString()===x.slice(0,23)+'Z')
  else if(t==='B') assert(typeof x==='boolean')
  else if(t==='true'||t==='True'||t==='false') eq(x,t!=='false')
  else if(t==='Reason') assert(table.reasons.includes(x))
  else if(t==='Action') assert(table.actions.includes(x))
  else if(t==='Signature') assert(typeof x==='string'&&/^[0-9a-f]{128}$/.test(x))
  else if(t.startsWith('=')||t.includes('|')) assert(t.replace(/^=/,'').split('|').includes(x))
  else if(['F','PositiveReal','Nonnegative','Probability'].includes(t)){
    assert(Number.isFinite(x)&&Math.abs(x)<=Number.MAX_SAFE_INTEGER)
    if(t==='Probability') assert(x>=0 && x<=1)
    if(t==='PositiveReal') assert(x>0)
    if(t==='Nonnegative') assert(x>=0)
  } else {
    assert(['U','P','Positive','Ppb'].includes(t),'unknown '+t)
    assert(Number.isSafeInteger(x)&&x>=(t==='U'?0:1))
    if(t==='Ppb') assert(x<=1000000000)
  }
}

function nativeShape(t,x) {
  if(t.endsWith('?') && x===null) return
  t=t.replace(/\?$/,'')
  if(t.startsWith('@')||t.startsWith('!')) return primitive('D',x)
  if('+[{'.includes(t[0])) {
    assert(Array.isArray(x))
    if(t.startsWith('+')) assert(x.length)
    if(t.includes('{')) order(x)
    for(const v of x) nativeShape(t.replace(/^\+?[\[{]/,'').slice(0,-1),v)
  } else if(t in t00.records){
    const rules=t00.records[t].fields
    fields(x,Object.keys(rules))
    for(const [k,v] of Object.entries(rules)) nativeShape(v,x[k])
  } else if(t in t00.enums) assert(t00.enums[t].includes(x),t)
  else primitive(t,x)
}
function native(raw,policy) {
  const r=canonical(raw)
  fields(r,['workspace_id','privacy_domain_id','workspace_mode','clinical_release_allowed','payload','schema_version'])
  eq(r.workspace_id,policy.workspace);eq(r.privacy_domain_id,policy.domain)
  eq(r.workspace_mode,'public_only');eq(r.clinical_release_allowed,false)
  const name=r.schema_version.split(':')[3]
  eq(r.schema_version,'urn:devharness:v3:'+name+':1')
  nativeShape(name,r.payload)
  return {key:hash(r.schema_version,'\0',raw),name,p:r.payload}
}
function graph(packet,db) {
  const active=new Set(), parsed=new Map(), policy=packet.policy, kinds=new Map()
  let visits=0
  assert(db.size<=4096 && [...db.values()].reduce((n,b)=>n+b.length,0)<=table.limits.total)
  function shape(rule,x,child) {
    if(rule.endsWith('?')&&x===null) return
    rule=rule.replace(/\?$/,'')
    if('*+^'.includes(rule[0])) {
      assert(Array.isArray(x)&&x.length<=table.limits.rows && (rule[0]==='*'||x.length))
      if(rule[0]==='^') order(x)
      for(const value of x) shape(rule.slice(1),value)
    } else if(rule.startsWith('@')) {
      primitive('D',x)
      follow(rule.slice(1),x)
    } else if(rule.startsWith('%')||rule==='File') {
      fields(x,['bytes','schema','content','media'])
      const role=child??rule.slice(1)
      primitive('D',x.content)
      eq(x.schema,hash('devharness.qualification.file/2\0',bytes(digest),'\0',role))
      eq(x.media,table.files[role].media)
      eq(x.bytes,db.get(x.content)?.length)
      assert(x.bytes<=table.files[role].maximum)
      file(x,role)
    } else if(rule in E||rule in V||rule in F) {
      const rules=(E[rule]??V[rule]??F[rule]).split(/\s+/).map(k=>k.split(':'))
      fields(x,rules.map(([k])=>k))
      for(const [k,v] of rules) shape(v,x[k],child)
    } else primitive(rule,x)
  }
  function readOnce(k,kind,decode) {
    assert(++visits<=table.limits.links && active.size<table.limits.depth && !active.has(k))
    const ref=kind+' '+k
    if(!parsed.has(ref)) {
      const b=db.get(k)
      assert(b,'absent '+ref)
      active.add(k)
      parsed.set(ref,decode(b))
      active.delete(k)
    }
    return parsed.get(ref)
  }
  function file(desc,role=kinds.get(desc.content)) {
    const k=desc.content
    kinds.set(k,role)
    return readOnce(k,'%'+role,b=>{
      eq(hash(b),k)
      if(role in P) {
        const rows=decodePage(b)
        assert(rows.length>=table.cardinality[role].minimum)
        const [type,child]=P[role].split(':')
        for(const row of rows)shape(type,row,child)
        return rows
      }
      if(role in N) {
        if(['Archive','Integer','Mask','Counts'].includes(role))return b
        const obj=canonical(b)
        if(role==='Delta')shape({started:'Started',recorded:'Recorded',refused:'Refused'}[obj.state],obj)
        return obj
      }
      const value=canonical(b)
      shape(role,value)
      return value
    })
  }
  function links(t,x){
    if(x===null)return
    t=t.replace(/\?$/,'')
    if(t.startsWith('@')){
      const kind=native(db.get(x),policy).name
      assert(t.slice(1).split('|').includes(kind));follow(kind,x)
    } else if(t.startsWith('!'))eq(hash(db.get(x)),x)
    else if('+[{'.includes(t[0]))for(const v of x) links(t.replace(/^\+?[\[{]/,'').slice(0,-1),v)
    else if(t in t00.records)for(const [k,v] of Object.entries(t00.records[t].fields))links(v,x[k])
  }
  function follow(t,k){
    return readOnce(k,'@'+t,raw=>{
      if(!(t in E)){
        const o=native(raw,policy)
        eq(o.key,k);eq(o.name,t);links(t,o.p)
        return o.p
      }
      const o=canonical(raw)
      fields(o,['domain','workspace','format','kind','clinical_release_allowed','payload'])
      eq(o.domain,policy.domain);eq(o.workspace,policy.workspace);eq(o.kind,t)
      eq(o.format,table.format);eq(o.clinical_release_allowed,false)
      eq(hash('devharness.'+table.format+'/'+t+'\0',raw),k)
      shape(t,o.payload)
      return o.payload
    })
  }
  shape('Policy',policy);shape('Floor',packet.floor);shape('Freeze',packet.view)
  eq(hash(jcs(packet.view)),packet.floor.freeze)
  eq(hash(jcs(policy)),packet.view.policy)
  eq(hash(jcs([packet.view.plan,packet.view.projected,packet.view.scope])),policy.attempts[0].public)
  const held=follow('Hold',packet.ids.Hold)
  eq(held.enabled,false)
  const lineage=file({content:packet.floor.lineage},'Lineage')
  return {follow,file,shape,lineage}
}

const packet=JSON.parse(gunzipSync(read('completed.json.gz'),{maxOutputLength:4<<20}))
const db=new Map(Object.entries(packet.objects).map(([k,v])=>[k,Buffer.from(v,'base64')]))
eq(packet.table,digest)
const {file,follow,shape,lineage}=graph(packet,db)
console.log('closed',db.size)

const {policy,ids,floor}=packet
const plan=follow('Plan',ids.Plan)
const inv=follow('CaseInventory',ids.CaseInventory)
const seal=follow('ObservationSeal',ids.ObservationSeal)
const judgment=follow('Judgment',ids.Judgment)
const assessment=follow('Assessment',ids.Assessment)
const scope=follow('Scope',plan.scope)
const close=follow('Closure',ids.Closure)
function indexed(desc) {
  return file(desc).flatMap(range=>{
    eq(range.start,0);eq(range.count,1)
    const r=file(range.data)
    eq(r.length,1)
    return r
  })
}
const opportunities=indexed(inv.page_index)
const sortedCells=[...plan.cells].sort((a,b)=>a.allocation_ppb-b.allocation_ppb||a.id.localeCompare(b.id))
const regime=o=>plan.cells.findIndex(c=>c.id===o.cell)
const checks=indexed(judgment.checks)
eq(inv.length,6);eq(plan.n,1);eq(plan.k,21);eq(plan.attempt_budget,[1,40])
eq(root('inventory',opportunities.map(opportunity=>({opportunity,plan:ids.Plan}))),inv.root)
eq(packet.journal.length,12)
eq(floor.span.first,1);eq(floor.span.last,12)
let prefix='0'.repeat(64)
for(const [i,[revision,actor,delta]] of packet.journal.entries()){
  eq(revision,i+1)
  const subject=i%2?null:canonical(Buffer.from(packet.subjects[i/2]))
  if(subject)shape('SubjectCut',subject)
  prefix=hash('devharness.qualification.journal/2\0',jcs([prefix,policy.domain,policy.workspace,1,
    revision,actor,hash(delta),subject]))
}
eq(floor.span.head,prefix)
function capture(execution,i,item) {
  const cap=file(execution.capture)
  const cut=cap.journal
  eq(cut.revision,2*i+1)
  const start=file(cut.start),end=file(cut.terminal)
  const [rev,actor,raw]=packet.journal[2*i]
  eq([rev,actor,raw],[cut.revision,cut.actor,jcs(start)])
  eq(packet.journal[2*i+1],[rev+1,actor,jcs(end)])
  eq(start.attempt,hash(jcs(['offline.expression.fixtures.v1',rev,start.subject])))
  eq(start.subject,end.subject);eq(end.attempt,execution.method_attempt)
  eq(end.archive,cap.archive.content)
  const subject=JSON.parse(packet.subjects[i])
  eq(subject.subject,start.subject);eq(subject.design,cap.actual.content)
  const parts=split(file(cap.archive))
  const header=canonical(parts[0])
  shape('Header',header)
  eq(header.attempt,start.attempt);eq(header.preflight,subject.preflight)
  eq(parts.length,5+header.objects+header.records)
  eq(parts[1],db.get(cap.request.content));eq(parts[2],db.get(cap.actual.content))
  eq(parts[3].length,0);eq(parts[4],db.get(cap.premises.content))
  const records=new Map()
  for(const b of parts.slice(5,5+header.records)){
    const r=native(b,policy)
    records.set(r.key,r)
  }
  const objects=new Map(parts.slice(5+header.records).map(b=>[hash(b),b]))
  function get(k,type) {
    const record=records.get(k)
    eq(record?.name,type)
    return record.p
  }
  const design=canonical(parts[2])
  eq(design.method,scope.method)
  eq(design.environment,scope.environment)
  eq(design.features,['a','b']);eq(design.rank,10);eq(design.residual_df,8)
  const consumption=file(cap.consumed)
  const admission=file(execution.admission)
  const mask=Number(file(consumption.assignment).readUInt16LE())
  const keyed=file(cap.facts)
  eq(mask,keyed.mask)
  eq(consumption.admission,execution.admission)
  eq(admission.proof,execution.proof)
  const proof=file(execution.proof)
  eq(proof.version,'measurement.proof/4')
  eq(proof.manifest,admission.manifest.content)
  eq(proof.audits.map(v=>[v.logical_dtype,v.exact_storage,v.transformed]),[['uint64',true,false]])
  eq(file(admission.receipt).proof,execution.proof.content)
  eq(subject.assignment,consumption.assignment.content);eq(subject.receipt,admission.receipt.content)
  const node=file(admission.manifest).nodes[0]
  eq(node.matrix.content,admission.matrix.content)
  const source=follow('SourceRecord',admission.source)
  const ref=follow('ObjectReference',source.original)
  eq(ref.content_sha256,node.matrix.content)
  eq(follow('FormatSchema',ref.format_schema).name,'u64')
  const att=native(Buffer.from(node.attestation),policy)
  const pub=follow('PublicKey',admission.key)
  eq(att.name,'Attestation');eq(att.p.public_key_id,admission.key)
  eq(att.p.actor_id,source.actor_id)
  const nativeEnvelope=(kind,payload)=> {
    const schema_version='urn:devharness:v3:'+kind+':1'
    const envelope={clinical_release_allowed:false,payload,privacy_domain_id:policy.domain,
      schema_version,workspace_id:policy.workspace,workspace_mode:'public_only'}
    return hash(schema_version,'\0',jcs(envelope))
  }
  eq(nativeEnvelope('SourceAttestation',{source:admission.source,object:source.original,
    assay:node.assay,layer:node.matrix.layer,kind:node.kind}),att.p.subject)
  const {signature,...unsigned}=att.p
  const msg=Buffer.concat([Buffer.from('devharness.ed25519/3\0urn:devharness:v3:UnsignedAttestation:1\0'),
    bytes(nativeEnvelope('UnsignedAttestation',unsigned))])
  const publicKey=createPublicKey({key:bytes('302a300506032b6570032100'+pub.key),type:'spki',format:'der'})
  assert(verify(null,msg,publicKey,bytes(signature)))
  const result=file(item.evidence).rows
  eq(header.results.length,result.length)
  for (const [j,key] of header.results.entries()){
    const feature=get(key,'FeatureResult')
    const fit=get(feature.diagnostics_digest,'FitDiagnostics')
    const evidence=get(get(fit.evidence,'Diagnostics').evidence[0],'Evidence')
    const obj=get(evidence.artifact,'ObjectReference')
    const detail=canonical(objects.get(obj.content_sha256))
    eq(fit.fallback,'none');eq(detail.design,cap.actual.content)
    eq(detail.attempt,start.attempt);eq(detail.hypothesis,feature.hypothesis_digest)
    eq(get(detail.hypothesis,'Hypothesis').feature,feature.feature_id)
    eq(detail.details.premises,cap.premises.content)
    eq(result[j],{feature:feature.feature_id,hypothesis:detail.hypothesis,
      status:feature.status,effect:feature.effect,p:feature.p_value,q:feature.q_bh,
      holm:feature.adjusted_p_holm,convergence:feature.convergence_status,
      reason:feature.reason_code,diagnostic:detail.details})
  }
  return {design,result,mask}
}

// Rational order and full denominator. Only the final display uses binary64.
const cmp=([a,b],[c,d])=>Number(BigInt(a)*BigInt(d)-BigInt(b)*BigInt(c))
const min=(x,y)=>cmp(x,y)<0?x:y
const max=(x,y)=>cmp(x,y)>0?x:y
function adjust(keys,rows) {
  eq(new Set(keys).size,keys.length)
  eq(rows.map(r=>r.key).sort(),[...keys].sort())
  const m=keys.length
  const ranked=rows.map(({key,p})=>({key,p:p??[1,1]})).sort((a,b)=>
    cmp(a.p,b.p)||(a.key<b.key?-1:1))
  const byKey=new Map()
  for(const [i,v] of ranked.entries()) {
    const holm=ranked.slice(0,i+1).reduce((x,{p:[a,b]},j)=>max(x,fraction(a*(m-j),b)),[0,1])
    const q=ranked.slice(i).reduce((x,{p:[a,b]},j)=>min(x,fraction(m*a,b*(i+j+1))),[1,1])
    byKey.set(v.key,[q,min(holm,[1,1])])
  }
  return rows.map(r=>r.p===null?[null,null]:byKey.get(r.key))
}

function verifyExact(measured,mask,trace,comparison,check) {
  const {result}=measured
  const partial=check.detected!==null
  const reference=partial?[[1,1],[1,512]]:[[1,1],[1,1]]
  const keys=result.map(x=>x.hypothesis)
  const adjusted=adjust(keys,keys.map((key,i)=>({key,p:reference[i]})))
  eq(measured.mask,mask);eq(trace.mask,mask);eq(trace.disposition,'REBUILT')
  eq(comparison.missing_effect,'INAPPLICABLE');eq(check.effect_error,null)
  eq(result.length,2);eq(trace.results.length,2);eq(comparison.features.length,2)
  let n=0
  for(const [j,actual] of result.entries()) {
    const {feature,diagnostic}=actual
    const ref=trace.results[j],p=reference[j]
    const [q,holm]=adjusted[j]
    const t=partial&&j===1?1:0
    eq(ref,{feature,hypothesis:keys[j],extreme:512/p[1],minimum:p,statistic:String(t),support:512,p,q,holm,reason:null})
    eq(actual.status,'estimated');eq(actual.effect,t);eq(actual.convergence,'exact')
    eq(actual.p,p[0]/p[1]);eq(actual.q,q[0]/q[1]);eq(actual.holm,holm[0]/holm[1])
    eq(diagnostic.statistic,String(t));eq(diagnostic.support,512)
    eq(diagnostic.minimum_with_ties,t?'1/512':'1')
    eq(diagnostic.p_exact,t?'1/512':'1')
    const rejected=cmp(holm,comparison.threshold)<=0
    n+=Number(rejected)
    eq(comparison.features[j],{feature,component:true,diagnostic:true,threshold:true,family:true,rejected})
  }
  eq(check.rejection_count,n);eq(n,Number(partial));eq(check.false_count,0)
  eq([check.slot_false,check.program_false,check.no_call,check.numerical_failure],[false,false,false,false])
  eq(check.omissions+check.exclusions,0)
}

function reconcileCensus(origins,reach) {
  const donors=new Set(),units=new Set(),blocks=new Set(),physical=new Map(),innovations=new Set()
  eq(origins.length,inv.length);eq(reach.length,inv.length)
  eq(lineage.links,[]);eq(lineage.reservation,inv.reservation);eq(lineage.partition,inv.partition)
  for(const [i,row] of origins.entries()){
    const o=opportunities[i],u=file(o.units),c=checks[i]
    eq(row.plan,ids.Plan);eq(row.opportunity,o.id)
    eq(row.namespace,file(scope.review_policy).namespace)
    eq(row.basis,"independent_fixture");eq(row.influences,[])
    eq(row.latent,u.latent);assert(row.latent.includes(row.innovation))
    assert(!innovations.has(row.innovation));innovations.add(row.innovation)
    eq(row.members.length,18);eq(u.members.length,9)
    eq(file(inv.membership)[i],{opportunity:o.id,members:u.members})
    eq(file(inv.relatedness)[i],{opportunity:o.id,blocks:u.members.map(x=>x.block),
                                latent:u.latent,related:[]})
    eq(file(inv.prior_use)[i],{opportunity:o.id,partition:inv.partition,prior:"fresh"})
    const admission=file(follow('Execution',c.execution).admission)
    const meta=new Map(file(admission.manifest).nodes[0].metadata.map(m=>[m.key,m]))
    for(const [index,pair] of u.members.entries()){
      const [a,b]=row.members.slice(2*index,2*index+2)
      eq([a.observation,b.observation],[pair.first,pair.second])
      eq(a.donor,b.donor)
      for(const [k,set] of [[a.donor,donors],[pair.unit,units],[pair.block,blocks]]){
        assert(!set.has(k));set.add(k)
      }
      for (const m of [a,b]) {
        eq(m.unit,pair.unit);eq(m.block,pair.block)
        for (const k of ["sample","specimen","library","aliquot"]) {
          eq(m[k],meta.get(m.observation)[k])
          if(m[k]!==null) {
            const identity=jcs([row.namespace,k,m[k]])
            if (physical.has(identity)) {
              assert(k==="specimen" || k==="aliquot")
              eq(physical.get(identity),a.donor)
            }
            physical.set(identity,a.donor)
          }
        }
      }
    }
    eq(reach[i],{opportunity:o.id,reached:true,attempted:true,complete:true,unavailable:0,
                  failed:0,filtered:0,no_call:false,fdp:fraction(c.false_count,Math.max(1,c.rejection_count))})
    eq(file(judgment.failures)[i],{opportunity:o.id,reasons:[]})
    eq(file(judgment.discrepancies)[i],{opportunity:o.id,discrepancies:[]})
  }
  eq(donors.size,54)
}
function checkCompleted(){
  reconcileCensus(lineage.rows,file(judgment.reach))
  const observed=[],history=[],judged=[],measured=[]
  const shards=indexed(seal.shard_index)
  const ledger=file(seal.accounting)
  const cells=file(judgment.totals)
  const origins=lineage.rows
  eq(new Set(origins.map(x=>x.acquisition)).size,6)
  eq(new Set(origins.flatMap(x=>x.latent)).size,6)
  for (const [i,o] of opportunities.entries()){
    eq(o.index,0);eq(o.cell,sortedCells[i].id)
    const shard=follow('Shard',shards[i]),[item]=file(shard.items)
    eq(item.opportunity,o.id);eq(ledger.winners[i],item.execution)
    const e=follow('Execution',item.execution), c=checks[i]
    eq(e.outcome,'COMPLETED');eq(c.execution,item.execution);eq(c.opportunity,o.id)
    const visible=file(o.blind_input)
    const captured=capture(e,i,item)
    const design=Object.fromEntries(table.design_projection.map(k=>[k,captured.design[k]]))
    const logical={plan:ids.Plan,cell:o.cell,index:0}
    const row={...logical,input:visible,design,outcome:e.outcome,rows:captured.result}
    const hist={...logical,item}
    eq(root('observations',[row]),shard.observation_root)
    eq(root('history',[hist]),shard.history_root)
    observed.push(row);history.push(hist);measured.push(captured)
    eq(c.detected,regime(o)%2?true:null);eq(c.covered,null)
    eq(cells[regime(o)],{cell:o.cell,opportunities:1,program:0,slot:0,detected:regime(o)%2,covered:0,numerical:0,
      no_call:0,omitted:0,exclusions:0})
  }
  eq(root('observations',observed),seal.observations_root)
  eq(root('history',history),seal.history_root)
  for(const [i,o] of opportunities.entries()){
    const c=checks[i],truth=file(c.truth),opened=file(c.reconstruction)
    eq(hash('devharness.qualification.truth/2\0',bytes(truth.nonce),jcs(truth)),o.truth_commitment)
    eq(hash('devharness.qualification.realization/2\0',bytes(truth.realization_nonce),jcs(o.blind_input)),o.realization_commitment)
    const origin=origins[i]
    eq(origin.schedule,hash('devharness.qualification.schedule/2\0',jcs([ids.Plan,o.cell,0,o.id,
       scope.generator.content,origin.innovation,origin.nuisance,truth.nonce,truth.potential])))
    eq(truth.nulls,[true,!Boolean(regime(o)%2)]);eq(truth.sentinel,regime(o)%2?'b':null)
    const seed=file(scope.stream_policy).seed
    for(const draw of truth.draws){
      const expected=hash(jcs([policy.domain,policy.lineage,plan.phase,1,ids.Plan,o.cell,0,draw.purpose,'1']))
      eq(draw.key,expected)
      const word=bytes(hash('devharness.qualification.draw/2\0',bytes(seed),bytes(expected),le(0))).readUInt32LE()
      eq(draw.words,[word])
      if(draw.purpose==='assignment')eq(truth.mask,word%512)
    }
    const counts=file(observed[i].input.content)
    eq(counts.readBigUInt64LE(),18n)
    for(const [j,member] of truth.potential.entries()){
      eq(member.control,[1,1]);eq(member.active,[1,1+regime(o)%2])
      const row=((truth.mask>>(j>>1))&1)===(j%2)?member.active:member.control
      for(let k=0;k<2;k++)eq(counts.readBigUInt64LE(8+16*j+k*8),BigInt(row[k]))
    }
    const compare=file(c.comparison)
    eq(compare.threshold,[1,[250,125,25][i>>1]])
    verifyExact(measured[i],truth.mask,opened,compare,c)
    const logical=hash(jcs([ids.Plan,o.cell,0,o.id]))
    judged.push({observations_root:seal.observations_root,opening:c.truth.content,check:{...c,execution:logical}})
  }
  eq(root('adjudication',judged),judgment.adjudication_root)
  return measured
}
const measured=checkCompleted()
console.log('verified six completed captures and all four roots')

function integer(desc) {
  const b=file(desc)
  assert(b.length && (b.length===1||b.at(-1)!==0))
  return Number(BigInt('0x'+Buffer.from(b).reverse().toString('hex')))
}
function enclosing(desc) {
  const x=file(desc),den=integer(x.denominator)
  assert(den && integer(x.low)<=integer(x.high))
  return [[integer(x.low),den],[integer(x.high),den]]
}
function limits(a,planning) {
  eq(a.decision,'HOLD')
  eq(a.plan,ids.Plan);eq(a.judgment,ids.Judgment)
  eq(planning.plan,ids.Plan);eq(planning.status,"INSUFFICIENT")
  eq(planning.n,plan.n)
  const roster=file(a.roster)
  const latest=file(file(seal.accounting).path).filter(row=>row.winner).at(-1).won
  assert(roster.instant>=latest)
  for(const s of roster.subjects) assert(latest<=s.issued && s.issued<=s.admitted && s.admitted<=roster.instant)
  assert(planning.searched_from<=plan.n && plan.n<=planning.cap)
  eq(planning.misses.length,21);eq(a.limits.length,21)
  for(const [i,limit] of a.limits.entries()) {
    const gate=plan.gates[i],proof=file(limit.exact_check)
    const power=gate.metric==='power'
    eq(proof.gate,limit.gate);eq(proof.gate,gate.id)
    eq(proof.plan,ids.Plan);eq(proof.status,'PROVED')
    eq(proof.target,gate.target);eq(proof.k,21);eq(proof.attempt,1)
    eq(proof.metric,gate.metric);eq(proof.n,1)
    eq(integer(proof.delta_denominator),840)
    const [n,d]=gate.target
    const cdf=[power?n:d-n,d]
    const [lo,hi]=enclosing(proof.right)
    assert(cmp(lo,cdf)<=0&&cmp(hi,cdf)>=0&&cmp(lo,[1,840])>0)
    eq([proof.cutoff,proof.left,limit.cutoff,proof.bad,limit.pass],[null,null,null,0,false])
    eq([limit.numerator,limit.denominator],[Number(power),1])
    eq(limit.bound,power?0.0011904761904761904:0.9988095238095238)
    eq(enclosing(planning.misses[i]),[[1,1],[1,1]])
  }
  eq(enclosing(planning.total),[[21,1],[21,1]])
}
limits(assessment,file(assessment.planning))
eq(close.disposition,'HOLD');eq(close.assessment,ids.Assessment)
const journal=file(close.log)
let retained='0'.repeat(64)
for(const [idx,event] of journal.entries()){
  eq(event.predecessor,retained);eq(event.sequence,idx+1)
  eq(event.cancelled,false)
  retained=hash('event/2\0',jcs(event))
}
eq(retained,floor.retained);eq(floor.closed,ids.Closure)
for(const [idx,subject] of file(assessment.roster).subjects.entries()){
  const roster=file(assessment.roster)
  eq(subject.actor,file(roster.policy).assessors[idx])
  eq(subject.prefix,hash('devharness.qualification.review/2\0',jcs([
    policy.domain,policy.workspace,policy.account,ids.Plan,ids.Debit,ids.ObservationSeal,
    ids.Judgment,roster.policy,roster.purpose,subject.actor,subject.key,subject.issued,subject.admitted])))
}
for(const input of data('arithmetic.json')){
  const {ids,order,p,q,holm,cut}=input
  const parts=order.map(k=>({key:k,p:p[ids.indexOf(k)]}))
  const ranked=adjust(ids,parts)
  eq(ranked,order.map(k=>[q[ids.indexOf(k)],holm[ids.indexOf(k)]]))
  eq(ranked.filter(([,a])=>a!==null&&cmp(a,cut)<=0).length,input.rejections)
}
eq(5/1536,0.0032552083333333335)
for(const mutation of data('mutations.json')){
  const loc=checks.findIndex(c=>c.detected)
  const obs=structuredClone(measured[loc])
  const check=structuredClone(checks[loc]),trace=structuredClone(file(check.reconstruction))
  const comparison=structuredClone(file(check.comparison))
  const a=structuredClone(assessment),planning=structuredClone(file(a.planning))
  Object.assign(({trace:trace.results[1],check,comparison,assessment:a,limit:a.limits[0],planning})[mutation.role],mutation.values)
  assert.throws(()=>{
    verifyExact(obs,obs.mask,trace,comparison,check)
    limits(a,planning)
  }, undefined, mutation.case)
}
for(const [rule,bad] of [['D','x'],['U',true],['P',0],['U',2**53],['B',0],['Q','2/4'],
   ['I',policy.account.toUpperCase().replace('4','0')],['R',[2,2]],['^S',['z','b']],['^S',['a','a']],
   ['Reason','UNKNOWN_SUCCESS'],['F',Infinity],['+U',[]],['=NONE','OK']]){
  assert.throws(()=>shape(rule,bad))
}
const reused=structuredClone(lineage.rows)
for(const m of reused[1].members.slice(0,2))m.donor=reused[0].members[0].donor
assert.throws(()=>reconcileCensus(reused,file(judgment.reach)))
const reach=structuredClone(file(judgment.reach))
reach[checks.findIndex(c=>c.detected)].fdp=[1,1]
assert.throws(()=>reconcileCensus(lineage.rows,reach))
assert.throws(()=>limits(assessment,{...file(assessment.planning),n:2}))
console.log('verified 21 nonpassing bounds, 5 arithmetic cases, 15 mutations and 14 syntax refusals')
