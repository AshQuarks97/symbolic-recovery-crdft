#!/bin/bash
# Merge the shards, print the curation table, write the data set.
set -euo pipefail
PY="$HOME/.conda/envs/crdft_gen/bin/python"
# No conda activate: `conda` is a shell function from .bashrc, which a batch
# job never sources, so it is simply not there. Calling the env's interpreter
# by absolute path needs no activation and cannot fail that way.
export PYTHONNOUSERSITE=1

echo "shards on disk: $(ls shards/shard_*.csv 2>/dev/null | wc -l)"
"$PY" -u build_reactivity_dataset.py assemble \
    --out shards --write reactivity_dataset_v2.csv

"$PY" - <<'EOF'
import hashlib, pandas as pd
h = hashlib.sha256(open("reactivity_dataset_v2.csv","rb").read()).hexdigest()
d = pd.read_csv("reactivity_dataset_v2.csv")
print(f"\nrows        {len(d):,d}")
print(f"sha256      {h}")
print(f"IP   mean {d.IP.mean():.4f}  min {d.IP.min():.4f}  max {d.IP.max():.4f}")
print(f"eta  mean {d.eta.mean():.4f}  min {d.eta.min():.4f}")
print(f"A+   min  {(d.IP + 3*d.EA).abs().min():.3e}   <- the guard in Section 3.2")
print("\nPut the sha256 in Section 3.1 and the Data Availability Statement.")
EOF
