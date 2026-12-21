"""Offline scan checks. No sockets or board access."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import xcorr_threshold_scan as runner


class FakeRegisters:
    def __init__(self, dma):
        self.build = runner.BUILDS["dma-st" if dma else "spybuffer-st"]
        self.dma = dma
        self.pb = self.spy_rpc = None
        self.initial = dict(triggerEnableLow=0x0F0F0F, selfTriggerCompensatorEnableLow=0,
                            selfTriggerInvertEnableLow=0, selfTriggerThreshold_16=31,
                            selfTriggerThreshold_19=29)
        self.values = self.initial.copy()

    def access(self, names, writes=None, expected=None):
        if any(self.values[k] != v for k, v in (expected or {}).items()):
            raise RuntimeError("configuration changed")
        self.values.update(writes or {})
        return {key: self.values[key] for key in names}


class ScanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "run"
        self.common = ["--output", str(self.dest), "--channels", "16,19", "-N", "2",
                       "-L", "8", "--range", "0x10", "0", "-8", "--settle-ms", "0"]

    @staticmethod
    def capture(args, path):
        path.mkdir()
        for lane in args.lanes:
            (path / f"channel_{lane}.dat").write_bytes(b"\0\0" * 16)

    def test_scans_and_restore(self):
        for dma in (False, True):
            with self.subTest(dma=dma):
                args = runner.parse_args(self.common + (["--dma", "--pretrigger", "2"] if dma else []))
                args.output = self.dest / args.profile
                regs = FakeRegisters(dma)
                seen = []

                def acquire(options, path):
                    cmd = runner.command(options, path)
                    self.assertIn("16,19,20,23", cmd)
                    self.assertIn("persistent" if dma else "--osc_mode", cmd)
                    seen.append(regs.values["selfTriggerThreshold_16"])
                    self.assertEqual(seen[-1], regs.values["selfTriggerThreshold_19"])
                    self.capture(options, path)

                with patch.object(runner, "read_trigger_source", return_value="timing"), \
                     patch.object(runner, "configure_trigger_source") as restore, \
                     patch.object(runner, "acquire", acquire):
                    runner.scan(args, regs)
                self.assertEqual(restore.call_count, int(not dma))
                self.assertEqual(seen, [16, 8, 0])
                self.assertEqual(regs.values, regs.initial)
                metadata = json.loads((args.output / "scan_metadata.json").read_text())
                self.assertEqual(metadata["pairs"], {"16": 20, "19": 23})
                self.assertIn("waveform_length = 8", (args.output / "xcorr_0x0000000/config.txt").read_text())

    def test_incomplete_or_analog_files_are_not_published(self):
        args = runner.parse_args(self.common + ["--dma"])
        regs = FakeRegisters(True)

        def bad_capture(options, path):
            self.capture(options, path)
            (path / "channel_20.dat").write_bytes(b"\x01\x00" * 16)

        with patch.object(runner, "acquire", bad_capture), self.assertRaisesRegex(RuntimeError, "Non-digital"):
            runner.scan(args, regs)
        self.assertFalse((self.dest / "xcorr_0x0000010").exists())
        self.assertEqual(regs.values, regs.initial)

    def test_interrupt_and_disabled_channels(self):
        args = runner.parse_args(self.common + ["--dma"])
        regs = FakeRegisters(True)
        regs.values["triggerEnableLow"] = 0
        with self.assertRaisesRegex(RuntimeError, "Disabled"):
            runner.scan(args, regs)
        self.assertFalse(self.dest.exists())
        regs.values.update(regs.initial)
        with patch.object(runner, "acquire", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            runner.scan(args, regs)
        self.assertEqual(regs.values, regs.initial)

    def test_dry_run_and_wrong_profile(self):
        with patch.object(runner, "connect") as connect:
            self.assertEqual(runner.main(self.common + ["--dry-run"]), 0)
            connect.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "Expected spybuffer-st"):
            runner.scan(runner.parse_args(self.common), FakeRegisters(True))
        self.assertFalse(self.dest.exists())


if __name__ == "__main__":
    unittest.main()
