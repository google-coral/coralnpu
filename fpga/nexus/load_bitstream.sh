#!/usr/bin/env bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

set -eu -o pipefail

usage() {
    echo "Usage:"
    echo "  load_bitstream.sh [--bitstream fpga/bitstreams/chip_nexus.bin] [--host nexus17] [--mcu_uart /dev/ttyUSB5] [--usb-serial Nexus-FTDI-17]"
    echo "  load_bitstream.sh --no-ftdi --host nexus09 [--bitstream fpga/bitstreams/chip_nexus.bin]"
    echo ""
    echo "Options:"
    echo "  -b, --bitstream    Path to bitstream file to load (default: fpga/bitstreams/chip_nexus.bin)"
    echo "  --host             Hostname or IP of Nexus SOM (default: nexus\${NEXUS_ID})"
    echo "  --mcu_uart         Path to device for Nexus MCU UART (default: /dev/Nexus-FTDI-\${NEXUS_ID}-MCU-UART)"
    echo "  --usb-serial       FTDI serial for deterministic DDR_STATUS polling (default: Nexus-FTDI-\${NEXUS_ID})"
    echo "  --no-ftdi,         Opt-in SOM-only prototype mode (skips tio/MCU UART, runs zturn --no-mcud,"
    echo "  --no-mcud          and polls DDR_STATUS via /usr/bin/wide_spi_loader on the SOM)"
    echo "  --ddr-timeout SEC  Seconds to wait for DDR4 calib + 16 GiB ECC scrub (default: 15)"
    echo "  -h, --help         Display this help message and exit"
    echo ""
    exit 1
}

NO_FTDI=0
DDR_TIMEOUT=15

while [[ "$#" -gt 0 ]]; do
    case "${1}" in
        -b|--bitstream)
            BITSTREAM_PATH="${2}"; shift 2 ;;
        --host)
            NEXUS_HOST="${2}"; shift 2 ;;
        --mcu_uart)
            MCU_UART="${2}"; shift 2 ;;
        --usb-serial)
            USB_SERIAL="${2}"; shift 2 ;;
        --no-ftdi|--no-mcud)
            NO_FTDI=1; shift ;;
        --ddr-timeout)
            DDR_TIMEOUT="${2}"; shift 2 ;;
        -h|--help)
            usage ;;
        *)
            echo "Unknown option: ${1}"; usage ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(
    if cd "${SCRIPT_DIR}/../.." 2>/dev/null; then
        pwd
    fi
)"

if [[ -z "${BITSTREAM_PATH:-}" ]]; then
    if [[ -n "${PROJECT_ROOT}" ]]; then
        BITSTREAM_PATH="${PROJECT_ROOT}/fpga/bitstreams/chip_nexus.bin"
    else
        BITSTREAM_PATH="chip_nexus.bin"
    fi
    echo "[INFO] --bitstream not specified, defaulting to ${BITSTREAM_PATH}"
fi

if [[ ! -f "${BITSTREAM_PATH}" ]]; then
    echo "[ERROR] Bitstream file not found: ${BITSTREAM_PATH}" >&2
    exit 1
fi

if [[ -z "${NEXUS_HOST:-}" ]]; then
    if [[ -n "${NEXUS_ID:-}" ]]; then
        NEXUS_HOST="nexus${NEXUS_ID}"
    else
        echo "[ERROR] Specify hostname of Nexus SOM with --host, or set NEXUS_ID" >&2
        exit 1
    fi
fi

if [[ "${NO_FTDI}" -eq 0 ]]; then
    if [[ -z "${MCU_UART:-}" ]]; then
        if [[ -n "${NEXUS_ID:-}" ]]; then
            MCU_UART="/dev/Nexus-FTDI-${NEXUS_ID}-MCU-UART"
        else
            echo "[ERROR] Specify path to MCU UART with --mcu_uart, or set NEXUS_ID (or pass opt-in --no-ftdi on SOM-only boards)" >&2
            exit 1
        fi
    fi

    if [[ -z "${USB_SERIAL:-}" && -n "${NEXUS_ID:-}" ]]; then
        USB_SERIAL="Nexus-FTDI-${NEXUS_ID}"
    fi

    # Check that tio is installed, issue error otherwise
    if ! command -v tio > /dev/null; then
        echo "[ERROR] tio command not found. Install with: sudo apt-get install tio" >&2
        exit 1
    fi
fi

nexus_mcu_write() {
    # Send command to the Nexus MCU REPL
    echo "Clearing MCU UART input buffer..."
    echo -e '\r' | tio "${MCU_UART}" --script "expect('Unrecognized command: \r', 1000)" --mute
    echo "Sending nexus MCU the command: $*"
    echo -ne "$*\r" | tio "${MCU_UART}" --script "expect('> ', 1000)" --mute
    echo
}

POLL_DDR_STATE=""

poll_ddr_ready_word() {
    local raw_hex="$1"
    local val=$(( raw_hex ))
    local calib=$(( val & 1 ))
    local scrub_done=$(( (val >> 2) & 1 ))
    local scrub_err=$(( (val >> 3) & 1 ))
    if (( scrub_err != 0 )); then
        echo "[ERROR] DDR4 ECC scrubber error reported (DDR_STATUS=${raw_hex})!" >&2
        POLL_DDR_STATE="error"
        return 0
    fi
    if (( calib == 1 && scrub_done == 1 )); then
        local width_b=$(( (val >> 8) & 0xFF ))
        local addr_b=$(( (val >> 16) & 0xFF ))
        echo "[INFO] DDR4 ready (DDR_STATUS=${raw_hex}: calib=1, scrub_done=1, width=${width_b}B, addr_bits=${addr_b})."
        POLL_DDR_STATE="ready"
        return 0
    fi
    POLL_DDR_STATE="pending"
    return 0
}

wait_for_ddr_ready() {
    local deadline=$(( SECONDS + DDR_TIMEOUT ))
    local loader_bin=""

    if [[ "${NO_FTDI}" -eq 1 ]]; then
        echo "[INFO] Polling DDR_STATUS (0x40001010) via SOM wide_spi_loader..."
        while (( SECONDS < deadline )); do
            local out hex_val
            out="$(ssh "root@${NEXUS_HOST}" "/usr/bin/wide_spi_loader peek 0x40001010" 2>/dev/null || true)"
            hex_val="$(echo "${out}" | grep -oE '0x[0-9a-fA-F]+' | tail -n 1 || true)"
            if [[ -n "${hex_val}" ]]; then
                poll_ddr_ready_word "${hex_val}"
                if [[ "${POLL_DDR_STATE}" == "ready" ]]; then
                    return 0
                elif [[ "${POLL_DDR_STATE}" == "error" ]]; then
                    return 1
                fi
            fi
            sleep 0.25
        done
        echo "[WARN] Timed out waiting for DDR_STATUS via wide_spi_loader after ${DDR_TIMEOUT}s." >&2
        return 1
    fi

    # Default FTDI mode: deterministically poll DDR_STATUS if nexus_loader is available
    if [[ -n "${USB_SERIAL:-}" ]]; then
        for cand in \
            "${PROJECT_ROOT}/bazel-bin/sw/utils/nexus_loader/nexus_loader" \
            "${PROJECT_ROOT}/sw/utils/nexus_loader/nexus_loader"; do
            if [[ -x "${cand}" ]]; then
                loader_bin="${cand}"
                break
            fi
        done
    fi

    if [[ -z "${loader_bin}" ]]; then
        echo "[INFO] nexus_loader not built/configured for polling; waiting 3s for DDR4 calibration & 16 GiB ECC scrub..."
        sleep 3
        return 0
    fi

    echo "[INFO] Polling DDR_STATUS (0x40001010) via FTDI (${USB_SERIAL})..."
    while (( SECONDS < deadline )); do
        local out hex_val
        out="$("${loader_bin}" --serial "${USB_SERIAL}" --highmem --read_word_addr 0x40001010 2>/dev/null || true)"
        hex_val="$(echo "${out}" | awk '/^DATA_WORD:/ {print $2}' | tail -n 1 || true)"
        if [[ -n "${hex_val}" ]]; then
            # Legacy bitstreams without DDR_STATUS return 0x00000000; fall back cleanly after 3s
            if [[ "${hex_val}" != "0x00000000" ]]; then
                poll_ddr_ready_word "${hex_val}"
                if [[ "${POLL_DDR_STATE}" == "ready" ]]; then
                    return 0
                elif [[ "${POLL_DDR_STATE}" == "error" ]]; then
                    return 1
                fi
            fi
        fi
        sleep 0.25
    done
    echo "[WARN] DDR_STATUS did not report ready within ${DDR_TIMEOUT}s (continuing; older bitstreams may not expose 0x40001010)." >&2
    return 0
}

BITSTREAM="$(basename "${BITSTREAM_PATH}")"
LOCAL_SHA="$(sha256sum "${BITSTREAM_PATH}" | cut -f1 -d' ')"
# shellcheck disable=SC2029
REMOTE_SHA="$(ssh "root@${NEXUS_HOST}" "sha256sum '/data/${BITSTREAM}' 2>/dev/null | cut -f1 -d' '" || true)"

if [[ "${LOCAL_SHA}" != "${REMOTE_SHA}" ]]; then
    scp "${BITSTREAM_PATH}" "root@${NEXUS_HOST}:/data/"
fi

if [[ "${NO_FTDI}" -eq 1 ]]; then
    echo "[INFO] Opt-in SOM-only mode (--no-ftdi): programming FPGA via zturn --no-mcud..."
    # shellcheck disable=SC2029
    if ! ssh "root@${NEXUS_HOST}" "zturn --no-mcud -d '/data/${BITSTREAM}'"; then
        echo "zturn --no-mcud failed, exiting" >&2
        exit 1
    fi
else
    # Loading a bitstream with the camera powered on can wedge it
    nexus_mcu_write "camera_powerdown"

    # ssh to nexus and run zturn
    # shellcheck disable=SC2029
    if ! ssh "root@${NEXUS_HOST}" "zturn -d '/data/${BITSTREAM}'"; then
        echo "zturn failed, exiting" >&2
        exit 1
    fi

    # enable camera
    nexus_mcu_write "camera_powerup"
fi

wait_for_ddr_ready
