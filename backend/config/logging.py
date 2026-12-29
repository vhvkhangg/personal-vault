"""Logging filters that keep OAuth callback queries out of server log lines."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping

_CALLBACK_QUERY = re.compile(r"(^|[\s\"']|https?://[^\s/?\"']+)/\?\S*?(?=[\"'](?:\s|$)|\s|$)")


def _strip_callback_query(text: str) -> str:
    return _CALLBACK_QUERY.sub(r"\1/", text)


class StripCallbackQueryFilter(logging.Filter):
    """Strip any query string on `/` from development server log messages and args."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _strip_callback_query(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                _strip_callback_query(arg) if isinstance(arg, str) else arg for arg in record.args
            )
        elif isinstance(record.args, Mapping):
            record.args = {
                key: _strip_callback_query(val) if isinstance(val, str) else val
                for key, val in record.args.items()
            }
        return True
