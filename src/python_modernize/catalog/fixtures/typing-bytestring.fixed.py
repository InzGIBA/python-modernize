from typing import ByteString
from collections.abc import ByteString as AbsByteString

def decode(data: bytes | bytearray | memoryview) -> str:
    return str(data)

def encode(data: bytes | bytearray | memoryview) -> bytes:
    return bytes(data)
