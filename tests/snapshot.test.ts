import { strict as assert } from 'node:assert';
import { calculateSnapshot } from '../lib/snapshot';
const point=(date:string,close:number|null,marketCap:number|null)=>({date,close,marketCap});
const data={asOf:'2026-01-05',source:'test',generatedAt:'test',sessions:['2025-12-31','2026-01-02','2026-01-05'],histories:{
  NVDA:[point('2025-12-31',100,1000),point('2026-01-02',110,1100),point('2026-01-05',99,990)],
  AMD:[point('2025-12-31',50,500),point('2026-01-05',55,550)],
  'I:NDX':[point('2025-12-31',100,null),point('2026-01-02',102,null),point('2026-01-05',103,null)]
}};
const s=calculateSnapshot(data);
assert(Math.abs(s.quotes.NVDA.returns['1D']!+0.1)<1e-10);
assert(Math.abs(s.quotes.NVDA.returns.YTD!+0.01)<1e-10);
assert.equal(s.quotes.AMD.returns.YTD,null);
assert.equal(s.core.returns['1D'],undefined);
assert.equal(s.groups.gpu.returns['1D'],undefined);
assert.equal(s.groups.gpu.breadth,0);
assert.equal(s.groups.gpu.breadthValid,1);
assert(Math.abs(s.benchmarks.NDX.returns.YTD!-0.03)<1e-10);
assert.equal(s.benchmarks.SOX.returns['1D'],null);
assert.throws(()=>calculateSnapshot({...data,asOf:'2026-01-06'}));
console.log('OK: session-aligned returns, missing data, benchmarks and sector breadth');

const ds=['2026-12-16','2026-12-17','2026-12-18','2026-12-21','2026-12-22','2026-12-23'];
const tick=['NVDA','AMD','AVGO','MRVL'];
const wh: Record<string,ReturnType<typeof point>[]>={};
for(const t of tick) wh[t]=ds.map((d,i)=>point(d,t==='NVDA'?100*Math.pow(1.1,i):100,9999));
const weights={asOf:ds.at(-1)!,method:'massive-verified-archive-prior-close-v1',days:ds.slice(0,-1),weights:Object.fromEntries(ds.slice(0,-1).map(d=>[d,Object.fromEntries(tick.map(t=>[t,{cap:t==='NVDA'?3:1,path:'test',retrieved:'test'}]))]))};
const wd={asOf:ds.at(-1)!,source:'test',generatedAt:'test',sessions:ds,histories:wh};
const weighted=calculateSnapshot(wd,weights);
assert(Math.abs(weighted.groups.gpu.returns['1D']!-0.05)<1e-10);
assert(Math.abs(weighted.groups.gpu.returns['5D']!-(Math.pow(1.05,5)-1))<1e-10);
assert.equal(weighted.groups.gpu.returns['10D'],null);
assert.equal(weighted.groups.gpu.returns['20D'],null);
assert.equal(weighted.sectors.hardware.returns['1D'],null); // incomplete broader membership
assert.equal(weighted.sectors.emerging,undefined);
const missing=structuredClone(weights); delete missing.weights[ds[0]].MRVL;
const gaps=calculateSnapshot(wd,missing);
assert.equal(gaps.groups.gpu.returns['5D'],null);
assert(Math.abs(gaps.groups.gpu.returns['1D']!-0.05)<1e-10);
assert.throws(()=>calculateSnapshot(wd,{...weights,asOf:'2026-12-24'}));
console.log('OK: sector prior-session weighted compounding, missing weights and incomplete membership');
