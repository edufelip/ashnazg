#!/usr/bin/env python3
"""Wire-level tests for mdns_shim.py.

The client side below re-implements exactly what dnssd_clientstub.c does, so a
pass here means a real dnssd client can talk to the shim: 28-byte big-endian
ipc_msg_hdr, a bare 4-byte error code per request, SCM_RIGHTS fd passing for
shared connections (with the leading empty ctrl_path byte), then reply frames.
"""

import array
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import mdns_shim


def recv_exact(sock, n):
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise AssertionError(f"eof after {len(data)}/{n} bytes")
        data += chunk
    return data


class DnssdClient:
    """Minimal dnssd_clientstub v1 client."""

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(path)
        self.ctx = b"CTXtoken"

    def close(self):
        self.sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def send(self, op, body=b"", ipc_flags=0, errsock=None):
        hdr = mdns_shim.HDR.pack(mdns_shim.VERSION, len(body), ipc_flags, op, self.ctx, 0)
        if errsock is None:
            self.sock.sendall(hdr + body)
        else:
            # deliver_request(): payload minus its last byte by write_all(), then
            # the last byte plus the result fd via sendmsg/SCM_RIGHTS.
            if body:
                self.sock.sendall(hdr + body[:-1])
                payload = body[-1:]
            else:
                self.sock.sendall(hdr)
                payload = b""
            self.sock.sendmsg([payload], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                           array.array("i", [errsock.fileno()]))])

    def read_error(self, sock=None):
        return struct.unpack("!i", recv_exact(sock or self.sock, 4))[0]

    def read_frame(self):
        version, datalen, ipc_flags, op, ctx, reg_index = mdns_shim.HDR.unpack(
            recv_exact(self.sock, mdns_shim.HDR.size))
        body = recv_exact(self.sock, datalen)
        flags, ifi, error = mdns_shim.REPLY_HDR.unpack(body[:mdns_shim.REPLY_HDR.size])
        # The wire carries error as uint32; the client casts it to
        # DNSServiceErrorType (int32), so sign-extend it here too.
        error = struct.unpack("!i", struct.pack("!I", error))[0]
        return {
            "version": version, "ipc_flags": ipc_flags, "op": op, "ctx": ctx,
            "reg_index": reg_index, "flags": flags, "ifi": ifi, "error": error,
            "body": body[mdns_shim.REPLY_HDR.size:],
        }

    def read_frames(self):
        frames = []
        while True:
            frame = self.read_frame()
            frames.append(frame)
            if not frame["flags"] & mdns_shim.FLAG_MORE_COMING:
                return frames

    def query(self, name, rrtype, rrclass=1, ifi=0, shared=True):
        body = struct.pack("!II", 0, ifi) + name.encode() + b"\0" + struct.pack("!HH", rrtype, rrclass)
        if not shared:
            self.send(mdns_shim.OP_QUERY, body)
            assert self.read_error() == 0
            return self.read_frames()
        err_r, err_w = socket.socketpair()
        try:
            self.send(mdns_shim.OP_QUERY, b"\0" + body, errsock=err_w)
            err_w.close()
            assert self.read_error(err_r) == 0
        finally:
            err_r.close()
        return self.read_frames()

    def addrinfo(self, hostname, protocols=0, ifi=0, shared=True):
        body = struct.pack("!III", 0, ifi, protocols) + hostname.encode() + b"\0"
        if not shared:
            self.send(mdns_shim.OP_ADDRINFO, body)
            assert self.read_error() == 0
            return self.read_frames()
        err_r, err_w = socket.socketpair()
        try:
            self.send(mdns_shim.OP_ADDRINFO, b"\0" + body, errsock=err_w)
            err_w.close()
            assert self.read_error(err_r) == 0
        finally:
            err_r.close()
        return self.read_frames()


def parse_rr(body):
    end = body.index(b"\0")
    name = body[:end].decode()
    rrtype, rrclass, rdlen = struct.unpack_from("!HHH", body, end + 1)
    rdata = body[end + 7:end + 7 + rdlen]
    ttl = struct.unpack_from("!I", body, end + 7 + rdlen)[0]
    return name, rrtype, rrclass, rdata, ttl


def fake_getaddrinfo(host, port, family=0, *args, **kwargs):
    # multi.test: two A records, no AAAA. v6.test: one AAAA record, no A.
    if host == "multi.test" and family == socket.AF_INET:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.2", 0))]
    if host == "v6.test" and family == socket.AF_INET6:
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", 0, 0, 0))]
    raise socket.gaierror(socket.EAI_NONAME, "name not known")


class ShimTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "mdns.sock")
        self.shim = mdns_shim.DnssdShim(self.path).start()
        self.thread = threading.Thread(target=self.shim.serve_forever, daemon=True)
        self.thread.start()
        self.client = DnssdClient(self.path)

    def tearDown(self):
        self.client.close()
        self.shim.stop()
        self.thread.join(2)
        self.tmp.cleanup()

    def connect(self):
        client = DnssdClient(self.path)
        self.addCleanup(client.close)
        client.send(mdns_shim.OP_CONNECTION, b"")
        self.assertEqual(client.read_error(), 0)
        return client

    # ---- shared connection + query_request ----------------------------

    def test_connection_request_then_query_a_localhost(self):
        client = self.connect()
        frames = client.query("localhost.", mdns_shim.RR_A)
        self.assertTrue(frames)
        for frame in frames:
            self.assertEqual(frame["version"], 1)
            self.assertEqual(frame["op"], mdns_shim.REPLY_QUERY)
            self.assertEqual(frame["ctx"], b"CTXtoken")
            self.assertEqual(frame["reg_index"], 0)
            self.assertEqual(frame["error"], 0)
            self.assertTrue(frame["flags"] & mdns_shim.FLAG_ADD)
            name, rrtype, rrclass, rdata, ttl = parse_rr(frame["body"])
            self.assertEqual(name, "localhost.")
            self.assertEqual(rrtype, mdns_shim.RR_A)
            self.assertEqual(rrclass, 1)
            self.assertEqual(len(rdata), 4)
            self.assertEqual(ttl, mdns_shim.TTL)
        addrs = {socket.inet_ntoa(parse_rr(f["body"])[3]) for f in frames}
        self.assertIn("127.0.0.1", addrs)
        self.assertFalse(frames[-1]["flags"] & mdns_shim.FLAG_MORE_COMING)

    def test_query_a_numeric_literal(self):
        client = self.connect()
        frames = client.query("127.0.0.1.", mdns_shim.RR_A)
        self.assertEqual([socket.inet_ntoa(parse_rr(f["body"])[3]) for f in frames], ["127.0.0.1"])

    def test_query_a_mocked_external_host(self):
        client = self.connect()
        with mock.patch.object(mdns_shim.socket, "getaddrinfo", side_effect=fake_getaddrinfo):
            frames = client.query("multi.test.", mdns_shim.RR_A)
        addrs = [socket.inet_ntoa(parse_rr(f["body"])[3]) for f in frames]
        self.assertEqual(addrs, ["192.0.2.1", "192.0.2.2"])
        self.assertTrue(frames[0]["flags"] & mdns_shim.FLAG_MORE_COMING)
        self.assertFalse(frames[-1]["flags"] & mdns_shim.FLAG_MORE_COMING)

    def test_query_without_attributes_ignores_trailing_tlvs(self):
        client = self.connect()
        body = (struct.pack("!II", 0, 0) + b"localhost.\0" + struct.pack("!HH", 1, 1)
                + b"\x00\x01\x00\x04data")
        err_r, err_w = socket.socketpair()
        try:
            client.send(mdns_shim.OP_QUERY, b"\0" + body, ipc_flags=2,
                        errsock=err_w)
            err_w.close()
            self.assertEqual(client.read_error(err_r), 0)
        finally:
            err_r.close()
        self.assertIn("127.0.0.1",
                      {socket.inet_ntoa(parse_rr(f["body"])[3]) for f in client.read_frames()})

    # ---- addrinfo_request --------------------------------------------

    def test_addrinfo_ipv4_literal_shared(self):
        client = self.connect()
        frames = client.addrinfo("1.1.1.1", mdns_shim.PROTO_IPV4)
        self.assertEqual(len(frames), 1)
        frame = frames[0]
        self.assertEqual(frame["op"], mdns_shim.REPLY_ADDRINFO)
        self.assertEqual(frame["error"], 0)
        name, rrtype, rrclass, rdata, ttl = parse_rr(frame["body"])
        self.assertEqual(name, "1.1.1.1")
        self.assertEqual(rrtype, mdns_shim.RR_A)
        self.assertEqual(rrclass, 1)
        self.assertEqual(socket.inet_ntoa(rdata), "1.1.1.1")
        self.assertEqual(ttl, mdns_shim.TTL)

    def test_addrinfo_ipv4_literal_direct_connection(self):
        # DNSServiceGetAddrInfo without DNSServiceCreateConnection: own socket,
        # error code and reply frames on that same socket, no ctrl_path byte.
        client = DnssdClient(self.path)
        self.addCleanup(client.close)
        frames = client.addrinfo("1.1.1.1", mdns_shim.PROTO_IPV4, shared=False)
        self.assertEqual([socket.inet_ntoa(parse_rr(f["body"])[3]) for f in frames], ["1.1.1.1"])

    def test_addrinfo_localhost_both_families(self):
        client = self.connect()
        frames = client.addrinfo("localhost", 0)
        by_type = {}
        for frame in frames:
            name, rrtype, _cls, rdata, _ttl = parse_rr(frame["body"])
            self.assertEqual(name, "localhost")
            by_type.setdefault(rrtype, []).append(rdata)
        self.assertEqual(socket.inet_ntoa(by_type[mdns_shim.RR_A][0]), "127.0.0.1")
        self.assertIn(mdns_shim.RR_AAAA, by_type)

    def test_addrinfo_multiple_ips_more_coming_cleared_on_last(self):
        client = self.connect()
        with mock.patch.object(mdns_shim.socket, "getaddrinfo", side_effect=fake_getaddrinfo):
            frames = client.addrinfo("multi.test", mdns_shim.PROTO_IPV4)
        self.assertEqual([socket.inet_ntoa(parse_rr(f["body"])[3]) for f in frames],
                         ["192.0.2.1", "192.0.2.2"])
        self.assertEqual(frames[0]["flags"], mdns_shim.FLAG_ADD | mdns_shim.FLAG_MORE_COMING)
        self.assertEqual(frames[-1]["flags"], mdns_shim.FLAG_ADD)

    # ---- negative answers, cancel, junk -------------------------------

    def test_query_aaaa_for_ipv4_only_host_is_no_such_record(self):
        client = self.connect()
        frames = client.query("127.0.0.1.", mdns_shim.RR_AAAA)
        self.assertEqual(len(frames), 1)
        frame = frames[0]
        self.assertEqual(frame["error"], mdns_shim.ERR_NOSUCHRECORD)
        self.assertEqual(frame["op"], mdns_shim.REPLY_QUERY)
        name, rrtype, _cls, rdata, ttl = parse_rr(frame["body"])
        self.assertEqual(rrtype, mdns_shim.RR_AAAA)
        self.assertEqual(rdata, b"")
        self.assertEqual(ttl, 0)
        # uds_daemon.c sets kDNSServiceFlagsAdd on negative answers too.
        self.assertEqual(frame["flags"], mdns_shim.FLAG_ADD)

    def test_addrinfo_nxdomain_is_no_such_record(self):
        client = self.connect()
        with mock.patch.object(mdns_shim.socket, "getaddrinfo", side_effect=fake_getaddrinfo):
            frames = client.addrinfo("nx.test", mdns_shim.PROTO_IPV4)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]["error"], mdns_shim.ERR_NOSUCHRECORD)
        self.assertEqual(frames[0]["op"], mdns_shim.REPLY_ADDRINFO)
        self.assertEqual(frames[0]["flags"], mdns_shim.FLAG_ADD)
        _name, rrtype, _cls, rdata, _ttl = parse_rr(frames[0]["body"])
        self.assertEqual(rrtype, mdns_shim.RR_A)
        self.assertEqual(rdata, b"")

    def test_addrinfo_nxdomain_both_families_one_negative_each(self):
        client = self.connect()
        with mock.patch.object(mdns_shim.socket, "getaddrinfo", side_effect=fake_getaddrinfo):
            frames = client.addrinfo("nx.test", 0)
        self.assertEqual([parse_rr(f["body"])[1] for f in frames],
                         [mdns_shim.RR_A, mdns_shim.RR_AAAA])
        self.assertEqual([f["error"] for f in frames], [mdns_shim.ERR_NOSUCHRECORD] * 2)
        self.assertEqual([f["flags"] for f in frames],
                         [mdns_shim.FLAG_ADD | mdns_shim.FLAG_MORE_COMING, mdns_shim.FLAG_ADD])

    def test_addrinfo_a_present_aaaa_absent(self):
        client = self.connect()
        with mock.patch.object(mdns_shim.socket, "getaddrinfo", side_effect=fake_getaddrinfo):
            frames = client.addrinfo("multi.test", mdns_shim.PROTO_IPV4 | mdns_shim.PROTO_IPV6)
        rrs = [parse_rr(f["body"]) for f in frames]
        self.assertEqual([(rr[1], rr[3]) for rr in rrs],
                         [(mdns_shim.RR_A, socket.inet_aton("192.0.2.1")),
                          (mdns_shim.RR_A, socket.inet_aton("192.0.2.2")),
                          (mdns_shim.RR_AAAA, b"")])
        self.assertEqual([f["error"] for f in frames],
                         [0, 0, mdns_shim.ERR_NOSUCHRECORD])
        self.assertEqual([rr[4] for rr in rrs], [mdns_shim.TTL, mdns_shim.TTL, 0])
        # Every frame is an add; MoreComing on all but the last, across families.
        self.assertEqual([f["flags"] for f in frames],
                         [mdns_shim.FLAG_ADD | mdns_shim.FLAG_MORE_COMING] * 2
                         + [mdns_shim.FLAG_ADD])

    def test_addrinfo_a_absent_aaaa_present(self):
        client = self.connect()
        with mock.patch.object(mdns_shim.socket, "getaddrinfo", side_effect=fake_getaddrinfo):
            frames = client.addrinfo("v6.test", 0)
        rrs = [parse_rr(f["body"]) for f in frames]
        self.assertEqual([(rr[1], rr[3]) for rr in rrs],
                         [(mdns_shim.RR_A, b""),
                          (mdns_shim.RR_AAAA, socket.inet_pton(socket.AF_INET6, "2001:db8::1"))])
        self.assertEqual([f["error"] for f in frames], [mdns_shim.ERR_NOSUCHRECORD, 0])
        self.assertEqual([f["flags"] for f in frames],
                         [mdns_shim.FLAG_ADD | mdns_shim.FLAG_MORE_COMING, mdns_shim.FLAG_ADD])

    def test_socket_is_owner_only(self):
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_cancel_request_is_silent_and_connection_stays_usable(self):
        client = self.connect()
        client.send(mdns_shim.OP_CANCEL, b"")
        frames = client.query("localhost.", mdns_shim.RR_A)
        self.assertIn("127.0.0.1",
                      {socket.inet_ntoa(parse_rr(f["body"])[3]) for f in frames})

    def test_unknown_opcode_returns_unsupported_and_survives(self):
        client = self.connect()
        client.send(200, b"\0\0\0\0")
        self.assertEqual(client.read_error(), mdns_shim.ERR_UNSUPPORTED)
        frames = client.query("localhost.", mdns_shim.RR_A)
        self.assertTrue(frames)
        self.assertEqual(frames[0]["error"], 0)

    def test_truncated_query_body_returns_bad_param(self):
        client = self.connect()
        err_r, err_w = socket.socketpair()
        try:
            client.send(mdns_shim.OP_QUERY, b"\0abc", errsock=err_w)
            err_w.close()
            self.assertEqual(client.read_error(err_r), mdns_shim.ERR_BADPARAM)
        finally:
            err_r.close()


class SigtermTest(unittest.TestCase):
    def test_sigterm_removes_socket_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "mdns.sock")
            proc = subprocess.Popen(
                [sys.executable, mdns_shim.__file__, "--socket", path],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(lambda: proc.poll() is None and proc.kill())
            for _ in range(100):
                if os.path.exists(path):
                    break
                time.sleep(0.02)
            self.assertTrue(os.path.exists(path), "daemon never bound the socket")
            with DnssdClient(path) as client:
                client.send(mdns_shim.OP_CONNECTION, b"")
                self.assertEqual(client.read_error(), 0)
            proc.terminate()
            self.assertEqual(proc.wait(timeout=5), 0)
            self.assertFalse(os.path.exists(path), "socket file left behind")


if __name__ == "__main__":
    unittest.main()
