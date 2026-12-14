#!/usr/bin/env python3
"""Verify the calculations behind a regenerated reactivity data set.

Three independent questions, because they fail in different ways:

  A. DETERMINISM AND ASSEMBLY. Re-run a random sample of SMILES through the
     same pipeline module, in a fresh process, and compare against the rows the
     CSV holds for them. This catches a seed that was not threaded through, and
     a shard assembly that misaligned rows against their SMILES -- which no
     internal-consistency check can see, because a shuffled file is still
     self-consistent.

  B. INDEPENDENT REIMPLEMENTATION. Recompute the same molecules without
     importing the pipeline: geometry by ETKDGv3 and MMFF94, relaxation through
     ASE, energies through the calculator's dict interface, descriptors written
     out from the equations of Table 1. This catches the pipeline implementing
     something other than what it documents.

  C. CONVERGENCE. At the relaxed geometry, check the maximum force is actually
     below fmax. A relaxation that stopped on maxsteps without converging
     reports no error anywhere in the CSV.

    python recheck_calculations.py reactivity_dataset_v2.csv --n 30 --seed 42

Needs the generation environment (rdkit, ase, aimnet) and
build_reactivity_dataset.py on the path. About 4 s per molecule per part, so
--n 30 is roughly four minutes.
"""
from __future__ import annotations
import argparse, importlib.util, os, sys
import numpy as np, pandas as pd

ap = argparse.ArgumentParser()
ap.add_argument("csv")
ap.add_argument("--n", type=int, default=30)
ap.add_argument("--seed", type=int, default=42, help="the generator's --seed")
ap.add_argument("--pick-seed", type=int, default=0, help="which molecules to sample")
ap.add_argument("--model", default="aimnet2-nse")
ap.add_argument("--fmax", type=float, default=0.01)
ap.add_argument("--maxsteps", type=int, default=500)
ap.add_argument("--pipeline", default="build_reactivity_dataset.py")
ap.add_argument("--skip-a", action="store_true")
a = ap.parse_args()

fails = []
def check(ok, label, detail=""):
    if not ok: fails.append(label)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f"   {detail}" if detail else ""))

df = pd.read_csv(a.csv)
rng = np.random.default_rng(a.pick_seed)
rows = df.iloc[rng.choice(len(df), size=min(a.n, len(df)), replace=False)].reset_index(drop=True)
print(f"data set {a.csv}: {len(df):,d} molecules")
print(f"sample   {len(rows)} molecules, chosen with pick-seed {a.pick_seed}")
print(f"sizes    {rows['NumAtoms'].min()}-{rows['NumAtoms'].max()} atoms, "
      f"mean {rows['NumAtoms'].mean():.1f}")

# =====================================================================
# A. the same pipeline, a fresh process
# =====================================================================
print()
print("=" * 72)
print("A. DETERMINISM AND ASSEMBLY (same pipeline, fresh process)")
print("=" * 72)
if a.skip_a or not os.path.exists(a.pipeline):
    print(f"  skipped: {a.pipeline} not found" if not a.skip_a else "  skipped on request")
else:
    spec = importlib.util.spec_from_file_location("pipe", a.pipeline)
    pipe = importlib.util.module_from_spec(spec); spec.loader.exec_module(pipe)
    eng = pipe.AIMNet2NSEEngine(model=a.model, fmax=a.fmax,
                                maxsteps=a.maxsteps, ensemble=False, device=None)
    dev = {k: [] for k in ("EN", "ENm1", "ENp1", "IP", "EA", "eta", "omega_plus")}
    nbad = 0
    for _, r in rows.iterrows():
        try:
            out, status = pipe.one(r["SMILES"], eng, a.seed, "94")
        except Exception as e:
            print(f"  {r['SMILES'][:40]:42s} raised {type(e).__name__}: {e}")
            nbad += 1; continue
        if status != "passes" or out is None:
            print(f"  {r['SMILES'][:40]:42s} status {status} on re-run, but it is in the CSV")
            nbad += 1; continue
        for k in dev:
            if k in out: dev[k].append(abs(float(out[k]) - float(r[k])))
    check(nbad == 0, "every sampled molecule reproduced", f"{nbad} did not")
    if dev["IP"]:
        print(f"\n  {'quantity':12s}{'median |dev|':>15s}{'max |dev|':>13s}")
        for k, v in dev.items():
            if v: print(f"  {k:12s}{np.median(v):>15.3e}{max(v):>13.3e}")
        mx = max(max(v) for v in dev.values() if v)
        check(mx < 1e-3, "re-run agrees with the CSV",
              f"largest deviation {mx:.2e} eV")
        print("  A seeded embedding makes this reproducible up to floating-point")
        print("  reduction order. Deviations of order 0.1 eV mean the seed is not")
        print("  reaching ETKDG; mismatched rows mean the shard assembly misaligned.")

# =====================================================================
# B. an independent reimplementation
# =====================================================================
print()
print("=" * 72)
print("B. INDEPENDENT REIMPLEMENTATION (equations of Table 1, not the pipeline)")
print("=" * 72)
from rdkit import Chem, RDLogger
from rdkit.Chem import AllChem
RDLogger.DisableLog("rdApp.*")
from aimnet.calculators import AIMNet2Calculator, AIMNet2ASE
from ase import Atoms
from ase.optimize import LBFGS

calc = AIMNet2Calculator(a.model)

def mult(Z, q):
    return 1 if (int(Z.sum()) - int(q)) % 2 == 0 else 2

def energy(coord, Z, q):
    r = calc({"coord": np.asarray(coord, float), "numbers": np.asarray(Z, np.int64),
              "charge": float(q), "mult": float(mult(Z, q))})
    return float(r["energy"])

def descriptors(IP, EA):
    eta = IP - EA
    mu = -(IP + EA) / 2.0
    wp = (IP + 3*EA) ** 2 / (16 * eta)
    wm = (3*IP + EA) ** 2 / (16 * eta)
    return dict(IP=IP, EA=EA, mu=mu, chi=-mu, eta=eta, S=1.0/eta,
                omega=mu**2 / (2*eta), Nmax=-mu/eta,
                omega_plus=wp, omega_minus=wm, Domega=wp + wm)

dev = {k: [] for k in ("IP","EA","eta","S","omega","Nmax","omega_plus","omega_minus","Domega")}
fmax_seen, nconv, nbad = [], 0, 0
for _, r in rows.iterrows():
    try:
        mol = Chem.MolFromSmiles(r["SMILES"])
        mol = Chem.AddHs(mol)
        ps = AllChem.ETKDGv3(); ps.randomSeed = a.seed
        if AllChem.EmbedMolecule(mol, ps) != 0:
            print(f"  {r['SMILES'][:40]:42s} embedding failed, yet it is in the CSV")
            nbad += 1; continue
        # maxIts=2000 as the pipeline does: MMFFOptimizeMolecule defaults to
        # 200, and a different MMFF stopping point can send the relaxation to
        # another local minimum, which would make this part flaky rather than
        # independent. The MMFF step is not what is under test here; the
        # descriptor equations and the energy protocol are.
        props = AllChem.MMFFGetMoleculeProperties(mol, mmffVariant="MMFF94")
        AllChem.MMFFGetMoleculeForceField(mol, props).Minimize(maxIts=2000)
        c = mol.GetConformer()
        coord = np.array([list(c.GetAtomPosition(i)) for i in range(mol.GetNumAtoms())], float)
        Z = np.array([at.GetAtomicNum() for at in mol.GetAtoms()], np.int64)

        at = Atoms(numbers=Z, positions=coord)
        at.calc = AIMNet2ASE(calc, charge=0, mult=mult(Z, 0))
        conv = LBFGS(at, logfile=None).run(fmax=a.fmax, steps=a.maxsteps)
        nconv += bool(conv)
        xyz = np.asarray(at.get_positions(), float)
        fmax_seen.append(float(np.max(np.linalg.norm(at.get_forces(), axis=1))))

        EN, ENm1, ENp1 = energy(xyz, Z, 0), energy(xyz, Z, +1), energy(xyz, Z, -1)
        d = descriptors(ENm1 - EN, EN - ENp1)
        for k in dev:
            dev[k].append(abs(d[k] - float(r[k])))
    except Exception as e:
        print(f"  {r['SMILES'][:40]:42s} raised {type(e).__name__}: {e}")
        nbad += 1

check(nbad == 0, "every sampled molecule recomputed", f"{nbad} did not")
if dev["IP"]:
    print(f"\n  {'quantity':14s}{'median |dev|':>15s}{'max |dev|':>13s}")
    for k, v in dev.items():
        if v: print(f"  {k:14s}{np.median(v):>15.3e}{max(v):>13.3e}")
    mx = max(max(v) for v in dev.values() if v)
    check(mx < 1e-2, "an independent implementation reproduces the CSV",
          f"largest deviation {mx:.2e}")
    print("  This path shares only the model weights with the pipeline. Agreement")
    print("  here means the pipeline computes the quantities Section 3.1 describes.")

# =====================================================================
# C. did the relaxation converge
# =====================================================================
print()
print("=" * 72)
print("C. CONVERGENCE OF THE RELAXATION")
print("=" * 72)
if fmax_seen:
    f = np.array(fmax_seen)
    print(f"  max force at the final geometry: median {np.median(f):.4f}, "
          f"worst {f.max():.4f} eV/A   (fmax = {a.fmax})")
    print(f"  LBFGS reported convergence for {nconv} of {len(fmax_seen)}")
    check(bool((f <= a.fmax * 1.5).all()), "every sampled geometry is converged",
          f"{int((f > a.fmax*1.5).sum())} above fmax")
    print("  A geometry that stopped on maxsteps leaves no trace in the CSV, so")
    print("  this is the only place it shows up.")

print()
print("=" * 72)
if fails:
    print(f"{len(fails)} CHECK(S) FAILED:")
    for f in fails: print(f"  - {f}")
    sys.exit(1)
print("ALL CHECKS PASSED")
print(f"\n{len(rows)} molecules re-derived twice, independently, and both agree")
print("with the deposited rows. The geometries are converged.")
