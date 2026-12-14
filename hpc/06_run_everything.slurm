#!/usr/bin/env bash
#SBATCH --job-name=crdft-all
#SBATCH --output=crdft-all-%j.out
#SBATCH --error=crdft-all-%j.err
#SBATCH --time=12:00:00
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1        # one thread for all three methods: see below
#SBATCH --mem=16G
#SBATCH --partition=dell      # <-- SET THIS. amd and dell also mount $HOME; intel does not.
# #SBATCH --nodelist=nodeNN      # <-- pin one node and record which: the paper reports it
#
# Runs the whole study in one allocation, in the only order that works: KAN
# first, then PySR, which reads the executed KAN notebook, then SINDy, which
# reads results/pysr_results.json. Then the figures and the extracted numbers.
#
# ONE THREAD, ALL THREE. The paper reports the cost column as a calibrated
# comparison, which it is only if every method had the same thread count.
# hpc/02_run_kan.slurm used to request 8 CPUs and set KAN_THREADS from
# SLURM_CPUS_PER_TASK, which left the KAN run multi-threaded while the two
# baselines ran on one thread. Single-threaded also fixes the reduction order,
# which is what makes each method deterministic given its seeds.
set -euo pipefail

ENVDIR="${ENVDIR:-${VENV:-$HOME/kan-env}}"
PYSR_ENV="${PYSR_ENV:-$HOME/pysr-env}"
SINDY_ENV="${SINDY_ENV:-$HOME/sindy-env}"

export SHELL=/bin/bash          # IPython's `!` escape; zsh is often absent on a node
export PYTHONNOUSERSITE=1       # ~/.local can shadow a pinned package
unset PYTHONPATH || true
export MPLBACKEND=Agg
export SKIP_PIP=1

export KAN_THREADS=1
export JULIA_NUM_THREADS=1
export OMP_NUM_THREADS=1
export MKL_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1
export NUMEXPR_NUM_THREADS=1
export JULIA_DEPOT_PATH="${JULIA_DEPOT_PATH:-$HOME/.julia}"
export PYTHON_JULIAPKG_PROJECT="${PYTHON_JULIAPKG_PROJECT:-$HOME/julia_env}"
export PYTHON_JULIAPKG_OFFLINE=yes

cd "${SLURM_SUBMIT_DIR:-$PWD}"

# --- guards, because each of these costs hours to discover late -------------
[ -f reactivity_dataset.csv ] || {
    echo "ERROR: reactivity_dataset.csv not in $PWD." >&2
    echo "       Build it with dataset/, then copy it here under this name." >&2
    exit 1; }

if [ -z "${EXPECTED_N:-}" ]; then
    echo "ERROR: EXPECTED_N is not set." >&2
    echo "       The three notebooks stop unless the molecule count matches it, and" >&2
    echo "       a regenerated data set does not have the published count. Set it to" >&2
    echo "       the number assemble.sh reported:" >&2
    echo "         sbatch --export=ALL,EXPECTED_N=<n> hpc/06_run_everything.slurm" >&2
    exit 1
fi
export EXPECTED_N

echo "data set : $(wc -l < reactivity_dataset.csv) lines, EXPECTED_N=$EXPECTED_N"
echo "sha256   : $(sha256sum reactivity_dataset.csv | cut -d' ' -f1)"
echo "node     : $(hostname)"
echo

echo "=== node check ==="
"$ENVDIR/bin/python" hpc/01_node_check.py

run_nb () {                     # run_nb <envdir> <notebook> <output>
    local env="$1" nb="$2" out="$3" start
    echo; echo "=== $nb ==="
    start=$(date +%s)
    "$env/bin/jupyter" nbconvert \
        --to notebook --execute "$nb" \
        --output "$out" \
        --ExecutePreprocessor.timeout=-1 \
        --ExecutePreprocessor.kernel_name=python3
    echo "=== $out in $(( $(date +%s) - start )) s ==="
}

run_nb "$ENVDIR"    KAN_from_CRDFT.ipynb    KAN_from_CRDFT_executed.ipynb
run_nb "$PYSR_ENV"  PySR_from_CRDFT.ipynb   PySR_from_CRDFT_executed.ipynb
run_nb "$SINDY_ENV" SINDy_from_CRDFT.ipynb  SINDy_from_CRDFT_executed.ipynb

echo; echo "=== figures and extracted numbers ==="
"$ENVDIR/bin/python" regenerate_figures.py
"$ENVDIR/bin/python" extract_kan_results.py

echo; echo "=== what to keep ==="
ls -la *_executed.ipynb results/ figures/ figures/panels/ 2>/dev/null || true
cat <<'NOTE'

Check, in this order:
  * the SINDy output does NOT say "PySR results not found";
  * results/ablation_table.tex exists;
  * results/standardization_table.tex exists: it is
    written only when the comparison cell runs, which needs TRAIN_ONLY_STATS
    to be unset or 0 so the published convention is the baseline;
  * the node name and thread count above go into Section 3.5 of the paper.
NOTE
