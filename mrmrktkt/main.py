"""Tharwa — Paper-trading bot for halal stocks and crypto.

Entry point. Initializes the system via SystemBootstrap, then runs
the TradingEngine loop.
"""
import asyncio
import logging
import os
import signal
from logging.handlers import RotatingFileHandler
from pathlib import Path

# Resolve data dir: prefer MRMRKTKT_DATA env var, then ~/.mrmrktkt
DATA_DIR = (
    Path(os.environ.get("MRMRKTKT_DATA", ""))
    if os.environ.get("MRMRKTKT_DATA")
    else Path.home() / ".mrmrktkt"
)

# Set up logging with rotating files BEFORE any app imports
# (app imports trigger third-party libs that can call basicConfig first)
_log_dir = DATA_DIR / "logs"
_log_dir.mkdir(parents=True, exist_ok=True)

_formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

_file_handler = RotatingFileHandler(
    _log_dir / "mrmrktkt.log",
    maxBytes=10 * 1024 * 1024,  # 10 MB
    backupCount=5,
    encoding="utf-8",
)
_file_handler.setFormatter(_formatter)

_console_handler = logging.StreamHandler()
_console_handler.setFormatter(_formatter)

# Directly configure root logger (basicConfig is a no-op if root already has handlers)
_root = logging.getLogger()
_root.setLevel(logging.INFO)
_root.addHandler(_file_handler)
_root.addHandler(_console_handler)

from mrmrktkt.core.log_redaction import install as install_log_redaction

install_log_redaction(_root.handlers)

logger = logging.getLogger("mrmrktkt")

# App imports AFTER logging is configured
from mrmrktkt.core.bootstrap import SystemBootstrap
from mrmrktkt.core.trading_engine import TradingEngine


async def main() -> None:
    logger.info("Tharwa v%s starting...", "0.1.0")

    bootstrap = SystemBootstrap(DATA_DIR)
    await bootstrap.initialize()

    if bootstrap.config.v2.enabled:
        from mrmrktkt.sleeves.engine_v2 import V2Engine

        engine = V2Engine(bootstrap)
        logger.info("V2 hold sleeve enabled; legacy stock trading engine disabled")
    else:
        engine = TradingEngine(bootstrap)

    # Crypto engine (optional, runs alongside stock engine)
    crypto_engine = None
    if bootstrap.config.v2.enabled and bootstrap.config.v2.crypto_swing.enabled:
        from mrmrktkt.crypto_swing.engine import CryptoSwingEngine

        crypto_engine = CryptoSwingEngine(bootstrap)
        logger.info("V2 crypto swing paper engine enabled")
    elif bootstrap.config.crypto.enabled and not bootstrap.config.v2.enabled:
        from mrmrktkt.core.crypto_engine import CryptoTradingEngine
        crypto_engine = CryptoTradingEngine(bootstrap)
        logger.info("Crypto trading engine enabled")

    # ── Shutdown coordination ──
    shutdown_event = asyncio.Event()
    stop_marker_task = None

    def _signal_handler():
        nonlocal stop_marker_task
        if stop_marker_task is None:
            stop_marker_task = asyncio.create_task(
                bootstrap.mark_stopping(), name="save-orderly-stop",
            )
        logger.info("Shutdown signal received")
        shutdown_event.set()
        engine.request_shutdown()
        if crypto_engine:
            crypto_engine.request_shutdown()

    loop = asyncio.get_running_loop()
    try:
        loop.add_signal_handler(signal.SIGINT, _signal_handler)
        loop.add_signal_handler(signal.SIGTERM, _signal_handler)
    except NotImplementedError:
        # Windows fallback: use signal.signal (add_signal_handler
        # raises NotImplementedError on Windows' ProactorEventLoop)
        import signal as signal_module

        def _win_handler(signum, frame):
            loop.call_soon_threadsafe(_signal_handler)

        signal_module.signal(signal_module.SIGINT, _win_handler)
        signal_module.signal(signal_module.SIGTERM, _win_handler)

    engine_tasks = [asyncio.create_task(engine.run(), name="stock-engine")]
    if crypto_engine:
        engine_tasks.append(asyncio.create_task(crypto_engine.run(), name="crypto-engine"))

    try:
        done, pending = await asyncio.wait(engine_tasks, return_when=asyncio.FIRST_EXCEPTION)
        # Check for exceptions in completed tasks
        for task in done:
            if task.exception() is not None:
                logger.error("Engine %s crashed: %s", task.get_name(), task.exception())
        # Cancel surviving tasks
        for task in pending:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                logger.debug("Engine task stopped during shutdown", exc_info=True)
    except asyncio.CancelledError:
        logger.info("Main tasks cancelled, shutting down gracefully")
        for task in engine_tasks:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                logger.debug("Engine task stopped during cancellation", exc_info=True)
    finally:
        if stop_marker_task is not None:
            await stop_marker_task
        await bootstrap.shutdown()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
