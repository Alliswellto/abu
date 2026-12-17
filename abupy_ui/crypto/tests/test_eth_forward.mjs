import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const now=Date.UTC(2026,11,17,1,5,12);
const account=(label,net=0)=>({
  label, description:'按已收盘线判定', initialCapital:700, equity:700+net, net, returnPct:net/7,
  maxDrawdownPct:3.01, margin:0, funding:-0.5, fees:1, startedAt:now-86400000,
  status:'等待新信号', signalCount:0, pending:[], trades:[]
});
const sample=()=>({
  venue:'Binance',samplingSeconds:10,lastMarketAt:now-2000,signalBoundary:now-12000,
  marketStatus:'行情已连接',signalStatus:'已检查',fundingStatus:'已核对',checks:16,
  quotes:{ETH:{price:2345.21,bid:2345.20,ask:2345.22,mark:2345.29},BTC:{price:81234.75}},
  accounts:{mid:account('核心对照',10),adaptive:account('动态风险',7)}
});
async function page(data){
  const html=readFileSync(new URL('../eth-forward.html',import.meta.url),'utf8');
  const ui=Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(([,k])=>
    [k,{innerHTML:'',textContent:'',value:'',dataset:{}}]));
  const times={},requests=[];
  let response=data,wall=now;
  vm.runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1],{
    document:{getElementById:k=>ui[k]}, Date:class extends Date { static now(){return wall;} },
    setInterval:(cb,ms)=>{times[ms]=cb;},setTimeout,clearTimeout,AbortController,
    fetch:async (url,options)=>{
      requests.push([url,options?.method||'GET']);
      if(response instanceof Error) throw response;
      return {ok:true,json:async()=>response};
    }
  });
  await new Promise(setImmediate);
  return {ui, requests, update:async data=>{response=data;await times[5000]();},
          advance:ms=>{wall+=ms;times[1000]();}};
}

test('ETH-only dashboard uses a relative, read-only API and compares independent wallets',async()=>{
  const s=sample();
  const {ui,requests,update}=await page(s);
  assert.deepEqual(requests,[['api/status','GET']]);
  assert.match(ui.tape.innerHTML,/2,345\.21/);
  assert.match(ui.tape.innerHTML,/81,234\.75/);
  assert.match(ui.accounts.innerHTML,/核心对照.*710\.00/s);
  assert.match(ui.accounts.innerHTML,/动态风险.*-3\.00/s);
  assert.match(ui.accounts.innerHTML,/空仓/);
  assert.match(ui.history.innerHTML,/暂无/);
  assert.doesNotMatch(JSON.stringify(ui),/NaN|undefined|Infinity/);
  s.accounts.test=account('新方案');
  await update(s);
  assert.match(ui.accounts.innerHTML,/新方案/);
  assert.equal(requests.length,2);
});

test('stale quotes disappear between polls and after losing contact even if the last quote is fresh',async()=>{
  const s=sample();
  const {ui,advance,update}=await page(s);
  advance(24000);
  assert.match(ui.alert.textContent,/25 秒/);
  assert.doesNotMatch(ui.tape.innerHTML,/2,345\.21/);
  s.lastMarketAt=now+24000;
  await update(s);
  assert.match(ui.tape.innerHTML,/2,345\.21/);
  await update(new Error('offline'));
  assert.match(ui.alert.textContent,/连接中断/);
  assert.doesNotMatch(ui.tape.innerHTML,/2,345\.21/);
  assert.match(ui.accounts.innerHTML,/核心对照/);
  await update(s);
  assert.equal(ui.alert.textContent,'');
});

test('missing quote and old signal boundary are distinguishable from an empty position',async()=>{
  const s=sample();
  s.signalBoundary=now-900000;
  s.quotes={}; s.marketStatus='行情暂停';
  const {ui,update}=await page(s);
  assert.match(ui.alert.textContent,/行情/);
  assert.doesNotMatch(ui.tape.innerHTML,/0\.00/);
  s.quotes=sample().quotes;s.marketStatus='行情已连接';
  await update(s);
  assert.match(ui.alert.textContent,/信号/);
  s.quotes.ETH.bookTs=now-60000;
  await update(s);
  assert.doesNotMatch(ui.tape.innerHTML,/2,345\.21/);
});

test('live reasons, protected positions, expiry, and filtered closed trades use escaped content',async()=>{
  const s=sample();
  const position={entryTime:now-120000,direction:'long',entryPrice:2250,quantity:0.22,
    stopPrice:2250,target:2340,riskLimit:0.03,protectedAt:now-50000,detail:{reason:'回踩 <均线>'}};
  s.accounts.mid.position=position;
  s.accounts.adaptive.pending=[{direction:'short',level:2255,validUntil:now+10000,detail:{reason:'反向触发'}}];
  s.accounts.mid.trades=[{...position,exitTime:now-10000,exitReason:'floor',exitPrice:2250,netPnl:7.3,fees:0.45}];
  s.accounts.adaptive.trades=[{...position,exitTime:now-15000,exitReason:'stop',netPnl:-5.55,detail:{reason:'<b>条件</b>'}}];
  const {ui,advance}=await page(s);
  assert.match(ui.accounts.innerHTML,/回踩 &lt;均线&gt;/);
  assert.match(ui.accounts.innerHTML,/反向触发/);
  assert.match(ui.accounts.innerHTML,/保护/);
  assert.match(ui.history.innerHTML,/\+7\.30/);
  assert.match(ui.history.innerHTML,/&lt;b&gt;条件/);
  ui.filter.value='mid';ui.filter.onchange();
  assert.doesNotMatch(ui.history.innerHTML,/-5\.55/);
  advance(11000);
  assert.doesNotMatch(ui.accounts.innerHTML,/反向触发/);
});

test('suspension takes priority over recent cached data and external labels cannot inject HTML',async()=>{
  const s=sample();
  s.marketStatus='行情暂停：等待 <img src=x onerror="bad">';
  s.accounts['evil" onfocus="bad']={...account('对照 <svg>'),description:'<script>bad</script>'};
  s.accounts.cross=account('交叉确认');
  const {ui,update}=await page(s);
  assert.match(ui.alert.textContent,/暂停/);
  assert.doesNotMatch(ui.tape.innerHTML,/2,345\.21/);
  assert.doesNotMatch(ui.quality.innerHTML+ui.accounts.innerHTML+ui.filter.innerHTML,/<img|<svg|<script| onfocus="bad/);
  assert.match(ui.filter.innerHTML,/对照 &lt;svg&gt;/);
  assert.match(ui.accounts.innerHTML,/交叉确认/);
  s.marketStatus='行情已连接';
  s.signalStatus='信号更新暂停';
  await update(s);
  assert.match(ui.alert.textContent,/信号/);
  assert.match(ui.tape.innerHTML,/2,345\.21/);
});

test('lost and malformed responses never reuse a normal operating status',async()=>{
  const {ui,update}=await page(new Error('network'));
  assert.match(ui.alert.textContent,/连接中断/);
  await update(sample());
  assert.equal(ui.alert.textContent,'');
  await update({accounts:{mid:{pending:'not a list'}}});
  assert.match(ui.alert.textContent,/连接中断/);
  assert.match(ui.accounts.innerHTML,/核心对照/);
  assert.doesNotMatch(ui.tape.innerHTML,/2,345\.21/);
});

test('carry compares with combined and counts only closed carry orders, independently of account delta',async()=>{
  const s=sample();
  s.accounts.combined=account('三项合用',12);
  const c=s.accounts.carry=account('费差回踩',15);
  s.accounts.cross=account('突破后少减仓');
  s.accounts.regime=account('急跌修复观察');
  s.carryStatus='等待结算 <BTC>，仅暂停费差补单';
  const {ui,update}=await page(s);
  assert.equal(ui.accounts.innerHTML.match(/<article>/g).length,6);
  assert.match(ui.accounts.innerHTML,/较三项合用<.*?\+3\.00 U/s);
  assert.doesNotMatch(ui.accounts.innerHTML,/非同期|<BTC>/);
  assert.match(ui.accounts.innerHTML,/费差单已平.*?0 笔/s);
  assert.match(ui.accounts.innerHTML,/等待结算 &lt;BTC&gt;/);
  assert.equal(ui.alert.textContent,'');
  assert.match(ui.tape.innerHTML,/2,345\.21/);
  c.startedAt+=60000;
  c.position={entryTime:now-1000,direction:'long',quantity:.25,detail:{carry:true}};
  c.trades=[
    {exitTime:now-10000,netPnl:4.5,detail:{carry:true}},
    {exitTime:now-11000,netPnl:-1.25,detail:{carry:true}},
    {exitTime:now-12000,netPnl:11.75},
  ];
  await update(s);
  assert.match(ui.accounts.innerHTML,/较三项合用（非同期）/);
  assert.match(ui.accounts.innerHTML,/费差补单 · 做多 0\.250 ETH/);
  assert.match(ui.accounts.innerHTML,/费差单已平.*?2 笔/s);
  assert.match(ui.accounts.innerHTML,/费差单净额.*?\+3\.25 U/s);
  assert.equal(ui.history.innerHTML.match(/费差补单/g).length,2);
});

test('runner and carry appear beside their common reference, with closed net per trade for all seven wallets',async()=>{
  const s=sample();
  const row=(netPnl,i)=>({exitTime:now-1000*(i+1),netPnl});
  s.accounts={
    mid:s.accounts.mid, combined:account('三项合用',12), runner:account('突破留仓',5),
    carry:account('费差回踩',13), adaptive:s.accounts.adaptive,
    cross:account('突破后少减仓'), regime:account('急跌修复观察')
  };
  const {runner,combined,adaptive}=s.accounts;
  runner.startedAt+=60000;
  runner.trades=[12,-5,1,4].map(row);
  runner.position={entryTime:now-100,direction:'long',quantity:.4,netPnl:1000};
  combined.trades=[13,-4,0].map(row);
  adaptive.trades=[-4].map(row);
  const {ui,update}=await page(s);
  const articles=()=>ui.accounts.innerHTML.split('</article>').slice(0,-1);
  const cards=articles();
  assert.deepEqual(cards.slice(0,4).map(c=>c.match(/<h3>(.*?)<\/h3>/)[1]),
    ['三项合用','突破留仓','费差回踩','核心对照']);
  assert.equal(cards.length,7);
  for(const card of cards){
    assert.match(card,/已平单均净额/);
    assert.match(card,/已平单笔中位数/);
  }
  assert.match(cards[1],/较三项合用（非同期）.*?-7\.00 U/s);
  assert.match(cards[2],/较三项合用<.*?\+1\.00 U/s);
  assert.match(cards[1],/已平单均净额.*?\+3\.00 U.*?已平单笔中位数.*?\+2\.50 U/s);
  assert.match(cards[0],/已平单均净额.*?\+3\.00 U.*?已平单笔中位数.*?>0\.00 U/s);
  assert.match(cards[4],/已平单均净额.*?-4\.00 U.*?已平单笔中位数.*?-4\.00 U/s);
  assert.match(cards[3],/已平单均净额<\/small><b>—<\/b>.*?已平单笔中位数<\/small><b>—<\/b>/s);
  assert.deepEqual(runner.trades.map(t=>t.netPnl),[12,-5,1,4]);
  runner.trades[1].netPnl=null;
  await update(s);
  assert.match(articles()[1],/已平单均净额<\/small><b>—<\/b>.*?已平单笔中位数<\/small><b>—<\/b>/s);
  assert.doesNotMatch(ui.accounts.innerHTML,/NaN|Infinity|undefined/);
});

test('costs use every closed trade of one selected wallet, including fills outside the recent list',async()=>{
  const s=sample();
  const flat={pricePnl:.5,fees:.5,slippage:.5,funding:0,netPnl:0};
  s.accounts.mid.trades=[
    {pricePnl:2,fees:3,slippage:1,funding:.5,netPnl:-.5},
    ...Array(29).fill(flat),
    {pricePnl:-1,fees:1,slippage:1,funding:0,netPnl:-2},
    {pricePnl:6,fees:1,slippage:1,funding:-.25,netPnl:4.75,reductions:[{time:now-10000,fee:.45}]},
  ].map((t,i)=>({...t,exitTime:now-(32-i)*1000}));
  s.accounts.mid.position={fees:100,slippage:20,netPnl:250};
  s.accounts.adaptive.trades=[{exitTime:now-500,pricePnl:50,fees:1,slippage:2,funding:1,netPnl:50}];
  const {ui,update}=await page(s);
  const select=id=>{ui.filter.value=id;ui.filter.onchange();};
  const costs=()=>ui.costs.innerHTML.replace(/<[^>]*>/g,' ');
  assert.doesNotMatch(costs(),/\d+\.\d+ U/);
  select('mid');
  assert.equal(ui.history.innerHTML.match(/<details>/g).length,30);
  assert.match(costs(),/全部已平仓\s+32 笔/);
  assert.match(costs(),/毛价差\s+\+39\.00 U/);
  assert.match(costs(),/手续费\s+19\.50 U/);
  assert.match(costs(),/滑点与取整\s+17\.50 U/);
  assert.match(costs(),/资金费净额\s+\+0\.25 U/);
  assert.match(costs(),/模拟净额\s+\+2\.25 U/);
  assert.match(costs(),/毛利转净亏\s+1 笔/);
  const first=ui.history.innerHTML.split('</details>')[0].replace(/<[^>]*>/g,' ');
  assert.match(first,/毛价差\s+\+7\.00 U/);
  assert.match(first,/手续费\s+1\.00 U/);
  assert.match(first,/滑点与取整\s+1\.00 U/);
  assert.match(first,/资金费净额\s+-0\.25 U/);
  select('adaptive');
  assert.match(costs(),/模拟净额\s+\+50\.00 U/);
  assert.doesNotMatch(costs(),/39\.00 U/);
  s.accounts.adaptive.trades=[];
  await update(s);
  assert.doesNotMatch(costs(),/\d+\.\d+ U/);
  select('mid');
  select('');
  assert.doesNotMatch(costs(),/\d+\.\d+ U/);
});

test('missing or inconsistent costs cannot produce partial totals or fabricated zeroes',async()=>{
  const s=sample();
  const t={exitTime:now-500,pricePnl:7,fees:.5,slippage:1,funding:-.5,netPnl:6};
  s.accounts.mid.trades=[t];
  const {ui,update}=await page(s);
  ui.filter.value='mid';ui.filter.onchange();
  assert.match(ui.costs.innerHTML,/\+6\.00 U/);
  for(const bad of [{slippage:null},{fees:-1},{funding:undefined},{pricePnl:'7'},{netPnl:999}]){
    s.accounts.mid.trades=[t,{...t,...bad,exitTime:now-100}];
    await update(s);
    assert.match(ui.costs.innerHTML,/暂不汇总/);
    assert.doesNotMatch(ui.costs.innerHTML,/\d+\.\d+ U|NaN|Infinity|undefined/);
    assert.doesNotMatch(ui.history.innerHTML,/\b0\.00 U|NaN|Infinity|undefined/);
  }
});

test('a shared API cooldown hides quotes and shows the Beijing retry time, not a promise of fresh prices',async()=>{
  const s=sample();
  s.apiRetryAt=Date.UTC(2026,11,17,13,1,52,743);
  s.marketStatus='行情暂停：币安接口限流（HTTP 418）';
  const {ui,update,advance}=await page(s);
  assert.match(ui.alert.textContent,/北京时间 2026-12-17 21:01:52/);
  assert.doesNotMatch(ui.tape.innerHTML,/2,345/);
  advance(s.apiRetryAt-now+500);
  assert.match(ui.alert.textContent,/等待新报价/);
  assert.doesNotMatch(ui.alert.textContent,/21:01:52/);
  delete s.apiRetryAt;
  s.marketStatus='行情已连接';
  s.lastMarketAt=s.signalBoundary=Date.UTC(2026,11,17,13,1,53);
  await update(s);
  assert.equal(ui.alert.textContent,'');
});
