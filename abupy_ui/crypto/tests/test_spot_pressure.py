import unittest
from decimal import Decimal as D

import numpy as np

from abupy_ui.crypto import execution as ex, spot_pressure_study as sp
from abupy_ui.crypto.timing import MINUTE as M, FIVE


class PressureTests(unittest.TestCase):
    def setUp(self):
        size = 32*288
        self.spot = np.repeat(np.array([[100.], [10.], [6.]]), size, axis=1)
        self.perp = self.spot.copy()
        self.i = 31*288+2
        self.perp[0, self.i] = 103
        self.atr = np.ones(size//3)

    def event(self):
        rows = sp.events(0, self.spot, self.perp, self.atr)
        return next((e for e in rows if e['time'] == (self.i+1)*FIVE), None)

    def test_side_comes_from_closed_spot_flow_only(self):
        e = self.event()
        self.assertEqual((e['direction'], e['source']), ('long', 'aligned'))
        self.spot[2, self.i-2:self.i+1] = 3
        self.assertEqual((self.event()['direction'], self.event()['source']), ('short', 'opposed'))
        self.spot[:, self.i+1:] = np.nan
        self.perp[:, self.i+1:] = np.nan
        self.atr[(self.i+1)//3:] = np.nan
        self.assertEqual(self.event()['direction'], 'short')
        self.spot[2, self.i] = np.nan
        self.assertIsNone(self.event())

    def test_price_and_perp_must_agree_and_no_filling_zeros(self):
        self.perp[0, self.i] = 97
        self.assertIsNone(self.event())
        self.perp[2, self.i-2:self.i+1] = 4
        self.assertEqual(self.event()['direction'], 'long')
        self.spot[1:, self.i] = 0
        self.assertIsNone(self.event())

    def test_prior_quantile_frozen_for_whole_day(self):
        x = np.arange(32*96, dtype=float)
        cutoff = sp.limits(x)
        self.assertTrue(np.isnan(cutoff[:30*96]).all())
        self.assertAlmostEqual(cutoff[-1], np.quantile(x[96:31*96], .99))
        self.assertTrue((cutoff[-96:] == cutoff[-1]).all())

    def market(self):
        raw = np.repeat(np.array([[100.], [100.2], [99.8], [100.], [1.]]), 1440, axis=1)
        coin = ex.Coin(raw, raw[:4].copy(), {480:D('.1'),960:D('0')},
                       dict(tickSz=D('.01'), lotSz=D('.001'), unit=D(1), minSz=D('.001')))
        return ex.Market(0, 0, 1440*M, {'BTC':coin})

    def test_delayed_orders_reach_only_designated_open(self):
        m = self.market()
        order = sp.schedule(self.event(), False)
        order.update(time=10*M, marketAt=11*M)
        m.coins['BTC'].bars[0, 11:13] = [100., 100.1]
        for case, entry, price in [('base', 11, 100.05), ('allShock', 12, 100.16)]:
            t = ex.replay(m, {'BTC':[order]}, 'floor', case, hold=15)['trades'][0]
            self.assertEqual((t['entry'],t['price']), (entry*M,price))
        m.coins['BTC'].bars[4,11] = 0
        self.assertEqual(ex.replay(m, {'BTC':[order]}, 'floor','base')['n'],0)
        order['marketAt'] = 9*M
        with self.assertRaises(ValueError):
            ex.replay(m, {'BTC':[order]}, 'floor','base')

    def test_funding_counted_once_only_inside_exposure(self):
        m = self.market()
        c = m.coins['BTC']
        up = sp.outcome(c, 479, 2, 1)
        down = sp.outcome(c, 479, 2, -1)
        self.assertAlmostEqual(up['net'], -40)
        self.assertAlmostEqual(down['net'], -20)
        self.assertAlmostEqual(sp.outcome(c, 480, 2, 1)['net'], -30)
        self.assertAlmostEqual(sp.outcome(c, 478, 2, 1)['net'], -30)

    def test_reduction_uses_only_lagged_flow(self):
        e = dict(time=10*FIVE, direction='long', source='breakout')
        self.spot[2, 6:9] = 3
        self.assertTrue(sp.against(0, self.spot, e, 5))
        self.assertFalse(sp.against(0, self.spot, e, 15))
        self.spot[2, 7] = np.nan
        self.assertFalse(sp.against(0, self.spot, e, 5))

    def test_month_bootstrap_keeps_same_event_comparisons_paired(self):
        a = dict(gross=30, fee=20, slip=10, funding=0, net=0, follow=1, fade=-1, month="2021-01")
        b = dict(a, gross=50, net=20, follow=21, fade=19)
        stats = sp.summarize([a, b], ["2021-01", "2021-02"])
        self.assertEqual(stats["interval"], [10.,10.])
        self.assertEqual(stats["vsFollow"], [-1.,-1.])

    def test_hide_raw_rows_only_for_presentation(self):
        sample = dict(windows={"review":dict(events=[1],accounts={"base":{"base":dict(n=1,trades=[2])}})})
        out = sp.compact(sample)
        self.assertEqual(out['windows']['review'],dict(accounts={"base":{"base":dict(n=1)}}))
        self.assertEqual(sample['windows']['review']['events'],[1])

    def test_fixed_horizon_waits_one_minute_skips_incomplete_endpoint(self):
        a = np.repeat(np.array([[100.], [110.], [98.], [100.], [1.]]), 2880, axis=1)
        a[0,10] = 110.
        a[3,25] = 102.
        coin = ex.Coin(a, a[:4].copy(), {i:D(0) for i in range(0,2880,480)}, {'tickSz': D('.01')})
        market = ex.Market(0,0,2880*M,{'BTC':coin})
        trades = [dict(entry=x*M, symbol="BTC", direction="long") for x in (10, 2850)]
        stats = sp.fixed_returns(market, trades)
        self.assertEqual(stats['15']['n'], 2)
        self.assertEqual(stats['60']['n'], 1)
        self.assertEqual(stats['15']['gross'], 100.)
        self.assertIsNone(stats['60']['exTop5'])

    def test_study_rejects_extra_assets_before_building_any_signals(self):
        m = self.market()
        m.coins["ETH"] = m.coins["BTC"]
        for source in ("data","flow","market"):
            data, flow = dict.fromkeys(m.coins), dict.fromkeys(m.coins)
            {"data":data,"flow":flow,"market":m.coins}[source]["SOL"] = None
            with self.assertRaisesRegex(ValueError, "BTC.*ETH"):
                sp.evaluate(m,data,flow)

    def test_single_asset_runs_do_not_inherit_a_busy_shared_wallet(self):
        m = self.market()
        m.coins["ETH"] = m.coins["BTC"]
        e = dict(time=10*M, level=100., direction="long", atr=1., source="breakout", score=2)
        book = {"BTC":[e], "ETH":[dict(e,time=15*M)]}
        r = sp.focus_accounts(m,book,"base")
        self.assertEqual(set(r), {"eth","btc","dual","shared"})
        self.assertEqual([t["symbol"] for t in r["shared"]["trades"]],["BTC"])
        for key in ("btc","eth"):
            t, = r[key]["trades"]
            self.assertEqual(t["symbol"],key.upper())
            self.assertEqual(t["equity"],700)
            self.assertEqual(r[key]["bySide"]["long"]["n"],1)
            self.assertEqual(r[key]["bySide"]["short"]["n"],0)
            self.assertAlmostEqual(t["net"],r[key]["net"])
            self.assertLessEqual(r[key]["maxConcurrent"],1)
        with self.assertRaisesRegex(ValueError, "BTC.*ETH"):
            sp.focus_accounts(m,dict(book, SOL=[e]),"base")

    def test_peer_check_rejects_same_asset_reference(self):
        m = self.market()
        m.coins["ETH"] = m.coins["BTC"]
        inputs = {s:(np.ones((6,288)),np.ones((2,96))) for s in m.coins}
        flows = {s:(self.spot,self.perp) for s in m.coins}
        with self.assertRaisesRegex(ValueError, "BTC.*ETH"):
            sp.evaluate(m,inputs,flows)

    def test_eth_trade_export_shows_only_recent_normal_fills(self):
        import csv
        from pathlib import Path
        from tempfile import TemporaryDirectory
        m = self.market()
        m.coins["ETH"] = m.coins["BTC"]
        e = dict(time=10*M, level=100., direction="long", atr=1., source="breakout", score=2)
        runs = sp.focus_accounts(m,{"ETH":[e],"BTC":[e]},"base")
        window = dict(events=[],focus={k:{"base":r,"fee":r} for k,r in runs.items()})
        with TemporaryDirectory() as folder:
            out = Path(folder)
            sp.export(dict(windows={"review":window,"dev":window}),out)
            with (out/"eth-trades.csv").open(encoding="utf-8-sig") as f:
                row, = csv.DictReader(f)
            self.assertEqual(row["币种"],"ETH")
            self.assertEqual(row["分段"],"review")
            self.assertEqual(float(row["初始止损价"]),97.)
            self.assertEqual(float(row["首个止盈目标价"]),103.)
            self.assertAlmostEqual(float(row["扣费净额 U"]),runs["eth"]["net"])
