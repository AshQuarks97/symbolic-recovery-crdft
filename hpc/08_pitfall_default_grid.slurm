#!/usr/bin/env bash
#SBATCH --job-name=crdft-pitfall
#SBATCH --output=crdft-pitfall-%j.out
#SBATCH --error=crdft-pitfall-%j.err
#SBATCH --time=06:00:00
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=16G
#SBATCH --partition=dell
#SBATCH --nodelist=node26        # the node of the headline run
#
# Reproduces the configuration pitfall of Section 4.3 and Table 4 with
# KAN_DEFAULT_GRID=1, which leaves pykan's spline grid at its default [-1,1].
#
# It runs in a subdirectory of its own, because the notebook overwrites
# results/figure_inputs.pkl and results/kan_paper_numbers.json, and those hold
# the headline run. Nothing outside pitfall_run/ is touched.
set -euo pipefail

ENVDIR="${ENVDIR:-$HOME/kan-env}"
RUNDIR="${RUNDIR:-pitfall_run}"

export SHELL=/bin/bash
export PYTHONNOUSERSITE=1
unset PYTHONPATH || true
export MPLBACKEND=Agg
export SKIP_PIP=1
export KAN_THREADS=1
export OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1

# The switch under test.
export KAN_DEFAULT_GRID=1

cd "${SLURM_SUBMIT_DIR:-$PWD}"
: "${EXPECTED_N:?set EXPECTED_N to the molecule count of reactivity_dataset.csv}"
export EXPECTED_N
[ -f reactivity_dataset.csv ] || { echo "ERROR: reactivity_dataset.csv missing" >&2; exit 1; }

mkdir -p "$RUNDIR/results" "$RUNDIR/figures"
cp -f KAN_from_CRDFT.ipynb figures_rsc.py rsc_style.py "$RUNDIR/"
ln -sf "$PWD/reactivity_dataset.csv" "$RUNDIR/reactivity_dataset.csv"

echo "node        : $(hostname)"
echo "KAN_DEFAULT_GRID = $KAN_DEFAULT_GRID   (1 = pykan's default [-1,1] grid)"
echo "EXPECTED_N  : $EXPECTED_N"
echo "sha256      : $(sha256sum reactivity_dataset.csv | cut -d' ' -f1)"
echo "running in  : $RUNDIR  (the headline results/ and figures/ are untouched)"
echo

cd "$RUNDIR"
start=$(date +%s)
"$ENVDIR/bin/jupyter" nbconvert --to notebook --execute KAN_from_CRDFT.ipynb \
    --output KAN_defaultgrid_executed.ipynb \
    --ExecutePreprocessor.timeout=-1 --ExecutePreprocessor.kernel_name=python3
echo "=== KAN_defaultgrid_executed.ipynb in $(( $(date +%s) - start )) s ==="

echo
echo "The numbers for Table 4 and Section 4.3 are the network's own edge slopes"
echo "under this switch. Pull them with:"
echo
cat <<'NOTE'
  python - <<'PY'
import json
nb = json.load(open("pitfall_run/KAN_defaultgrid_executed.ipynb"))
for i, c in enumerate(nb["cells"]):
    t = "".join("".join(o.get("text", "")) for o in (c.get("outputs") or [])
                if o.get("output_type") == "stream")
    if any(w in t for w in ("unrounded", "outside", "DEFAULT_GRID", "recovers")):
        print("=" * 70, f"\ncell {i}")
        print("\n".join(l for l in t.split("\n") if "it/s" not in l and l.strip()))
PY
NOTE
