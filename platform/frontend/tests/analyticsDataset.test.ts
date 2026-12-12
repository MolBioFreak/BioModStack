import { test } from 'node:test';
import assert from 'node:assert/strict';
import { prepareTable, pairAudit, collectModels, referencePages } from '../src/features/projectAnalytics/analyticsDataset';
const text = `job_id	name	variant	pair	species	value
j1	b	B	p2	s1	2
j2	a	A	p1	s1	0
j1	c	A	p2	s1	4
j2	d	B	p1	s1	6
other	x	B	p3	s1	7`;
const mapping = {label:'name',group:'variant',pair:'pair',block:'species',metrics:['value'],collapse:false};
test('keyed rows preserve targets, zeros, source membership and deliberate collapse',()=>{
 const data=prepareTable(text,mapping,['j1','j2']);
 assert.equal(data.excluded,1);assert.equal(data.rows.length,4);
 assert.equal(pairAudit(data.rows).matched,2);
 assert.equal(pairAudit([...data.rows,data.rows[0]]).ambiguous,1);
 const d=prepareTable(text,{...mapping,pair:'species',collapse:true},['j1','j2']);
 assert.equal(pairAudit(d.rows).matched,1);
 assert.equal(d.rows.find(r=>r.group==='B')?.metrics.value,4);
 assert.equal(d.rows.find(r=>r.group==='A')?.metrics.value,2);
 assert.deepEqual(d.rows[0].source_job_ids,['j1','j2']);
});
test('reference pages cover every non-reference exactly once including tail',()=>{
 for(const size of [1,24,25,250,251,500,501,1112]){
  const ids=Array.from({length:size},(_,i)=>String(i));const ref=ids[size-1];
  const parts=referencePages(ids,ref,250);
  assert.ok(parts.every(part=>part[0]===ref && part.length<=250));
  assert.deepEqual(parts.flatMap(part=>part.slice(1)),ids.slice(0,-1));
 }
});
test('read every page without mutating the first result',async()=>{
 const first={models:[1],models_total:3,models_offset:0};
 assert.deepEqual((await collectModels(first,async offset=>({...first,models_offset:offset,models:[offset+1]}))).models,[1,2,3]);
 assert.deepEqual(first.models,[1]);
 await assert.rejects(()=>collectModels(first,async()=>first),/page/);
});
