#!/usr/bin/env bash
# Sweep only XCorr. Frontend configuration uses the same clients as vgain_scan.sh.

xcorr_main() {
    set -e
    fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
    help_scan() {
        cat <<'EOF'
Usage: bash xcorr_threshold_scan.sh --output DIR -N COUNT
       (--thresholds WORD [WORD ...] | --range START STOP STEP) [options]

WORD is a 28-bit decimal or hex register encoding. The range includes STOP
when the step reaches it. Use --channels 16,17 or -channel 16 17 to select
ADC sources from 0..3, 8..11 and 16..19 (default: all). Each CFD lane is ADC+4.

Acquisition: --dma [--pretrigger SAMPLES] [--force-acq]
             --trigger-source software|external|timing (default: software)
             -L SAMPLES (default: 2048) --chunk COUNT (default: 10)
             --settle-ms MS (default: 100)
Connection:  -ip IP -port PORT --route ROUTE --timeout-ms MS --identity NAME
             Defaults: 127.0.0.1, 40001, mezz/0, 30000 ms.

Use the already configured, aligned frontend, or supply both fixed setpoints:
  -bias VOLTS -vgain DAC [-trim DAC|'[DAC, DAC, ...]'] [-bias_control VOLTS]
  --bias-safe-window-mv MIN MAX [--allow-unmonitored-bias]
  -set_as_DAC                      Interpret bias and bias_control as DAC codes
  --offset DAC | --pedestal ADC    Default: tune pedestal to 8192
  --plateau-margin ADC [--plateau-diff ADC]

The same fixed bias and VGAIN apply to every selected AFE. TRIM vectors follow
the ADC channel order. Nonzero TRIM requires a validated bias window. When
configuring the frontend, the scan resets bias, TRIM, VGAIN and pedestal using
the vgain_scan.sh sequence on exit. Bias control retains its configured value.
Use exclusive board access. --yes skips frontend confirmation. --dry-run
validates the plan offline.
EOF
    }

    script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
    client_dir="$script_dir/../client"
    python_bin=${DAPHNE_PYTHON:-python3}
    source "$script_dir/../utils/identity_cli.sh"
    parse_daphne_identity "$@"
    set -- "${DAPHNE_CLIENT_ARGS[@]}"

    output='' n='' length=2048 chunk=10 settle_ms=100 pretrigger=0 force=false
    backend=spybuffer profile=spybuffer-st build=0x0A95E9E9 trigger=software
    ip=127.0.0.1 port=40001 route=mezz/0 timeout_ms=30000
    bias='' vgain='' bias_control=0 trim=0 offset='' pedestal='' plateau_margin='' plateau_diff=''
    bias_dac=false dry_run=false yes=false
    channel_spec='' sweep='' frontend_options=false dma_options=false
    thresholds=() bias_options=()
    while (( $# )); do
        case "$1" in
            -h|--help) help_scan; exit 0 ;;
            --dma) backend=dma; profile=dma-st; build=0x06BA8480; shift ;;
            --force-acq|--force_acq) force=true; dma_options=true; shift ;;
            -set_as_DAC|--set-as-dac) bias_dac=true; frontend_options=true; shift ;;
            --allow-unmonitored-bias) bias_options+=("$1"); frontend_options=true; shift ;;
            --yes|-y) yes=true; shift ;;
            --dry-run) dry_run=true; shift ;;
            --thresholds)
                [[ -z "$sweep" ]] || fail 'Choose one threshold specification'
                sweep=list; shift
                while (( $# )) && [[ "$1" != -* ]]; do thresholds+=("$1"); shift; done ;;
            --range)
                [[ -z "$sweep" && $# -ge 4 ]] || fail 'Use --range START STOP STEP'
                sweep=range; start=$2; stop=$3; step=$4; shift 4 ;;
            --bias-safe-window-mv)
                (( $# >= 3 )) || fail 'Use --bias-safe-window-mv MIN MAX'
                bias_options+=("$1" "$2" "$3"); frontend_options=true; shift 3 ;;
            -channel)
                shift
                channel_spec=''
                while (( $# )) && [[ "$1" != -* ]]; do channel_spec+="${channel_spec:+,}$1"; shift; done
                [[ -n "$channel_spec" ]] || fail 'Specify at least one ADC channel' ;;
            *)
                case "$1" in
                    --output|-output_folder|--output-folder|--folder|-folder) var=output ;;
                    --channels) var=channel_spec ;;
                    -N) var=n ;;
                    -L) var=length ;;
                    --chunk|-chunk) var=chunk ;;
                    --settle-ms) var=settle_ms ;;
                    --pretrigger) var=pretrigger; dma_options=true ;;
                    --trigger-source|-trigger_source) var=trigger ;;
                    --ip|-ip) var=ip ;;
                    --port|-port) var=port ;;
                    --route|-route) var=route ;;
                    --timeout-ms|--timeout_ms) var=timeout_ms ;;
                    --bias|--vbias|-bias|-vbias) var=bias; frontend_options=true ;;
                    --vgain|-vgain) var=vgain; frontend_options=true ;;
                    --bias-control|-bias_control) var=bias_control; frontend_options=true ;;
                    --trim|-trim) var=trim; frontend_options=true ;;
                    --offset) var=offset; frontend_options=true ;;
                    --pedestal|-pedestal) var=pedestal; frontend_options=true ;;
                    --plateau-margin) var=plateau_margin; frontend_options=true ;;
                    --plateau-diff) var=plateau_diff; frontend_options=true ;;
                    *) fail "Unknown option $1" ;;
                esac
                [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || fail "Missing value for $1"
                if [[ "$var" == bias && -n "$bias" || "$var" == vgain && -n "$vgain" ]]; then
                    fail 'Supply one fixed bias and one fixed VGAIN'
                fi
                printf -v "$var" '%s' "$2"
                shift 2 ;;
        esac
    done
    [[ -n "$output" && -n "$n" && -n "$sweep" ]] || fail 'Use --output DIR, -N COUNT and a threshold list or range'

    for var in n length chunk pretrigger settle_ms port timeout_ms; do
        value=${!var}
        [[ "$value" =~ ^[0-9]{1,9}$ ]] || fail "Expected an unsigned integer for $var"
        printf -v "$var" '%d' "$((10#$value))"
    done
    (( n && length && chunk >= 1 && chunk <= 1024 && pretrigger < length )) || fail 'Check N, L, chunk (1..1024) and pretrigger (< L)'
    (( port >= 1 && port <= 65535 && timeout_ms >= 10 && timeout_ms <= 600000 )) || fail 'Check port and timeout (10..600000 ms)'
    [[ "$trigger" =~ ^(software|external|timing)$ ]] || fail 'Invalid trigger source'
    dma_args=() pedestal_args=()
    if [[ "$backend" == dma ]]; then
        dma_args=(--dma --capture-mode persistent --pretrigger "$pretrigger" --trigger-timeout-ms "$timeout_ms")
        pedestal_args=(--dma)
        if $force; then dma_args+=(--force-acq); pedestal_args+=(--force-acq); fi
    else
        (( length <= 2048 )) && ! $dma_options || fail 'Spybuffer requires L <= 2048. DMA options require --dma'
    fi

    parse_word() {
        case "$1" in
            0x*|0X*) [[ "$1" =~ ^0[xX][[:xdigit:]]{1,8}$ ]] || return 1; word=$(($1)) ;;
            *) [[ "$1" =~ ^[0-9]{1,9}$ ]] || return 1; word=$((10#$1)) ;;
        esac
        (( word <= 0x0FFFFFFF ))
    }
    if [[ "$sweep" == range ]]; then
        parse_word "$start" || fail 'Invalid START'; start=$word
        parse_word "$stop" || fail 'Invalid STOP'; stop=$word
        parse_word "${step#-}" || fail 'Invalid STEP'
        if [[ "$step" == -* ]]; then word=$((-word)); fi
        step=$word
        (( step != 0 && (stop-start)*step >= 0 )) || fail 'STEP must advance towards STOP'
        for ((value=start; (stop-value)*step>=0; value+=step)); do
            (( ${#thresholds[@]} < 65536 )) || fail 'Too many threshold points'
            thresholds+=("$value")
        done
    fi
    (( ${#thresholds[@]} >= 1 && ${#thresholds[@]} <= 65536 )) || fail 'Specify 1..65536 threshold values'
    declare -A seen_words=() selected=() used_afes=()
    for i in "${!thresholds[@]}"; do
        parse_word "${thresholds[i]}" || fail "Invalid 28-bit threshold ${thresholds[i]}"
        [[ -z "${seen_words[$word]:-}" ]] || fail "Duplicate threshold $word"
        thresholds[i]=$word
        seen_words[$word]=1
    done

    channel_spec=${channel_spec:-0,1,2,3,8,9,10,11,16,17,18,19}
    [[ "$channel_spec" =~ ^[[:blank:]]*[0-9]+([[:blank:]]*,[[:blank:]]*[0-9]+)*[[:blank:]]*$ ]] || fail 'Use --channels 0,1,16'
    read -r -a channels <<< "${channel_spec//,/ }"
    controls=(triggerEnableLow selfTriggerCompensatorEnableLow selfTriggerInvertEnableLow)
    threshold_regs=() digital=() lanes=()
    for ch in "${channels[@]}"; do
        [[ "$ch" =~ ^([0-3]|8|9|10|11|16|17|18|19)$ ]] || fail "Invalid ADC source $ch"
        [[ -z "${selected[$ch]:-}" ]] || fail "Duplicate ADC source $ch"
        selected[$ch]=1; selected[$((ch+4))]=1
        used_afes[$((ch/8))]=1
        threshold_regs+=("selfTriggerThreshold_$ch")
        digital+=("$((ch+4))")
    done
    for ((ch=0; ch<24; ch++)); do
        if [[ -n "${selected[$ch]:-}" ]]; then lanes+=("$ch"); fi
    done
    channel_csv=$(IFS=,; echo "${channels[*]}")
    lane_csv=$(IFS=,; echo "${lanes[*]}")
    digital_csv=$(IFS=,; echo "${digital[*]}")
    names=("${controls[@]}" "${threshold_regs[@]}")
    connection=(-ip "$ip" -port "$port" --route "$route" --timeout-ms "$timeout_ms")
    register_args=("${connection[@]}" --expected-build "$build" --backend "$backend")
    regs() { "$python_bin" "$client_dir/fpga_register.py" "${register_args[@]}" "$@"; }
    active_child=''
    # wait is interruptible. On exit, let the clients finish their own cleanup
    # after SIGTERM before sending restoration requests.
    run_child() {
        "$@" &
        active_child=$!
        local status=0
        wait "$active_child" || status=$?
        active_child=''
        return "$status"
    }
    client() { run_child "$python_bin" "$client_dir/$1.py" "${connection[@]}" "${@:2}"; }

    if $frontend_options; then
        [[ -n "$bias" && -n "$vgain" ]] || fail 'Frontend options require one -bias and one -vgain'
        [[ "$vgain" =~ ^[0-9]{1,4}$ ]] && (( 10#$vgain <= 4095 )) || fail 'VGAIN must be a DAC code in 0..4095'
        [[ -z "$offset" || -z "$pedestal" ]] || fail 'Choose --offset or --pedestal'
        if [[ -n "$offset" ]]; then
            [[ "$offset" =~ ^[0-9]{1,4}$ ]] && (( 10#$offset <= 4095 )) || fail 'OFFSET must be a DAC code in 0..4095'
            [[ -z "$plateau_margin$plateau_diff" ]] || fail 'Plateau options require pedestal tuning'
        fi
        pedestal=${pedestal:-8192}
        [[ "$pedestal" =~ ^[0-9]{1,5}$ ]] && (( 10#$pedestal <= 16383 )) || fail 'Pedestal must be in 0..16383'
        trim_values=()
        if [[ "$trim" == \[*\] ]]; then trim=${trim:1:${#trim}-2}; fi
        [[ "$trim" =~ ^[[:blank:]]*[0-9]{1,4}([[:blank:]]*,[[:blank:]]*[0-9]{1,4})*[[:blank:]]*$ ]] || fail 'Invalid TRIM DAC or comma-separated vector'
        read -r -a trim_values <<< "${trim//,/ }"
        (( ${#trim_values[@]} == 1 || ${#trim_values[@]} == ${#channels[@]} )) || fail 'TRIM must be scalar or one value per ADC source'
        if $bias_dac; then bias_options+=(--set-as-dac); fi
    fi

    # Group only the ADC lanes for analog configuration. CFD partner lanes
    # share the capture but are never passed to OFFSET or pedestal tuning.
    afe_channels() {
        afe_adc=(); trim_map=()
        for i in "${!channels[@]}"; do
            ch=${channels[i]}
            if (( ch/8 == $1 )); then
                afe_adc+=("$ch")
                trim_map+=("$ch:${trim_values[i]:-${trim_values[0]}}")
            fi
        done
    }
    bias_client() {
        local action=$1 afe=$2
        shift 2
        client protobuf_vgain_bias "$action" --afe "$afe" \
            --state-file "$output/.bias_trim_state_afe${afe}.json" "${bias_options[@]}" "$@"
    }
    if $frontend_options; then
        for afe in 0 1 2; do
            if [[ -n "${used_afes[$afe]:-}" ]]; then
                afe_channels "$afe"
                bias_client validate "$afe" --bias "$bias" --bias-control "$bias_control" --trim-map "${trim_map[@]}"
            fi
        done
    fi

    printf '%s ADC=%s CFD=%s N=%s L=%s source=%s chunk=%s, %s threshold points\n' \
        "$profile" "$channel_csv" "$digital_csv" "$n" "$length" "$trigger" "$chunk" "${#thresholds[@]}"
    if $frontend_options; then
        printf 'Fixed frontend bias=%s (DAC=%s), VGAIN=%s, TRIM=%s, bias-control=%s\n' "$bias" "$bias_dac" "$vgain" "$trim" "$bias_control"
    fi
    if $dry_run; then
        for word in "${thresholds[@]}"; do printf '%d -> xcorr_0x%07X\n' "$word" "$word"; done
        exit 0
    fi
    [[ ! -e "$output" && ! -L "$output" ]] || fail "Output already exists: $output"
    if $frontend_options && ! $yes; then
        read -r -p 'Apply frontend settings and restore defaults after the scan? [y/N] ' confirmation
        [[ "$confirmation" == [yY] ]] || fail 'Scan cancelled'
    fi

    read_registers() {
        local -n destination=$1
        shift
        local result
        result=$(regs --values "$@") || return 1
        read -r -a destination <<< "$result"
        (( ${#destination[@]} == $# )) || return 1
        local value
        for value in "${destination[@]}"; do [[ "$value" =~ ^[0-9]{1,10}$ ]] || return 1; done
    }
    read_registers initial "${names[@]}"
    for ch in "${channels[@]}"; do
        (( initial[0] & (1<<ch) )) || fail "Selftrigger is disabled for source $ch. Configure the frontend first."
    done
    original=("${initial[@]:${#controls[@]}}")
    previous=("${original[@]}")
    original_source=''
    if [[ "$backend" == spybuffer ]]; then original_source=$(regs --spy-source); fi
    mkdir -p -- "$(dirname -- "$output")"
    mkdir -- "$output"
    "$python_bin" - "$output" "$profile" "$build" "$route" "$channel_csv" "$n" "$length" "$trigger" \
        "$pretrigger" "$force" "$settle_ms" "$original_source" "$chunk" "$bias" "$bias_dac" "$bias_control" \
        "$vgain" "$trim" "$offset" "$pedestal" "${initial[*]}" "${thresholds[*]}" <<'PY'
import json
from pathlib import Path
import sys

(folder, profile, build, route, channels, n, length, trigger, pretrigger, force,
 settle, source, chunk, bias, bias_dac, bias_control, vgain, trim, offset,
 pedestal, initial, thresholds) = sys.argv[1:]
adc = [int(ch) for ch in channels.split(",")]
names = ["triggerEnableLow", "selfTriggerCompensatorEnableLow", "selfTriggerInvertEnableLow"]
names += [f"selfTriggerThreshold_{ch}" for ch in adc]
metadata = dict(profile=profile, build_id=build, route=route, pairs={ch: ch + 4 for ch in adc},
                sample_period_ns=16, waveforms=int(n), waveform_length=int(length),
                trigger_source=trigger, pretrigger=int(pretrigger) if profile == "dma-st" else None,
                force_acq=force == "true", settle_ms=int(settle), chunk=int(chunk),
                original_spy_source=source or None,
                original_registers=dict(zip(names, map(int, initial.split()))),
                thresholds=[int(t) for t in thresholds.split()])
if bias:
    metadata["frontend"] = dict(bias=bias, bias_is_dac=bias_dac == "true",
                                bias_control=bias_control, vgain=int(vgain), trim=trim,
                                offset=int(offset) if offset else None,
                                pedestal=None if offset else int(pedestal))
(Path(folder) / "scan_metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
PY

    touched_afes=()
    attempted=()
    spy_touched=false
    tune_pedestal() {
        local target=$1
        shift
        client protobuf_configure_pedestal_level "${pedestal_args[@]}" -channel "${afe_adc[@]}" \
            --use-current-offset -target_pedestal "$target" -method regula_falsi --auto -L "$length" "$@"
    }
    restore_thresholds() {
        (( ${#attempted[@]} )) || return 0
        local -a current restore=()
        local i
        read_registers current "${threshold_regs[@]}" || return 1
        [[ "${current[*]}" != "${original[*]}" ]] || return 0
        if [[ "${current[*]}" != "${attempted[*]}" && "${current[*]}" != "${previous[*]}" ]]; then
            echo 'Thresholds changed externally or a write only partially committed.' >&2
            return 1
        fi
        for i in "${!threshold_regs[@]}"; do
            restore+=(--require "${threshold_regs[i]}" "${current[i]}" --set "${threshold_regs[i]}" "${original[i]}")
        done
        regs "${restore[@]}" "${threshold_regs[@]}"
    }
    cleanup() {
        local status=$? failed=0 afe
        trap - EXIT
        trap '' INT TERM HUP
        if [[ -n "$active_child" ]]; then
            kill -TERM "$active_child" 2>/dev/null || true
            wait "$active_child" 2>/dev/null || true
        fi
        if (( ${#touched_afes[@]} )); then
            # First make every affected AFE safe before tuning any pedestal.
            local -a powered_down=()
            for afe in "${touched_afes[@]}"; do
                if bias_client shutdown "$afe" >> "$output/frontend_restore.log" 2>&1; then
                    powered_down+=("$afe")
                else
                    echo "ERROR: AFE $afe bias/TRIM shutdown unconfirmed" >&2
                    failed=1
                fi
            done
            for afe in "${powered_down[@]}"; do
                afe_channels "$afe"
                {
                    client protobuf_configure_vgain -afe "$afe" -vgain_value 1700 || failed=1
                    spy_touched=true
                    tune_pedestal 8192 || failed=1
                    client protobuf_read_configuration -afe "$afe" -channel "${afe_adc[@]}" \
                        --offset --trim --bias --vgain --bias-control --compact || failed=1
                } >> "$output/frontend_restore.log" 2>&1
            done
        fi
        if restore_thresholds >> "$output/register_restore.log" 2>&1; then
            echo 'Original thresholds verified.'
        else
            echo 'ERROR: Threshold restoration unconfirmed. See scan_metadata.json and register_restore.log.' >&2
            failed=1
        fi
        if [[ -n "$original_source" ]] && $spy_touched; then
            regs --spy-source "$original_source" >> "$output/register_restore.log" 2>&1 || failed=1
        fi
        if (( failed )); then
            echo "ERROR: Restoration incomplete. See logs in $output." >&2
            (( status )) || status=1
        fi
        exit "$status"
    }
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    trap 'exit 129' HUP

    if $frontend_options; then
        log="$output/frontend_config.log"
        for afe in 0 1 2; do
            [[ -n "${used_afes[$afe]:-}" ]] || continue
            afe_channels "$afe"
            touched_afes+=("$afe")
            printf 'Configuring AFE %s ADC channels %s. Log: %s\n' "$afe" "${afe_adc[*]}" "$log"
            bias_client apply "$afe" --bias "$bias" --bias-control "$bias_control" \
                --trim-map "${trim_map[@]}" >> "$log" 2>&1
            client protobuf_configure_vgain -afe "$afe" -vgain_value "$vgain" >> "$log" 2>&1
            if [[ -n "$offset" ]]; then
                for ch in "${afe_adc[@]}"; do
                    client protobuf_configure_offset --channel "$ch" --offset-value "$offset" >> "$log" 2>&1
                done
            else
                tuning=()
                if [[ -n "$plateau_margin" ]]; then tuning+=(--plateau-margin "$plateau_margin"); fi
                if [[ -n "$plateau_diff" ]]; then tuning+=(--plateau-diff "$plateau_diff"); fi
                spy_touched=true
                tune_pedestal "$pedestal" "${tuning[@]}" >> "$log" 2>&1
            fi
            client protobuf_read_configuration -afe "$afe" -channel "${afe_adc[@]}" \
                --offset --trim --bias --vgain --bias-control --compact >> "$log" 2>&1
        done
    fi

    printf -v delay '%d.%03d' "$((settle_ms/1000))" "$((settle_ms%1000))"
    for index in "${!thresholds[@]}"; do
        word=${thresholds[index]}
        printf -v point 'xcorr_0x%07X' "$word"
        folder="$output/$point"
        partial="$folder.partial"
        printf '[%s/%s] %s (%s)\n' "$((index+1))" "${#thresholds[@]}" "$point" "$word"
        compare=(); updates=(); verify=()
        for i in "${!controls[@]}"; do compare+=(--require "${controls[i]}" "${initial[i]}"); done
        attempted=()
        for i in "${!threshold_regs[@]}"; do
            reg=${threshold_regs[i]}
            updates+=(--require "$reg" "${previous[i]}" --set "$reg" "$word")
            verify+=(--require "$reg" "$word")
            attempted+=("$word")
        done
        regs "${compare[@]}" "${updates[@]}" "${names[@]}" >> "$output/threshold_writes.log"
        previous=("${attempted[@]}")
        sleep "$delay"
        mkdir -- "$partial"
        spy_touched=true
        run_child "$python_bin" "$client_dir/protobuf_acquire_list_channels.py" \
            -ip "$ip" -port "$port" --route "$route" --timeout_ms "$timeout_ms" \
            "${dma_args[@]}" -foldername "$partial" -channel_list "${lanes[@]}" \
            -N "$n" -L "$length" -chunk "$chunk" -debug -compression_format 7z -trigger_source "$trigger"
        regs --values "${compare[@]}" "${verify[@]}" "${names[@]}" > /dev/null
        "$python_bin" - "$partial" "$n" "$length" "$lane_csv" "$digital_csv" <<'PY'
from pathlib import Path
import sys
import numpy as np

folder, n, length, lanes, digital = sys.argv[1:]
digital = set(digital.split(","))
for ch in lanes.split(","):
    path = Path(folder) / f"channel_{ch}.dat"
    if path.stat().st_size != 2 * int(n) * int(length):
        sys.exit(f"Incomplete waveform file: {path}")
    if ch in digital:
        with path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                samples = np.frombuffer(block, dtype="<u2")
                if not np.all((samples == 0) | (samples == 16383)):
                    sys.exit(f"Non-digital samples in {path}. Check profile and channel mapping.")
PY
        printf 'waveform_length = %s\nwaveforms = %s\nxcorr_threshold = %s\nxcorr_threshold_hex = 0x%07X\nchannels = %s\n' \
            "$length" "$n" "$word" "$word" "$lane_csv" > "$partial/config.txt"
        mv -T -- "$partial" "$folder"
    done
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    xcorr_main "$@"
else
    (xcorr_main "$@")
    return $?
fi
