"""msgspec JSON serialization — 5x faster than stdlib, compatible interface.

Extracted from Neptune utils/json_utils.py.
"""

from collections.abc import Callable

from msgspec.json import Encoder, decode, encode
from msgspec.json import format as msgspec_format

_encoder = Encoder()
_buffer = bytearray(64 * 1024)


def dumps(
    obj: dict | list | str | float | bool | None,
    *,
    default: Callable | None = None,
    ensure_ascii: bool = False,
    indent: int | None = None,
    **_kwargs,
) -> str:
    if ensure_ascii:
        import json

        return json.dumps(obj, ensure_ascii=True, indent=indent, default=default)

    if indent:
        raw = encode(obj, enc_hook=default) if not isinstance(obj, (bytes, str)) else (obj.encode("utf-8") if isinstance(obj, str) else obj)
        return msgspec_format(raw, indent=indent).decode("utf-8")

    if default is not None:
        return encode(obj, enc_hook=default).decode("utf-8")

    _encoder.encode_into(obj, _buffer)
    return _buffer.decode("utf-8")


def loads(s: str | bytes, **_kwargs) -> dict | list | str | int | float | bool | None:
    try:
        return decode(s)
    except Exception:
        # fallback to stdlib
        import json as _json

        return _json.loads(s if isinstance(s, str) else s.decode("utf-8", errors="replace"))
