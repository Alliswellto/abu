"""Persistent public-data-only Binance forward account, never exchange orders.

Wallet cash is settled PnL after fees; available cash additionally reserves 10%
of the open notional. Equity uses observed mark prices. Fills are simulated at
the next observed executable bid/ask, with the study's adverse slippage.
"""
import json
import math
import sqlite3
from contextlib import closing
from decimal import Decimal as D
from types import SimpleNamespace

from . import contract_replay as engine
from . import execution as ex
from .paper import TRADE_SYMBOLS

MINUTE = 60_000
CAPITAL = D(700)
FEE = D('.001')
COOLDOWN = 60 * MINUTE
MAX_AGE = 15_000


def _encode(value):
    if isinstance(value, D):
        return {'$decimal': str(value)}
    raise TypeError(f'Unsupported account value: {type(value).__name__}')


def _decode(value):
    return D(value['$decimal']) if set(value) == {'$decimal'} else value


def _number(value):
    if isinstance(value, bool):
        raise ValueError('Boolean is not a monetary value')
    result = D(str(value))
    if not result.is_finite():
        raise ValueError('Non-finite monetary value')
    return result


def _quote(raw, now):
    try:
        if 'bookTs' in raw or 'markTs' in raw:
            book, mark = raw['bookTs'], raw['markTs']
        else:
            book = mark = raw['ts']  # Legacy single-clock snapshots.
        for stamp in (book, mark):
            if (isinstance(stamp, bool) or not isinstance(stamp, (int, float))
                    or not math.isfinite(stamp) or stamp <= 0 or not 0 <= now-stamp <= MAX_AGE):
                return None
        result = {k: _number(raw[k]) for k in ('bid', 'ask', 'price', 'mark')}
        if min(result.values()) <= 0 or result['bid'] > result['ask']:
            return None
        # Attribute all fills to receipt, after settlements through this instant.
        return dict(result, ts=now, bookTs=int(book), markTs=int(mark))
    except (KeyError, ValueError, ArithmeticError, TypeError):
        return None


class BinancePaperAccount:
    """A shared BTC/ETH 700-USDT wallet with causal, idempotent local fills.

    ``started_at`` is the *current process* start, not the original account
    inception. Restarting preserves positions and clears pending entry plans.
    Normalized ``specs`` use the contract_replay decimal spec representation.
    """

    def __init__(self, path, started_at, specs):
        if type(started_at) is not int or started_at <= 0 or not specs:
            raise ValueError('A process start and contract specifications are required')
        self.path = str(path)
        self.specs = specs
        self.session_start = started_at
        initial = dict(startedAt=started_at, updatedAt=None, wallet=CAPITAL,
                       peak=CAPITAL, maxDrawdownPct=D(0), position=None,
                       pending={}, signals={}, cooldown={}, quoteTimes={},
                       trades=[], fills=[], funding=D(0), fees=D(0),
                       equity=CAPITAL, status='等待新信号', sessions=1)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS binance_paper_account '
                       '(id INTEGER PRIMARY KEY, data TEXT NOT NULL)')
            inserted = db.execute('INSERT OR IGNORE INTO binance_paper_account VALUES (1, ?)',
                                  (self._dump(initial),)).rowcount
            if not inserted:
                state = self._load(db)
                state['pending'] = {}
                state['sessions'] += 1
                state['status'] = '已恢复持仓，等待新鲜行情' if state['position'] else '已恢复账本，等待新信号'
                self._save(db, state)

    @staticmethod
    def _dump(state):
        return json.dumps(state, default=_encode, ensure_ascii=False, allow_nan=False)

    @staticmethod
    def _load(db):
        return json.loads(db.execute('SELECT data FROM binance_paper_account WHERE id=1').fetchone()[0],
                          object_hook=_decode)

    def _save(self, db, state):
        db.execute('UPDATE binance_paper_account SET data=? WHERE id=1', (self._dump(state),))

    @staticmethod
    def _public(state):
        position = state['position']
        margin = position['quantity'] * position['entryPrice'] / 10 if position else D(0)
        equity = state['equity']
        data = dict(initialCapital=CAPITAL, startedAt=state['startedAt'],
                    updatedAt=state['updatedAt'], status=state['status'],
                    cash=state['wallet']-margin, walletBalance=state['wallet'],
                    margin=margin, equity=equity, net=equity-CAPITAL,
                    returnPct=100*(equity-CAPITAL)/CAPITAL,
                    maxDrawdownPct=state['maxDrawdownPct'], position=position,
                    trades=state['trades'], fills=state['fills'],
                    fees=state['fees'], funding=state['funding'],
                    signalCount=len(state['signals']), pending=list(state['pending'].values()),
                    sessions=state['sessions'], execution='local-paper',
                    sampling='Observed snapshots only; outages can miss intratick price crossings.')
        return engine._out(data)

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as db:
            return self._public(self._load(db))

    def _register(self, state, plans, now):
        for raw in plans:
            try:
                symbol, stamp, direction = raw['symbol'], raw['time'], raw['direction']
                until = raw.get('validUntil', stamp+5*MINUTE)
                if (symbol not in TRADE_SYMBOLS or symbol not in self.specs or direction not in engine.SIGNS
                        or type(stamp) is not int or type(until) is not int
                        or not max(self.session_start, state['startedAt']) <= stamp <= now < until
                        or until > stamp+5*MINUTE):
                    continue
                if min(_number(raw['level']), _number(raw['atr'])) <= 0:
                    continue
                decision = raw['decision']
                if decision['action'] not in ('normal', 'extend'):
                    raise ValueError('This paper trial supports the noG policy only')
                risk = decision.get('risk')
                if risk is not None and not 0 < _number(risk) <= D('.03'):
                    raise ValueError('Invalid risk cap')
                key = f'{symbol}:{stamp}:{direction}'
                if key not in state['signals']:
                    # Never use the quote which was already visible when a plan was registered.
                    state['signals'][key] = dict(time=stamp, symbol=symbol, observedAt=now)
                    state['pending'][key] = dict(raw, observedAt=now, validUntil=until)
            except (KeyError, ValueError, ArithmeticError, TypeError):
                continue
        for key, event in list(state['pending'].items()):
            if event['symbol'] not in TRADE_SYMBOLS or now >= event['validUntil']:
                del state['pending'][key]

    @staticmethod
    def _payment_quantity(pos, stamp):
        return pos['initialQuantity'] - sum(
            (row['quantity'] for row in pos['reductions'] if row['time'] < stamp), D(0))

    def _funding(self, state, funding, now):
        # Reconcile late-published settlement rows even after a reduction or exit.
        positions = [*state['trades']]
        if state['position']:
            positions.append(state['position'])
        for pos in positions:
            paid = {row['fundingTime'] for row in pos['fundingEvents']}
            for row in funding.get(pos['symbol'], []):
                try:
                    stamp = row['fundingTime']
                    if (type(stamp) is not int or not pos['entryTime'] < stamp <= now
                            or stamp in paid or stamp > pos.get('exitTime', now)):
                        continue
                    rate, mark = _number(row['realizedRate']), _number(row['markPrice'])
                    if mark <= 0:
                        continue
                except (KeyError, ValueError, ArithmeticError, TypeError):
                    continue
                amount = -engine.SIGNS[pos['direction']]*self._payment_quantity(pos, stamp)*mark*rate
                pos['fundingCash'] += amount
                pos['fundingEvents'].append(dict(fundingTime=stamp, realizedRate=rate,
                                                markPrice=mark, cash=amount))
                paid.add(stamp)
                state['wallet'] += amount
                state['funding'] += amount
                if 'exitTime' in pos:
                    pos['netPnl'] += amount
                    pos['pnl'] = pos['netPnl']
                    pos['funding'] = pos['fundingCash']

    @staticmethod
    def _settings(symbol, event):
        hours = 72 if (symbol, event['direction']) == ('ETH', 'short') else (
            48 if event['decision']['action'] == 'extend' else 24)
        return hours, ex.Management(reinvest=True)

    def _open(self, state, key, event, quote):
        symbol, side = event['symbol'], event['direction']
        if symbol not in TRADE_SYMBOLS:
            return
        ref = quote['ask' if side == 'long' else 'bid']
        risk = event['decision'].get('risk')
        risk = _number(risk) if risk is not None else None
        hours, settings = self._settings(symbol, event)
        pos = ex._position(SimpleNamespace(spec=self.specs[symbol]), symbol, event, quote['ts'],
                           ref, state['wallet'], FEE, risk, settings)
        if not pos:
            return
        # Execution._position's unusedCash represents an artificial sizing budget,
        # so it must not be used as wallet cash in a leveraged account.
        pos.pop('unusedCash', None)
        if settings.quarters != 2:
            pos['cutQuarters'] = settings.quarters
        pos.update(initialQuantity=pos['quantity'], signalTime=event['time'],
                   signal=event, initialEquity=state['wallet'],
                   initialEntryFee=pos['entryFee'], reductions=[],
                   fees=pos['entryFee'], realizedPricePnl=D(0),
                   initialStop=pos['stopPrice'], protectedAt=None,
                   holdUntil=quote['ts']+hours*60*MINUTE, lastMark=quote['mark'],
                   action=event['decision']['action'], riskLimit=risk,
                   entryId=key, detail=event.get('detail', {}))
        state['position'] = pos
        state['wallet'] -= pos['entryFee']
        state['fees'] += pos['entryFee']
        state['fills'].append(dict(id=key+':open', symbol=symbol, direction=side,
                                   action='open', ts=quote['ts'],
                                   bookTs=quote['bookTs'], markTs=quote['markTs'],
                                   quantity=pos['quantity'], price=pos['entryPrice'],
                                   fee=pos['entryFee'], signalTime=event['time']))

    def _reduce(self, state, pos, quote):
        symbol = pos['symbol']
        spec = self.specs[symbol]
        cut = ex._cut_quantity(pos['initialQuantity'], spec['lotSz']*spec['unit'], pos.get('cutQuarters', 2))
        if cut <= 0:
            # Match the replay: the stop changes only after an actual reduction.
            return
        ref = quote['bid' if pos['direction'] == 'long' else 'ask']
        price = engine._fill_price(ref, pos['direction'] == 'short', spec['tickSz'])
        fee = cut*price*FEE
        pnl = engine.SIGNS[pos['direction']]*(price-pos['entryPrice'])*cut
        pos['quantity'] -= cut
        pos['contracts'] = pos['quantity']/spec['unit']
        pos['reductions'].append(dict(time=quote['ts'], quantity=cut, price=price, fee=fee))
        pos['fees'] += fee
        pos['realizedPricePnl'] += pnl
        pos['slippage'] += abs(price-ref)*cut
        pos.update(stopPrice=float(pos['entryPrice']), protectedAt=quote['ts'])
        state['wallet'] += pnl-fee
        state['fees'] += fee
        state['fills'].append(dict(id=pos['entryId']+(':quarter' if pos.get('cutQuarters') == 1 else ':half'), symbol=symbol,
                                   direction=pos['direction'], action='reduce', ts=quote['ts'],
                                   bookTs=quote['bookTs'], markTs=quote['markTs'],
                                   quantity=cut, price=price, fee=fee, reason='target'))

    def _close(self, state, pos, quote, reason):
        symbol, side = pos['symbol'], pos['direction']
        ref = quote['bid' if side == 'long' else 'ask']
        if reason == 'liquidation':
            price = pos['entryPrice']*(1-engine.SIGNS[side]*D('.1'))
            fee = D(0)
        else:
            price = engine._fill_price(ref, side == 'short', self.specs[symbol]['tickSz'])
            fee = pos['quantity']*price*FEE
            pos['slippage'] += abs(price-ref)*pos['quantity']
        pnl = engine.SIGNS[side]*(price-pos['entryPrice'])*pos['quantity']
        pos['fees'] += fee
        pos['realizedPricePnl'] += pnl
        state['wallet'] += pnl-fee
        state['fees'] += fee
        net = pos['realizedPricePnl']-pos['fees']+pos['fundingCash']
        pos.update(exitTime=quote['ts'], exitReason=reason, exitPrice=price, exitFee=fee,
                   pricePnl=pos['realizedPricePnl'], netPnl=net, pnl=net, funding=pos['fundingCash'])
        state['trades'].append(pos)
        state['fills'].append(dict(id=pos['entryId']+':close', symbol=symbol,
                                   direction=side, action='close', ts=quote['ts'],
                                   bookTs=quote['bookTs'], markTs=quote['markTs'],
                                   quantity=pos['quantity'], price=price, fee=fee, reason=reason))
        state['cooldown'][symbol] = quote['ts']+COOLDOWN
        state['position'] = None

    def _manage(self, state, quote, *, new_book, new_mark):
        pos = state['position']
        side = engine.SIGNS[pos['direction']]
        if new_mark and quote['markTs'] > pos['entryTime']:
            pos['lastMark'] = quote['mark']
            liq = D(str(ex.liquidation_price(pos['entryPrice'], side)))
            if side*(quote['mark']-liq) <= 0:
                self._close(state, pos, quote, 'liquidation')
                return
        if not new_book or quote['bookTs'] <= state['fills'][-1]['ts']:
            return
        executable = quote['bid' if side > 0 else 'ask']
        if side*(executable-D(str(pos['stopPrice']))) <= 0:
            self._close(state, pos, quote, 'floor' if pos['protectedAt'] else 'stop')
        elif quote['ts'] >= pos['holdUntil']:
            self._close(state, pos, quote, 'timeout')
        elif pos['protectedAt'] is None and side*(executable-D(str(pos['target']))) >= 0:
            self._reduce(state, pos, quote)

    @staticmethod
    def _value(state):
        pos = state['position']
        unrealized = (engine.SIGNS[pos['direction']]*(pos['lastMark']-pos['entryPrice'])*pos['quantity']
                      if pos else D(0))
        state['equity'] = state['wallet']+unrealized
        state['peak'] = max(state['peak'], state['equity'])
        if state['peak'] > 0:
            state['maxDrawdownPct'] = max(state['maxDrawdownPct'],
                                          100*(state['peak']-state['equity'])/state['peak'])

    def observe(self, quotes, plans, funding, now):
        if type(now) is not int or now <= 0:
            raise ValueError('Observation time must be positive milliseconds')
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            state = self._load(db)
            if now <= (state['updatedAt'] or 0):
                return self._public(state)
            self._register(state, plans, now)
            self._funding(state, funding, now)
            # Older ledgers tracked the oldest component as one timestamp.
            books = state['quoteTimes']
            marks = state.setdefault('markTimes', books.copy())
            position = state['position']
            fresh, updated = {}, set()
            for symbol in self.specs:
                q = _quote(quotes.get(symbol) or {}, now)
                if not q:
                    continue
                new_book = q['bookTs'] > books.get(symbol, 0)
                new_mark = q['markTs'] > marks.get(symbol, 0)
                if not (new_book or new_mark):
                    continue
                updated.add(symbol)
                if new_book:
                    books[symbol] = q['bookTs']
                    if q['markTs'] >= marks.get(symbol, 0):
                        fresh[symbol] = q
                if new_mark:
                    marks[symbol] = q['markTs']
                if position and position['symbol'] == symbol:
                    self._manage(state, q, new_book=new_book, new_mark=new_mark)
            # Same observed instant: score first, then BTC. Never trade an old
            # already-touched candidate later just because the account is free.
            candidates = sorted(list(state['pending'].items()),
                                key=lambda pair: (-pair[1].get('score', 0), pair[1]['symbol'] != 'BTC'))
            for key, event in candidates:
                q = fresh.get(event['symbol'])
                if not q or q['bookTs'] <= event['observedAt']:
                    continue
                side = engine.SIGNS[event['direction']]
                if side*(q['price']-_number(event['level'])) < 0:
                    continue
                del state['pending'][key]
                # A delayed book from before the previous exit cannot spend
                # the released margin, even if it came from the other symbol.
                if (position is not None or state['position'] is not None or state['wallet'] <= 0
                        or (state['fills'] and q['bookTs'] <= state['fills'][-1]['ts'])
                        or q['bookTs'] < state['cooldown'].get(event['symbol'], 0)):
                    continue
                self._open(state, key, event, q)
            self._value(state)
            state['updatedAt'] = now
            state['status'] = ('持仓跟踪中' if state['position'] else '等待信号触价' if state['pending'] else '等待新信号')
            if not updated:
                state['status'] = '等待新鲜行情'
            elif state['position'] and state['position']['symbol'] not in updated:
                state['status'] = '持仓行情过期，等待恢复'
            self._save(db, state)
            return self._public(state)
