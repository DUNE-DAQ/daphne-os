#!/usr/bin/env python3
"""Read or update named digital self-trigger registers via daphneServer V2.

Names follow FpgaRegDict.cpp: selfTriggerThreshold_0 ... _39,
triggerEnableLow/High, selfTriggerCompensatorEnableLow/High and
selfTriggerInvertEnableLow/High. The server checks availability and width.
"""
import argparse
from contextlib import contextmanager
import uuid

from identity_cli import add_identity_argument


def connection_options(parser):
    parser.add_argument("-ip", "--ip", default="127.0.0.1")
    parser.add_argument("-port", "--port", type=int, default=40001)
    parser.add_argument("--route", default="mezz/0")
    parser.add_argument("--timeout-ms", "--timeout_ms", type=int, default=30000)
    add_identity_argument(parser)


class Registers:
    def __init__(self, pb, transport):
        self.pb = pb
        self.transport = transport
        caps = transport.rpc(pb.MT2_ACQUISITION_CAPABILITIES_REQ,
                             pb.AcquisitionCapabilitiesRequest(maximum_protocol_revision=3),
                             pb.MT2_ACQUISITION_CAPABILITIES_RESP, pb.AcquisitionCapabilitiesResponse)
        if not caps.success or not caps.register_access_supported or not caps.gateware_build_id:
            raise RuntimeError(caps.message or "Named register access unavailable. Check server version and profile.")
        self.build = caps.gateware_build_id
        self.dma = caps.backend == pb.ACQUISITION_DMA

    def access(self, names, writes=None, expected=None):
        """One ordered batch with optional compare-before-write and verified readback."""
        writes, expected = writes or {}, expected or {}
        if not names or len(set(names)) != len(names) or (writes.keys() | expected.keys()) - set(names):
            raise ValueError("Specify each register exactly once")
        p = self.pb
        req = p.RegisterAccessRequest(expected_build_id=self.build)
        for name in names:
            op = req.operations.add(name=name)
            if name in writes:
                op.write_value = writes[name]
            if name in expected:
                op.expected_value = expected[name]
        reply = self.transport.rpc(p.MT2_REGISTER_ACCESS_REQ, req,
                                   p.MT2_REGISTER_ACCESS_RESP, p.RegisterAccessResponse)
        if not reply.success:
            raise RuntimeError(reply.message or "Register access failed")
        values = dict(reply.values)
        if set(values) != set(names) or any(values[k] != v for k, v in writes.items()):
            raise RuntimeError("Incomplete or inconsistent register readback")
        return values

    def spy_rpc(self, message_type, payload):
        reply = self.transport.request(message_type, payload)
        return reply.type, reply.payload


@contextmanager
def connect(args):
    from protobuf_loader import load_protobuf_modules
    from v2_client import V2Client

    pb, _ = load_protobuf_modules(require_register_access=True)
    identity = args.identity or "register-" + uuid.uuid4().hex
    with V2Client(pb, args.ip, args.port, route=args.route,
                  timeout_ms=args.timeout_ms, identity=identity) as client:
        yield Registers(pb, client)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    connection_options(parser)
    parser.add_argument("name", help="Register name, e.g. selfTriggerThreshold_16")
    parser.add_argument("--write", type=lambda x: int(x, 0), help="Unsigned decimal or 0x... (default: read)")
    parser.add_argument("--expect", type=lambda x: int(x, 0), help="Require this current register value")
    args = parser.parse_args()
    if args.timeout_ms < 1 or not 1 <= args.port <= 65535:
        parser.error("Invalid timeout or port")
    try:
        with connect(args) as regs:
            writes = {} if args.write is None else {args.name: args.write}
            expected = {} if args.expect is None else {args.name: args.expect}
            value = regs.access([args.name], writes, expected)[args.name]
            print(f"build=0x{regs.build:08X} {args.name} = 0x{value:08X} ({value})")
    except (RuntimeError, ValueError, TimeoutError, ImportError) as exc:
        parser.exit(1, f"Register access failed: {exc}\n")


if __name__ == "__main__":
    main()
