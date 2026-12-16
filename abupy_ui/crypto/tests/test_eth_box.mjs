import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

function page(includeFull=false){
  const a=Date.UTC(2025,0,31,23,50), b=Date.UTC(2025,1,1);
  const order=(entry,source,net)=>({signal:entry-300000,entry,exit:entry+1200000,source,net,reduced:source==="breakout",
    price:2020,target:2040,stop:2000,direction:'long',explanation:source==='box'?'回踩 <确认>':'原突破',
    fees:1.1,slip:.5,funded:-.4,riskPct:1.25,accountPct:.3,reason:'timeout'});
  const r={n:2,wins:2,activeDays:2,net:14,dd:6.4,extraN:1,extraNet:10,extraW3:0,lowerN:1,
    months:[{month:'2025-01',complete:false,net:4},{month:'2025-02',complete:true,net:10}],
    trades:[order(a,'breakout',4),order(b,'box',10)],
    compare:{commonDelta:1,common:1,new:1,newNet:10,missed:1,missedNet:6,episodes:{withoutThree:-2.1}}};
  const mid={...r,net:9,extraN:0,extraNet:0,trades:[r.trades[0]],compare:null};
  const review={start:'2025-01-03',end:'2026-12-14',
    results:{mid:{base:mid,allShock:{...mid,net:22}},mixed:{base:r,allShock:{...r,net:7}},
      box:{base:{...r,net:35},allShock:{unavailable:'缺少行情'}}},
    conflicts:{base:[{hit:a,entry:b,source:'box',status:'持仓中',direction:'long',net:6,otherNet:10}]},
    overlap:{base:[{label:'核心在仓',n:2,net:31,gross:34,cost:3,w3:-5}],allShock:[]}};
  const data={labels:{mid:'原核心',box:'仅箱体',mixed:'合并'},cases:{base:'正常',allShock:'三项叠加'},
    windows:{review,dev:{start:'2021-01-01',end:'2025-01-01',results:{mid:{base:mid}}}}};
  if(includeFull)data.windows.full={...review,start:'2021-01-01',results:{mid:{base:mid},mixed:{base:{...r,net:104}}}};
  const html=readFileSync(new URL('../eth_box_template.html',import.meta.url),'utf8');
  const ui=Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(([,id])=>[id,{}]));
  vm.runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1].replace('__ETH_BOX__',()=>JSON.stringify(data)),
    {document:{getElementById:id=>ui[id]}});
  return ui;
}
const choose=(el,value)=>{el.value=value;el.onchange()};
const click=(el,key)=>el.onclick({target:{dataset:{key}}});

test('separate overlap study does not contaminate the actual wallet delta',()=>{
  const ui=page();
  assert.equal(ui.plan.value,'mixed');
  assert.match(ui.range.textContent,/2026-12-13/);
  assert.match(ui.comparison.innerHTML,/\+14\.00 U/);
  assert.match(ui.comparison.innerHTML,/\+5\.00 U/);
  assert.match(ui.comparison.innerHTML,/\+10\.00 U/);
  assert.match(ui.matching.textContent,/-2\.10%/);
  assert.match(ui.overlap.innerHTML,/核心在仓.*\+31\.00 U/);
  assert.doesNotMatch(ui.comparison.innerHTML,/31\.00 U/);
  click(ui.comparison,'mid');
  assert.doesNotMatch(ui.trades.innerHTML,/回踩/);
  assert.match(ui.overlap.innerHTML,/31\.00 U/);
});
test('UTC opening month and source filter intersect, with signed funding and escaped explanations',()=>{
  const ui=page();
  click(ui.months,'2025-01');
  assert.match(ui.trades.innerHTML,/原突破/);
  assert.doesNotMatch(ui.trades.innerHTML,/回踩/);
  choose(ui.source,'box');
  assert.doesNotMatch(ui.trades.innerHTML,/原突破|回踩/);
  choose(ui.month,'2025-02');
  assert.match(ui.trades.innerHTML,/回踩 &lt;确认&gt;/);
  assert.match(ui.trades.innerHTML,/-0\.40 U/);
});
test('changing period or case refreshes the matching baseline and clears unavailable data',()=>{
  const ui=page();
  choose(ui.scenario,'allShock');
  assert.match(ui.comparison.innerHTML,/-15\.00 U/);
  assert.doesNotMatch(ui.overlap.innerHTML,/31\.00 U/);
  choose(ui.plan,'box');
  assert.match(ui.comparison.innerHTML,/缺少行情/);
  assert.doesNotMatch(ui.months.innerHTML+ui.trades.innerHTML,/2025-01|回踩/);
  choose(ui.period,'dev');
  assert.match(ui.range.textContent,/2024-12-31/);
  assert.doesNotMatch(JSON.stringify(ui),/NaN|Infinity|undefined/);
});

test('continuous window is offered only when present and keeps review as default',()=>{
  assert.doesNotMatch(page().period.innerHTML,/连续期/);
  const ui=page(true);
  assert.match(ui.period.innerHTML,/连续期/);
  assert.equal(ui.period.value,'review');
  choose(ui.period,'full');
  assert.match(ui.range.textContent,/2021-01-01 至 2026-12-13/);
  assert.match(ui.comparison.innerHTML,/\+104\.00 U/);
});

test('reports the effect on the whole account and can isolate reduced trades',()=>{
  const ui=page();
  assert.match(ui.effect.textContent,/\+5\.00 U/);
  choose(ui.source,'reduced');
  assert.match(ui.trades.innerHTML,/原突破/);
  assert.doesNotMatch(ui.trades.innerHTML,/回踩/);
  choose(ui.plan,'box');
  choose(ui.scenario,'allShock');
  assert.equal(ui.effect.textContent,'');
});

test('missed orders are tied to the mixed comparison and cleared when absent',()=>{
  const ui=page();
  assert.match(ui.conflicts.innerHTML,/持仓中.*箱体.*\+10\.00 U/);
  choose(ui.plan,'mid');
  assert.equal(ui.conflicts.innerHTML,'');
  choose(ui.plan,'mixed');
  choose(ui.scenario,'allShock');
  assert.equal(ui.conflicts.innerHTML,'');
});
