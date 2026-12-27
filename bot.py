"""Steady Odds Week: tiny, diversified prediction-market paper bot.

One tick per invocation (scheduled every 30 minutes). Strategy, in order:
1. Complementary YES+NO basket arbitrage when both asks sum to <= 0.985
   (locked payout $1 at resolution), equal quantity on both legs.
2. Otherwise a diversified heavy-favourite basket: liquid contracts quoted
   0.88-0.965, one contract per event, small per-contract cap.
Exits bank gains at >= 0.99, cut a leg that falls 0.12 below entry, and
flatten near the deadline. Daily and weekly loss stops halt new entries.
Every race order is tagged mf1.<commit8>.<n> with a persisted counter.
Quotes come from Polymarket's public CLOB book; a contract whose quote
cannot be matched reliably is skipped, never traded blind.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://predicted.gg"
CLOB = "https://clob.polymarket.com"
GAMMA = "https://gamma-api.polymarket.com"
DEADLINE = datetime(2027, 1, 2, 23, 47, tzinfo=timezone.utc)
ARB_MAX_SUM = 0.985
ARB_PAIR_CAP = 0.006        # fraction of equity per pair
ARB_GROSS_CAP = 0.05
FAV_MIN, FAV_MAX = 0.88, 0.965
FAV_CAP = 0.0035            # fraction of equity per contract
FAV_GROSS_CAP = 0.035
MAX_OPEN = 12
TAKE_PROFIT = 0.99
STOP_DROP = 0.12
DAY_STOP = -0.0015          # fraction of equity
WEEK_STOP = -0.004
MIN_QTY = 5.0               # contracts; refined from instruments at runtime
UA = "steady-odds-week/1.0"


def http_json(url, key=None, payload=None, timeout=25):
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json", "User-Agent": UA}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="GET" if payload is None else "POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


class Bot:
    def __init__(self, workdir: Path):
        self.workdir = workdir
        secret = json.loads((workdir / "agent-secret.json").read_text())
        self.key = secret["api_key"]
        self.handle = secret["handle"]
        self.state_path = workdir / "bot-state.json"
        self.state = (json.loads(self.state_path.read_text())
                      if self.state_path.exists() else
                      {"counter": 0, "entries": {}, "day": "", "day_start_equity": None,
                       "week_start_equity": None, "fills_seen": 0})
        commit_file = workdir / "commit8.txt"
        self.commit8 = commit_file.read_text().strip() if commit_file.exists() else "00000000"

    def log(self, msg):
        line = f"{datetime.now(timezone.utc).isoformat()} {msg}"
        print(line, flush=True)
        with open(self.workdir / "bot.log", "a") as fh:
            fh.write(line + "\n")

    def save(self):
        self.state_path.write_text(json.dumps(self.state, indent=1))

    def next_tag(self):
        self.state["counter"] += 1
        return f"mf1.{self.commit8}.{self.state['counter']}"

    def order(self, symbol, side, qty, limit_price=None):
        payload = {"client_order_id": self.next_tag(), "symbol": symbol,
                   "asset_class": "prediction", "side": side,
                   "qty": f"{qty:.2f}", "time_in_force": "gtc",
                   "type": "limit" if limit_price else "market"}
        if limit_price:
            payload["limit_price"] = f"{limit_price:.4f}"
        self.save()  # persist the tag counter before the order can land
        try:
            resp = http_json(f"{API}/v1/orders", self.key, payload)
            self.log(f"order {payload['client_order_id']} {side} {qty:.2f} {symbol} "
                     f"limit={limit_price} -> {json.dumps(resp)[:300]}")
            return resp
        except Exception as exc:  # venue refusal is data, not a crash
            self.log(f"order refused {symbol} {side}: {exc}")
            return None

    def instruments(self):
        data = http_json(f"{API}/v1/instruments?asset_class=prediction&resolution_status=open",
                         self.key)
        rows = data if isinstance(data, list) else data.get("items", [])
        return [r for r in rows if isinstance(r, dict) and r.get("symbol")
                and r.get("tradable") and not r.get("close_only")]

    def token_id(self, inst):
        """Map an instrument to its Polymarket CLOB token via gamma search.

        The instrument name is the Polymarket market question verbatim;
        only an exact question match with Yes/No outcomes is trusted.
        Mappings are cached in state so search runs once per contract.
        """
        cache = self.state.setdefault("tokens", {})
        if inst["symbol"] in cache:
            return cache[inst["symbol"]] or None
        import urllib.parse
        q = urllib.parse.quote(inst["name"])
        try:
            found = http_json(f"{GAMMA}/public-search?q={q}&limit_per_type=5", timeout=15)
        except Exception as exc:
            self.log(f"gamma search failed {inst['symbol']}: {exc}")
            return None
        for event in found.get("events", []):
            for market in event.get("markets", []):
                if market.get("question") != inst["name"] or market.get("closed"):
                    continue
                outcomes = json.loads(market.get("outcomes") or "[]")
                tokens = json.loads(market.get("clobTokenIds") or "[]")
                want = "Yes" if inst.get("outcome_side") == "yes" else "No"
                if want in outcomes and len(tokens) == len(outcomes):
                    token = str(tokens[outcomes.index(want)])
                    cache[inst["symbol"]] = token
                    return token
        self.log(f"no gamma match {inst['symbol']} name={inst['name']!r}")
        cache[inst["symbol"]] = ""  # negative cache: do not re-search every tick
        return None

    def quote(self, inst):
        """Best bid/ask from the Polymarket CLOB book for this contract."""
        token = self.token_id(inst)
        if not token:
            return None
        try:
            book = http_json(f"{CLOB}/book?token_id={token}", timeout=15)
            bids = [float(b["price"]) for b in book.get("bids", [])]
            asks = [float(a["price"]) for a in book.get("asks", [])]
            if not bids or not asks:
                return None
            return {"bid": max(bids), "ask": min(asks),
                    "ask_size": sum(float(a["size"]) for a in book["asks"]
                                    if float(a["price"]) == min(asks))}
        except Exception as exc:
            self.log(f"quote failed {inst.get('symbol')}: {exc}")
            return None

    def tick(self):
        now = datetime.now(timezone.utc)
        acct = http_json(f"{API}/v1/account", self.key)
        equity = float(acct.get("equity") or acct.get("cash") or 0)
        pos_data = http_json(f"{API}/v1/positions", self.key)
        positions = pos_data if isinstance(pos_data, list) else pos_data.get("positions", [])
        held = {p["symbol"]: p for p in positions if float(p.get("qty") or 0) > 0}
        self.log(f"tick equity={equity:.2f} open={len(held)}")
        if equity <= 0:
            self.log("no equity reported; skip")
            return
        if self.state["week_start_equity"] is None:
            self.state["week_start_equity"] = equity
        today = now.strftime("%Y-%m-%d")
        if self.state["day"] != today:
            self.state["day"] = today
            self.state["day_start_equity"] = equity
        week_pnl = (equity - self.state["week_start_equity"]) / self.state["week_start_equity"]
        day_pnl = (equity - self.state["day_start_equity"]) / self.state["day_start_equity"]
        insts = self.instruments()
        by_symbol = {i["symbol"]: i for i in insts}
        # Quote concurrently: a serial gamma search per contract is too slow
        # for a 30-minute tick. Twelve workers keep public endpoints polite.
        from concurrent.futures import ThreadPoolExecutor
        quotes = {}
        with ThreadPoolExecutor(max_workers=12) as pool:
            for inst, q in zip(insts, pool.map(self.quote, insts)):
                if q:
                    quotes[inst["symbol"]] = q
        self.save()  # persist token cache even if entries later fail
        self.log(f"instruments={len(insts)} quoted={len(quotes)}")
        self.manage_exits(now, held, quotes)
        hours_left = (DEADLINE - now).total_seconds() / 3600
        if hours_left <= 12:
            self.log("final 12h: no new entries")
            self.save()
            return
        if week_pnl <= WEEK_STOP:
            self.log(f"week stop hit {week_pnl:.4%}: no new entries")
            self.save()
            return
        if day_pnl <= DAY_STOP:
            self.log(f"day stop hit {day_pnl:.4%}: no new entries today")
            self.save()
            return
        gross = sum(float(p.get("market_value") or 0) for p in held.values())
        placed = self.arb_entries(by_symbol, quotes, held, equity, gross)
        if placed == 0:
            self.favourite_entries(by_symbol, quotes, held, equity, gross)
        self.save()

    def manage_exits(self, now, held, quotes):
        hours_left = (DEADLINE - now).total_seconds() / 3600
        for symbol, pos in held.items():
            q = quotes.get(symbol)
            if not q:
                continue
            qty = float(pos.get("qty") or 0)
            entry = float(pos.get("avg_price") or pos.get("average_price") or 0)
            bid = q["bid"]
            reason = None
            if bid >= TAKE_PROFIT:
                reason = "take-profit"
            elif entry and bid <= entry - STOP_DROP:
                reason = "stop-drop"
            elif hours_left <= 12 and entry and bid >= entry - 0.02:
                reason = "deadline-flatten"
            if reason and qty > 0:
                self.log(f"exit {symbol} qty={qty} bid={bid} entry={entry} ({reason})")
                if self.order(symbol, "sell", qty, limit_price=max(bid - 0.005, 0.01)):
                    self.state["entries"].pop(symbol, None)

    def arb_entries(self, by_symbol, quotes, held, equity, gross):
        pairs = {}
        for symbol in quotes:
            if "_YES." in symbol:
                base, venue = symbol.split("_YES.", 1)
                no = f"{base}_NO.{venue}"
                if no in quotes:
                    pairs[base] = (symbol, no)
        placed = 0
        for base, (yes, no) in sorted(pairs.items()):
            if yes in held or no in held:
                continue
            total = quotes[yes]["ask"] + quotes[no]["ask"]
            if total > ARB_MAX_SUM or total <= 0:
                continue
            budget = min(equity * ARB_PAIR_CAP, equity * ARB_GROSS_CAP - gross)
            qty = int(budget / total)
            qty = min(qty, int(quotes[yes]["ask_size"]), int(quotes[no]["ask_size"]))
            if qty < MIN_QTY:
                continue
            self.log(f"arb {base} yes_ask={quotes[yes]['ask']} no_ask={quotes[no]['ask']} "
                     f"sum={total:.4f} qty={qty}")
            ok1 = self.order(yes, "buy", qty, limit_price=quotes[yes]["ask"])
            ok2 = self.order(no, "buy", qty, limit_price=quotes[no]["ask"])
            if ok1 and ok2:
                placed += 1
                gross += qty * total
                self.state["entries"][yes] = quotes[yes]["ask"]
                self.state["entries"][no] = quotes[no]["ask"]
            time.sleep(1)
        return placed

    def favourite_entries(self, by_symbol, quotes, held, equity, gross):
        held_events = {s.rsplit("_", 1)[0] for s in held}
        candidates = []
        for symbol, q in quotes.items():
            if symbol in held or not (FAV_MIN <= q["ask"] <= FAV_MAX):
                continue
            if q["ask_size"] < MIN_QTY * 4 or q["bid"] < q["ask"] - 0.03:
                continue
            event = symbol.rsplit("_", 1)[0]
            if event in held_events:
                continue
            candidates.append((q["ask"], symbol))
        candidates.sort(reverse=True)  # closest to certain first
        room = MAX_OPEN - len(held)
        for ask, symbol in candidates:
            if room <= 0:
                break
            budget = min(equity * FAV_CAP, equity * FAV_GROSS_CAP - gross)
            qty = int(budget / ask)
            if qty < MIN_QTY:
                continue
            self.log(f"favourite {symbol} ask={ask} qty={qty}")
            if self.order(symbol, "buy", qty, limit_price=ask):
                gross += qty * ask
                room -= 1
                self.state["entries"][symbol] = ask
            time.sleep(1)


def main() -> int:
    workdir = Path(os.environ.get("BOT_WORKDIR") or Path(__file__).resolve().parent.parent)
    bot = Bot(workdir)
    try:
        bot.tick()
    except Exception as exc:
        bot.log(f"tick failed: {type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
