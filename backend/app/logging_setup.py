import json
import logging
import os

# Access-line fields, in order. The text format keeps the original positional layout.
ACCESS_FIELDS = ("request_id", "method", "path", "status", "latency_ms")


class JsonAccessFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        values = record.args if isinstance(record.args, tuple) else ()
        return json.dumps(dict(zip(ACCESS_FIELDS, values, strict=True)))


def configure_access_log(access_log: logging.Logger) -> None:
    """Attach the access handler once; LOG_FORMAT=json switches it to one JSON object per line."""
    if access_log.handlers:
        return
    handler = logging.StreamHandler()
    if os.environ.get("LOG_FORMAT", "text").lower() == "json":
        handler.setFormatter(JsonAccessFormatter())
    access_log.addHandler(handler)
    access_log.setLevel(logging.INFO)
