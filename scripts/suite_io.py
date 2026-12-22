"""Bounded, strict file formats shared by the planner, workers and offline verifier."""
import hashlib
import json
import math
import os
import stat
from pathlib import Path

MIB = 1 << 20


def _object(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("duplicate JSON key")
    return out


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite number")
    return number


def decode(data):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                          parse_constant=_finite, parse_float=_finite)
    except (UnicodeError, RecursionError, ValueError) as exc:
        raise ValueError("invalid JSON input") from exc


def encode(data):
    return (json.dumps(data, ensure_ascii=False, separators=(",", ":"),
                       allow_nan=False, sort_keys=True) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path, limit=MIB):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("expected bounded regular file")
        data = source.read(limit + 1)
        after = os.fstat(fd)
        if len(data) != info.st_size or after.st_ctime_ns != info.st_ctime_ns:
            raise ValueError("input changed during read")
        return data


def persist(path, data):
    """Write once. A torn record is invalid evidence, never an invitation to rerun."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(data)
        output.flush()
        os.fsync(fd)
    parent = os.open(Path(path).parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
