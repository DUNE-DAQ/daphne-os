#!/usr/bin/env python3
"""Acquire ColdBox ADC/CFD pairs for MATLAB, changing only XCorr thresholds.

Configure and align the AFEs once before running. Requires exclusive use of
the configured board and a server with the named register RPC. Examples:

  python3 scripts/xcorr_threshold_scan.py --channels 16,17 --thresholds 0x3000 0x5000 -N 50 --output run_spy
  python3 scripts/xcorr_threshold_scan.py --dma --range 0x2000 0x6000 0x1000 -L 100000 --pretrigger 50000 -N 10 --output run_dma
"""
import argparse
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

CLIENT = Path(__file__).resolve().parents[1] / "daphne-server" / "client"
sys.path.insert(0, str(CLIENT))
from fpga_register import connect, connection_options
from trigger_source import configure_trigger_source, read_trigger_source

SOURCES = (0, 1, 2, 3, 8, 9, 10, 11, 16, 17, 18, 19)
CONTROLS = ["triggerEnableLow", "selfTriggerCompensatorEnableLow", "selfTriggerInvertEnableLow"]
BUILDS = {"spybuffer-st": 0x0A95E9E9, "dma-st": 0x06BA8480}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    connection_options(parser)
    parser.add_argument("--output", "-output_folder", type=Path, required=True, help="New scan directory")
    parser.add_argument("--channels", default=",".join(map(str, SOURCES)), help="Comma-separated ADC sources only")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--thresholds", nargs="+", type=lambda s: int(s, 0), help="28-bit words in decimal or hex")
    group.add_argument("--range", nargs=3, type=lambda s: int(s, 0), metavar=("START", "STOP", "STEP"),
                       help="Inclusive bound, use a negative step for descending scans")
    parser.add_argument("-N", type=int, required=True, help="Waveforms per threshold")
    parser.add_argument("-L", type=int, default=2048, help="Samples per waveform")
    parser.add_argument("--trigger-source", "-trigger_source", choices=("software", "external", "timing"),
                        default="software")
    parser.add_argument("--dma", action="store_true", help="Use persistent DMA-ST instead of spybuffer-ST")
    parser.add_argument("--pretrigger", type=int, default=0, help="DMA only")
    parser.add_argument("--force-acq", "--force_acq", action="store_true",
                        help="Explicit DMA override for an unverified eye scan")
    parser.add_argument("--settle-ms", type=int, default=100, help="Delay after threshold readback")
    parser.add_argument("--dry-run", action="store_true", help="Print scan without connecting or creating files")
    args = parser.parse_args(argv)
    try:
        args.channels = [int(ch) for ch in args.channels.split(",")]
    except ValueError:
        parser.error("Use --channels 0,1,16")
    if len(set(args.channels)) != len(args.channels) or set(args.channels) - set(SOURCES):
        parser.error(f"Choose distinct ADC sources from {SOURCES}. CFD channels are added automatically.")
    if args.range:
        start, stop, step = args.range
        if not step or (stop - start) * step < 0 or not (0 <= start < 2**28 and 0 <= stop < 2**28):
            parser.error("Use 28-bit endpoints and a nonzero step towards STOP")
        args.thresholds = range(start, stop + (1 if step > 0 else -1), step)
    if len(args.thresholds) > 65536 or any(not 0 <= t < 2**28 for t in args.thresholds):
        parser.error("Expected at most 65536 threshold words, each 0..0x0FFFFFFF")
    if len(set(args.thresholds)) != len(args.thresholds):
        parser.error("Duplicate threshold")
    if args.N < 1 or args.L < 1 or not 0 <= args.pretrigger < args.L:
        parser.error("Require N,L > 0 and 0 <= pretrigger < L")
    if not args.dma and (args.L > 2048 or args.pretrigger or args.force_acq):
        parser.error("Spybuffer supports L <= 2048. --pretrigger and --force-acq require --dma.")
    if not 1 <= args.port <= 65535 or not 10 <= args.timeout_ms <= 600000 or args.settle_ms < 0:
        parser.error("Check port, timeout (10..600000 ms) and nonnegative settling time")
    args.profile = "dma-st" if args.dma else "spybuffer-st"
    args.lanes = sorted(args.channels + [ch + 4 for ch in args.channels])
    return args


def command(args, folder):
    cmd = [sys.executable, str(CLIENT / "protobuf_acquire_list_channels.py"),
           "-ip", args.ip, "-port", str(args.port), "--route", args.route,
           "--timeout_ms", str(args.timeout_ms), "-foldername", str(folder),
           "-channel_list", ",".join(map(str, args.lanes)), "-N", str(args.N), "-L", str(args.L),
           "--trigger-source", args.trigger_source]
    if args.identity:
        cmd += ["--identity", args.identity + "-acquire"]
    if args.dma:
        cmd += ["--dma", "--capture-mode", "persistent", "--pretrigger", str(args.pretrigger),
                "--trigger-timeout-ms", str(args.timeout_ms)]
        if args.force_acq:
            cmd.append("--force-acq")
    else:
        cmd.append("--osc_mode")
    return cmd


def acquire(args, folder):
    # Give the DMA client time to cancel and release its session before
    # attempting the register restore. subprocess.run kills it on Ctrl+C.
    cmd = command(args, folder)
    with subprocess.Popen(cmd) as child:
        try:
            status = child.wait()
        except KeyboardInterrupt:
            child.terminate()
            try:
                child.wait(timeout=args.timeout_ms / 1000 + 15)
            except subprocess.TimeoutExpired:
                child.kill()
            raise
        if status:
            raise subprocess.CalledProcessError(status, cmd)


def verify_files(args, folder):
    import numpy as np
    for ch in args.lanes:
        path = folder / f"channel_{ch}.dat"
        if path.stat().st_size != 2 * args.N * args.L:
            raise RuntimeError(f"Incomplete waveform file: {path}")
        if ch not in args.channels:
            with path.open("rb") as stream:
                while block := stream.read(1024 * 1024):
                    trace = np.frombuffer(block, dtype="<u2")
                    if not np.all((trace == 0) | (trace == 16383)):
                        raise RuntimeError(f"Non-digital samples in {path}. Check profile and channel mask.")


def scan(args, regs):
    if regs.build != BUILDS[args.profile] or regs.dma != args.dma:
        raise RuntimeError(f"Expected {args.profile} 0x{BUILDS[args.profile]:08X}, got 0x{regs.build:08X}")
    names = [f"selfTriggerThreshold_{ch}" for ch in args.channels]
    initial = regs.access(CONTROLS + names)
    disabled = [ch for ch in args.channels if not initial["triggerEnableLow"] & (1 << ch)]
    if disabled:
        raise RuntimeError(f"Disabled ADC sources {disabled}. Configure the frontend before scanning.")
    original = {key: initial[key] for key in names}
    source = None if args.dma else read_trigger_source(regs.pb, regs.spy_rpc)
    args.output.mkdir(parents=True, exist_ok=False)
    metadata = dict(profile=args.profile, build_id=f"0x{regs.build:08X}", route=args.route,
                    pairs={ch: ch + 4 for ch in args.channels}, sample_period_ns=16,
                    waveform_length=args.L, waveforms=args.N, trigger_source=args.trigger_source,
                    pretrigger=args.pretrigger if args.dma else None, force_acq=args.force_acq,
                    settle_ms=args.settle_ms, thresholds=list(args.thresholds),
                    original_registers=initial, original_spy_source=source)
    (args.output / "scan_metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    previous = initial
    attempted = original
    try:
        for index, threshold in enumerate(args.thresholds, 1):
            folder = args.output / f"xcorr_0x{threshold:07X}"
            partial = folder.with_suffix(".partial")
            print(f"[{index}/{len(args.thresholds)}] threshold = {threshold} (0x{threshold:07X})", flush=True)
            attempted = dict.fromkeys(names, threshold)
            previous = regs.access(CONTROLS + names, attempted, previous)
            time.sleep(args.settle_ms / 1000)
            acquire(args, partial)
            regs.access(CONTROLS + names, expected=previous)
            verify_files(args, partial)
            (partial / "config.txt").write_text(
                f"waveform_length = {args.L}\nwaveforms = {args.N}\nxcorr_threshold = {threshold}\n"
                f"xcorr_threshold_hex = 0x{threshold:07X}\nchannels = {','.join(map(str, args.lanes))}\n",
                encoding="utf-8")
            partial.rename(folder)
    finally:
        try:
            current = regs.access(names)
            # A timed-out RPC may have committed even if the reply was lost.
            if current != original:
                if current != attempted and current != {key: previous[key] for key in names}:
                    raise RuntimeError("Thresholds changed externally. Check scan_metadata.json before restoring.")
                regs.access(names, original, current)
            print("Original thresholds verified.", flush=True)
        except Exception as exc:
            raise RuntimeError(f"Threshold restoration unconfirmed. See {args.output / 'scan_metadata.json'}: {exc}") from exc
        finally:
            if source is not None and source != args.trigger_source:
                configure_trigger_source(regs.pb, regs.spy_rpc, source)


def main(argv=None):
    args = parse_args(argv)
    print(f"{args.profile} ADC/CFD {[(ch, ch+4) for ch in args.channels]} "
          f"N={args.N} L={args.L} source={args.trigger_source} output={args.output}")
    if args.dry_run:
        for threshold in args.thresholds:
            print(f"{threshold} -> xcorr_0x{threshold:07X}")
        return 0
    if args.output.exists():
        raise FileExistsError(f"Refusing to overwrite {args.output}")
    with connect(args) as regs:
        scan(args, regs)
    return 0


if __name__ == "__main__":
    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, interrupt)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (RuntimeError, ValueError, OSError, subprocess.CalledProcessError, ImportError) as exc:
        sys.exit(f"Scan failed: {exc}")
