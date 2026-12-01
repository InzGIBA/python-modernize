#//@ python: 3.12
from typing import ByteString
from collections.abc import ByteString as AbsByteString

def decode(data: ByteString) -> str:  #~ typing-bytestring
    return str(data)

def encode(data: AbsByteString) -> bytes:  #~ typing-bytestring
    return bytes(data)
