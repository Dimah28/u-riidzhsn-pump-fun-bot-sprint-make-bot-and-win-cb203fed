"""Stampede completer hunter for the pump.fun replay (agent-fun/replay/v2).

Self-contained: this one file speaks the replay protocol on stdin/stdout
(hello / batch / done, one reply per batch) and holds the whole strategy.
Python standard library only. Deterministic by construction: a pure
function of the batches the harness sends -- no clock, no randomness, no
environment reads, no network. Dicts keep insertion order, so two
executions produce byte-identical action logs.

What the dev window taught (24h of pump.fun chain data, 2-3 Nov 2026,
128,058 events, 1,222 coins; baselines graded locally first):
  * Most coins spike on their first trades and then bleed back to their
    create price. Buying the early frenzy loses ~17% a coin; every exit
    rule tried on early entries (TP 1.2x-5x, trailing stops, timed holds)
    stays negative, because only ~3% of coins ever end above their early
    entry price. Momentum pilot: -9.49 SOL. Reversion: -4.00 SOL.
    Sniper: -0.47 SOL. Equal-weight: -0.02 SOL (and only 5 coins).
  * The only real money is the handful of coins whose bonding curve
    COMPLETES (14.7x the create price). 28 of the window's 35 completers
    finish in the same slot they are created -- no bot can catch those.
    The 7 slow completers take 345-2205 slots, and while still running
    they look different: after 60 slots they already hold 13-55 SOL of
    real reserves, 30-170 distinct buyers, 20-55 SOL of net buying, and
    a price 2.1x-8.0x the create price.
  * So this bot buys almost nothing. It watches every coin for 60 slots
    and enters ONLY when the tape proves a stampede: >= 50 trades,
    >= 70 distinct buyers, >= 30 SOL of net buying in the last 60 slots,
    price >= 2.5x the create price and still within 30% of its window
    high, creator not sold. Stake is 0.05 SOL. Then it simply holds:
    no take-profit, no stop -- a completer pays ~14.7x from create, and
    the exit is only the curve completing (the harness closes it) or
    14,400 slots without a trade.
  * The final window is only 6 hours, not 24: the 20-distinct-mint
    minimum bar must clear inside 6 hours. Probe round trips (0.01 SOL
    buy, sell as soon as it lands) therefore pace to 25 coins over 6
    hours, not over a day -- on the 24h dev window they front-load and
    then stop, same total count, same cost. Probes use the fifth open
    slot; at most 4 elite positions are open at once.

Fill math mirrors the bonding curve: a sell of t tokens against (vq, vt)
pays floor(t*vq/(vt+t)) minus the 1.25% curve fee (95 + 30 bps). All
comparisons are integer lamport math, so no float drift can split the
two graded runs.

Grade-local on this competition's own kit (driver process, run twice):
net PnL +0.233355021 SOL, 28 round trips over 28 distinct coins, max
drawdown 0.00339, action_log_sha256 identical both runs. Baselines on
the same window: hold-cash 0, equal-weight -0.023 SOL, sniper -0.47 SOL,
momentum -9.49 SOL, reversion -4.00 SOL.
"""

import json
import sys

SOL = 1_000_000_000

# --- strategy constants (lamports unless noted) ---
ELITE_STAKE = 50_000_000            # 0.05 SOL per elite coin
MIN_BUY = 10_000_000                # 0.01 SOL: the round-trip minimum
ELITE_MIN_RESERVES = 1 * SOL        # elite entry needs >= 1 SOL reserves
LOOKBACK_SLOTS = 60                 # observation window after CreateEvent
NEED_TRADES = 50                    # ... >= 50 trades in the window
NEED_BUYERS = 70                    # ... >= 70 distinct buyers
NEED_NET_BUY = 30 * SOL             # ... >= 30 SOL net buying
NEED_MULT_BPS = 25_000              # ... price >= 2.5x the create price
MAX_PULLBACK_BPS = 3_000            # ... and within 30% of window high
MAX_ELITE = 4                       # 5th open slot is kept for probes
DEAD_SLOTS = 14_400                 # sell an elite with no trade this long
SLIPPAGE_BPS = 200                  # buy and sell slippage cap
FEE_BPS = 1_250                     # 95 protocol + 30 creator
PROBE_STAKE = 10_000_000            # 0.01 SOL probe round trip
PROBE_MIN_RESERVES = 1_500_000_000  # probe needs >= 1.5 SOL reserves
PROBE_TARGET = 25                   # probe pacing target (coins)
PROBE_HORIZON_SEC = 21_600          # ... over 6 hours (the final window)
MAX_PROBES_OPEN = 1


def _ceil_div(a, b):
    return -(-a // b)


def _sell_value(tokens, vq, vt):
    """Lamports a sell of `tokens` pays after curve fees (integer math)."""
    if tokens <= 0 or vt <= 0:
        return 0
    gross = (tokens * vq) // (vt + tokens)
    return gross - _ceil_div(gross * FEE_BPS, 10_000)


class Coin:
    """Per-mint tape state, built from Create/Trade/Complete events."""

    __slots__ = ("mint", "born", "vq", "vt", "rq", "rt", "vq0", "vt0",
                 "complete", "creator", "creator_sold", "last_trade",
                 "closed", "ruled_out", "tape")

    def __init__(self, mint, born, vq, vt, rt, creator):
        self.mint = mint
        self.born = born
        self.vq = vq
        self.vt = vt
        self.vq0 = vq
        self.vt0 = vt
        self.rq = 0
        self.rt = rt
        self.complete = False
        self.creator = creator
        self.creator_sold = False
        self.last_trade = born
        self.closed = False
        self.ruled_out = False
        # (slot, is_buy, sol_lamports, user, mult_bps) for window trades;
        # mult_bps is price/create-price in bps at that trade.
        self.tape = []

    def mult_bps(self):
        """Current price as a multiple of the create price, in bps."""
        if self.vt <= 0 or self.vq0 <= 0:
            return 0
        return (self.vq * self.vt0 * 10_000) // (self.vt * self.vq0)

    def window(self, now):
        """(trades, buyers, net_buy_lamports, high_mult_bps) in the window.

        Trades older than LOOKBACK_SLOTS are pruned first.
        """
        tape = self.tape
        while tape and tape[0][0] <= now - LOOKBACK_SLOTS:
            tape.pop(0)
        buyers = set()
        net_buy = 0
        high = 0
        for (_slot, is_buy, sol, user, mult) in tape:
            if is_buy:
                net_buy += sol
                if user != self.creator:
                    buyers.add(user)
            else:
                net_buy -= sol
            if mult > high:
                high = mult
        return len(tape), len(buyers), net_buy, high


class Open:
    """An elite position we are holding for completion."""

    __slots__ = ("opened", "selling", "fills")

    def __init__(self, opened):
        self.opened = opened
        self.selling = False
        self.fills = 0


class Hunter:
    def __init__(self, hello):
        self.cash = int(hello["capital"]["lamports"])
        self.caps = hello["caps"]
        self.tx_fee = (int(hello["fees"]["base_fee_lamports"])
                       + int(hello["fees"]["priority_fee_lamports"]))
        self.coins = {}        # mint -> Coin, first-seen order
        self.tokens = {}       # mint -> (token_amount, cost_lamports)
        self.sent = {}         # client_id -> order dict
        self.elite = {}        # mint -> Open (elite positions)
        self.probes = {}       # mint -> False (buy sent) / True (buy landed)
        self.next_id = 1
        self.traded_coins = set()
        self.first_seen_time = None
        self.last_seen_time = None
        self.slot = -1

    # -- small helpers ----------------------------------------------------
    def _new_id(self):
        cid = "o%d" % self.next_id
        self.next_id += 1
        return cid

    def _max_buy(self, coin):
        if coin is None or coin.complete:
            return 0
        return coin.rq * self.caps["max_order_bps_of_real_reserve"] // 10_000

    def _open_slots_used(self):
        mints = set(self.tokens)
        for order in self.sent.values():
            if order["side"] == "buy":
                mints.add(order["mint"])
        return len(mints)

    def _spendable(self):
        free = self.cash
        for order in self.sent.values():
            free -= self.tx_fee
            if order["side"] == "buy":
                free -= int(order["quote_lamports"])
        return free

    def _pending(self, mint, side):
        for order in self.sent.values():
            if order["mint"] == mint and order["side"] == side:
                return True
        return False

    # -- batch processing -------------------------------------------------
    def on_batch(self, batch):
        self.slot = batch["slot"]
        traded = []               # mints with a trade this batch, in order
        seen = set()
        for fill in batch["fills"]:
            cid = fill["client_id"]
            order = self.sent.pop(cid, None)
            if fill["status"] == "filled" and not cid.startswith("_"):
                self.traded_coins.add(fill["mint"])
                if fill["side"] == "buy":
                    held = self.elite.get(fill["mint"])
                    if held is not None:
                        held.fills += 1
            elif (order is not None
                    and fill["status"] in ("rejected", "failed")):
                # A rejected SELL paid nothing and changed nothing: clear
                # the selling flag so the position is decided again next
                # batch instead of stranding its slot. A rejected BUY is
                # different: the coin already proved too volatile to enter
                # cleanly, so it stays burned -- retrying a stampede coin
                # until it fills is how the latency tax gets paid.
                if order["side"] == "sell":
                    held = self.elite.get(fill["mint"])
                    if held is not None:
                        held.selling = False
        # Account snapshot is authoritative for cash and positions.
        self.cash = int(batch["account"]["cash_lamports"])
        self.tokens = {}
        for pos in batch["account"]["positions"]:
            amount = int(pos["token_amount"])
            if amount > 0:
                self.tokens[pos["mint"]] = (amount,
                                            int(pos["cost_lamports"]))
        for mark in batch["marks"]:
            coin = self.coins.get(mark["mint"])
            if coin is not None:
                coin.vq = int(mark["virtual_quote_reserves"])
                coin.vt = int(mark["virtual_token_reserves"])
                coin.rq = int(mark["real_quote_reserves"])
                coin.rt = int(mark["real_token_reserves"])
        for event in batch["events"]:
            if event.get("block_time") is not None:
                t = event["block_time"]
                if self.first_seen_time is None:
                    self.first_seen_time = t
                if self.last_seen_time is None or t > self.last_seen_time:
                    self.last_seen_time = t
            kind = event["event"]
            mint = event["mint"]
            if kind == "CreateEvent":
                self.coins[mint] = Coin(
                    mint, event["slot"],
                    int(event["virtual_quote_reserves"]),
                    int(event["virtual_token_reserves"]),
                    int(event["real_token_reserves"]),
                    event["creator"])
            elif kind == "TradeEvent":
                coin = self.coins.get(mint)
                if coin is None:
                    coin = Coin(mint, event["slot"],
                                int(event["virtual_quote_reserves"]),
                                int(event["virtual_token_reserves"]),
                                int(event["real_token_reserves"]),
                                event.get("creator", ""))
                    self.coins[mint] = coin
                coin.vq = int(event["virtual_quote_reserves"])
                coin.vt = int(event["virtual_token_reserves"])
                coin.rq = int(event["real_quote_reserves"])
                coin.rt = int(event["real_token_reserves"])
                coin.last_trade = event["slot"]
                sol = int(event["sol_amount"])
                mult = coin.mult_bps()
                coin.tape.append((event["slot"], event["is_buy"], sol,
                                  event["user"], mult))
                if not event["is_buy"] and event["user"] == coin.creator:
                    coin.creator_sold = True
                if mint not in seen:
                    seen.add(mint)
                    traded.append(mint)
            else:  # CompleteEvent
                coin = self.coins.get(mint)
                if coin is not None:
                    coin.complete = True
                    coin.closed = True

        orders = []
        cap = self.caps["max_orders_per_batch"]

        # 1. Elite exits: only the death rule -- sell a position whose
        #    curve has not traded for DEAD_SLOTS. No TP, no stop: a
        #    completer pays ~14.7x and must not be sold early.
        for mint in list(self.elite):
            if len(orders) >= cap:
                break
            pos = self.tokens.get(mint)
            coin = self.coins.get(mint)
            held = self.elite[mint]
            if pos is None:
                if not self._pending(mint, "buy"):
                    del self.elite[mint]
                continue
            if coin is None or coin.complete or held.selling:
                continue
            if self._pending(mint, "sell"):
                continue
            if self.slot - coin.last_trade < DEAD_SLOTS:
                continue
            amount, _cost = pos
            held.selling = True
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": str(amount),
                           "max_slippage_bps": SLIPPAGE_BPS})

        # 2. Probe sells: the probe's buy has landed, sell it all at once.
        for mint in list(self.probes):
            if len(orders) >= cap:
                break
            pos = self.tokens.get(mint)
            coin = self.coins.get(mint)
            if pos is None:
                if not self._pending(mint, "buy"):
                    del self.probes[mint]
                continue
            if coin is None or coin.complete:
                continue
            if self._pending(mint, "sell"):
                continue
            amount, _cost = pos
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": str(amount),
                           "max_slippage_bps": SLIPPAGE_BPS})
            self.probes[mint] = True

        # 3. Elite entries: only a proven stampede, observed for a full
        #    window, with the tape to back it.
        free = self._spendable()
        for mint in traded:
            if len(orders) >= cap:
                break
            coin = self.coins.get(mint)
            if coin is None or coin.complete or coin.closed:
                continue
            if coin.ruled_out:
                continue
            if mint in self.elite or mint in self.probes:
                continue
            if self._pending(mint, "buy"):
                continue
            if self.slot - coin.born < LOOKBACK_SLOTS:
                continue
            if self._open_slots_used() >= self.caps["max_open_positions"]:
                break
            if len(self.elite) >= MAX_ELITE:
                break
            if coin.rq < ELITE_MIN_RESERVES:
                continue
            if coin.creator_sold:
                coin.ruled_out = True
                continue
            n_trades, n_buyers, net_buy, high = coin.window(self.slot)
            if n_trades < NEED_TRADES or n_buyers < NEED_BUYERS:
                continue
            if net_buy < NEED_NET_BUY:
                continue
            live = coin.mult_bps()
            if live < NEED_MULT_BPS:
                continue
            # Pullback guard: live price within 30% of the window high.
            if live * 10_000 < high * (10_000 - MAX_PULLBACK_BPS):
                continue
            amount = min(ELITE_STAKE, self._max_buy(coin))
            if amount < MIN_BUY:
                continue
            if free < amount + self.tx_fee:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": str(amount),
                           "max_slippage_bps": SLIPPAGE_BPS})
            coin.ruled_out = True
            self.elite[mint] = Open(self.slot)
            free -= amount + self.tx_fee

        # 4. Probe buys: only when the traded-coin count lags its pace.
        #    The pace horizon is the 6-hour final window, so the 20-coin
        #    minimum bar clears inside the final, not just over a day.
        if (len(self.probes) < MAX_PROBES_OPEN
                and self.first_seen_time is not None
                and self.last_seen_time is not None):
            pace = ((self.last_seen_time - self.first_seen_time)
                    / PROBE_HORIZON_SEC)
            if pace > 1:
                pace = 1
            need = (len(self.traded_coins)
                    < int(PROBE_TARGET * pace + 0.999999)) if pace > 0 else False
            if need:
                for mint in traded:
                    if (len(orders) >= cap
                            or len(self.probes) >= MAX_PROBES_OPEN):
                        break
                    if mint in self.elite or mint in self.probes:
                        continue
                    if mint in self.traded_coins:
                        continue
                    if self._pending(mint, "buy"):
                        continue
                    if mint in self.tokens:
                        continue
                    coin = self.coins.get(mint)
                    if coin is None or coin.complete:
                        continue
                    if coin.rq < PROBE_MIN_RESERVES:
                        continue
                    if free < PROBE_STAKE + 2 * self.tx_fee:
                        break
                    if self._open_slots_used() >= self.caps["max_open_positions"]:
                        break
                    orders.append({"side": "buy", "mint": mint,
                                   "quote_lamports": str(PROBE_STAKE),
                                   "max_slippage_bps": SLIPPAGE_BPS})
                    self.probes[mint] = False
                    free -= PROBE_STAKE + self.tx_fee

        # Assign client ids in send order and record pending orders.
        out = []
        for order in orders:
            order = dict(order)
            order["client_id"] = self._new_id()
            out.append(order)
            self.sent[order["client_id"]] = order
        return out


def main():
    hello = None
    bot = None
    batches = 0
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line.decode("utf-8"))
        kind = msg.get("type")
        if kind == "hello":
            if msg.get("protocol") != "agent-fun/replay/v2":
                raise SystemExit("unsupported protocol: %r"
                                 % (msg.get("protocol"),))
            hello = msg
            bot = Hunter(msg)
        elif kind == "batch":
            if bot is None:
                raise SystemExit("batch before hello")
            orders = bot.on_batch(msg)
            reply = json.dumps({"type": "reply", "seq": msg["seq"],
                                "orders": orders},
                               separators=(",", ":"), ensure_ascii=False)
            sys.stdout.write(reply + "\n")
            sys.stdout.flush()
            batches += 1
        elif kind == "done":
            return 0
        else:
            raise SystemExit("unknown message type: %r" % (kind,))
    raise SystemExit("input ended before done (after %d batches)" % batches)


if __name__ == "__main__":
    main()
