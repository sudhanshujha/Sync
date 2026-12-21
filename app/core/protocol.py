"""The /mesh wire protocol: many streams over one WebSocket.

Text frames are JSON objects with "s" (stream number) and "type". Stream 0 is the core's own:
  server -> client  {"s":0,"type":"hello","protocol":1,"node":{...},"trust":"guest","services":[...]}
  client -> server  {"s":0,"type":"open","stream":1,"svc":"audio","params":{"channel":"everything"}}
  server -> client  {"s":0,"type":"opened","stream":1,"svc":"audio"}  or  {"s":0,"type":"error",...}
  either way        {"s":0,"type":"close","stream":1}
  any stream        {"s":N,"type":"ping","t0":...}  ->  {"s":N,"type":"pong","t0":...,"t1":...,"t2":...}
Binary frames: a 4-byte header (version, flags, stream number little-endian), then the service's bytes.
"""

import json
import struct

VERSION = 1
CONTROL = 0
MAX_STREAM = 0xFFFF
MAX_TEXT = 64 * 1024
BIN_HEADER = struct.Struct("<BBH")


def is_stream_id(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_STREAM


def parse_text(text: str) -> dict:
    """A validated envelope, or ValueError."""
    if len(text) > MAX_TEXT:
        raise ValueError("message too long")
    msg = json.loads(text)
    if not isinstance(msg, dict):
        raise ValueError("a message must be a JSON object")
    if not is_stream_id(msg.get("s")):
        raise ValueError('"s" must be a stream number')
    if not isinstance(msg.get("type"), str):
        raise ValueError('"type" must be a string')
    return msg


def text_frame(stream: int, msg: dict) -> str:
    return json.dumps({"s": stream, **msg})


def binary_frame(stream: int, payload: bytes, flags: int = 0) -> bytes:
    return BIN_HEADER.pack(VERSION, flags, stream) + payload


def parse_binary(data: bytes):
    """(stream, flags, payload), or ValueError."""
    if len(data) < BIN_HEADER.size:
        raise ValueError("binary frame too short")
    version, flags, stream = BIN_HEADER.unpack_from(data)
    if version != VERSION:
        raise ValueError(f"unsupported binary frame version {version}")
    return stream, flags, data[BIN_HEADER.size:]
