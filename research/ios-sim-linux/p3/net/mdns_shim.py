#!/usr/bin/env python3
"""Linux DNS-SD (mDNSResponder) v1 shim for the iOS simulator.

Listens on a Unix domain socket and speaks Apple's dnssd_ipc v1 protocol, the
same protocol libsystem_dnssd and libnetwork talk to mDNSResponder.  Every
resolution is answered from the Linux host resolver, so a client inside the
simulator resolves names through the host instead of through mDNS.

Wire format is taken from the vendored sources, not from memory:
  a3/upstream/darling-*/src/external/mDNSResponder/mDNSShared/dnssd_ipc.h
  a3/upstream/darling-*/src/external/mDNSResponder/mDNSShared/dnssd_clientstub.c
  a3/upstream/darling-*/src/external/mDNSResponder/mDNSShared/uds_daemon.c

  ipc_msg_hdr: version, datalen, ipc_flags, op, client_context[8], reg_index
               -- ten 32-bit words, all big-endian except client_context,
               which is an opaque 64-bit value echoed back verbatim.
  reply body:  flags, interface_index, error (three big-endian uint32), then
               the operation's payload.
  immediate reply for every non-cancel request: a bare 4-byte big-endian error
  code, written either to the shared socket or to the fd the client passed via
  SCM_RIGHTS (in which case the payload starts with an empty C string, the old
  ctrl_path field, which must be skipped).

Usage: mdns_shim.py --socket <path> [--verbose]
"""

from __future__ import annotations

import argparse
import array
import os
import signal
import socket
import stat
import struct
import sys
import threading

VERSION = 1
HDR = struct.Struct("!IIII8sI")  # version, datalen, ipc_flags, op, ctx, reg_index
REPLY_HDR = struct.Struct("!III")  # flags, interface index, error

# request_op_t / reply_op_t from dnssd_ipc.h (enum order: connection=1 ...
# port_mapping=14, addrinfo=15, send_bpf=16, getpid=17, release=18, delegate=19)
OP_CONNECTION = 1
OP_CONNECTION_DELEGATE = 19
OP_QUERY = 8
OP_ADDRINFO = 15
OP_CANCEL = 63
REPLY_QUERY = 68
REPLY_ADDRINFO = 72

IPC_FLAGS_NOREPLY = 1 << 0

FLAG_MORE_COMING = 0x1
FLAG_ADD = 0x2

PROTO_IPV4 = 0x01
PROTO_IPV6 = 0x02

RR_A = 1
RR_AAAA = 28
CLASS_IN = 1

ERR_NONE = 0
ERR_BADPARAM = -65540
ERR_UNSUPPORTED = -65544
ERR_NOSUCHRECORD = -65554

TTL = 60

_FAMILY = {RR_A: socket.AF_INET, RR_AAAA: socket.AF_INET6}
_RRTYPE = {socket.AF_INET: RR_A, socket.AF_INET6: RR_AAAA}


def resolve(host: str, family: int) -> list[bytes]:
    """Host resolver -> list of packed 4/16-byte addresses, deduplicated."""
    if not host:
        return []
    try:
        infos = socket.getaddrinfo(host, None, family)
    except (socket.gaierror, UnicodeError):
        return []
    out: list[bytes] = []
    for info in infos:
        addr = info[4][0].split("%", 1)[0]
        try:
            packed = socket.inet_pton(family, addr)
        except OSError:
            continue
        if packed not in out:
            out.append(packed)
    return out


def rr_body(name: str, rrtype: int, rrclass: int, rdata: bytes, ttl: int) -> bytes:
    """name C string, type/class/rdlength, rdata, ttl -- see queryrecord_result_reply."""
    return (
        name.encode("utf-8", "surrogateescape")
        + b"\0"
        + struct.pack("!HHH", rrtype, rrclass, len(rdata))
        + rdata
        + struct.pack("!I", ttl)
    )


def frame(op: int, ctx: bytes, flags: int, ifi: int, error: int, body: bytes) -> bytes:
    return (
        HDR.pack(VERSION, REPLY_HDR.size + len(body), 0, op, ctx, 0)
        + REPLY_HDR.pack(flags, ifi & 0xFFFFFFFF, error & 0xFFFFFFFF)
        + body
    )


class DnssdShim:
    def __init__(self, path: str, verbose: bool = False):
        self.path = os.path.abspath(path)
        self.verbose = verbose
        self._stop = threading.Event()
        self._listener: socket.socket | None = None
        self._threads: list[threading.Thread] = []

    # ---- lifecycle -----------------------------------------------------

    def log(self, msg: str) -> None:
        if self.verbose:
            print(f"mdns_shim[{os.getpid()}]: {msg}", file=sys.stderr, flush=True)

    def start(self) -> "DnssdShim":
        try:
            if stat.S_ISSOCK(os.lstat(self.path).st_mode):
                os.unlink(self.path)
        except FileNotFoundError:
            pass
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(self.path)
        # Owner only: under rootless Darling every simulator process runs as
        # the same uid as this shim.
        os.chmod(self.path, 0o600)
        listener.listen(100)
        listener.settimeout(0.5)
        self._listener = listener
        self.log(f"listening on {self.path}")
        return self

    def serve_forever(self) -> None:
        listener = self._listener
        assert listener is not None, "start() first"
        while not self._stop.is_set():
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            thread = threading.Thread(target=self._serve_client, args=(conn,), daemon=True)
            thread.start()
            self._threads = [t for t in self._threads if t.is_alive()]
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        listener, self._listener = self._listener, None
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        self.log("stopped")

    # ---- per-client loop ----------------------------------------------

    def _serve_client(self, conn: socket.socket) -> None:
        try:
            while True:
                header = self._read_exact(conn, HDR.size)
                if header is None:
                    return
                version, datalen, ipc_flags, op, ctx, _reg_index = HDR.unpack(header)
                if version != VERSION:
                    self.log(f"bad version {version}, closing")
                    return
                if datalen > 70000:
                    self.log(f"oversized request {datalen}, closing")
                    return
                body, errfd = self._read_body(conn, datalen) if datalen else (b"", None)
                if op == OP_CANCEL:
                    if errfd is not None:
                        os.close(errfd)
                    self.log("cancel_request")
                    continue
                # A request with a separate error fd carries the old ctrl_path
                # C string first; the client stub always sends it empty.
                if errfd is not None and body[:1] == b"\0":
                    body = body[1:]

                err, replies = self._dispatch(op, ctx, body)
                self._send_error(conn, errfd, err)
                if replies and err == ERR_NONE and not (ipc_flags & IPC_FLAGS_NOREPLY):
                    try:
                        for chunk in replies():
                            conn.sendall(chunk)
                    except OSError as exc:
                        self.log(f"reply send failed: {exc}")
                        return
        except (ConnectionError, OSError) as exc:
            self.log(f"client closed: {exc}")
        finally:
            conn.close()

    def _dispatch(self, op: int, ctx: bytes, body: bytes):
        """Return (immediate_error, replies_or_None).  replies is a callable
        so a slow host lookup never delays the immediate error code."""
        if op in (OP_CONNECTION, OP_CONNECTION_DELEGATE):
            self.log("connection_request")
            return ERR_NONE, None
        if op == OP_QUERY:
            parsed = self._parse_query(body)
            if parsed is None:
                self.log(f"malformed query_request {body.hex()}")
                return ERR_BADPARAM, None
            ifi, name, rrtype, rrclass = parsed
            self.log(f"query_request {name!r} type {rrtype}")
            return ERR_NONE, lambda: self._query_replies(ctx, ifi, name, rrtype, rrclass)
        if op == OP_ADDRINFO:
            parsed = self._parse_addrinfo(body)
            if parsed is None:
                self.log(f"malformed addrinfo_request {body.hex()}")
                return ERR_BADPARAM, None
            ifi, protocols, hostname = parsed
            self.log(f"addrinfo_request {hostname!r} protocols {protocols}")
            return ERR_NONE, lambda: self._addrinfo_replies(ctx, ifi, protocols, hostname)
        self.log(f"unsupported op {op}")
        return ERR_UNSUPPORTED, None

    # ---- request parsing ----------------------------------------------

    @staticmethod
    def _parse_query(body: bytes):
        if len(body) < 9:
            return None
        _flags, ifi = struct.unpack_from("!II", body, 0)
        end = body.find(b"\0", 8)
        if end < 0 or end + 5 > len(body):
            return None
        name = body[8:end].decode("utf-8", "surrogateescape")
        rrtype, rrclass = struct.unpack_from("!HH", body, end + 1)
        return ifi, name, rrtype, rrclass

    @staticmethod
    def _parse_addrinfo(body: bytes):
        if len(body) < 12:
            return None
        _flags, ifi, protocols = struct.unpack_from("!III", body, 0)
        end = body.find(b"\0", 12)
        if end < 0:
            return None
        hostname = body[12:end].decode("utf-8", "surrogateescape")
        return ifi, protocols, hostname

    # ---- replies -------------------------------------------------------

    def _query_replies(self, ctx: bytes, ifi: int, name: str, rrtype: int, rrclass: int):
        family = _FAMILY.get(rrtype)
        records = resolve(name.rstrip("."), family) if family is not None else []
        if not records:
            # Negative answers carry kDNSServiceFlagsAdd too: uds_daemon.c
            # sets it from AddRecord, which is true for a new negative answer.
            self.log(f"query {name!r} type {rrtype}: no record")
            return [frame(REPLY_QUERY, ctx, FLAG_ADD, ifi, ERR_NOSUCHRECORD,
                          rr_body(name, rrtype, rrclass, b"", 0))]
        return [
            frame(REPLY_QUERY, ctx,
                  FLAG_ADD | (FLAG_MORE_COMING if i + 1 < len(records) else 0),
                  ifi, ERR_NONE, rr_body(name, rrtype, rrclass, rdata, TTL))
            for i, rdata in enumerate(records)
        ]

    def _addrinfo_replies(self, ctx: bytes, ifi: int, protocols: int, hostname: str):
        want_v4 = protocols == 0 or protocols & PROTO_IPV4
        want_v6 = protocols == 0 or protocols & PROTO_IPV6
        families = [f for f, want in ((socket.AF_INET, want_v4), (socket.AF_INET6, want_v6)) if want]
        if not families:  # protocol mask with no address family: honour "both"
            families = [socket.AF_INET, socket.AF_INET6]

        host = hostname.rstrip(".") or hostname
        # (family, rdata, error): every address found, and one NoSuchRecord
        # answer for each requested family that has none, so a client waiting
        # for both A and AAAA learns that the missing one will not come.
        answers = []
        for family in families:
            found = resolve(host, family)
            if found:
                answers.extend((family, rdata, ERR_NONE) for rdata in found)
            else:
                self.log(f"addrinfo {hostname!r} family {family}: no record")
                answers.append((family, b"", ERR_NOSUCHRECORD))
        return [
            frame(REPLY_ADDRINFO, ctx,
                  FLAG_ADD | (FLAG_MORE_COMING if i + 1 < len(answers) else 0),
                  ifi, error,
                  rr_body(hostname, _RRTYPE[family], CLASS_IN, rdata,
                          TTL if error == ERR_NONE else 0))
            for i, (family, rdata, error) in enumerate(answers)
        ]

    # ---- plumbing ------------------------------------------------------

    @staticmethod
    def _read_exact(conn: socket.socket, n: int):
        data = b""
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                if not data:
                    return None  # clean close before a new message
                raise ConnectionError("eof mid-header")
            data += chunk
        return data

    @staticmethod
    def _read_body(conn: socket.socket, n: int):
        """Read n payload bytes; also collect any SCM_RIGHTS error-return fd."""
        data = b""
        errfd = None
        while len(data) < n:
            chunk, ancdata, _flags, _addr = conn.recvmsg(n - len(data), socket.CMSG_SPACE(16))
            if not chunk:
                raise ConnectionError("eof mid-body")
            for level, typ, cdata in ancdata:
                if level == socket.SOL_SOCKET and typ == socket.SCM_RIGHTS:
                    fds = array.array("i")
                    fds.frombytes(cdata[: len(cdata) - len(cdata) % fds.itemsize])
                    for fd in fds:
                        if errfd is None:
                            errfd = fd
                        else:
                            os.close(fd)
            data += chunk
        return data, errfd

    @staticmethod
    def _send_error(conn: socket.socket, errfd, err: int) -> None:
        payload = struct.pack("!i", err)
        try:
            if errfd is None:
                conn.sendall(payload)
            else:
                os.write(errfd, payload)
        except OSError:
            pass
        finally:
            if errfd is not None:
                try:
                    os.close(errfd)
                except OSError:
                    pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Linux DNS-SD v1 UDS shim")
    parser.add_argument("--socket", required=True, help="Unix domain socket path to serve on")
    parser.add_argument("--verbose", action="store_true", help="log requests to stderr")
    args = parser.parse_args(argv)

    shim = DnssdShim(args.socket, args.verbose)

    def _terminate(signum, _frame):
        shim.log(f"signal {signum}, shutting down")
        shim.stop()

    signal.signal(signal.SIGINT, _terminate)
    signal.signal(signal.SIGTERM, _terminate)

    shim.start()
    try:
        shim.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shim.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
