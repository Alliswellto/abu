import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import vm from 'node:vm';

const start = Date.UTC(2025, 0, 3), minute = 60000;
function fixture() {
  const a = {symbol:'BTC', direction:'long', entry:start, exit:start+15*minute, reason:'stop',
    price:100, stop:97, target:103, exitPrice:96.95, partAt:null, net:-3.45, source:'breakout'};
  const b = {symbol:'ETH', direction:'short', entry:start+120*minute, exit:start+180*minute,
    price:201, stop:204, target:198, partAt:start+135*minute, partPrice:198.12, exitPrice:201.1,
    reason:'floor', net:6.78, source:'breakout'};
  const horizon={n:2, favorable:1, adverse:1, flat:0};
  const summary={n:2, m15:horizon, m60:horizon, max:horizon, stop:{n:1, entry:1, target:1, complete:1},
    partial:{n:1, backToEntry:1, medianGivebackU:4.25, givebackU:4.25}};
  const rows=[{...a, postStop:{entryAt:start+26*minute, targetAt:start+45*minute}},
    {...b, runner:{backToEntry:true, givebackU:4.25}}];
  const candles=({entry,exit,price})=>Array.from({length:12+(exit-entry)/(5*minute)},(_,i)=>[
    entry+(i-12)*5*minute,price,price+1,price-1,price+.5]);
  const base={net:3.33, daily:2/710, n:2, dd:14.3, trades:[a,b], w5:-3.45};
  return {labels:{base:'原策略',joint:'联合方案'}, cases:{base:'正常', fee:'加费', late:'参考滞后'},
    selected:'joint',audit:{summary,rows}, bars:[candles(a),candles(b)],
    results:{base:{base,fee:{...base,net:-1}},joint:{base:{...base,net:19.95,dd:13.1},
      fee:{...base,net:-9.47},late:{unavailable:'缺失标记价'}}}};
}

function open(data=fixture()) {
  const file=readFileSync(new URL('../tactics_template.html',import.meta.url),'utf8');
  const nodes=Object.fromEntries([...file.matchAll(/ id="([^"]+)"/g)].map(([,id])=>
    [id,{setAttribute(name,value){this[name]=value}}]));
  const script=file.match(/<script>([\s\S]*?)<\/script>/)[1];
  vm.runInNewContext(script.replace('__TACTICS__',JSON.stringify(data)), {
    document:{getElementById:id=>nodes[id]}
  });
  return nodes;
}
function choose(node,value){node.value=value;node.onchange()}

test('filtering a stop and a protected runner updates candles, direction, price levels and events',()=>{
  const ui=open();
  choose(ui.filter,'stop');
  assert.match(ui.chart.innerHTML,/做多/);
  assert.match(ui.chart.innerHTML,/97\.00/);
  assert.match(ui.events.innerHTML,/-3\.45 U/);
  assert.match(ui.insight.innerHTML,/00:45/);
  choose(ui.filter,'floor');
  assert.match(ui.chart.innerHTML,/做空/);
  assert.match(ui.chart.innerHTML,/减半/);
  assert.match(ui.events.innerHTML,/198\.12/);
  assert.match(ui.insight.innerHTML,/4\.25 U/);
  assert.doesNotMatch(ui.chart.innerHTML,/NaN|Infinity|undefined/);
});

test('changing plan or execution stress never substitutes a different trade in the audit',()=>{
  const ui=open();
  choose(ui.filter,'all');
  choose(ui.trade,'1');
  const chart=ui.chart.innerHTML;
  assert.match(ui.compare.innerHTML,/\+19\.95 U/);
  choose(ui.scenario,'fee');
  assert.match(ui.compare.innerHTML,/-9\.47 U/);
  choose(ui.plan,'base');
  assert.match(ui.compare.innerHTML,/-1\.00 U/);
  assert.doesNotMatch(ui.compare.innerHTML,/-9\.47 U/);
  assert.equal(ui.chart.innerHTML,chart);
});

test('unavailable results and empty case lists clear stale values',()=>{
  const data=fixture();
  data.audit.rows.length=1;
  const ui=open(data);
  choose(ui.scenario,'late');
  assert.match(ui.compare.innerHTML,/缺失标记价/);
  choose(ui.filter,'floor');
  assert.doesNotMatch(ui.chart.innerHTML+ui.events.innerHTML+ui.insight.innerHTML,/BTC|3\.45|NaN|undefined/);
  choose(ui.filter,'stop');
  assert.match(ui.events.innerHTML,/-3\.45 U/);
});

test('keyboard cursor advances a single candle and view changes retain transaction details',()=>{
  const ui=open();
  choose(ui.filter,'floor');
  assert.match(ui.ohlc.textContent,/02:00/);
  ui.chart.onkeydown({key:'ArrowRight',preventDefault(){}});
  assert.match(ui.ohlc.textContent,/02:05/);
  assert.match(ui.chart.innerHTML,/cursor/);
  choose(ui.view,'part');
  assert.match(ui.ohlc.textContent,/02:15/);
  assert.match(ui.events.innerHTML,/198\.12/);
});

test('an older 710-day report hides the four-year block',()=>{
  assert.equal(open().four.hidden,true);
});

test('four-year plans preserve interim milestones, independent balances and missing scenarios',()=>{
  const data=fixture();
  const normal={net:2100,dd:23.4,n:16,first3000:Date.UTC(2021,1,1),first2100:Date.UTC(2021,0,10),
    months:[{month:'2021-01',complete:true,close:2200,net:1500,pct:214.29,dd:9.32}]};
  const stress={net:700,dd:28.4,n:13,first3000:null,first2100:null,months:[]};
  const missing={unavailable:'历史缺失'};
  data.four={periods:{dev:'2021–2024',recent:'最近四年'},labels:{joint:'连续复核',pivot:'波段'},
    results:{dev:{joint:{base:normal,allShock:stress},pivot:{base:stress,allShock:missing}},
      recent:{joint:{base:missing,allShock:missing}}}};
  const ui=open(data), prior=ui.chart.innerHTML;
  assert.equal(ui.four.hidden,false);
  assert.equal(ui.fourPeriod.value,'dev');
  assert.match(ui.fourSummary.innerHTML,/月均净额 \+43\.75 U/);
  assert.match(ui.fourSummary.innerHTML,/2800\.00 U/);
  assert.match(ui.fourSummary.innerHTML,/4\.00 倍/);
  assert.match(ui.fourSummary.innerHTML,/2021-02-01/);
  assert.match(ui.fourSummary.innerHTML,/期末低于/);
  assert.match(ui.fourSummary.innerHTML,/1400\.00 U/);
  assert.match(ui.fourSummary.innerHTML,/未达到/);
  assert.match(ui.fourMonths.innerHTML,/2021-01/);
  assert.doesNotMatch(ui.fourCurve.innerHTML,/NaN|Infinity/);
  choose(ui.fourPlan,'pivot');
  assert.match(ui.fourSummary.innerHTML,/历史缺失/);
  choose(ui.fourPeriod,'recent');
  assert.doesNotMatch(ui.fourSummary.innerHTML+ui.fourMonths.innerHTML,/2021-01|1400\.00 U|NaN/);
  assert.equal(ui.chart.innerHTML,prior);
});
