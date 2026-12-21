# Python clients

Use Python 3.10 or newer. The requirements include the transport, protobuf
compiler/runtime, analysis tools, and the Qt oscilloscope dependencies.
Run the following commands from `daphne-server/`.

## ColdBox XCorr threshold scan

Use the updated server for both ST profiles and regenerate the Python bindings.
The register RPC uses the names and field widths in `srcs/FpgaRegDict.cpp`.
It accepts `selfTriggerThreshold_0` through `selfTriggerThreshold_39` (instrumented
sources only on DMA-ST) and the Low/High registers for `triggerEnable`,
`selfTriggerCompensatorEnable` and `selfTriggerInvertEnable`. Values are unsigned
register encodings. The 28-bit threshold is interpreted as signed by the FPGA.
For example, the following commands read CH16 and then write it only if its
previous value was 0x5000. A standalone write persists.

```bash
python3 client/fpga_register.py selfTriggerThreshold_16
python3 client/fpga_register.py selfTriggerThreshold_16 --expect 0x5000 --write 0x4800
```

Align the AFEs before the scan and use the board exclusively. The script uses
the acquisition client from `vgain_scan.sh`, with streaming for spybuffer-ST
(a95e9e9) and persistent capture for DMA-ST (6ba8480). The default endpoint is
127.0.0.1 port 40001, route `mezz/0`. Use `--dry-run` to preview offline.

```bash
bash bash_scripts/xcorr_threshold_scan.sh --channels 16,17,18,19 \
  --thresholds 0x3000 0x4000 0x5000 -N 100 -L 2048 --output runs/spy_threshold
bash bash_scripts/xcorr_threshold_scan.sh --dma --range 0x2000 0x6000 0x1000 \
  -N 10 -L 100000 --pretrigger 50000 --output runs/dma_threshold
```

Pass one `-bias` and one `-vgain` to configure the selected AFEs before starting
the sweep. For per-channel TRIM, use e.g. `-trim '[100,200]'` with
`--channels 16,17` and pass the validated effective voltage bounds using
`--bias-safe-window-mv MIN MAX`. Use `--offset DAC` for a fixed OFFSET or
`--pedestal ADC` to tune it. With frontend configuration enabled, the script
reduces bias before clearing active TRIM and restores bias, TRIM, VGAIN and
pedestal to the same defaults as `vgain_scan.sh`.

The range order is START STOP STEP, inclusive when the step reaches STOP.
The default trigger is software. Pass `--trigger-source timing` or
`--trigger-source external` for hardware events. Use `--force-acq` only for an
intentionally unverified DMA alignment. By default the scan captures sources
0–3, 8–11 and 16–19 with their CFD lanes (+4) in each event. Each point has
`channel_<n>.dat` files (ADC14 in little-endian uint16), `config.txt` for
MATLAB and the usual DMA metadata when applicable. Incomplete points retain
`.partial`. Original thresholds and the spy trigger source are saved in
`scan_metadata.json`. The script attempts restoration on completion or error.
After loss of connectivity, check these values before resuming.

## Client identities

ZeroMQ clients accept `--identity NAME` and the alias `-identity NAME`, including
both acquisition backends. Existing defaults are preserved when the option is
omitted. Choose different identities for simultaneous clients of the same server.
An identity contains 1 to 255 UTF-8 bytes and cannot start with NUL.

```bash
python client/osc.py -ip 127.0.0.1 -port 40001 -L 1024 \
  --channels 0,1 --trigger-source timing --identity scope-alice
python client/protobuf_acquire_list_channels.py -ip 127.0.0.1 -port 40001 \
  -foldername output/run1 -channel_list 0,1 -L 1024 -N 100 \
  --trigger-source timing --identity acquire-bob
```

Bash scan runners accept the same flags. The PowerShell VGAIN runner accepts
`-Identity NAME`. Runners propagate the base through `DAPHNE_IDENTITY`; each
Python child appends its process ID. Python LED scans derive a unique identity
for each child invocation. This includes configuration, readback, acquisition
and restoration. An explicit client flag overrides the inherited value.
On resume, supply the desired identity again; it is a connection option and is
independent of the saved acquisition plan.

Tools with several connections derive role suffixes from the supplied name.
For example, `osc.py` uses `NAME-trigger-config` for setup and `NAME` for
acquisition. Leave room within the 255-byte limit for these suffixes.

Identities select the destination of replies. The hardware and trigger source
remain shared between clients; identities do not reserve an acquisition.

## Windows / PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r client/requirements.txt
.\client\generate_protos.ps1 -Python .\.venv\Scripts\python.exe
.\.venv\Scripts\python.exe client/synthetic_sipm.py --help
```

## Linux / macOS / Bash

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r client/requirements.txt
bash client/generate_protos.sh --python .venv/bin/python
.venv/bin/python client/synthetic_sipm.py --help
```

The generation scripts use `python -m grpc_tools.protoc`; a separate `protoc`
installation or C++ server build is unnecessary. The default output is
`srcs/protobuf/`, supporting both `from srcs.protobuf import ...` and
`protobuf_loader.py`. Generated files are ignored by Git. Regenerate after
schema changes, using the same Python environment that runs the clients.
Both scripts locate the schemas relative to their own location and can be
invoked from any working directory.

For clients using `protobuf_loader.py`, a custom output directory can be used:

```powershell
.\client\generate_protos.ps1 -Python .\.venv\Scripts\python.exe -OutputDir .\build-client\srcs\protobuf
$env:DAPHNE_PROTO_PYTHON_DIR = (Resolve-Path .\build-client\srcs\protobuf).Path
```

```bash
bash client/generate_protos.sh --python .venv/bin/python --output-dir build-client/srcs/protobuf
export DAPHNE_PROTO_PYTHON_DIR="$PWD/build-client/srcs/protobuf"
```

Clients that import directly from `srcs.protobuf` require the default output.
If existing server build bindings are found first by `protobuf_loader.py`, set
`DAPHNE_PROTO_PYTHON_DIR` to the desired output directory to select it explicitly.
Relative custom output paths are resolved from the working directory.

DMA clients check the generated descriptor before importing bindings. Copies
without the force acquisition and ramp verification fields are skipped, including
older paths selected by environment variables. If no compatible copy exists,
the client reports a local schema error before contacting the server. To select
the refreshed default bindings explicitly in an existing PowerShell session:

```powershell
$env:DAPHNE_PROTO_PYTHON_DIR = (Resolve-Path .\srcs\protobuf).Path
```

The PDS detail/seed configuration helpers additionally require the separate
PDS source checkout expected by `pds_configure_utils.py`; it is not a PyPI
dependency in this requirements file.
