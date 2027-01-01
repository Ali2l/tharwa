"""Separate, paper-only Alpaca crypto account and symbol boundary."""
from __future__ import annotations

import asyncio
import copy
import inspect
import json
import math
import os
import re
import socket
import threading
import time
import weakref
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path

from requests import Session
from requests.adapters import HTTPAdapter

from mrmrktkt.crypto_swing.amounts import floor_quantity
from mrmrktkt.execution.base import BrokerOrder, BrokerUnavailableError, OrderStatus
from mrmrktkt.sleeves.execution import call

_NOT_SENT = object()
_SUBMISSIONS: dict[tuple[str, str], set[object]] = {}
_SUBMISSIONS_LOCK = threading.Lock()
_ACCOUNT_SUMMARY_TIMEOUT = 10
_ACCOUNT_SUMMARY_WAIT = 3
_CLOSE_TIMEOUT = 4.8


class _InterruptibleConnection:
    """Keep checked-out sockets reachable when the owning session closes."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        with self.owner._connection_lock:
            self.owner._connections.add(self)

    def connect(self):
        self.owner._check_open(self)
        super().connect()
        # HTTP/1.0 and Connection: close detach connection.sock after headers;
        # the response's file can still own this socket while reading its body.
        self._crypto_socket = self.sock
        # Closing may have raced a TCP/TLS connection attempt.
        self.owner._check_open(self)


class _DefaultTimeoutAdapter(HTTPAdapter):
    """Bound each SDK HTTP request, including read-only SDK retries."""

    def __init__(self, *args, request_timeout=(5, 20), **kwargs):
        self._request_timeout = request_timeout
        self._connection_lock = threading.RLock()
        self._connections = weakref.WeakSet()
        self._closed = False
        super().__init__(*args, **kwargs)

    def _configure_pool(self, manager):
        if getattr(manager, "_crypto_owner", None) is self:
            return
        pools = {}
        for scheme, pool in manager.pool_classes_by_scheme.items():
            class Connection(_InterruptibleConnection, pool.ConnectionCls):
                owner = self

            class Pool(pool):
                ConnectionCls = Connection

            pools[scheme] = Pool
        manager.pool_classes_by_scheme = pools
        manager._crypto_owner = self

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self._configure_pool(self.poolmanager)

    def proxy_manager_for(self, *args, **kwargs):
        with self._connection_lock:
            manager = super().proxy_manager_for(*args, **kwargs)
            self._configure_pool(manager)
            return manager

    @staticmethod
    def _interrupt(connection):
        sock = connection.sock or getattr(connection, "_crypto_socket", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # Already closed by the request's worker.

    def _check_open(self, connection=None):
        if self._closed:
            if connection is not None:
                self._interrupt(connection)
            raise RuntimeError("Crypto HTTP client is closed")

    def send(self, request, **kwargs):
        self._check_open()
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = self._request_timeout
        return super().send(request, **kwargs)

    def close(self):
        with self._connection_lock:
            self._closed = True
            # Session.close() alone only clears idle pooled connections. Shutdown
            # also releases a worker blocked on response headers or response data.
            for connection in tuple(self._connections):
                self._interrupt(connection)
        super().close()


def failure(message, cause="alpaca", **details):
    return BrokerUnavailableError(message, cause_code=cause, details=details)


def _value(value):
    return str(getattr(value, "value", value))


def _account_identity(value):
    """Reject absent identities and synthetic broker/display fallbacks."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if (not value or value.upper() in {"NONE", "NULL", "UNKNOWN", "ERROR", "TIMEOUT", "IBKR"}
            or value.upper().startswith(("ALPACA-", "PAPER-", "IBKR-", "SIMULATED", "SYNTHETIC"))):
        return None
    return value


def broker_symbol(symbol: str) -> str:
    if not re.fullmatch(r"[A-Z0-9]+/USDT", symbol):
        raise failure("Invalid crypto symbol", "order_unclear")
    return symbol[:-4] + "USD"


def ledger_symbol(symbol: str) -> str:
    if re.fullmatch(r"[A-Z0-9]+/?USD", symbol):
        return symbol.removesuffix("USD").rstrip("/") + "/USDT"
    raise failure("Unexpected symbol in crypto account", "mismatch")


@dataclass(frozen=True)
class CryptoAsset:
    symbol: str
    min_order_size: float
    min_trade_increment: float
    tradable: bool = True


@dataclass(frozen=True)
class CryptoPosition:
    symbol: str
    quantity: float
    is_crypto: bool = True


@dataclass(frozen=True)
class SubmissionRejected:
    status_code: int
    reason: str


@dataclass(frozen=True)
class SubmissionAcceptedUnknown:
    """A duplicate client ID proves acceptance but supplies no order snapshot."""


class AlpacaCryptoBroker:
    def __init__(self, cache_dir, *, trading_client=None, quote_client=None):
        self.cache_path = Path(cache_dir) / "alpaca_assets.json"
        self._trading, self._quotes = trading_client, quote_client
        self._mutations = None
        self._configured_clients = set()
        self.known_assets: dict[str, CryptoAsset] = {}
        self.buy_assets: dict[str, CryptoAsset] = {}
        self._cache = None
        self.account = None
        self._ready = False
        self._summary_client = None
        self._summary_task = None
        self._summary_operation = None
        self._summary_thread = None
        self._closed = False
        self._summary_checked = None
        self._summary_updated = None
        self._summary = {"cash": None, "equity": None, "stale": True}

    async def read_account_summary(self):
        """Wait briefly for a shared refresh when account figures are missing or expired."""
        now = time.monotonic()
        if (not self._closed and (self._summary_task is None or self._summary_task.done())
                and (self._summary_operation is None or self._summary_operation.done())
                and (self._summary_checked is None or now - self._summary_checked >= 60)):
            self._summary_task = asyncio.create_task(self._refresh_account_summary())
        if (not self._closed and self._summary_task is not None and not self._summary_task.done()
                and (self._summary_updated is None or now - self._summary_updated >= 60)):
            await asyncio.wait({asyncio.shield(self._summary_task)}, timeout=_ACCOUNT_SUMMARY_WAIT)
            now = time.monotonic()
        return {**self._summary, "stale": (
            self._summary["stale"] or self._summary_updated is None
            or now - self._summary_updated >= 60)}

    def _account_summary_client(self):
        self._clients()
        if self._summary_client is None:
            from alpaca.common.rest import RESTClient

            if isinstance(self._trading, RESTClient):
                self._summary_client = copy.copy(self._trading)
                self._summary_client._session = Session()
                self._summary_client._retry = 0
                self._summary_client._retry_wait = 0
                self._summary_client._retry_codes = ()
                for scheme in ("https://", "http://"):
                    self._summary_client._session.mount(scheme, _DefaultTimeoutAdapter(
                        request_timeout=(2, 3), max_retries=0))
            else:
                self._summary_client = self._trading
        return self._summary_client

    async def _refresh_account_summary(self):
        if self._closed:
            return
        try:
            method = self._account_summary_client().get_account
            if inspect.iscoroutinefunction(method):
                operation = asyncio.create_task(method())
            else:
                loop = asyncio.get_running_loop()
                operation = loop.create_future()

                def finish(result=None, error=None):
                    if not operation.done():
                        if error is None:
                            operation.set_result(result)
                        else:
                            operation.set_exception(error)

                def invoke():
                    try:
                        result, error = method(), None
                    except Exception as exc:  # noqa: BLE001 -- returned to the background task
                        result, error = None, exc
                    try:
                        loop.call_soon_threadsafe(finish, result, error)
                    except RuntimeError:  # The application has already closed its event loop.
                        pass

                # A stalled dashboard read must not occupy the order path's executor.
                self._summary_thread = threading.Thread(
                    target=invoke, name="crypto-account-summary", daemon=True)
                self._summary_thread.start()
            self._summary_operation = operation
            operation.add_done_callback(lambda future: None if future.cancelled() else future.exception())
            # Keep tracking a timed-out worker so subsequent requests cannot pile up reads.
            account = await asyncio.wait_for(asyncio.shield(operation), _ACCOUNT_SUMMARY_TIMEOUT)
            cash, equity = float(account.cash), float(account.equity)
            if not all(math.isfinite(value) for value in (cash, equity)):
                raise ValueError("Invalid account figures")
            self._summary = {"cash": cash, "equity": equity, "stale": False}
            self._summary_updated = time.monotonic()
        except Exception:  # noqa: BLE001 -- never expose SDK errors or account identifiers
            self._summary = {**self._summary, "stale": True}
        finally:
            self._summary_checked = time.monotonic()

    async def close(self):
        """Stop refreshes and release broker HTTP workers within five seconds."""
        self._closed = True
        self._ready = False
        self._summary = {**self._summary, "stale": True}
        deadline = time.monotonic() + _CLOSE_TIMEOUT
        pending = {task for task in (self._summary_task, self._summary_operation)
                   if task is not None and not task.done()}
        for task in pending:
            task.cancel()
        sessions = {getattr(client, "_session", None) for client in (
            self._summary_client, self._mutations, self._trading, self._quotes)}
        for session in sessions - {None}:
            session.close()
        if pending:
            await asyncio.wait(pending, timeout=max(0, deadline - time.monotonic()))
        # Do not use the shared executor: it may itself contain a blocked SDK read.
        while self._summary_thread is not None and self._summary_thread.is_alive():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.01, remaining))
        if self._summary_thread is not None:
            self._summary_thread.join(timeout=0)

    def _clients(self):
        if self._closed:
            raise failure("Crypto broker is closed", "crypto_account")
        if self._trading is not None and self._quotes is not None:
            self._configure_clients()
            return
        key = os.environ.get("MRMRKTKT_ALPACA_CRYPTO_KEY", "").strip()
        secret = os.environ.get("MRMRKTKT_ALPACA_CRYPTO_SECRET", "").strip()
        if not key or not secret:
            raise failure("Crypto paper account keys are missing", "crypto_keys")
        from alpaca.data.historical.crypto import CryptoHistoricalDataClient
        from alpaca.trading.client import TradingClient

        if self._trading is None:
            self._trading = TradingClient(key, secret, paper=True)
        if self._quotes is None:
            self._quotes = CryptoHistoricalDataClient(key, secret)

        self._configure_clients()

    def _configure_clients(self):
        from alpaca.common.rest import RESTClient

        if self._mutations is None:
            if isinstance(self._trading, RESTClient):
                # Preserve SDK credentials/options but never share its session or
                # retry settings with the client used for read-only recovery.
                self._mutations = copy.copy(self._trading)
                self._mutations._session = Session()
                self._mutations._retry = 0
                self._mutations._retry_wait = 0
                self._mutations._retry_codes = ()
            else:
                self._mutations = self._trading  # Injected non-HTTP test clients.
        for client in (self._trading, self._mutations, self._quotes):
            if id(client) in self._configured_clients:
                continue
            session = getattr(client, "_session", None)
            if isinstance(session, Session):
                session.mount("https://", _DefaultTimeoutAdapter(max_retries=0))
                session.mount("http://", _DefaultTimeoutAdapter(max_retries=0))
            self._configured_clients.add(id(client))

    def _submission_key(self, coid):
        return (_account_identity(getattr(self.account, "account_number", None)) or "", coid)

    def submission_in_flight(self, coid):
        with _SUBMISSIONS_LOCK:
            return bool(_SUBMISSIONS.get(self._submission_key(coid)))

    async def _sdk(self, method, *args, send_guard=None, submission_id=None):
        key, token = self._submission_key(submission_id), object()
        if submission_id is not None:
            with _SUBMISSIONS_LOCK:
                _SUBMISSIONS.setdefault(key, set()).add(token)

        def finished():
            if submission_id is not None:
                with _SUBMISSIONS_LOCK:
                    active = _SUBMISSIONS.get(key, set())
                    active.discard(token)
                    if not active:
                        _SUBMISSIONS.pop(key, None)

        if inspect.iscoroutinefunction(method):
            async def invoke_async():
                try:
                    if send_guard is not None and not send_guard():
                        return _NOT_SENT
                    return await method(*args)
                finally:
                    finished()

            operation = asyncio.create_task(invoke_async())
        else:
            def invoke_sync():
                try:
                    # No yield between the final live control check and one POST.
                    if send_guard is not None and not send_guard():
                        return _NOT_SENT
                    return method(*args)
                finally:
                    finished()  # A cancelled async caller cannot clear this.

            try:
                operation = asyncio.get_running_loop().run_in_executor(None, invoke_sync)
            except BaseException:
                finished()
                raise
        # Consume late exceptions without cancelling queued/running SDK workers.
        operation.add_done_callback(lambda future: None if future.cancelled() else future.exception())
        client = getattr(method, "__self__", None)
        retries = max(0, getattr(client, "_retry", 0))
        timeout = (retries + 1) * 25 + retries * max(0, getattr(client, "_retry_wait", 0)) + 5
        return await asyncio.wait_for(asyncio.shield(operation), timeout=timeout)

    async def ensure_account(self, stock_broker):
        self._ready = False
        self._clients()
        try:
            self.account = await self._sdk(self._trading.get_account)
            stock_id = _account_identity(await call(stock_broker.read_account_identity))
            crypto_id = _account_identity(getattr(self.account, "account_number", None))
        except Exception:  # noqa: BLE001 -- sanitize all SDK/transport errors
            raise failure("The separate crypto paper account could not be verified",
                          "crypto_account") from None
        if not crypto_id or not stock_id or crypto_id == stock_id:
            raise failure("Crypto must use a different paper account from stocks",
                          "crypto_account")
        self._ready = True

    @staticmethod
    def _asset(raw):
        symbol = ledger_symbol(str(raw.symbol))
        minimum, increment = float(raw.min_order_size), float(raw.min_trade_increment)
        if not all(math.isfinite(v) and v > 0 for v in (minimum, increment)):
            raise ValueError("Invalid crypto asset quantities")
        return CryptoAsset(symbol, minimum, increment,
                           _value(raw.asset_class) == "crypto" and _value(raw.status) == "active"
                           and raw.tradable is True)

    def _read_cache(self):
        if self._cache is not None:
            return
        self._cache = {}
        try:
            data = json.loads(self.cache_path.read_text())
            assets = {s: CryptoAsset(**a) for s, a in data.get("metadata", data.get("assets", {})).items()}
            offered = {s: CryptoAsset(**a) for s, a in data.get("assets", {}).items()}
            for s, a in list(assets.items()) + list(offered.items()):
                broker_symbol(s)
                if s != a.symbol or not all(math.isfinite(v) and v > 0 for v in
                                            (a.min_order_size, a.min_trade_increment)) or not isinstance(a.tradable, bool):
                    raise ValueError("Invalid cache")
            if "fetched_day" in data:
                datetime.fromisoformat(data["fetched_day"])
            datetime.fromisoformat(data["attempted_day"])
            self.known_assets = assets
            self._cache = data
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            pass

    def _write_cache(self):
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.cache_path.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(self._cache))
            temporary.replace(self.cache_path)
        finally:
            temporary.unlink(missing_ok=True)

    async def assets(self, now):
        self._clients()
        self._read_cache()
        self.buy_assets = {}
        day = now.astimezone(UTC).date()
        if self._cache.get("attempted_day") != day.isoformat():
            self._cache["attempted_day"] = day.isoformat()
            try:
                from alpaca.trading.enums import AssetClass
                from alpaca.trading.requests import GetAssetsRequest

                raw = await self._sdk(self._trading.get_all_assets,
                                      GetAssetsRequest(asset_class=AssetClass.CRYPTO))
                assets = {}
                for item in raw:
                    if _value(item.asset_class) != "crypto" or not str(item.symbol).endswith("/USD"):
                        continue
                    asset = self._asset(item)
                    assets[asset.symbol] = asset
                self.known_assets.update(assets)
                self._cache.update(fetched_day=day.isoformat(),
                                   assets={s: asdict(a) for s, a in assets.items()},
                                   metadata={s: asdict(a) for s, a in self.known_assets.items()})
            except Exception:  # noqa: BLE001 -- sanitize all SDK/transport errors
                # Old metadata remains useful for exit sizes, but not fresh buys.
                self.asset_refresh_failed = True
            try:
                self._write_cache()
            except OSError:
                pass
        try:
            age = (day - datetime.fromisoformat(self._cache["fetched_day"]).date()).days
            if 0 <= age <= 7:
                self.buy_assets = {s: CryptoAsset(**a) for s, a in self._cache["assets"].items()
                                   if a["tradable"]}
        except (KeyError, TypeError, ValueError):
            pass
        return self.buy_assets

    async def asset(self, symbol):
        if symbol in self.known_assets:
            return self.known_assets[symbol]
        try:
            asset = self._asset(await self._sdk(self._trading.get_asset, broker_symbol(symbol)))
            if asset.symbol != symbol:
                raise ValueError("Wrong asset")
            self.known_assets[symbol] = asset
            return asset
        except Exception:  # noqa: BLE001 -- sanitize all SDK/transport errors
            raise failure("Crypto position size limits are unavailable", "mismatch",
                          symbol=symbol) from None

    def round_quantity(self, symbol, quantity):
        asset = self.known_assets[symbol]
        return floor_quantity(quantity, asset.min_trade_increment)

    async def reference_price(self, symbol, side):
        self._clients()
        try:
            from alpaca.data.requests import CryptoLatestQuoteRequest

            pair = broker_symbol(symbol)
            quotes = await self._sdk(self._quotes.get_crypto_latest_quote,
                                     CryptoLatestQuoteRequest(symbol_or_symbols=pair))
            quote = quotes[pair]
            price = float(quote.ask_price if side == "buy" else quote.bid_price)
            return price if math.isfinite(price) and price > 0 else None
        except Exception:  # noqa: BLE001 -- sanitize all SDK/transport errors
            return None

    async def positions(self):
        try:
            result = []
            for raw in await self._sdk(self._trading.get_all_positions):
                quantity = float(raw.qty)
                if not math.isfinite(quantity) or quantity < 0:
                    raise ValueError("Invalid quantity")
                crypto = (_value(raw.asset_class) == "crypto"
                          and bool(re.fullmatch(r"[A-Z0-9]+/?USD", str(raw.symbol))))
                symbol = ledger_symbol(str(raw.symbol)) if crypto else str(raw.symbol)
                result.append(CryptoPosition(symbol, quantity, crypto))
            return result
        except Exception:  # noqa: BLE001 -- sanitize all SDK/transport errors
            raise failure("Crypto account positions could not be read", "mismatch") from None

    @staticmethod
    def _order(raw):
        status = _value(raw.status)
        states = {"filled": OrderStatus.FILLED, "canceled": OrderStatus.CANCELLED,
                  "expired": OrderStatus.CANCELLED, "rejected": OrderStatus.REJECTED,
                  "partially_filled": OrderStatus.PARTIALLY_FILLED}
        pending = {"new", "accepted", "pending_new", "pending_cancel", "accepted_for_bidding",
                   "stopped", "suspended", "calculated", "done_for_day"}
        if status not in states and status not in pending:
            raise failure("Crypto order status is unclear", "order_unclear")
        return BrokerOrder(
            order_id=str(raw.id), client_order_id=str(raw.client_order_id or ""),
            symbol=(ledger_symbol(str(raw.symbol))
                    if re.fullmatch(r"[A-Z0-9]+/?USD", str(raw.symbol)) else str(raw.symbol)),
            side=_value(raw.side),
            quantity=float(raw.qty) if raw.qty is not None else 0,
            notional=(float(raw.notional) if getattr(raw, "notional", None) is not None else None),
            filled_quantity=float(raw.filled_qty or 0),
            filled_price=float(raw.filled_avg_price or 0),
            status=states.get(status, OrderStatus.SUBMITTED),
            timestamp=getattr(raw, "filled_at", None) or getattr(raw, "updated_at", None)
            or datetime.now(UTC))

    async def open_orders(self):
        try:
            from alpaca.trading.enums import QueryOrderStatus
            from alpaca.trading.requests import GetOrdersRequest

            orders = await self._sdk(self._trading.get_orders,
                                     GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=500))
            if len(orders) >= 500:
                raise ValueError("Open order response may be truncated")
            snapshots = []
            for order in orders:
                try:
                    snapshots.append(self._order(order))
                except (BrokerUnavailableError, ValueError, TypeError, AttributeError):
                    raise failure("An open crypto account order could not be verified", "mismatch",
                                  foreign_orders=[str(getattr(order, "symbol", "Unknown"))]) from None
            return snapshots
        except BrokerUnavailableError:
            raise
        except Exception:  # noqa: BLE001 -- sanitize all SDK/transport errors
            raise failure("Crypto open orders could not be verified", "mismatch") from None

    async def lookup(self, coid):
        try:
            return self._order(await self._sdk(self._trading.get_order_by_client_id, coid))
        except Exception as exc:  # noqa: BLE001 -- only HTTP 404 means absent
            if getattr(exc, "status_code", None) == 404:
                return None
            raise failure("Crypto order lookup failed", "order_unclear") from None

    async def submit(self, symbol, side, quantity, coid, *, notional=None, send_guard=None):
        if not self._ready:
            raise failure("Crypto account has not been verified", "crypto_account")
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest

        try:
            size = {"notional": notional} if side == "buy" else {"qty": quantity}
            if side == "buy" and (notional is None or not math.isfinite(notional) or notional <= 0):
                raise ValueError("Crypto buys require a positive notional")
            result = await self._sdk(self._mutations.submit_order, MarketOrderRequest(
                symbol=broker_symbol(symbol), **size, side=OrderSide(side),
                time_in_force=TimeInForce.GTC, client_order_id=coid), send_guard=send_guard,
                submission_id=coid)
            return None if result is _NOT_SENT else self._order(result)
        except Exception as exc:  # noqa: BLE001 -- never persist SDK response bodies
            from alpaca.common.exceptions import APIError

            status = getattr(exc, "status_code", None)
            message = re.sub(r"[_\W]+", " ", str(exc).lower())
            if (isinstance(exc, APIError) and status == 422
                    and re.search(r"client\s*order\s*id", message)
                    and re.search(r"duplicate|must\s+be\s+unique|not\s+unique|"
                                  r"already\s+(?:been\s+)?(?:exists?|used|in\s+use)", message)):
                return SubmissionAcceptedUnknown()
            if (isinstance(exc, APIError) and isinstance(status, int)
                    and 400 <= status < 500 and status not in {408, 429}):
                try:
                    reason = HTTPStatus(status).phrase
                except ValueError:
                    reason = "Client error"
                return SubmissionRejected(status, f"HTTP {status}: {reason}")
            raise failure("Crypto order submission needs recovery", "order_unclear") from None

    async def cancel(self, order_id):
        try:
            await self._sdk(self._mutations.cancel_order_by_id, order_id)
        except Exception:  # noqa: BLE001 -- sanitize all SDK/transport errors
            raise failure("Crypto order cancellation needs confirmation", "order_unclear") from None
