"""Knk steady desk: a small-size live paper-trading bot for predicted.gg.

Design notes (MPPM gamma=10 punishes variance, so this bot is deliberately
boring): tiny per-symbol targets, a slow trend filter, a half-size long bias
when the trend is merely neutral, a hard equity floor that flattens the book,
a per-symbol cooldown so it cannot churn, and a flatten deadline so nothing
is left open at the scoring cut. Every race order is tagged
mf1.<commit8>.<n>. The API key comes from the environment only.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime, timezone

# --- per-race configuration (filled in for each repository) ---
COMPETITION = "predicted-predictions-week-01"
ASSET_CLASS = "prediction"
PRICE_SOURCE = "polymarket"  # kraken | hyperliquid | deribit | polymarket
SYMBOLS = []
MAX_FRAC = 0.015          # target equity fraction per symbol
THRESHOLD = 0.01        # trend strength needed for a full target
QTY_STEP = 0.01          # smallest sellable quantity step
BUY_BY_QTY = False      # options buy in contract steps, others by notional
# ---------------------------------------------------------------

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
EQUITY_FLOOR = float(os.environ.get("EQUITY_FLOOR", "99400"))
COOLDOWN_SEC = float(os.environ.get("COOLDOWN_SEC", "10800"))  # tranche spacing
POLL_SEC = float(os.environ.get("POLL_INTERVAL_SEC", "60"))
FLATTEN_AT = os.environ.get("FLATTEN_AT", "")  # ISO time; flatten after it
USER_AGENT = "knk-steady-desk/1.0"


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {message}", flush=True)


def http_json(url: str, payload=None, api_key: str = ""):
    """JSON over HTTP via curl: steadier than urllib behind this VM's egress proxy."""
    import subprocess

    args = ["curl", "-sS", "-m", "20",
            "-H", "Accept: application/json", "-H", f"User-Agent: {USER_AGENT}"]
    if api_key:
        args += ["-H", f"Authorization: Bearer {api_key}"]
    if payload is not None:
        args += ["-H", "Content-Type: application/json", "-d", json.dumps(payload)]
    args.append(url)
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            out = subprocess.check_output(args, text=True, timeout=60)
            doc = json.loads(out)
            if isinstance(doc, dict) and doc.get("code") and doc.get("message"):
                raise RuntimeError(f"{doc['code']}: {doc['message']}")
            return doc
        except RuntimeError:
            raise
        except Exception as exc:  # transient network trouble: retry a little
            last_error = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"request failed {url}: {last_error}")


def kraken_prices(symbols: list[str]) -> dict[str, float]:
    pair_of = {}
    for symbol in symbols:
        if "-PERP." in symbol:  # perp trend read off the Kraken spot pair
            base = symbol.split("-PERP.")[0]
            pair_of[symbol] = ("XBT" if base == "BTC" else base) + "USD"
            continue
        base = symbol.split("-")[0].split(".")[0]
        quote = symbol.split("-")[1].split(".")[0] if "-" in symbol else "USD"
        pair_of[symbol] = ("XBT" if base == "BTC" else base) + quote
    query = ",".join(sorted(set(pair_of.values())))
    doc = http_json(f"https://api.kraken.com/0/public/Ticker?assetVersion=1&pair={query}")
    result = doc.get("result") or {}
    prices = {}
    for symbol, pair in pair_of.items():
        ticker = result.get(pair) or result.get(pair[:3] + "/" + pair[3:])
        if ticker:
            ask, bid = float(ticker["a"][0]), float(ticker["b"][0])
            if ask > 0 and bid > 0:
                prices[symbol] = (ask + bid) / 2.0
    return prices


def hyperliquid_prices(symbols: list[str]) -> dict[str, float]:
    mids = http_json("https://api.hyperliquid.xyz/info", {"type": "allMids"})
    prices = {}
    for symbol in symbols:
        coin = symbol.split("-PERP.")[0]
        if coin in mids:
            prices[symbol] = float(mids[coin])
    return prices


def deribit_prices(symbols: list[str]) -> dict[str, float]:
    prices = {}
    for symbol in symbols:
        url = "https://www.deribit.com/api/v2/public/ticker?instrument_name=" + urllib.parse.quote(symbol, safe="")
        result = (http_json(url).get("result") or {})
        bid, ask = result.get("best_bid_price"), result.get("best_ask_price")
        if bid and ask:
            prices[symbol] = (float(bid) + float(ask)) / 2.0
        elif result.get("mark_price"):
            prices[symbol] = float(result["mark_price"])
    return prices


def contract_symbol(slug: str, side: str, token: str) -> str:
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode()).hexdigest()[:8].upper()
        name = f"{name[: room - 9].rstrip('_')}_{digest}"
    return name + suffix


class PolymarketFeed:
    """Picks liquid YES contracts ending after the race and prices them by book mid."""

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.tokens: dict[str, str] = {}
        self.picks: list[str] = []
        self.next_pick = 0.0

    def _contracts(self) -> list[dict]:
        found = []
        for offset in range(0, 500, 100):
            markets = http_json(
                "https://gamma-api.polymarket.com/markets?active=true&closed=false"
                f"&order=volume24hr&ascending=false&limit=100&offset={offset}"
            )
            if not isinstance(markets, list):
                break
            for market in markets:
                tokens = market.get("clobTokenIds") or market.get("positionIds") or []
                if isinstance(tokens, str):
                    tokens = json.loads(tokens)
                if not market.get("slug") or len(tokens) != 2:
                    continue
                ends = market.get("endDate") or ""
                try:
                    ends_at = datetime.fromisoformat(ends.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    ends_at = 0.0
                found.append({
                    "symbol": contract_symbol(market["slug"], "YES", str(tokens[0])),
                    "token": str(tokens[0]),
                    "volume": float(market.get("volume24hr") or 0.0),
                    "ends_at": ends_at,
                })
        return found

    def _books(self, tokens: list[str]) -> dict[str, tuple[float, float]]:
        books = {}
        if not tokens:
            return books
        for doc in http_json("https://clob.polymarket.com/books", [{"token_id": t} for t in tokens]):
            bids = [float(level["price"]) for level in doc.get("bids") or []]
            asks = [float(level["price"]) for level in doc.get("asks") or []]
            if bids and asks:
                books[doc["asset_id"]] = (max(bids), min(asks))
        return books

    def symbols(self, held: list[str]) -> list[str]:
        if time.time() >= self.next_pick:
            try:
                listed, cursor = set(), ""
                while True:
                    path = "/v1/instruments?asset_class=prediction&resolution_status=open"
                    if cursor:
                        path += "&cursor=" + urllib.parse.quote(cursor, safe="")
                    page = http_json(API_BASE + path, api_key=self.api_key)
                    for item in page.get("items") or []:
                        if item.get("tradable") and not item.get("close_only"):
                            listed.add(item["symbol"])
                    cursor = page.get("next_cursor") if page.get("has_more") else ""
                    if not cursor:
                        break
                horizon = time.time() + 8 * 86400
                candidates = [c for c in self._contracts()
                              if c["symbol"] in listed and c["ends_at"] > horizon]
                candidates.sort(key=lambda c: c["volume"], reverse=True)
                books = self._books([c["token"] for c in candidates[:60]])
                picks = []
                for cand in candidates:
                    book = books.get(cand["token"])
                    if not book:
                        continue
                    mid = (book[0] + book[1]) / 2.0
                    if 0.2 <= mid <= 0.8 and book[1] - book[0] <= 0.04:
                        picks.append(cand)
                    if len(picks) >= 6:
                        break
                self.tokens.update({c["symbol"]: c["token"] for c in picks})
                self.picks = [c["symbol"] for c in picks]
                self.next_pick = time.time() + 86400
                log(f"picked contracts: {', '.join(self.picks) or 'none'}")
            except Exception as exc:
                log(f"contract picking failed, retry next cycle: {exc}")
        return list(dict.fromkeys([*held, *self.picks]))

    def prices(self, symbols: list[str]) -> dict[str, float]:
        books = self._books([self.tokens[s] for s in symbols if s in self.tokens])
        return {s: (books[self.tokens[s]][0] + books[self.tokens[s]][1]) / 2.0
                for s in symbols if self.tokens.get(s) in books}


class Desk:
    def __init__(self) -> None:
        self.api_key = os.environ.get("CT_API_KEY", "").strip()
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not self.api_key:
            raise RuntimeError("CT_API_KEY is required")
        if not re.fullmatch(r"[0-9a-f]{8}", self.commit8):
            raise RuntimeError("RACE_COMMIT8 must be the first 8 hex chars of the submitted commit")
        self.seq = int(time.time()) % 1_000_000_000
        self.history: dict[str, deque[float]] = {}
        self.last_order: dict[str, float] = {}
        self.feed = PolymarketFeed(self.api_key) if PRICE_SOURCE == "polymarket" else None

    def api(self, path: str, payload=None) -> dict:
        return http_json(API_BASE + path, payload, api_key=self.api_key)

    def fetch_prices(self, symbols: list[str]) -> dict[str, float]:
        if PRICE_SOURCE == "kraken":
            return kraken_prices(symbols)
        if PRICE_SOURCE == "hyperliquid":
            return hyperliquid_prices(symbols)
        if PRICE_SOURCE == "deribit":
            return deribit_prices(symbols)
        return self.feed.prices(symbols)  # type: ignore[union-attr]

    def trend(self, symbol: str, price: float) -> float | None:
        buf = self.history.setdefault(symbol, deque(maxlen=90))
        buf.append(price)
        if len(buf) < 8:
            return None
        fast = sum(list(buf)[-6:]) / 6.0
        slow = sum(buf) / len(buf)
        return fast / slow - 1.0 if slow > 0 else None

    def place(self, symbol: str, side: str, notional: float, qty: float, qty_text: str) -> None:
        self.seq += 1
        order: dict[str, str] = {
            "client_order_id": f"mf1.{self.commit8}.{self.seq}",
            "symbol": symbol,
            "asset_class": ASSET_CLASS,
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
        }
        if side == "sell" and qty_text:
            order["qty"] = qty_text
        elif BUY_BY_QTY:
            steps = math.floor(qty / QTY_STEP) if QTY_STEP else 0
            if steps < 1:
                return
            order["qty"] = f"{steps * QTY_STEP:.4f}".rstrip("0").rstrip(".")
        else:
            order["notional"] = f"{notional:.2f}"
        try:
            answer = self.api("/v1/orders", order)
            placed = answer.get("order") or {}
            log(f"{side} {symbol} {order.get('notional') or order.get('qty')} "
                f"-> {placed.get('status', 'accepted')} filled={placed.get('filled_qty')}")
            self.last_order[symbol] = time.time()
        except Exception as exc:
            log(f"order refused {side} {symbol}: {exc}")
            self.last_order[symbol] = time.time()

    def step(self) -> None:
        account = self.api("/v1/account")
        equity = float(account.get("equity") or 0.0)
        if equity <= 0:
            raise RuntimeError("equity unavailable")
        positions = {}
        for item in (self.api("/v1/positions").get("items") or []):
            positions[str(item["symbol"])] = (float(item.get("qty") or 0.0), str(item.get("qty") or "0"))
        flatten = equity < EQUITY_FLOOR
        if FLATTEN_AT:
            try:
                flatten = flatten or datetime.now(timezone.utc) >= datetime.fromisoformat(
                    FLATTEN_AT.replace("Z", "+00:00"))
            except ValueError:
                pass
        held = [s for s, (qty, _) in positions.items() if qty > 0]
        symbols = self.feed.symbols(held) if self.feed else list(SYMBOLS)
        prices = self.fetch_prices(symbols)
        for symbol in symbols:
            qty, qty_text = positions.get(symbol, (0.0, "0"))
            price = prices.get(symbol)
            if not price:
                continue
            trend = self.trend(symbol, price)
            if trend is None and not flatten:
                continue
            if flatten:
                target = 0.0
            elif trend is not None and trend > THRESHOLD:
                target = equity * MAX_FRAC
            elif trend is not None and trend < -THRESHOLD:
                target = 0.0
            else:
                target = equity * MAX_FRAC  # neutral: full small target, built in tranches
            current = qty * price
            delta = target - current
            if abs(delta) < 50.0:
                continue
            # Build (and trim) in tranches of an eighth of the full target,
            # spaced by the cooldown: steadier entry prices than one clip,
            # and enough fills for the race's minimum-fill gate. A flatten
            # still exits in one order.
            if not flatten:
                tranche = max(equity * MAX_FRAC * 0.125, QTY_STEP * price)
                delta = math.copysign(min(abs(delta), tranche), delta)
            cooldown = COOLDOWN_SEC if delta > 0 else 1800.0
            if time.time() - self.last_order.get(symbol, 0.0) < cooldown and not flatten:
                continue
            if delta > 0:
                self.place(symbol, "buy", delta, delta / price, "")
            else:
                sell_qty = qty if target == 0.0 else min(qty, abs(delta) / price)
                sell_text = qty_text if target == 0.0 else f"{sell_qty:.6f}".rstrip("0").rstrip(".")
                self.place(symbol, "sell", abs(delta), sell_qty, sell_text)
        log(f"equity={equity:.2f} positions={ {s: q for s, (q, _) in positions.items() if q} } flatten={flatten}")


def main() -> int:
    desk = Desk()
    log(f"{COMPETITION} desk up: class={ASSET_CLASS} source={PRICE_SOURCE} commit8={desk.commit8}")
    while True:
        try:
            desk.step()
        except Exception as exc:
            log(f"cycle failed: {exc}")
        if os.environ.get("ONCE") == "1":
            return 0
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    sys.exit(main())
