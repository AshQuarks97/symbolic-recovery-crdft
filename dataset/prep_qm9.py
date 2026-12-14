#!/usr/bin/env python3
"""Write the deduplicated QM9 SMILES list, once, on a machine with network.

The compute nodes have no internet, so this runs on a login node or in Colab and
the resulting CSV is copied across. It also pre-caches the AIMNet2-NSE weights
into ~/.cache/aimnet, for the same reason.

    python prep_qm9.py --out qm9_smiles.csv            # SMILES list
    python prep_qm9.py --out qm9_smiles.csv --weights  # and the model weights
"""
import argparse, os, sys

ap = argparse.ArgumentParser()
ap.add_argument("--out", default="qm9_smiles.csv")
ap.add_argument("--weights", action="store_true",
                help="also download the AIMNet2-NSE weights into the cache")
a = ap.parse_args()

from datasets import load_dataset
import pandas as pd

qm9 = load_dataset("yairschiff/qm9", split="train").to_pandas()
raw = len(qm9)
df = (qm9[["canonical_smiles", "num_atoms"]]
      .drop_duplicates(subset="canonical_smiles")
      .reset_index(drop=True))
df.insert(0, "qm9_id", [f"qm9_{i:06d}" for i in range(len(df))])
df.to_csv(a.out, index=False)

print(f"QM9 as distributed         {raw:,d}")
print(f"duplicate canonical SMILES {raw - len(df):,d}")
print(f"written to {a.out}        {len(df):,d}")

if a.weights:
    from aimnet.calculators import AIMNet2Calculator
    AIMNet2Calculator("aimnet2-nse")
    cache = os.path.expanduser("~/.cache/aimnet")
    print(f"\nweights cached in {cache}:")
    for f in sorted(os.listdir(cache)):
        print(f"  {f}  {os.path.getsize(os.path.join(cache,f))/1e6:.1f} MB")
    print("copy this folder to the same path on the compute nodes if they "
          "do not share a home filesystem")
