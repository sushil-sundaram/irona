#!/usr/bin/env bash
# Build the PCBWorld real-board set (D3) with PCBWorld's own scripts, inside the irona-bench image.
#
#   tools/bench/prepare.sh WORKDIR
#
# WORKDIR gets the PCBWorld and PCBench clones and the converted boards (about 4 GB). The boards end up in
# WORKDIR/data/pcbench/exacad_sorted, the folder `irona bench run` takes. PCBWorld-Engine is GPL-3.0: it is cloned
# and run here, never copied into Irona.
set -euo pipefail
mkdir -p "${1:?usage: prepare.sh WORKDIR}"
work=$(cd "$1" && pwd)
here=$(cd "$(dirname "$0")" && pwd)

[ -d "$work/PCBWorld" ] || git clone --depth 1 https://github.com/LGAI-Research/PCBWorld.git "$work/PCBWorld"
git -C "$work/PCBWorld" submodule update --init --depth 1 engine
mkdir -p "$work/data"
[ -d "$work/data/PCBench" ] || git clone --depth 1 https://github.com/PCBench/PCBench.git "$work/data/PCBench"

docker build -t irona-bench "$here"
docker run --rm --user root -v "$work:/w" -w /w/PCBWorld \
  -e PCBWORLD_DATA_ROOT=/w/data -e KICAD_CLI=/usr/bin/kicad-cli -e PCBNEW_PYTHON=/usr/bin/python3 \
  -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/w/PCBWorld:/w/PCBWorld/tools/datagen/pcbench_prep \
  irona-bench sh -c 'ln -sf /usr/bin/python3 /usr/local/bin/python && bash tools/quickstart/prepare_pcbench.sh --workers "$(nproc)"'
