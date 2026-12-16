import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

function report(change=()=>{}) {
  const html=readFileSync(new URL('../eth_execution_template.html',import.meta.url),'utf8');
  const ui=Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(([,id])=>[id,{setAttribute(k,v){this[k]=v}}]));
  const a=Date.UTC(2025,0,3), b=Date.UTC(2025,1,1), minute=60000;
  const trade={signal:b-5*minute,entry:b,exit:b+720*minute,price:2020,trigger:2020.03,exitPrice:2001,
    q:1,partAt:b+15*minute,partPrice:1988.11,partQ:.5,target:1988,stop:2052,direction:'short',
    net:23,reason:'timeout',fees:1.2,slip:.43,funded:-.31,explanation:'回踩 <确认>',pullback:true,
    bars:Array.from({length:156},(_,i)=>[b+(i-12)*5*minute,2020,2021,2018,2019])};
  const first={...trade,entry:a,exit:a+minute,explanation:'原突破',direction:'long',net:-5,
    trigger:null,partAt:null,partPrice:null,partQ:0,target:2052,stop:1988,reason:'stop',bars:null};
  const r={n:2,net:18,dd:4.6,wins:1,daily:.1,w5:-5,signals:129,touches:48,activeDays:2,
    extraN:1,extraNet:23,extraW3:0,months:[{month:'2025-01',net:-5,entries:1,complete:false},
      {month:'2025-02',net:23,entries:1,complete:true},{month:'2025-03',net:0,entries:0,complete:true}],trades:[first,trade]};
  const data={selected:'joint',labels:{base:'基准',joint:'组合'},cases:{base:'正常',fee:'加费'},
    windows:{review:{start:'2025-01-03',end:'2025-04-01',results:{
      joint:{base:r,fee:{...r,net:-9,trades:[first]}},base:{base:{...r,net:45},fee:{unavailable:'缺少行情'}}}},
      dev:{start:'2021-01-01',end:'2025-01-01',results:{joint:{base:{...r,net:4,trades:[],months:[]}}}}}};
  change(data);
  vm.runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1].replace('__ETH_EXECUTION__',()=>JSON.stringify(data)),
    {document:{getElementById:id=>ui[id]}});
  return ui;
}
const choose=(el,value)=>{el.value=value;el.onchange()};
test('default selection and UTC exclusive end update with plan and period',()=>{
  const ui=report();
  assert.match(ui.range.textContent,/2025-03-31/);
  assert.match(ui.summary.innerHTML,/\+18\.00 U/);
  assert.match(ui.summary.innerHTML,/-5\.00 U/);
  assert.match(ui.frequency.textContent,/129.*48/);
  assert.match(ui.comparison.innerHTML,/\+45\.00 U/);
  choose(ui.period,'dev');
  assert.match(ui.range.textContent,/2024-12-31/);
  assert.match(ui.summary.innerHTML,/\+4\.00 U/);
  assert.doesNotMatch(ui.months.innerHTML,/2025-02/);
});
test('selected fill uses real split price and close trigger, plus a narrower entry view',()=>{
  const ui=report();
  choose(ui.month,'2025-02');
  assert.match(ui.explanation.innerHTML,/回踩 &lt;确认&gt;/);
  assert.match(ui.events.innerHTML,/1988\.11/);
  assert.match(ui.chart.innerHTML,/2020\.03/);
  assert.match(ui.chart.innerHTML,/2052\.00/);
  assert.match(ui.chart.innerHTML,/做空/);
  const full=ui.chart.innerHTML;
  choose(ui.view,'entry');
  assert.ok(ui.chart.innerHTML.length<full.length);
  assert.doesNotMatch(ui.chart.innerHTML,/NaN|Infinity|undefined/);
  choose(ui.month,'2025-01');
  assert.match(ui.explanation.innerHTML,/原突破/);
  assert.equal(ui.chart.innerHTML,'');
  assert.doesNotMatch(ui.events.innerHTML,/1988\.11/);
  choose(ui.month,'2025-03');
  assert.doesNotMatch(ui.explanation.innerHTML,/原突破|确认/);
});
test('a missing condition clears stale profit, trade prices and candles',()=>{
  const ui=report();
  choose(ui.scenario,'fee');
  assert.match(ui.summary.innerHTML,/-9\.00 U/);
  assert.equal(ui.chart.innerHTML,'');
  choose(ui.plan,'base');
  assert.match(ui.summary.innerHTML,/缺少行情/);
  assert.doesNotMatch(ui.events.innerHTML+ui.summary.innerHTML,/2020|-9\.00 U|NaN/);
});

test('a trade without a trigger only shows its actual fills, with no stale split marker',()=>{
  const ui=report(data=>{
    const [first,trade]=data.windows.review.results.joint.base.trades;
    first.bars=trade.bars.slice(0,13).map(([ts,...v])=>[ts-trade.entry+first.entry,...v]);
  });
  ui.next.onclick();
  assert.match(ui.chart.innerHTML,/做多/);
  assert.doesNotMatch(ui.chart.innerHTML,/原触发|分批止盈|NaN/);
  ui.prev.onclick();
  choose(ui.view,'part');
  assert.match(ui.ohlc.textContent,/00:15/);
  ui.chart.onkeydown({key:'ArrowRight',preventDefault(){}});
  assert.match(ui.ohlc.textContent,/00:20/);
});

test('clickable monthly and scheme rows change the rendered execution',()=>{
  const ui=report();
  ui.months.onclick({target:{dataset:{key:'2025-01'}}});
  assert.match(ui.explanation.innerHTML,/原突破/);
  ui.comparison.onclick({target:{dataset:{key:'base'}}});
  assert.match(ui.summary.innerHTML,/\+45\.00 U/);
  assert.match(ui.explanation.innerHTML,/原突破/);
});

test('comparison reconciles the same signals and identifies the review decision',()=>{
  const ui=report(data=>{
    const w=data.windows.review;
    w.checks={base:{primary:true,frequency:true},allShock:{primary:false,frequency:false}};
    w.results.joint.base.compare={common:1,commonDelta:-10,improvedPrice:1,new:1,newNet:12,missed:1,missedNet:29,newDays:1,lostDays:2};
  });
  assert.match(ui.verdict.textContent,/保留原突破/);
  assert.match(ui.matched.textContent,/基准.*-27.00 U.*共同.*1.*-10.00 U.*新增.*12.00 U.*缺少.*29.00 U/);
  choose(ui.plan,'base');
  assert.equal(ui.matched.textContent,'');
});

test('monthly exploration shows which rules governed each signal',()=>{
  const ui=report(data=>{
    data.labels.rolling='按月选择';
    const runs=data.windows.review.results;
    runs.rolling={base:{...runs.joint.base,trades:[{...runs.joint.base.trades[1],applied:'base'}]}};
  });
  choose(ui.plan,'rolling');
  assert.match(ui.explanation.innerHTML,/当月方案.*基准/);
});

test('the exploratory view can share a chart and match the same signal to baseline',()=>{
  const ui=report(data=>{
    data.featured='space';
    data.labels.space='按空间减仓（探索）';
    const w=data.windows.review, t=w.results.base.base.trades[1];
    w.charts={c1:t.bars};
    w.results.space={base:{...w.results.joint.base,trades:[{...t,bars:null,chart:'c1',obstacle:true,
      barrier:2005,net:43,accountPct:3.21,target:1970}]}};
  });
  assert.equal(ui.plan.value,'space');
  assert.match(ui.chart.innerHTML,/做空.*|2005.00/);
  assert.match(ui.chart.innerHTML,/波段价 2005.00/);
  assert.match(ui.twin.textContent,/基准.*1988.00.*23.00 U/);
  assert.match(ui.events.innerHTML,/3.21%/);
  choose(ui.scenario,'fee');
  assert.equal(ui.chart.innerHTML,'');
  assert.equal(ui.twin.textContent,'');
});

test('overlapping positions are compared together and cleared when switching to baseline',()=>{
  const ui=report(data=>{
    const r=data.windows.review.results.joint.base;
    r.compare={common:1,commonDelta:-10,improvedPrice:1,new:1,newNet:12,missed:1,missedNet:29,newDays:1,lostDays:2,
      episodes:{groups:4,start:Date.UTC(2025,0,3),end:Date.UTC(2025,0,4),relative:4.2,withoutBest:-.1,withoutThree:-3.2}};
  });
  assert.match(ui.blocks.textContent,/4 组.*\+4.20%.*2025-01-03.*-0.10%.*-3.20%/);
  choose(ui.plan,'base');
  assert.equal(ui.blocks.textContent,'');
});

test('paired limit order uses the same target rule for baseline and shows the comparison fill',()=>{
  const ui=report(data=>{
    const runs=data.windows.review.results;
    data.labels.mid='同目标市价';
    data.labels.midLimit='同目标限价';
    data.references={midLimit:'mid'};
    runs.mid={base:{...runs.joint.base,net:9}};
    runs.midLimit=runs.joint;
  });
  choose(ui.plan,'midLimit');
  assert.match(ui.matched.textContent,/同目标市价.*\+9.00 U/);
  assert.match(ui.twin.textContent,/同目标市价.*1988.11/);
});

test('development-only diagnostics keep extra PnL distinct from account PnL across changes',()=>{
  const ui=report(data=>{
    data.screen=[{label:'回踩',case:'base',net:1,w3:-2,n:10,activeDays:8,passed:false}];
    data.frequency=[{label:'原增频',case:'base',n:20,net:15.01,extraN:11,extraNet:-6.31,extraCosts:4.25}];
    data.windows.review.results.joint.base.trades[1].fallback=true;
  });
  assert.match(ui.audits.innerHTML,/原增频.*-6.31 U.*\+15.01 U/);
  assert.match(ui.screens.innerHTML,/回踩.*-2.00 U.*未通过/);
  assert.match(ui.events.innerHTML,/市价补救/);
  choose(ui.period,'dev');
  assert.match(ui.audits.innerHTML,/原增频.*-6.31 U.*\+15.01 U/);
  assert.doesNotMatch(ui.events.innerHTML,/市价补救/);
});
