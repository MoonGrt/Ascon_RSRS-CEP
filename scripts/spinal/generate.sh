#!/usr/bin/env bash
# Regenerate the full, pre-extraction RSRS_CEP SoC from this standalone bundle.
set -euo pipefail

bundle_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
export ASCON_BUNDLE_BUILD_ROOT=${ASCON_BUNDLE_BUILD_ROOT:-"$bundle_root/build"}
if [[ $# -lt 1 || ( "$1" != fpga && "$1" != asic ) ]]; then
  printf 'Usage: %s <fpga|asic> [output-dir] [firmware-prefix]\n' "$0" >&2
  exit 2
fi
platform=$1
target_root="$bundle_root"
generated_dir=${2:-"$ASCON_BUNDLE_BUILD_ROOT/$platform/generated"}
firmware_prefix=${3:-"$bundle_root/prebuild/firmware/ascon"}
if [[ -n "${JAVA_HOME:-}" ]]; then
  export PATH="$JAVA_HOME/bin:$PATH"
fi

for lane in 0 1 2 3; do
  if [[ ! -f "${firmware_prefix}${lane}.mem" ]]; then
    printf 'Missing firmware lane: %s\n' "${firmware_prefix}${lane}.mem" >&2
    exit 2
  fi
done

if [[ ! -f "$target_root/rtl/spinal/AsconSoc.scala" ||
      ! -f "$target_root/rtl/spinal/AsconTight.scala" ||
      ! -f "$target_root/rtl/verilog/ascon/ascon_rsrs_cep.sv" ||
      ! -f "$target_root/rtl/verilog/ascon/component.sv" ||
      ! -f "$target_root/rtl/verilog/lbus.sv" ]]; then
  printf 'The standalone RTL dependencies are incomplete.\n' >&2
  exit 2
fi

export ASCON_PLATFORM="$platform" LEVEL_HIDING_ROOT="$target_root"
export DESIGN=tight RISCV_ISA=rv32im ASCON_VARIANT=rsrs_cep
export TCM_BYTES=16384
export SASEBO_WORD_IO=1 SASEBO_TCM_IO=0 SASEBO_CLOCK_HZ=24000000
export ASCON_NOISE=0 ASCON_MMIO_STUDY=0
export ASCON_RANDOM_SEED=6a09e667f3bcc909bb67ae8584caa73b
export VEX_DSE_NO_WB=0 VEX_DSE_NO_WBB=1 VEX_DSE_DBUS_PIPE=half
export VEX_DSE_IBUS_PENDING=2 VEX_DSE_PREDICTION=STATIC VEX_DSE_SHIFTER=late
export VEX_DSE_FULL_BYPASS=1 VEX_DSE_EARLY_DBUS=1 VEX_DSE_EARLY_BRANCH=1

mkdir -p "$generated_dir"
sbt_bin=${SBT_BIN:-sbt}
if ! command -v "$sbt_bin" >/dev/null 2>&1; then
  printf 'sbt not found; set SBT_BIN or install sbt 1.6.0.\n' >&2
  exit 2
fi

cd "$bundle_root/scripts/spinal"
set +e
"$sbt_bin" -batch \
  "runMain levelhiding.GenerateSoc \"$generated_dir\" \"$firmware_prefix\""
build_status=$?
set -e

# Keep sbt's project metadata with the other generated files.
cache_archive="$ASCON_BUNDLE_BUILD_ROOT/sbt-metadata/$(date +%Y%m%d-%H%M%S)-$$"
for local_cache in target project/target; do
  if [[ -d "$local_cache" && ! -L "$local_cache" ]]; then
    mkdir -p "$cache_archive"
    mv "$local_cache" "$cache_archive/${local_cache//\//-}"
  fi
done
exit "$build_status"
