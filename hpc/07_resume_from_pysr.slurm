#!/usr/bin/env bash
#SBATCH --job-name=crdft-resume
#SBATCH --output=crdft-resume-%j.out
#SBATCH --error=crdft-resume-%j.err
#SBATCH --time=10:00:00
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=16G
#SBATCH --partition=dell
#SBATCH --nodelist=node26        # the node the KAN stage ran on: keep it
#
# Resumes after a completed KAN stage. Runs PySR, SINDy, the figures and the
# extracted numbers, reusing KAN_from_CRDFT_executed.ipynb rather than refitting.
#
# The same node as the KAN run, on purpose: the cost column in the paper is a
# calibrated comparison only if every method ran on the same hardware with the
# same thread count.
set -euo pipefail

PY="$HOME/.conda/envs/kan-env/bin/python"            # overridden below if ENVDIR is set
ENVDIR="${ENVDIR:-$HOME/kan-env}"
PYSR_ENV="${PYSR_ENV:-$HOME/base-env}"
SINDY_ENV="${SINDY_ENV:-$HOME/base-env}"

export SHELL=/bin/bash
export PYTHONNOUSERSITE=1
unset PYTHONPATH || true
export MPLBACKEND=Agg
export SKIP_PIP=1
export KAN_THREADS=1 JULIA_NUM_THREADS=1 JULIA_NUM_GC_THREADS=1
export OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export JULIA_DEPOT_PATH="${JULIA_DEPOT_PATH:-$HOME/.julia}"
export PYTHON_JULIAPKG_PROJECT="${PYTHON_JULIAPKG_PROJECT:-$HOME/julia_env}"
export PYTHON_JULIAPKG_OFFLINE=yes

cd "${SLURM_SUBMIT_DIR:-$PWD}"

[ -f reactivity_dataset.csv ] || { echo "ERROR: reactivity_dataset.csv missing" >&2; exit 1; }
[ -s KAN_from_CRDFT_executed.ipynb ] || {
    echo "ERROR: KAN_from_CRDFT_executed.ipynb missing or empty." >&2
    echo "       There is nothing to resume from; run hpc/06_run_everything.slurm." >&2
    exit 1; }
: "${EXPECTED_N:?set EXPECTED_N to the molecule count assemble.sh reported}"
export EXPECTED_N

# Stale result files from an earlier release are the reason this script exists.
# PySR_from_CRDFT regenerates results/kan_results.json from the executed KAN
# notebook, but ONLY when the file is absent: a leftover from another data set
# is read and the notebook stops, correctly, on the molecule count. Remove the
# three JSONs that the three stages write, and keep what this run produced.
for f in results/kan_results.json results/pysr_results.json results/sindy_results.json; do
    if [ -f "$f" ]; then
        n=$("$ENVDIR/bin/python" -c "import json,sys;print(json.load(open('$f')).get('n_molecules','?'))" 2>/dev/null || echo "?")
        echo "removing stale $f (n_molecules=$n)"
        rm -f "$f"
    fi
done

echo "node     : $(hostname)"
echo "data set : EXPECTED_N=$EXPECTED_N, sha256 $(sha256sum reactivity_dataset.csv | cut -d' ' -f1)"
echo "KAN      : reusing $(ls -l KAN_from_CRDFT_executed.ipynb | awk '{print $5" bytes, "$6" "$7" "$8}')"
echo

run_nb () {
    local env="$1" nb="$2" out="$3" start
    echo; echo "=== $nb ==="
    start=$(date +%s)
    "$env/bin/jupyter" nbconvert --to notebook --execute "$nb" --output "$out" \
        --ExecutePreprocessor.timeout=-1 --ExecutePreprocessor.kernel_name=python3
    echo "=== $out in $(( $(date +%s) - start )) s ==="
}

run_nb "$PYSR_ENV"  PySR_from_CRDFT.ipynb   PySR_from_CRDFT_executed.ipynb
run_nb "$SINDY_ENV" SINDy_from_CRDFT.ipynb  SINDy_from_CRDFT_executed.ipynb

echo; echo "=== figures and extracted numbers ==="
"$ENVDIR/bin/python" regenerate_figures.py
"$ENVDIR/bin/python" extract_kan_results.py

echo; echo "=== produced ==="
ls -la *_executed.ipynb results/ 2>/dev/null || true
