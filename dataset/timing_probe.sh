#!/bin/bash
# Measure the real cost before committing the array. Run this first:
#   sbatch timing_probe.sh      (or just bash timing_probe.sh on a login node
#                                if it has the GPU/CPU you will actually use)
#SBATCH --job-name=crdft_probe
#SBATCH --cpus-per-task=1
#SBATCH --time=01:00:00
#SBATCH --output=logs/probe_%j.out
#SBATCH --partition=amd,dell
PY="$HOME/.conda/envs/crdft_gen/bin/python"

set -euo pipefail
mkdir -p logs
# No conda activate: `conda` is a shell function from .bashrc, which a batch
# job never sources, so it is simply not there. Calling the env's interpreter
# by absolute path needs no activation and cannot fail that way.
# Belt and braces: the env is Python 3.12 and ~/.local only holds 3.11
# packages, so nothing can shadow it, but a future 3.11 env would break again.
export PYTHONNOUSERSITE=1
export OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1

# 500 molecules from the middle of QM9, where the molecules are the typical size.
"$PY" -u - <<'EOF'
import pandas as pd
df = pd.read_csv("qm9_smiles.csv")
mid = len(df) // 2
df.iloc[mid:mid + 500].to_csv("qm9_probe.csv", index=False)
print(f"probe: rows {mid}..{mid+500} of {len(df)}, "
      f"mean atoms {df.iloc[mid:mid+500]['num_atoms'].mean():.1f}")
EOF

# /usr/bin/time is not on every node; fall back to the shell's own timing.
TIMER=""
[ -x /usr/bin/time ] && TIMER="/usr/bin/time -v"
SECONDS=0
$TIMER "$PY" -u build_reactivity_dataset.py run \
    --qm9 qm9_probe.csv --qm9-col canonical_smiles --out probe_shards \
    --engine aimnet2nse --model aimnet2-nse --seed 42 2>&1 | tail -25
echo "wall time for the probe: ${SECONDS} s" 

"$PY" - <<'EOF'
import glob, pandas as pd
d = pd.concat([pd.read_csv(f) for f in glob.glob("probe_shards/shard_*.csv")])
t = d["CalculationTime"].dropna()
print(f"\n{len(d)} molecules, median {t.median():.2f} s, mean {t.mean():.2f} s")
total = t.mean() * 133798 / 3600
print(f"extrapolated to 133,798 molecules: {total:.0f} core-hours")
for n in (20, 40, 80, 160):
    print(f"  with {n:3d} array tasks: {total/n:5.1f} h wall")
EOF
