"""Pump.fun 6h paper-sprint bot (agent-fun/replay/v2, Python 3.13, stdlib only).

Two-tier disciplined momentum strategy on bonding-curve tokens:

* Tier A (core): coins whose real SOL reserve is at least 8 SOL but below
  45 SOL (late-curve coins near completion are avoided), with price up at
  least 5% over the last ~75 slots, decayed buy pressure at least 68%, and
  price within 25% of its peak. Sized at the harness cap (1% of real
  reserve), at most 0.6 SOL.
* Tier B (quota): smaller 0.02 SOL momentum entries on coins with at least
  1.5 SOL real reserve, taken only until 24 distinct coins have been bought,
  so the guardrail of round trips of at least 0.01 SOL on at least 20 coins
  is met with margin. If the window is quiet, tier-B thresholds loosen with
  elapsed slots so the quota still fills.

Exits for every position: take profit at +50%, stop loss at -15%, a trailing
exit (down 28% from the post-entry peak after being up 25%), a soft time stop
(625 slots and under +2%), and a hard time stop at 2250 slots. At most 5 open
positions (the harness cap), at most 2 entries per coin, 750-slot cooldown
after an exit. Exposure is a small fraction of the 10 SOL paper capital, so
drawdown stays far below the 50% guardrail.

Deterministic: no clock, no randomness, no network; ties break by mint.
"""

import json
import sys
from collections import deque

LAMPORTS = 1_000_000_000

# --- strategy constants (slots are ~0.4s) -----------------------------------
VOL_HALF_LIFE = 150          # decay for buy/sell pressure
MOM_SLOTS = 75               # momentum lookback
MOM_MAX = 1.20               # do not chase vertical moves
PEAK_DD_MAX = 0.25           # stay within 25% of the coin's peak price
MAX_REAL_SOL = 45.0          # avoid late-curve coins
TIER_A_REAL_SOL = 8.0
TIER_A_MOM_MIN = 0.05
TIER_A_BP_MIN = 0.68
TIER_A_MIN_TRADES = 8
TIER_A_MIN_VOL_SOL = 0.5
TIER_A_SIZE_CAP = 600_000_000        # 0.6 SOL
TIER_B_REAL_SOL = 1.5
TIER_B_MOM_MIN = 0.03
TIER_B_BP_MIN = 0.58
TIER_B_MIN_TRADES = 4
TIER_B_MIN_VOL_SOL = 0.2
TIER_B_SIZE = 20_000_000             # 0.02 SOL
QUOTA_DISTINCT = 24                  # distinct coins to buy (guardrail: 20)
MIN_BUY_LAMPORTS = 12_000_000        # above the 0.01 SOL round-trip floor
TAKE_PROFIT = 0.50
STOP_LOSS = 0.15
TRAIL_ARM = 0.25
TRAIL_DROP = 0.28
SOFT_HOLD_SLOTS = 625
SOFT_HOLD_MIN_RET = 0.02
MAX_HOLD_SLOTS = 2250
COOLDOWN_SLOTS = 750
MAX_ENTRIES_PER_MINT = 2
SLIPPAGE_BPS = 10_000


class Coin:
    __slots__ = ("mint", "vq", "vt", "real", "price", "peak", "trades",
                 "hist", "buy_vol", "sell_vol", "last_decay", "last_slot",
                 "complete")

    def __init__(self, mint, slot):
        self.mint = mint
        self.vq = 0
        self.vt = 0
        self.real = 0
        self.price = 0.0
        self.peak = 0.0
        self.trades = 0
        self.hist = deque()
        self.buy_vol = 0.0
        self.sell_vol = 0.0
        self.last_decay = slot
        self.last_slot = slot
        self.complete = False

    def set_reserves(self, vq, vt, real):
        self.vq = vq
        self.vt = vt
        self.real = real
        if vt > 0 and vq > 0:
            self.price = vq / vt
            if self.price > self.peak:
                self.peak = self.price


class Bot:
    def __init__(self, hello):
        caps = hello["caps"]
        self.max_open = int(caps["max_open_positions"])
        self.max_order_bps = int(caps["max_order_bps_of_real_reserve"])
        self.max_orders = int(caps["max_orders_per_batch"])
        fees = hello["fees"]
        self.tx_fee = int(fees["base_fee_lamports"]) + int(fees["priority_fee_lamports"])
        self.cash = int(hello["capital"]["lamports"])
        self.coins = {}
        self.positions = {}       # mint -> token_amount (from account)
        self.entry = {}           # mint -> {slot, price, peak}
        self.pending = {}         # client_id -> order dict
        self.entries = {}         # mint -> buy count (filled or pending)
        self.bought_distinct = set()
        self.cooldown_until = {}
        self.first_slot = None
        self.next_id = 1

    # -- state updates --------------------------------------------------------
    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    def apply_fills(self, fills, slot):
        for f in fills:
            order = self.pending.pop(f["client_id"], None)
            mint = f["mint"]
            if f["side"] == "buy":
                if f["status"] == "filled":
                    self.bought_distinct.add(mint)
                    tokens = int(f["token_amount"])
                    quote = int(f["quote_lamports"])
                    price = quote / tokens if tokens > 0 else 0.0
                    c = self.coins.get(mint)
                    peak = max(price, c.price if c else 0.0)
                    self.entry[mint] = {"slot": slot, "price": price, "peak": peak}
                else:
                    # Rejected/failed buy: back off briefly, allow a retry later.
                    self.entries[mint] = max(0, self.entries.get(mint, 1) - 1)
                    self.cooldown_until[mint] = slot + 100
            elif f["side"] == "sell" and f["status"] == "filled":
                self.entry.pop(mint, None)
                self.cooldown_until[mint] = slot + COOLDOWN_SLOTS
            _ = order

    def apply_events(self, events, slot):
        touched = []
        seen = set()
        for e in events:
            mint = e["mint"]
            c = self.coin(mint, slot)
            kind = e["event"]
            if kind == "CreateEvent":
                c.set_reserves(int(e["virtual_quote_reserves"]),
                               int(e["virtual_token_reserves"]), 0)
            elif kind == "CompleteEvent":
                c.complete = True
            else:  # TradeEvent
                c.set_reserves(int(e["virtual_quote_reserves"]),
                               int(e["virtual_token_reserves"]),
                               int(e["real_quote_reserves"]))
                c.trades += 1
                dt = slot - c.last_decay
                if dt > 0:
                    decay = 0.5 ** (dt / VOL_HALF_LIFE)
                    c.buy_vol *= decay
                    c.sell_vol *= decay
                    c.last_decay = slot
                amount = int(e["sol_amount"]) / LAMPORTS
                if e["is_buy"]:
                    c.buy_vol += amount
                else:
                    c.sell_vol += amount
                if not c.hist or slot - c.hist[-1][0] >= 5:
                    c.hist.append((slot, c.price))
                while c.hist and c.hist[0][0] < slot - 3000:
                    c.hist.popleft()
            c.last_slot = slot
            if mint not in seen:
                seen.add(mint)
                touched.append(c)
        return touched

    def apply_marks(self, marks):
        for m in marks:
            c = self.coin(m["mint"], m["slot"])
            c.set_reserves(int(m["virtual_quote_reserves"]),
                           int(m["virtual_token_reserves"]),
                           int(m["real_quote_reserves"]))

    def apply_account(self, account):
        self.cash = int(account["cash_lamports"])
        self.positions = {}
        for p in account["positions"]:
            tokens = int(p["token_amount"])
            if tokens > 0:
                self.positions[p["mint"]] = tokens
                if p["mint"] not in self.entry:
                    cost = int(p["cost_lamports"])
                    price = cost / tokens if tokens > 0 else 0.0
                    self.entry[p["mint"]] = {
                        "slot": self.first_slot or 0, "price": price, "peak": price}

    # -- decisions ------------------------------------------------------------
    def free_cash(self):
        free = self.cash
        for o in self.pending.values():
            free -= self.tx_fee
            if o["side"] == "buy":
                free -= o["quote_lamports"]
        return free

    def committed(self):
        mints = set(self.positions)
        for o in self.pending.values():
            if o["side"] == "buy":
                mints.add(o["mint"])
        return mints

    def exit_orders(self, slot):
        orders = []
        pending_sells = {o["mint"] for o in self.pending.values() if o["side"] == "sell"}
        for mint in sorted(self.positions):
            if mint in pending_sells:
                continue
            c = self.coins.get(mint)
            info = self.entry.get(mint)
            if c is None or info is None or c.complete or c.price <= 0:
                continue
            if c.price > info["peak"]:
                info["peak"] = c.price
            entry_price = info["price"]
            if entry_price <= 0:
                continue
            ret = c.price / entry_price - 1.0
            age = slot - info["slot"]
            leave = (
                ret >= TAKE_PROFIT
                or ret <= -STOP_LOSS
                or (info["peak"] / entry_price - 1.0 >= TRAIL_ARM
                    and c.price / info["peak"] - 1.0 <= -TRAIL_DROP)
                or age >= MAX_HOLD_SLOTS
                or (age >= SOFT_HOLD_SLOTS and ret < SOFT_HOLD_MIN_RET)
            )
            if leave:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": self.positions[mint],
                               "max_slippage_bps": SLIPPAGE_BPS})
        return orders

    def entry_orders(self, touched, slot, budget):
        if budget <= 0:
            return []
        elapsed = slot - (self.first_slot or slot)
        committed = self.committed()
        slots_free = self.max_open - len(committed)
        if slots_free <= 0:
            return []
        pending_mints = {o["mint"] for o in self.pending.values()}
        distinct_done = len(self.bought_distinct | committed)
        candidates = []
        for c in touched:
            mint = c.mint
            if mint in committed or mint in pending_mints or c.complete:
                continue
            if slot < self.cooldown_until.get(mint, 0):
                continue
            if self.entries.get(mint, 0) >= MAX_ENTRIES_PER_MINT:
                continue
            if c.price <= 0 or c.peak <= 0:
                continue
            real_sol = c.real / LAMPORTS
            tier_a = real_sol >= TIER_A_REAL_SOL
            if not tier_a and distinct_done >= QUOTA_DISTINCT:
                continue
            min_real = TIER_B_REAL_SOL
            if elapsed >= 25000:
                min_real = min(min_real, 1.2)
            if real_sol < min_real or real_sol > MAX_REAL_SOL:
                continue
            if c.trades < (TIER_A_MIN_TRADES if tier_a else TIER_B_MIN_TRADES):
                continue
            if c.price / c.peak - 1.0 < -PEAK_DD_MAX:
                continue
            # Momentum versus the price ~MOM_SLOTS ago.
            target = slot - MOM_SLOTS
            base = None
            for hist_slot, hist_price in c.hist:
                if hist_slot <= target:
                    base = hist_price
                else:
                    break
            if base is None:
                if not tier_a and c.hist and slot - c.hist[0][0] >= 25:
                    base = c.hist[0][1]
                else:
                    continue
            if base <= 0:
                continue
            momentum = c.price / base - 1.0
            mom_min = TIER_A_MOM_MIN if tier_a else TIER_B_MOM_MIN
            if not tier_a and elapsed >= 25000:
                mom_min = min(mom_min, 0.0)
            if not tier_a and elapsed >= 42000:
                mom_min = -0.2
            if momentum < mom_min or momentum > MOM_MAX:
                continue
            total_vol = c.buy_vol + c.sell_vol
            if total_vol < (TIER_A_MIN_VOL_SOL if tier_a else TIER_B_MIN_VOL_SOL):
                continue
            buy_pressure = c.buy_vol / total_vol if total_vol > 0 else 0.0
            bp_min = TIER_A_BP_MIN if tier_a else TIER_B_BP_MIN
            if not tier_a and elapsed >= 25000:
                bp_min = min(bp_min, 0.52)
            if buy_pressure < bp_min:
                continue
            score = momentum * buy_pressure
            score *= 2.0 if tier_a else 1.0
            if self.entries.get(mint, 0) > 0:
                score *= 0.5
            candidates.append((-score, mint, c, tier_a))
        candidates.sort(key=lambda item: (item[0], item[1]))

        orders = []
        free = self.free_cash()
        for _neg_score, mint, c, tier_a in candidates:
            if len(orders) >= budget or slots_free <= 0:
                break
            if not tier_a and distinct_done >= QUOTA_DISTINCT:
                continue
            max_buy = c.real * self.max_order_bps // 10_000
            size_cap = TIER_A_SIZE_CAP if tier_a else TIER_B_SIZE
            amount = min(max_buy, size_cap, free // 4)
            if amount < MIN_BUY_LAMPORTS:
                continue
            if free < amount + self.tx_fee:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            self.entries[mint] = self.entries.get(mint, 0) + 1
            distinct_done += 1
            slots_free -= 1
            free -= amount + self.tx_fee
        return orders

    def prune(self, slot):
        # Bound memory on long windows: forget coins idle for 6000+ slots
        # that we neither hold nor have orders on. Checked periodically by
        # elapsed slots so it fires whatever the absolute slot numbers are.
        if (slot - (self.first_slot or slot)) % 5000 != 0 and len(self.coins) < 20000:
            return
        keep = set(self.positions) | {o["mint"] for o in self.pending.values()}
        stale = [m for m, c in self.coins.items()
                 if m not in keep and c.last_slot < slot - 6000]
        for m in stale:
            del self.coins[m]

    def on_batch(self, batch):
        slot = int(batch["slot"])
        if self.first_slot is None:
            self.first_slot = slot
        self.apply_fills(batch["fills"], slot)
        self.apply_account(batch["account"])
        self.apply_marks(batch["marks"])
        touched = self.apply_events(batch["events"], slot)
        orders = self.exit_orders(slot)
        orders += self.entry_orders(touched, slot, self.max_orders - len(orders))
        orders = orders[: self.max_orders]
        wire = []
        for o in orders:
            client_id = "o%d" % self.next_id
            self.next_id += 1
            record = dict(o)
            record["client_id"] = client_id
            self.pending[client_id] = record
            if o["side"] == "buy":
                wire.append({"side": "buy", "client_id": client_id,
                             "mint": o["mint"],
                             "quote_lamports": str(o["quote_lamports"]),
                             "max_slippage_bps": o["max_slippage_bps"]})
            else:
                wire.append({"side": "sell", "client_id": client_id,
                             "mint": o["mint"],
                             "token_amount": str(o["token_amount"]),
                             "max_slippage_bps": o["max_slippage_bps"]})
        self.prune(slot)
        return wire


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg)
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
