import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync, existsSync} from 'node:fs';
import vm from 'node:vm';

const path = new URL('../eth_hourly_template.html',import.meta.url);
const hour = 3600000;
const start = Date.UTC(2025,0,10,10);
function example(t,short=false) {
  return {signal:t,entry:t+60000,exit:t+hour,direction:short?'short':'long',
    price:2501,stop:short?2555:2489,target:short?2430:2570,exitPrice:2511,
    net:short?-9.6:7.2,reason:short?'反向信号':'急跌后收复 <MA> & 强势',
    bars:[[t-2*hour,2490,2503,2480,2485],[t-hour,2485,2504,2472,2500]]};
}
function fixture() {
  const labels={runner:'突破留仓',strong:'小时强信号',wide:'小时宽筛选',scaled:'小时分档'};
  const results={};
  for(const [i,k] of Object.keys(labels).entries()){
    const n=[85,131,340,233][i];
    results[k]={base:{n,activeDays:n-2,net:103+i,dd:12.2,gross:155+i,costs:52,w5:-60,
      months:[{month:'2025-01',complete:false,entries:1,net:6.2+i,pct:0.9,dd:1.2},
              {month:'2025-02',complete:true,entries:2,net:-77.7-i,pct:-10.2,dd:11.2}]},
      allShock:{n:n-1,net:-310-i,dd:44.2}};
  }
  results.runner.base.activeDays=85;
  return {days:710,start:'2025-01-03',end:'2026-12-13',labels,results,
    funnel:{days:129,hitDays:93,activeDays:85,signals:879,hits:431,busy:343,cooldown:3},
    examples:[example(start),example(Date.UTC(2025,1,11,17),true)]};
}
function page(data=fixture()){
  assert.ok(existsSync(path),'missing ETH hourly HTML template');
  const tpl=readFileSync(path,'utf8');
  assert.equal(tpl.split('__DATA__').length,2);
  assert.doesNotMatch(tpl,/<(?:script|link|img)\b[^>]*(?:src|href)=|\bfetch\(/i);
  const html=tpl.replace('__DATA__',()=>JSON.stringify(data).replaceAll('<','\\u003c'));
  const ui=Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(([,id])=>
    [id,{innerHTML:'',textContent:'',value:'',disabled:false}]));
  vm.runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1],{document:{getElementById:id=>ui[id]}});
  return ui;
}
test('calendar funnel and count funnel are kept separate and frequency includes flat days',()=>{
  const ui=page();
  assert.match(ui.funnel.innerHTML,/710.*129.*93.*85/s);
  assert.match(ui.why.textContent,/581.*36.*8/s);
  assert.match(ui.touch.textContent,/879.*448.*431.*343.*3.*85/s);
  assert.match(ui.compare.innerHTML,/突破留仓.*8\.35.*小时分档.*3\.05/s);
  assert.match(ui.compare.innerHTML,/52\.00.*106\.00.*12\.20%/s);
  assert.match(ui.delta.textContent,/小时分档.*突破留仓.*148.*3\.00.*0\.00/);
  assert.doesNotMatch(JSON.stringify(ui),/NaN|Infinity|undefined/);
});
test('changing execution conditions only changes the comparison and never imputes missing cost fields',()=>{
  const ui=page();
  const months=ui.months.innerHTML;
  ui.scenario.value='allShock';
  ui.scenario.onchange();
  assert.match(ui.compare.innerHTML,/-313\.00.*44\.20%/s);
  assert.doesNotMatch(ui.compare.innerHTML,/NaN|undefined|52\.00/);
  assert.equal(ui.months.innerHTML,months);
  assert.match(ui.delta.textContent,/148.*-3\.00/);
  assert.match(months,/2025-01\*.*2025-02/s);
  assert.match(months,/-80\.70/);
  ui.plan.value='strong';
  ui.plan.onchange();
  assert.match(ui.months.innerHTML,/-78\.70/);
});
test('price candles are closed at signal time and selected trade exposes UTC, direction and levels',()=>{
  const data=fixture();
  data.examples[0].bars.push([start,9999,9999,9999,9999]);
  const ui=page(data);
  assert.match(ui.detail.innerHTML,/做多.*2025-01-10 10:00.*10:01/s);
  assert.match(ui.reason.textContent,/急跌后收复 <MA>/);
  assert.match(ui.chart.innerHTML,/止损 2,489\.00/);
  assert.match(ui.chart.innerHTML,/首目标 2,570\.00/);
  assert.equal((ui.chart.innerHTML.match(/<title>/g)||[]).length,2);
  assert.doesNotMatch(ui.chart.innerHTML,/9,999|9999\.00/);
  assert.equal(ui.prev.disabled,true);
  ui.next.onclick();
  assert.match(ui.detail.innerHTML,/做空.*2025-02-11 17:00.*-9\.60/s);
  assert.match(ui.chart.innerHTML,/止损 2,555\.00/);
  assert.match(ui.chart.innerHTML,/首目标 2,430\.00/);
  assert.equal(ui.next.disabled,true);
  ui.trade.value='0';
  ui.trade.onchange();
  assert.equal(ui.prev.disabled,true);
});
test('no trades and no eligible candles do not print false prices or totals',()=>{
  const d=fixture();
  d.examples[0].bars=[];
  d.results.runner.base.n=0;
  const ui=page(d);
  assert.match(ui.chart.innerHTML,/无.*K 线/);
  assert.doesNotMatch(ui.compare.innerHTML,/Infinity|NaN/);
  d.examples=[];
  const empty=page(d);
  assert.equal(empty.trade.disabled,true);
  assert.equal(empty.next.disabled,true);
  assert.equal(empty.prev.disabled,true);
});

test('the chart labels the last complete daily extreme, including when it is the target',()=>{
  const data=fixture();
  data.examples[0].dailyEdge=2570;
  data.examples[1].dailyEdge=2498;
  const ui=page(data);
  assert.match(ui.chart.innerHTML,/日高 2,570\.00/);
  assert.match(ui.chart.innerHTML,/首目标 2,570\.00/);
  ui.next.onclick();
  assert.match(ui.chart.innerHTML,/日低 2,498\.00/);
  assert.doesNotMatch(ui.chart.innerHTML,/日高/);
});

test('overlap groups use UTC entry days, never post-exit or exact-time matches',()=>{
  const d=fixture();
  d.runnerEntries=[{entry:start+hour,net:20},{entry:start+24*hour,net:-3.25}];
  const ui=page(d);
  assert.match(ui.overlap.innerHTML,/同日.*1 天.*小时分档独有.*1 天.*-9\.60.*突破留仓独有.*1 天.*-3\.25/s);
  assert.match(ui.caption.textContent,/同日/);
  ui.next.onclick();
  assert.match(ui.caption.textContent,/仅小时分档/);
});
