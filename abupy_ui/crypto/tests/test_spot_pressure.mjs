import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

function report(change=()=>{}) {
  const html=readFileSync(new URL('../spot_pressure_template.html',import.meta.url),'utf8');
  const ui=Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(([,id])=>[id,{}]));
  const signal={n:12,net:-20.25,gross:10,fee:20,slip:10,funding:-.25,interval:[-34,3],exTop5:-45};
  function run(net, month, simultaneous=false) {
    return {n:8,wins:5,net,dd:12.5,w5:-12,daily:.11,positive:2,negative:1,liquidations:0,
      fees:23.15,slip:6.2,funded:-4.32,maxConcurrent:simultaneous?2:1,dualMinutes:simultaneous?123:0,
      bySide:{long:{n:5,wins:3,net:net-3.25},short:{n:3,wins:2,net:3.25}},
      months:[{month,complete:false,entries:8,net,close:700+net,dd:12.5,pct:100*net/700}]};
  }
  function window(start,end,amount) {
    const cases=(n,both=false)=>Object.fromEntries(['base','fee','late','nextOpen','allShock'].map((k,i)=>
      [k,run(n-10*i,start.slice(0,7),both)]));
    return {start,end,core:{60:signal,1440:{...signal,net:44}},
      stats:{240:{all:signal,aligned:{...signal,net:2}},60:{all:{...signal,net:-15}}},
      accounts:{base:cases(amount+17)},focus:{eth:cases(amount),btc:cases(amount+8),
        shared:cases(amount+17),dual:cases(amount+23,true)}};
  }
  const data={labels:{base:'原突破'},windows:{dev:window('2021-01-01','2025-01-01',80),
    review:window('2025-01-03','2026-12-14',35)}};
  change(data);
  vm.runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1].replace('__PRESSURE__',()=>JSON.stringify(data)),
    {document:{getElementById:id=>ui[id]}});
  return ui;
}
const choose=(node,value)=>{node.value=value;node.onchange()};

test('review opens on separate ETH and BTC wallets and keeps combined results separate',()=>{
  const ui=report();
  assert.equal(ui.period.value,'review');
  assert.match(ui.range.textContent,/2026-12-13/);
  assert.match(ui.singles.innerHTML,/ETH.*\+35\.00 U.*BTC.*\+43\.00 U/);
  assert.doesNotMatch(ui.singles.innerHTML,/\+58\.00 U/);
  assert.match(ui.comparison.innerHTML,/\+52\.00 U.*\+58\.00 U/);
  choose(ui.plan,'dual');
  assert.match(ui.usage.textContent,/123/);
  assert.match(ui.sides.innerHTML,/\+54\.75 U/);
});

test('one period selector refreshes monthly, direction, spot and all cost rows',()=>{
  const ui=report();
  choose(ui.plan,'btc');
  choose(ui.period,'dev');
  assert.match(ui.range.textContent,/2024-12-31/);
  assert.match(ui.planMonths.innerHTML,/2021-01/);
  assert.doesNotMatch(ui.planMonths.innerHTML,/2025-01/);
  assert.match(ui.sides.innerHTML,/\+84\.75 U.*\+3\.25 U/);
  assert.match(ui.costs.innerHTML,/\+88\.00 U.*\+48\.00 U/);
  assert.match(ui.costs.innerHTML,/-4\.32 U/);
  assert.match(ui.core.innerHTML,/\+44\.00 bp/);
  assert.match(ui.spot.innerHTML,/-20\.25 bp/);
  assert.match(ui.spot.innerHTML,/-0\.25 bp/);
  assert.match(ui.groups.innerHTML,/\+2\.00/);
  choose(ui.horizon,'60');
  assert.match(ui.spot.innerHTML,/-15\.00 bp/);
});

test('each condition updates the selected single-coin wallet and the separate spot research account',()=>{
  const ui=report();
  choose(ui.plan,'eth');
  for(const [key,net,spot] of [['fee',25,42],['late',15,32],['nextOpen',5,22],['allShock',-5,12],['base',35,52]]){
    choose(ui.scenario,key);
    assert.ok(ui.singles.innerHTML.includes(net.toFixed(2)+' U'));
    assert.ok(ui.accounts.innerHTML.includes(spot.toFixed(2)+' U'));
    assert.ok(ui.planMonths.innerHTML.includes(net.toFixed(2)+' U'));
  }
});

test('missing or empty wallets never inherit values from the previous account',()=>{
  const ui=report(d=>{
    d.windows.review.focus.btc.base={unavailable:'标记价缺失'};
    d.windows.review.focus.shared.base={n:0,wins:0,net:0,dd:0,bySide:{},months:[]};
  });
  choose(ui.plan,'btc');
  assert.match(ui.comparison.innerHTML,/标记价缺失/);
  assert.doesNotMatch(ui.sides.innerHTML+ui.planMonths.innerHTML,/31\.75 U|2025-01/);
  choose(ui.plan,'shared');
  assert.doesNotMatch(JSON.stringify(ui),/NaN|undefined|Infinity/);
});
