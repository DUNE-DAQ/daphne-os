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
    parser.add_argument("names", nargs="*", help="Register names, e.g. selfTriggerThreshold_16")
    parser.add_argument("--write", type=word, help="Write one register (default: read)")
    parser.add_argument("--expect", type=word, help="Require this current value for one register")
    parser.add_argument("--set", nargs=2, action="append", default=[], metavar=("NAME", "VALUE"),
                        help="Set a named register in the batch (repeatable)")
    parser.add_argument("--require", nargs=2, action="append", default=[], metavar=("NAME", "VALUE"),
                        help="Compare a named register in the batch before writes (repeatable)")
    parser.add_argument("--values", action="store_true", help="Print decimal readback in positional order")
    parser.add_argument("--expected-build", type=word, help="Reject any other gateware build")
    parser.add_argument("--backend", choices=("dma", "spybuffer"), help="Require the selected backend")
    parser.add_argument("--spy-source", nargs="?", const="read",
                        choices=("read", "software", "external", "timing", "all"),
                        help="Read or set the spybuffer trigger source instead of accessing registers")
    args = parser.parse_args()
    if args.timeout_ms < 1 or not 1 <= args.port <= 65535:
        parser.error("Invalid timeout or port")
    single = args.write is not None or args.expect is not None
    if single and (len(args.names) != 1 or args.set or args.require):
        parser.error("--write and --expect apply to one positional register")
    if args.spy_source:
        if args.names or single or args.set or args.require or args.values:
            parser.error("--spy-source must be used separately from register operations")
    elif not args.names:
        parser.error("Specify at least one register")
    try:
        writes = batch_values(args.set)
        expected = batch_values(args.require)
        if args.write is not None:
            writes[args.names[0]] = args.write
        if args.expect is not None:
            expected[args.names[0]] = args.expect
        with connect(args) as regs:
            if args.expected_build is not None and args.expected_build != regs.build:
                raise RuntimeError(f"Expected build 0x{args.expected_build:08X}, got 0x{regs.build:08X}")
            if args.backend and regs.dma != (args.backend == "dma"):
                raise RuntimeError(f"Expected {args.backend} backend")
            if args.spy_source:
                from trigger_source import configure_trigger_source, read_trigger_source

                if regs.dma:
                    raise RuntimeError("The spybuffer trigger source is unavailable on DMA")
                if args.spy_source == "read":
                    print(read_trigger_source(regs.pb, regs.spy_rpc))
                else:
                    print(configure_trigger_source(regs.pb, regs.spy_rpc, args.spy_source))
                return
            values = regs.access(args.names, writes, expected)
            if args.values:
                print(*(values[name] for name in args.names))
            else:
                for name in args.names:
                    value = values[name]
                    print(f"build=0x{regs.build:08X} {name} = 0x{value:08X} ({value})")
    except (RuntimeError, ValueError, TimeoutError, ImportError) as exc:
        parser.exit(1, f"Register access failed: {exc}\n")


def word(text):
    value = int(text, 0)
    if not 0 <= value <= 0xFFFFFFFF:
        raise ValueError(f"Expected an unsigned 32-bit value, got {text}")
    return value


def batch_values(pairs):
    values = {}
    for name, value in pairs:
        if name in values:
            raise ValueError(f"Duplicate value for {name}")
        values[name] = word(value)
    return values


if __name__ == "__main__":
    main()
