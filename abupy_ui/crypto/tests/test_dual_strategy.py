import unittest
from statistics import fmean

from abupy_ui.crypto.dual_strategy import replay, signal_candidates


M = 60_000
FIVE = 5 * M
START = 100 * FIVE


def bar(t, size=M, *, o=100, h=100.1, l=99.9, c=100, v=100, closed=True):
    return dict(t=t, end=t + size, o=o, h=h, l=l, c=c, v=v, closed=closed)


def trend():
    result = []
    for i in range(66):
        price = 100 + i * 0.1
        result.append(bar(i*FIVE, FIVE, o=price, h=price + 0.05, l=price-0.05, c=price))
    result[-2].update(l=106.0)
    result[-1].update(h=106.9, c=106.85, v=125)
    return result


def mirror(b):
    return dict(b, o=220-b['o'], h=220-b['l'], l=220-b['h'], c=220-b['c'])


def event(time=START, side='long', score=3, atr=0.5):
    return dict(t=time-FIVE, time=time, direction=side, price=99, score=score, atr=atr, reasons=[])


def sim(bars, events, direction='long', min_score=0):
    return replay(bars, events, start=START, end=bars[-1]['end'], direction=direction, min_score=min_score)


class DualSignalTests(unittest.TestCase):
    def test_mirrored_trend_touch_breakout_and_evidence_scores(self):
        for side, bars in [('long', trend()), ('short', [mirror(b) for b in trend()])]:
            with self.subTest(side=side):
                sig, = signal_candidates(bars)
                self.assertEqual((sig['t'], sig['time']), (bars[-1]['t'], bars[-1]['end']))
                self.assertEqual((sig['price'], sig['direction'], sig['score']), (bars[-1]['c'], side, 3))
                self.assertGreater(sig['atr'], 0)
                self.assertTrue(all(isinstance(r,str) for r in sig['reasons']))
                self.assertTrue(any('MA60' in r for r in sig['reasons']))
                bars[-1]['v'] = 124.99
                self.assertEqual(signal_candidates(bars)[0]['score'], 2)

    def test_warmup_gaps_open_bars_and_no_future_information(self):
        bars = trend()
        self.assertFalse(signal_candidates(bars[:-1]))
        self.assertFalse(signal_candidates(bars[1:]))
        self.assertFalse(signal_candidates(bars[:7] + bars[8:]))
        self.assertFalse(signal_candidates(bars[:-1] + [dict(bars[-1], closed=False)]))
        sig, = signal_candidates(bars)
        after = bar(bars[-1]['end'], FIVE, h=200, c=200)
        self.assertEqual(sig, signal_candidates(bars + [after])[0])
        with self.assertRaises(ValueError):
            signal_candidates(bars + [bars[-1]])

    def test_previous_or_current_candle_must_touch_prior_ma_band_and_break_is_strict(self):
        bars = trend()
        bars[-2].update(l=bars[-2]['c'] - 0.01)
        self.assertFalse(signal_candidates(bars))
        bars[-1].update(l=106.05)
        self.assertTrue(signal_candidates(bars))
        bars[-1].update(c=bars[-2]['h'])
        self.assertFalse(signal_candidates(bars))

    def test_six_signal_close_features_use_only_completed_bars(self):
        bars = trend()
        for side, data in [('long', bars), ('short', [mirror(b) for b in bars])]:
            with self.subTest(side=side):
                sign = 1 if side == 'long' else -1
                sig, = signal_candidates(data)
                previous, current = data[-2:]
                atr = fmean(max(b['h']-b['l'], abs(b['h']-a['c']), abs(b['l']-a['c']))
                            for a,b in zip(data[-15:-1],data[-14:]))
                closes = [b['c'] for b in data]
                fast = fmean(closes[-20:])
                slow = fmean(closes[-60:])
                location = (current['c'] - current['l'] if sign == 1 else current['h'] - current['c'])
                boundary = previous['h'] if sign == 1 else previous['l']
                expected = [sign*(fast-slow)/atr, sign*(slow-fmean(closes[-66:-6]))/atr,
                            atr/current['c'], 1.25, location/(current['h']-current['l']),
                            sign*(current['c']-boundary)/atr]
                self.assertEqual(len(sig['features']),6)
                for actual, want in zip(sig['features'],expected):
                    self.assertAlmostEqual(actual,want)
                for b in data[-21:-1]:
                    b['v'] = 0
                data[-1].update(h=current['c'],l=current['c'],o=current['c'])
                flat, = signal_candidates(data)
                self.assertEqual((flat['features'][3:5],flat['score']),([0,0.5],1))


class DualReplayTests(unittest.TestCase):
    def test_signal_price_not_fill_price_and_terminal_close_has_both_costs(self):
        bars = [bar(START+i*M, o=102, c=102, h=102.1, l=101.9) for i in range(2)]
        result = sim(bars, [event(START-FIVE), event(), event(START+FIVE)])
        tr, = result['trades']
        self.assertEqual(tr['entryTime'], START)
        self.assertEqual(tr['exitTime'], START+2*M)
        self.assertEqual(tr['exitReason'], 'window_end')
        self.assertEqual(tr['entryReference'], 102)
        self.assertAlmostEqual(tr['entryPrice'], 102*1.0005)
        self.assertAlmostEqual(tr['exitPrice'], 102*0.9995)
        self.assertAlmostEqual(tr['quantity'], 700 / (tr['entryPrice']*1.001))
        self.assertAlmostEqual(tr['fees'], tr['quantity']*(tr['entryPrice']+tr['exitPrice'])*0.001)
        self.assertAlmostEqual(tr['netPnl'], tr['quantity']*(tr['exitPrice']-tr['entryPrice']) - tr['fees'])
        m = result['metrics']
        self.assertAlmostEqual(m['equity'], 700+tr['netPnl'])
        self.assertAlmostEqual(m['grossLoss'], -tr['netPnl'])
        self.assertEqual((m['wins'],m['profitFactor'],m['avgLoss']), (0,0,-tr['netPnl']))
        self.assertGreater(m['maxDrawdownPct'],0)

    def test_every_side_stops_first_on_same_bar_and_targets_cover_net_risk(self):
        for side in ('long', 'short'):
            with self.subTest(side=side):
                e = event(side=side, atr=1)
                loss = sim([bar(START, h=110, l=90)], [e], side)['trades'][0]
                win = sim([bar(START, h=110 if side=='long' else 100,
                                   l=100 if side=='long' else 90)], [e], side)['trades'][0]
                self.assertEqual(loss['exitReason'], 'stop')
                self.assertEqual(win['exitReason'], 'target')
                self.assertAlmostEqual(abs(100 - loss['stopPrice']), 1.)
                self.assertGreaterEqual(abs(100 - win['targetPrice']) + 1e-12, 1.6)
                self.assertGreaterEqual(win['netPnl'] + 1e-9, -loss['netPnl'])

    def test_open_gap_uses_available_open_even_if_other_limit_hit_later(self):
        for side, gap, expected in [('long',90,'stop_gap'),('short',110,'stop_gap'),
                                    ('long',110,'target_gap'),('short',90,'target_gap')]:
            with self.subTest(side=side,gap=gap):
                bars = [bar(START),bar(START+M,o=gap,c=gap,l=80,h=120)]
                tr = sim(bars,[event(side=side)],side)['trades'][0]
                self.assertEqual(tr['exitReference'],gap)
                self.assertEqual(tr['exitReason'],expected)
                self.assertEqual(tr['exitTime'],START+M)

    def test_timeout_period_and_duration_are_in_minutes(self):
        bars = [bar(START+i*M) for i in range(125)]
        tr, = sim(bars, [event(),event(START+FIVE)])['trades']
        self.assertEqual(tr['exitTime']-tr['entryTime'], 120*M)
        self.assertEqual(tr['exitReason'], 'timeout')
        with self.assertRaises(ValueError):
            sim(bars[:4]+bars[5:], [event()])
        with self.assertRaises(ValueError):
            sim(bars[:-1]+[dict(bars[-1],closed=False)],[event()])

    def test_empty_account_and_both_exact_window_edges(self):
        bars = [bar(START+i*M) for i in range(5)]
        self.assertFalse(sim(bars, [event(START-FIVE), event(START+FIVE)])['trades'])
        m = sim(bars, [])['metrics']
        self.assertEqual((m['equity'], m['netPnl'], m['fees'], m['wins'], m['trades']), (700,0,0,0,0))
        self.assertIsNone(m['profitFactor'])
        self.assertIsNone(m['avgLoss'])
        self.assertIsNone(m['avgWin'])
        self.assertEqual(sim(bars,[event(atr=0.1)])['trades'][0]['stopPrice'], 99.5)

    def test_combined_account_one_position_scores_and_compounding(self):
        bars = [bar(START+i*M) for i in range(11)]
        bars[6].update(h=103)
        bars[10].update(l=97)
        events = [event(), event(START+FIVE, side='short'), event(START+2*FIVE, side='short', score=1)]
        both = sim(bars, events, 'both')
        a,b = both['trades']
        self.assertEqual([(t['direction'], t['exitReason']) for t in (a,b)], [('long','target'),('short','target')])
        self.assertAlmostEqual(b['quantity']*b['entryPrice']*1.001, 700+a['netPnl'])
        self.assertEqual(both['metrics']['wins'],2)
        self.assertIsNone(both['metrics']['profitFactor'])
        self.assertEqual(sim(bars, events, 'both', min_score=2)['metrics']['trades'],1)
        self.assertEqual(sim(bars, events, 'short')['trades'][0]['entryTime'], START+FIVE)
        self.assertFalse(sim(bars, [event(bars[-1]['end'] // FIVE * FIVE + FIVE)])['trades'])
        with self.assertRaises(ValueError):
            sim(bars,[event(), event(side='short')], 'both')
