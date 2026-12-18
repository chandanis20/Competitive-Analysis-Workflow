from __future__ import annotations

import base64
import gzip


def gzip_compress(data: str) -> str:
    compressed = gzip.compress(data.encode(), compresslevel=9)
    return base64.urlsafe_b64encode(compressed).decode().rstrip("=")


def gzip_decompress(data: str) -> str:
    padding = 4 - len(data) % 4
    if padding != 4:
        data += "=" * padding
    compressed = base64.urlsafe_b64decode(data)
    return gzip.decompress(compressed).decode()
