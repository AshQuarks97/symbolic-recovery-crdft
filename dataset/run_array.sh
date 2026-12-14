#!/bin/bash
# =====================================================================
# Regenerate the CRDFT reactivity data set with the protocol of Section 3.1:
# ETKDGv3 (seeded) -> MMFF94 -> AIMNet2-NSE relaxation of the neutral ->
# three single points on that geometry.
#
#   sbatch run_array.sh
#
# Resumable: a task that dies leaves finished shards on disk, and re-running
# the same sbatch skips them. Shards are written to a .part file and renamed,
# so a kill mid-write cannot leave a half shard that a later run would trust.
# =====================================================================
#SBATCH --job-name=crdft_gen
#SBATCH --array=0-99%50              # 100 tasks, at most 50 running at once
#SBATCH --cpus-per-task=1            # single-threaded on purpose, see below
#SBATCH --time=24:00:00
#SBATCH --output=logs/gen_%A_%a.out
#SBATCH --error=logs/gen_%A_%a.err
#SBATCH --partition=amd,dell         # both share $HOME; intel does not
# Not gpu_k40m: the K40m is Kepler (sm_35) and PyTorch 2.x does not
# support it, nor does the warp-lang that aimnet pulls in. CPU is the
# right answer here anyway, since the work splits perfectly by shard.
PY="$HOME/.conda/envs/crdft_gen/bin/python"   # the generation env, by absolute path

set -euo pipefail
# Must equal the --array WIDTH (0-99 -> 100). The %50 above only limits how
# many run at once; all 100 indices still run, so NTASKS stays 100.
NTASKS=100
QM9=qm9_smiles.csv                   # from prep_qm9.py
OUT=shards

mkdir -p logs "$OUT"

# No conda activate: `conda` is a shell function from .bashrc, which a batch
# job never sources, so it is simply not there. Calling the env's interpreter
# by absolute path needs no activation and cannot fail that way.

# One thread per task. Oversubscription is the usual way a job array of
# torch processes ends up slower than a serial run, and single-threaded
# reduction also keeps the energies reproducible run to run.
# Belt and braces: the env is Python 3.12 and ~/.local only holds 3.11
# packages, so nothing can shadow it, but a future 3.11 env would break again.
export PYTHONNOUSERSITE=1
export OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export TORCH_NUM_THREADS=1
export HF_HUB_OFFLINE=1              # nothing should reach the network here

echo "task ${SLURM_ARRAY_TASK_ID} of ${NTASKS} on $(hostname) at $(date)"
"$PY" -u build_reactivity_dataset.py run \
    --qm9 "$QM9" --qm9-col canonical_smiles \
    --out "$OUT" \
    --engine aimnet2nse --model aimnet2-nse \
    --seed 42 --mmff 94 --fmax 0.01 --maxsteps 500 \
    --task "${SLURM_ARRAY_TASK_ID}" --of "${NTASKS}"
echo "task ${SLURM_ARRAY_TASK_ID} finished at $(date)"
