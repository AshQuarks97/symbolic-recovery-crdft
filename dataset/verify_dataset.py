#!/usr/bin/env python3
"""Check a regenerated reactivity data set before anything is run on it.

    python verify_dataset.py reactivity_dataset_v2.csv \
        [--shards shards] [--against reactivity_dataset.csv]

Every check prints PASS, FAIL or NOTE. FAIL means do not proceed.
"""
from __future__ import annotations
import argparse, glob, hashlib, json, os, sys
import numpy as np, pandas as pd

ap = argparse.ArgumentParser()
ap.add_argument("csv")
ap.add_argument("--shards", default="shards")
ap.add_argument("--against", default=None, help="the previous data set, to compare against")
ap.add_argument("--qm9", default="qm9_smiles.csv")
a = ap.parse_args()

fails = []
def check(ok, label, detail=""):
    tag = "PASS" if ok else "FAIL"
    if not ok:
        fails.append(label)
    print(f"  [{tag}] {label}" + (f"   {detail}" if detail else ""))
def note(label, detail=""):
    print(f"  [NOTE] {label}" + (f"   {detail}" if detail else ""))

df = pd.read_csv(a.csv)
sha = hashlib.sha256(open(a.csv, "rb").read()).hexdigest()

print("=" * 72)
print("1. IDENTITY AND SHAPE")
print("=" * 72)
print(f"  file    {a.csv}")
print(f"  sha256  {sha}")
print(f"  rows    {len(df):,d}")
NEEDED = ["SMILES","NumAtoms","EN","ENm1","ENp1","IP","EA","mu","chi","eta","S",
          "omega","Nmax","omega_plus","omega_minus","Domega","CalculationTime"]
missing = [c for c in NEEDED if c not in df.columns]
check(not missing, "all expected columns present", f"missing: {missing}" if missing else "")
check(df["SMILES"].nunique() == len(df), "no duplicate SMILES",
      f"{len(df)-df['SMILES'].nunique()} duplicates")
num = df[[c for c in NEEDED if c != "SMILES"]]
check(int((~np.isfinite(num)).sum().sum()) == 0, "no non-finite values",
      f"{int((~np.isfinite(num)).sum().sum())} cells")

print()
print("=" * 72)
print("2. DID THE RELAXATION ACTUALLY RUN?")
print("=" * 72)
ct = df["CalculationTime"].to_numpy()
med = float(np.median(ct))
print(f"  median CalculationTime  {med:.3f} s")
print(f"  total                   {ct.sum()/3600:.2f} core-hours")
check(med > 0.5, "cost per molecule is consistent with a geometry relaxation",
      f"median {med*1000:.0f} ms -- three single points alone cost about 50 ms, "
      "so a value in that range means no relaxation happened")

print()
print("=" * 72)
print("3. DO THE ALGEBRAIC IDENTITIES HOLD?")
print("=" * 72)
IP, EA = df["IP"].to_numpy(), df["EA"].to_numpy()
mu = -(IP + EA) / 2.0
eta = IP - EA
ident = {
    "mu = -(IP+EA)/2":            (df["mu"],          mu),
    "chi = -mu":                  (df["chi"],         -mu),
    "eta = IP-EA":                (df["eta"],         eta),
    "S = 1/eta":                  (df["S"],           1.0 / eta),
    "omega = mu^2/(2 eta)":       (df["omega"],       mu**2 / (2 * eta)),
    "Nmax = -mu/eta":             (df["Nmax"],        -mu / eta),
    "omega+ = (IP+3EA)^2/(16eta)":(df["omega_plus"],  (IP + 3*EA)**2 / (16*eta)),
    "omega- = (3IP+EA)^2/(16eta)":(df["omega_minus"], (3*IP + EA)**2 / (16*eta)),
    "Domega = omega+ + omega-":   (df["Domega"],
                                   (IP+3*EA)**2/(16*eta) + (3*IP+EA)**2/(16*eta)),
}
worst = 0.0
for label, (have, want) in ident.items():
    have = np.asarray(have, float)
    rel = np.abs(have - want) / np.maximum(np.abs(want), 1e-30)
    m = float(np.nanmax(rel)); worst = max(worst, m)
    check(m < 1e-10, label, f"max relative deviation {m:.2e}")
print(f"\n  largest deviation over all nine identities: {worst:.2e}")
print("  These are exact by construction. A failure here means the generator and")
print("  the descriptor definitions disagree, and nothing downstream is valid.")

print()
print("=" * 72)
print("4. PHYSICS")
print("=" * 72)
check(bool((df["eta"] > 0).all()), "eta > 0 for every molecule")
check(bool((df["IP"] > df["EA"]).all()), "IP > EA for every molecule")
check(bool((df["S"] > 0).all()), "S > 0 for every molecule")
for c, lo, hi in (("IP", 3.0, 25.0), ("EA", -10.0, 10.0), ("eta", 0.0, 30.0)):
    v = df[c]
    inside = bool(((v > lo) & (v < hi)).all())
    check(inside, f"{c} within [{lo}, {hi}] eV",
          f"range [{v.min():.3f}, {v.max():.3f}]")
Aplus = np.abs(IP + 3*EA)
print(f"\n  min |IP + 3EA| = {Aplus.min():.4e}   <- the log guard quoted in Section 3.2")
print(f"  min |3IP + EA| = {np.abs(3*IP + EA).min():.4e}")
note("put both into Section 3.2; the published values were for the old data set")

print()
print("=" * 72)
print("5. COMPLETENESS OF THE RUN")
print("=" * 72)
shards = sorted(glob.glob(os.path.join(a.shards, "shard_*.csv")))
if shards:
    idx = [int(os.path.basename(s).split("_")[1].split(".")[0]) for s in shards]
    starts = sorted(idx)
    gaps = [s for s in range(0, max(starts)+1, 500) if s not in set(starts)]
    check(len(shards) == 268, "268 shards on disk", f"found {len(shards)}")
    check(not gaps, "no gaps in the shard sequence",
          f"missing starts: {gaps[:10]}{'...' if len(gaps)>10 else ''}")
    tot = {}
    for j in sorted(glob.glob(os.path.join(a.shards, "shard_*.json"))):
        for k, v in json.load(open(j)).items():
            tot[k] = tot.get(k, 0) + v
    if tot:
        n_in = sum(tot.values())
        print(f"\n  attempted {n_in:,d}")
        for k, v in sorted(tot.items(), key=lambda kv: -kv[1]):
            if v: print(f"    {k:24s}{v:>8,d}  ({100*v/n_in:5.2f}%)")
        check(n_in == 133798, "every submitted molecule accounted for",
              f"{n_in:,d} of 133,798")
        kept = n_in - sum(v for k, v in tot.items() if k != "passes")
        check(kept == len(df), "retained count matches the CSV",
              f"{kept:,d} vs {len(df):,d}")
        ef = tot.get("embed_failed", 0)
        note("embedding failure rate", f"{ef:,d} of {n_in:,d} = {100*ef/n_in:.2f}%")
        note("for comparison", "the unseeded classification gave 1,769 (1.32%); "
             "the timing probe gave 2.80% on 500 typical molecules")
else:
    note("shard directory not found", f"skipped section 5 ({a.shards})")

prov = os.path.join(a.shards, "provenance.json")
if os.path.exists(prov):
    p = json.load(open(prov))
    print()
    print("=" * 72)
    print("6. PROVENANCE")
    print("=" * 72)
    for k in ("engine", "models", "seed", "mmff", "fmax", "maxsteps", "python"):
        if k in p: print(f"  {k:12s} {p[k]}")
    for k, v in (p.get("versions") or {}).items():
        print(f"  {k:12s} {v}")
    check(p.get("seed") is not None, "an embedding seed is recorded")
    check("nse" in str(p.get("models", "")).lower() or "nse" in str(p.get("engine","")).lower(),
          "the AIMNet2-NSE engine is recorded")
    note("these go into Section 3.1 verbatim", "especially the RDKit version")

if a.against and os.path.exists(a.against):
    print()
    print("=" * 72)
    print("7. AGAINST THE PREVIOUS DATA SET")
    print("=" * 72)
    old = pd.read_csv(a.against)
    m = df.merge(old, on="SMILES", suffixes=("_new", "_old"))
    print(f"  matched on SMILES: {len(m):,d}  (new {len(df):,d}, old {len(old):,d})")
    print(f"\n  {'column':14s}{'MAE':>12s}{'max |dev|':>12s}{'corr':>9s}")
    for c in ("IP", "EA", "eta", "omega", "omega_plus"):
        x, y = m[f"{c}_new"], m[f"{c}_old"]
        d = (x - y).abs()
        print(f"  {c:14s}{d.mean():>12.4e}{d.max():>12.4e}{x.corr(y):>9.5f}")
    print("\n  The geometry changed, so these must NOT be near zero. An MAE in IP of")
    print("  order 0.1 eV is the expected size of relaxing the neutral geometry;")
    print("  agreement to 1e-6 would mean the relaxation never ran.")

print()
print("=" * 72)
if fails:
    print(f"{len(fails)} CHECK(S) FAILED -- do not run the notebooks yet:")
    for f in fails: print(f"  - {f}")
    sys.exit(1)
print("ALL CHECKS PASSED")
print(f"\nRun the study with:  sbatch --export=ALL,EXPECTED_N={len(df)} "
      "hpc/06_run_everything.slurm")
print(f"README sha256 =      {sha}")
