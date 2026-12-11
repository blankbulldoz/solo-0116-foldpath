import os
import struct
from dataclasses import dataclass

CLOSE_WRITE = 0x00000008
MOVED_FROM = 0x00000040
MOVED_TO = 0x00000080
DELETE = 0x00000200
DELETE_SELF = 0x00000400
MOVE_SELF = 0x00000800
UNMOUNT = 0x00002000
OVERFLOW = 0x00004000
IGNORED = 0x00008000
ONLYDIR = 0x01000000
ISDIR = 0x40000000
LOSS = DELETE_SELF | MOVE_SELF | UNMOUNT | IGNORED
WATCH_MASK = CLOSE_WRITE | MOVED_FROM | MOVED_TO | DELETE | DELETE_SELF | MOVE_SELF | ONLYDIR
HEADER = struct.Struct('=iIII')

@dataclass(frozen=True)
class Notice:
    watch: int
    mask: int
    cookie: int
    name: str


def unpack(block):
    offset = 0
    while offset < len(block):
        watch, mask, cookie, length = HEADER.unpack_from(block, offset)
        offset += HEADER.size
        end = offset + length
        if end > len(block):
            raise ValueError('内核通知记录不完整')
        name = os.fsdecode(block[offset:end].split(b'\0', 1)[0])
        yield Notice(watch, mask, cookie, name)
        offset = end
