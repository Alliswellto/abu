"""Closed-hour ETH decisions, risk and fill attribution."""
from dataclasses import replace
from decimal import Decimal as D
import unittest

import numpy as np

from abupy_ui.crypto import execution as ex, eth_hourly_study as hourly
from abupy_ui.crypto.timing import MINUTE

H = 60*MINUTE
DAY = 24*H


def fixture(short=False):
    n = 31*1440
    bars = np.repeat([[100.], [101.], [99.], [100.], [1.]], n, axis=1)
    t = 30*1440
    bars[1:3, t-12*60:t] = [[100.1], [99.9]]
    bars[1, t-1440] = 110
    bars[2, t-1440] = 90
    bars[1:, t:t+60] = [[103.1], [99.9], [103.], [3.]]
    bars[:4,t+60:] += 3.
    if short:
        bars[:4] = 200-bars[[0,2,1,3]]
    spec = dict(unit=D(1), tickSz=D('.01'), minSz=D('.001'), lotSz=D('.001'))
    funding = {k:D(0) for k in range(0,n,480)}
    coin = ex.Coin(bars, bars[:4].copy(), funding, spec)
    return ex.Market(0, 30*DAY, 31*DAY, {'ETH':coin})


class HourlyTests(unittest.TestCase):
    def test_no_intrahour_or_future_inputs(self):
        w = fixture()
        events = hourly.signals(w)
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event['time'], 30*DAY+H)
        self.assertEqual(event['direction'], 'long')
        self.assertEqual(event['rank'], 1)
        self.assertEqual(event['volumeRatio'], 3)
        w.coins['ETH'].bars[:, w.index(event['time']):] = 9000
        self.assertEqual(hourly.signals(w)[0], event)
        with self.assertRaises(ValueError):
            hourly.signals(replace(w, start=28*DAY))

    def test_only_complete_four_hour_and_daily_candles_price_the_order(self):
        for short, stop, target in [(False, 99.89, 110), (True, 100.11, 90)]:
            w = fixture(short)
            event = hourly.signals(w)[0]
            self.assertAlmostEqual(event['stop'], stop)
            self.assertEqual(event['target'], target)
            self.assertEqual(event['range4h'], 2)
            self.assertEqual(event['dayEnd'], 30*DAY)
            self.assertEqual(event['fourEnd'], 30*DAY)
            self.assertEqual(event['marketAt'], event['time'])

    def test_same_hour_new_day_extreme_changes_target_without_rewriting_stop(self):
        w = fixture()
        w.coins['ETH'].bars[1,29*1440] = 101
        event = hourly.signals(w)[0]
        self.assertAlmostEqual(event['target'], 105.1)
        self.assertAlmostEqual(event['stop'], 99.89)
        w.coins['ETH'].bars[4,30*1440:30*1440+60] = 1
        self.assertFalse(hourly.signals(w))

    def test_sizing_changes_only_for_less_extreme_signals(self):
        w = fixture()
        original = hourly.signals(w)
        weaker = [dict(original[0], rank=.96)]
        self.assertEqual(hourly.run(w, weaker, 'strong', 'base')['n'], 0)
        a = hourly.run(w, weaker, 'scaled', 'base')['trades'][0]
        b = hourly.run(w, weaker, 'wide', 'base')['trades'][0]
        self.assertEqual(a['capPct'], 1.5)
        self.assertEqual(b['capPct'], 3)
        self.assertLess(a['q'], b['q'])
        self.assertEqual(a['stop'], b['stop'])
        self.assertEqual(a['target'], b['target'])
        self.assertEqual(a['entry'], 30*DAY+H)
        self.assertEqual(hourly.run(w, original, 'scaled', 'base')['trades'][0]['q'], b['q'])
        late = hourly.run(w, original, 'scaled', 'allShock')['trades'][0]
        self.assertEqual(late['entry'], a['entry']+11*MINUTE)
        self.assertEqual(late['target'], b['target'])

    def test_reject_crossed_stop_or_target_and_insufficient_space_after_costs(self):
        w = fixture()
        events = hourly.signals(w)
        for price in (99.8, 110., 109.95, 114.):
            w.coins['ETH'].bars[0,30*1440+60] = price
            self.assertEqual(hourly.run(w, events, 'scaled', 'base')['n'], 0)
        w.coins['ETH'].bars[0,30*1440+60] = 103.
        self.assertEqual(hourly.run(w,[dict(events[0],stop=90.)], 'scaled', 'base')['n'], 0)

    def test_old_rule_funnel_distinguishes_same_day_repeats_and_misses(self):
        w = fixture()
        t = w.start+H
        e = dict(time=t,direction="long",level=103.,score=1,atr=1.,price=103.,source='breakout',
                 decision=dict(quarters=1,targetR=1.,risk=.03))
        orders = [e,dict(e,time=t+H),dict(e,time=t+2*H,level=200.)]
        r = hourly.baseline(w, orders, 'base')
        self.assertEqual(r["n"],1)
        self.assertEqual(r["funnel"]["signals"],3)
        self.assertEqual(r["funnel"]["days"],1)
        self.assertEqual(r["funnel"]["hits"],2)
        self.assertEqual(r["funnel"]["busy"],1)
        self.assertEqual(r["funnel"]["cooldown"],0)

    def test_hourly_confirmation_can_fill_after_five_minutes_but_expires_at_next_hour(self):
        w = fixture()
        e = dict(hourly.signals(w)[0], level=105.)
        i = w.index(e["time"])
        w.coins["ETH"].bars[1, i+60] = 106.
        self.assertEqual(hourly.run(w, [e], "confirm", "base")["n"], 0)
        w.coins["ETH"].bars[1, i+42] = 106.
        r = hourly.run(w, [e], "confirm", "base")
        self.assertEqual(r["n"], 1)
        self.assertEqual(r["trades"][0]["entry"], e["time"]+42*MINUTE)
        self.assertEqual(r["trades"][0]["reference"], 105.)
        w.coins["ETH"].bars[1, i+2] = 106.
        late = hourly.run(w, [e], "confirm", "late")
        self.assertEqual(late["trades"][0]["entry"], e["time"]+42*MINUTE)

    def test_4h_stop_control_does_not_raise_quantity_in_capped_case(self):
        w = fixture()
        t = w.start+H
        orders = [dict(time=t,direction="long",level=103.,score=1,atr=1.,price=103.,source='breakout',
                       decision=dict(quarters=1,targetR=1.25,risk=.03))]
        original = hourly.baseline(w, orders, 'base')['trades'][0]
        free = hourly.stop_control(w, orders, 'base', capped=False)['trades'][0]
        fixed = hourly.stop_control(w, orders, 'base', capped=True)['trades'][0]
        self.assertEqual(original["stop"], 100)
        self.assertEqual(free["stop"], 101)
        self.assertEqual(fixed["stop"], 101)
        self.assertGreater(free["q"], original["q"])
        self.assertLessEqual(fixed["q"], original["q"])
        self.assertAlmostEqual(fixed["q"], original["q"], delta=.001)
        self.assertEqual(original["target"], fixed["target"])

    def test_examples_end_on_signal_and_match_actual_prices(self):
        w = fixture()
        orders = hourly.signals(w)
        r = hourly.run(w, orders, 'scaled', 'base')
        example = hourly.examples(w, orders, r)[0]
        self.assertEqual(len(example["bars"]), 48)
        self.assertEqual(example["bars"][-1], [w.start, 100., 103.1, 99.9, 103.])
        self.assertEqual(example["target"], r["trades"][0]["target"])
        self.assertEqual(example["stop"], r["trades"][0]["stop"])
        self.assertEqual(example["bars"][-1][0]+H, example["signal"])

    def test_no_backdating_touch_window(self):
        w = fixture()
        e = hourly.signals(w)[0]
        del e['marketAt']
        e['touchWindow'] = (e['time']-MINUTE, e['time']+H)
        with self.assertRaises(ValueError):
            ex.touches(w, {'ETH':[e]})

    def test_export_preserves_details_and_escapes_embedded_script(self):
        import csv
        import json
        import tempfile
        from pathlib import Path
        w = fixture()
        e = hourly.signals(w)
        r = hourly.run(w, e, 'scaled', 'base')
        examples = hourly.examples(w, e, r)
        examples[0]['reason'] = '</script><b>'
        window = dict(days=1, start='1970-01-31', end='1970-01-31', examples=examples,
                      funnel=r['funnel'], labels=hourly.LABELS,
                      results={k:dict(base=r,allShock=r) for k in hourly.LABELS})
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            hourly.export({'review':window},path)
            html = (path/'eth-hourly.html').read_text()
            self.assertNotIn('__DATA__',html)
            self.assertIn('"runnerEntries": [{"entry":',html)
            self.assertNotIn('</script><b>',html)
            out = json.loads((path/'eth-hourly.json').read_text())
            self.assertEqual(out['review']['examples'], examples)
            with (path/'eth-hourly.csv').open(encoding='utf-8-sig') as f:
                rows = list(csv.reader(f))
                self.assertEqual(len(rows), 1+2*len(hourly.LABELS))
                self.assertTrue(all(len(row)==len(rows[0]) for row in rows))
