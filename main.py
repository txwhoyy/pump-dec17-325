"""Fresh-coin momentum bot for the pump.fun 6H paper sprint (agent-fun/replay/v2).

Strategy, in one breath: watch every coin's early tape, buy a fixed slice only
when a young coin shows broad, accelerating buy pressure near its window high,
then leave on a balanced take-profit / stop-loss pair (or a trailing stop once
the trade has paid for itself). Small probe round trips keep the guardrail
pace (>=20 coins with a >=0.01 SOL round trip) without risking real size.

Why these numbers: pump.fun curves either ignite in their first minutes or
bleed out, so entries are restricted to coins 120..2500 slots old -- old
enough that the bundled launch dump has shown itself, young enough that the
move is still ahead. The exit pair (+38% / -7%) is deliberately asymmetric in
the other direction from a scalper's: with ~125bps of curve fees plus slippage
on both legs, a tight take-profit never clears costs, while a tight stop cuts
the many false ignitions before they become drawdown. One fixed stake per
position (no pyramiding) keeps every coin's risk identical and the drawdown
math trivial: five slots x 0.35 SOL is the worst case, well inside 50%.

Deterministic: no clock, no network, no randomness; iteration only over
insertion-ordered dicts fed by the batch stream. Each batch (one slot of
events) is answered with at most max_orders_per_batch orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL
CURVE_FEE = 0.0125  # ~125bps protocol+creator fallback

# --- entry signal -----------------------------------------------------------
WINDOW = 45            # slots of tape judged for momentum
MIN_AGE = 120          # slots since CreateEvent before entry is allowed
MAX_AGE = 2500         # ...and after this the coin is no longer "fresh"
MIN_NET_SOL = 0.6      # net buy SOL (buys - sells) inside the window
MIN_BUYS = 4           # buy trades inside the window
MIN_BUYERS = 4         # distinct buying wallets (broad, not one whale)
MIN_PRICE_UP = 0.08    # price rise across the window, lower bound
MAX_PRICE_UP = 0.90    # ...upper bound: already ran, skip the chase
NEAR_HIGH = 0.93       # price must sit at >=93% of the window high
ACCEL = 0.8            # newer-half net inflow >= 0.8x older half
LONG_WINDOW = 135      # short window + 90 slots of prior tape for decel check
DECEL = 0.6            # short-window inflow rate must keep >=60% of prior rate
MIN_RQ_SOL = 1.2       # real SOL reserve bounds at entry
MAX_RQ_SOL = 45.0

# --- sizing / exits ---------------------------------------------------------
STAKE_SOL = 0.35       # fixed stake per position, single shot
MIN_BUY_SOL = 0.02     # smallest buy worth sending (above 0.01 guardrail)
BUY_SLIP_BPS = 1500
TAKE_PROFIT = 0.38     # sell whole position at +38% over cost
STOP_LOSS = 0.07       # ...or at -7%
TRAIL_ARM = 0.15       # trailing stop arms once value >= cost * 1.15
TRAIL = 0.18           # ...then exits 18% below the peak close value
MAX_HOLD = 900         # slots; stale positions are closed either way
COOLDOWN = 200         # slots before the same coin may be re-entered
MAX_ENTRIES = 2        # entries per coin over the run
MAX_EXPOSURE_SOL = 2.5

# --- guardrail probes -------------------------------------------------------
TARGET_COINS = 26      # pace target, guardrail floor is 20 round trips
PACE_SECS = 14_400     # reach the target pace over the first 4 hours
PROBE_SOL = 0.02       # probe round-trip size (>= 0.01 SOL minimum)
MAX_PROBES = 1


class Tape:
    __slots__ = ("created", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None
        self.trades = []  # (slot, is_buy, sol, user, price)
        self.entries = 0
        self.last_exit = -10**12


class Held:
    __slots__ = ("opened", "peak_value", "exiting", "filled")

    def __init__(self, opened):
        self.opened = opened
        self.peak_value = 0.0
        self.exiting = False
        self.filled = False


tapes = {}
held = {}
probes = {}  # mint -> True once its sell has been sent
my_coins = set()
first_time = None
last_time = None


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = Tape()
        tapes[mint] = t
    return t


def entry_signal(t, now, rq_sol):
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if t.created is None:
        return False
    age = now - t.created
    if age < MIN_AGE or age > MAX_AGE:
        return False
    start = now - WINDOW
    mid = now - WINDOW / 2
    buy_sol = sell_sol = 0.0
    buys = 0
    net_old = net_new = 0.0
    net_prior = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    buyers = set()
    for slot, is_buy, sol, user, price in t.trades:
        if slot <= start:
            start_price = price
            if slot > now - LONG_WINDOW:
                net_prior += sol if is_buy else -sol
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            buyers.add(user)
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys < MIN_BUYS or len(buyers) < MIN_BUYERS:
        return False
    if buy_sol - sell_sol < MIN_NET_SOL:
        return False
    if start_price <= 0 or last <= 0:
        return False
    up = last / start_price - 1.0
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    if net_new <= 0 or net_new < ACCEL * net_old:
        return False
    # Deceleration vs the longer tape: a coin can sit near its window high
    # purely because an earlier burst lifted it there. If that burst's
    # inflow rate (per slot, over the 90 slots before this window) was
    # strong and the current window's rate has faded below DECEL of it,
    # the move is exhausting, not igniting -- skip it even at the high.
    # A flat/negative prior tape means this window IS the ignition, so it
    # is never penalised here.
    if net_prior > 0:
        prior_rate = net_prior / (LONG_WINDOW - WINDOW)
        short_rate = (buy_sol - sell_sol) / WINDOW
        if short_rate < DECEL * prior_rate:
            return False
    return True


def close_value_sol(state, mint, pos, marks):
    """SOL the position would realise selling whole now, fees deducted."""
    curve = state.curves.get(mint)
    if curve is None:
        return 0.0
    mk = marks.get(mint)
    if mk is not None:
        vq = int(mk["virtual_quote_reserves"])
        vt = int(mk["virtual_token_reserves"])
    else:
        vq = curve.virtual_quote_reserves
        vt = curve.virtual_token_reserves
    tokens = pos.token_amount
    if vt + tokens <= 0:
        return 0.0
    gross = tokens * vq / (vt + tokens) / LAMPORTS
    return gross * (1.0 - CURVE_FEE) - state.tx_fee_lamports() / LAMPORTS


def on_batch(state, batch):
    global first_time, last_time
    now = batch["slot"]
    caps = state.hello["caps"]
    order_cap = caps["max_orders_per_batch"]
    tx_sol = state.tx_fee_lamports() / LAMPORTS

    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            my_coins.add(f["mint"])

    traded = []
    traded_seen = set()
    for e in batch["events"]:
        bt = e.get("block_time")
        if bt is not None:
            if first_time is None:
                first_time = bt
            if last_time is None or bt > last_time:
                last_time = bt
        kind = e["event"]
        if kind == "CreateEvent":
            tape_of(e["mint"]).created = e["slot"]
        elif kind == "TradeEvent":
            t = tape_of(e["mint"])
            vt = int(e["virtual_token_reserves"])
            price = int(e["virtual_quote_reserves"]) / vt if vt > 0 else 0.0
            t.trades.append(
                (e["slot"], bool(e["is_buy"]), int(e["sol_amount"]) / LAMPORTS, e["user"], price)
            )
            if e["mint"] not in traded_seen:
                traded_seen.add(e["mint"])
                traded.append(e["mint"])
    for mint in traded:
        t = tapes[mint]
        cut = 0
        while cut < len(t.trades) and t.trades[cut][0] <= now - LONG_WINDOW - 5:
            cut += 1
        if cut:
            del t.trades[:cut]

    marks = {m["mint"]: m for m in batch["marks"]}
    pending_mints = set()
    sell_pending = set()
    for p in state.pending.values():
        pending_mints.add(p.order["mint"])
        if p.order["side"] == "sell":
            sell_pending.add(p.order["mint"])

    orders = []

    # Exits first: take-profit, stop-loss, trailing stop, time stop.
    for mint in list(held):
        h = held[mint]
        pos = state.positions.get(mint)
        if pos is None:
            if mint not in pending_mints:
                del held[mint]
                t = tape_of(mint)
                if h.filled:
                    t.last_exit = now
                else:
                    t.entries = max(0, t.entries - 1)
            continue
        h.filled = True
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        cost = pos.cost_lamports / LAMPORTS
        value = close_value_sol(state, mint, pos, marks)
        if value > h.peak_value:
            h.peak_value = value
        exit_now = h.exiting
        if not exit_now and cost > 0 and value >= cost * (1.0 + TAKE_PROFIT):
            exit_now = True
        if not exit_now and cost > 0 and value <= cost * (1.0 - STOP_LOSS):
            exit_now = True
        if (
            not exit_now
            and cost > 0
            and h.peak_value >= cost * (1.0 + TRAIL_ARM)
            and value <= h.peak_value * (1.0 - TRAIL)
        ):
            exit_now = True
        if not exit_now and now - h.opened > MAX_HOLD:
            exit_now = True
        if not exit_now:
            continue
        h.exiting = True
        if mint in sell_pending or len(orders) >= order_cap:
            continue
        orders.append(
            {"side": "sell", "mint": mint, "token_amount": pos.token_amount,
             "max_slippage_bps": 10_000}
        )

    # Probe round trips: sell the whole probe as soon as its buy lands.
    for mint in list(probes):
        pos = state.positions.get(mint)
        if pos is None:
            if mint not in pending_mints:
                del probes[mint]
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete or mint in pending_mints:
            continue
        if len(orders) >= order_cap:
            break
        orders.append(
            {"side": "sell", "mint": mint, "token_amount": pos.token_amount,
             "max_slippage_bps": 10_000}
        )
        probes[mint] = True

    # Entries: fixed stake, fresh coins with broad accelerating momentum.
    free = state.free_cash_lamports() / LAMPORTS
    slots_left = caps["max_open_positions"] - state.committed_position_count()
    exposure = 0.0
    for mint in held:
        pos = state.positions.get(mint)
        if pos is not None:
            exposure += pos.cost_lamports / LAMPORTS
    for mint in traded:
        if len(orders) >= order_cap or slots_left <= 0:
            break
        if mint in held or mint in probes or mint in pending_mints:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        t = tapes[mint]
        if t.entries >= MAX_ENTRIES or now - t.last_exit < COOLDOWN:
            continue
        rq_sol = curve.real_quote_reserves / LAMPORTS
        if not entry_signal(t, now, rq_sol):
            continue
        cap_sol = state.max_buy_lamports(mint) / LAMPORTS
        amount = min(cap_sol, STAKE_SOL, MAX_EXPOSURE_SOL - exposure, free - tx_sol)
        if amount < MIN_BUY_SOL:
            continue
        orders.append(
            {"side": "buy", "mint": mint,
             "quote_lamports": int(amount * LAMPORTS),
             "max_slippage_bps": BUY_SLIP_BPS}
        )
        held[mint] = Held(now)
        t.entries += 1
        free -= amount + tx_sol
        exposure += amount
        slots_left -= 1

    # Guardrail pacing: tiny probe round trips on liquid coins when the
    # distinct-coin count lags the pace toward 20+ round trips.
    # Late-window discipline: the linear pace assumes probes always find a
    # liquid fresh coin, which fails when the tape thins out. Past the 4h
    # pace horizon, if the distinct-coin count is still under the 20-coin
    # guardrail floor (plus a small buffer for probes that never fill),
    # run two probes concurrently instead of one so the shortfall closes
    # before the 6h sprint ends rather than in its final minutes.
    elapsed = (last_time - first_time) if (first_time is not None and last_time is not None) else 0
    urgent = elapsed > PACE_SECS and len(my_coins) < 22
    max_probes = 2 if urgent else MAX_PROBES
    if (
        len(probes) < max_probes
        and slots_left > 0
        and first_time is not None
        and last_time is not None
        and len(orders) < order_cap
    ):
        pace = min(1.0, elapsed / PACE_SECS)
        if len(my_coins) < int(TARGET_COINS * pace + 0.999):
            min_rq = PROBE_SOL * 10_000 / caps["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= order_cap or len(probes) >= max_probes:
                    break
                if mint in held or mint in probes or mint in pending_mints:
                    continue
                if mint in my_coins or mint in state.positions:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / LAMPORTS < min_rq * 1.5:
                    continue
                if free < PROBE_SOL + 2 * tx_sol:
                    break
                orders.append(
                    {"side": "buy", "mint": mint,
                     "quote_lamports": int(PROBE_SOL * LAMPORTS),
                     "max_slippage_bps": BUY_SLIP_BPS}
                )
                probes[mint] = False
                free -= PROBE_SOL + tx_sol
                slots_left -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
