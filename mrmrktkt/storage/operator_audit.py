"""Best-effort account comparison facts for the read-only daily operator."""
from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime

from mrmrktkt.storage.models import EventRecord

logger = logging.getLogger(__name__)


async def record_reconciliation(db, *, source: str, account: str, ok: bool,
                                now: datetime, symbols=()) -> None:
    """Observe an actual comparison without making trading depend on its audit."""
    try:
        safe_symbols = sorted({symbol for symbol in symbols
                               if isinstance(symbol, str)
                               and re.fullmatch(r"[A-Za-z0-9./-]{1,30}", symbol)})
        payload = {
            "account": account, "ok": ok,
            "detail": "My records match the account." if ok else "My records and the account differ.",
            "symbols": safe_symbols,
        }
        async with db.session() as session:
            session.add(EventRecord(
                source=source, event_type="reconciliation", headline=account,
                content_snippet=json.dumps(payload), acted_on=True,
                created_at=now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC),
            ))
            await session.commit()
    except Exception:  # noqa: BLE001 - observation failures must never block trading
        # Database exceptions can include statement parameters; retain no raw error.
        logger.warning("The account comparison could not be saved for the daily review")
