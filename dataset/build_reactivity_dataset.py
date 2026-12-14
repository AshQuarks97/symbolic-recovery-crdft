#!/usr/bin/env python3
"""Rebuild the CRDFT reactivity data set from QM9, by the protocol of Section 3.1.

    SMILES  ->  RDKit embedding  ->  MMFF94 pre-optimization
            ->  AIMNet2-NSE reoptimization of the neutral
            ->  single points at N-1, N, N+1 electrons on that geometry
            ->  vertical IP and EA  ->  the eight global descriptors
            ->  curation (non-finite, or eta <= 0)

AIMNet2-NSE is the charge- and spin-aware potential of Kalita et al.; the
released weights are registered in the ``aimnet`` package as ``aimnet2-nse_0``
through ``aimnet2-nse_3``, a four-member ensemble.

REPRODUCIBILITY. ``--seed`` is passed to ETKDG and recorded, with the MMFF
variant, the convergence criterion and every library version, in
``provenance.json`` beside the shards. The data set released before v1.2.0 was
generated without an explicit seed, so its membership was a property of one
execution; keep ``provenance.json`` with any CSV this script produces.

ETKDG's success rate and MMFF's parameter assignment are both version
dependent, so the RDKit version in ``provenance.json`` is part of the
specification, not a footnote: a different RDKit gives a different curated
count from the same seed.

Two subcommands, because the expensive part has to survive an interruption:

    # a dry run of the whole pipeline, no model download, seconds
    python build_reactivity_dataset.py run --qm9 qm9_smiles.csv --engine stub --limit 200
    # the real thing, resumable: re-running skips finished shards
    python build_reactivity_dataset.py run --qm9 qm9_smiles.csv --engine aimnet2nse --seed 42
    python build_reactivity_dataset.py assemble --out shards --write reactivity_dataset.csv

``--compare <csv>`` measures agreement against an existing data set, molecule by
molecule on SMILES, which is how the v1.1.0 file was shown to have been computed
on MMFF94 geometries rather than the reoptimized ones Section 3.1 describes.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tarfile
import time

import numpy as np
import pandas as pd

SHARD = 500                      # molecules per shard; a shard is written atomically
STATUS = ["passes", "smiles_unparsed", "embed_failed", "mmff_failed",
          "opt_failed", "energy_failed", "nonfinite_descriptor", "eta_le_0"]


# --------------------------------------------------------------------------- #
# descriptors
# --------------------------------------------------------------------------- #
def descriptors(ip: float, ea: float) -> dict:
    """The eight global CRDFT descriptors, by their finite-difference definitions."""
    mu = -(ip + ea) / 2
    chi = (ip + ea) / 2
    eta = ip - ea
    d = {"mu": mu, "chi": chi, "eta": eta}
    d["S"] = 1 / eta
    d["Nmax"] = chi / eta
    d["omega"] = mu ** 2 / (2 * eta)
    d["omega_plus"] = (ip + 3 * ea) ** 2 / (16 * eta)
    d["omega_minus"] = (3 * ip + ea) ** 2 / (16 * eta)
    # Net electrophilicity, Chattaraj's Delta omega^{+-} = omega^+ + omega^-.
    # --compare checks this against the published column; if it disagrees, the
    # published file used another convention and this line is what to change.
    d["Domega"] = d["omega_plus"] + d["omega_minus"]
    return d


def curate(row: dict) -> str:
    """The curation verdict for one finished molecule, in the notebooks' order."""
    eta = row.get("eta")
    if eta is None or not math.isfinite(eta) or eta <= 0:
        return "eta_le_0"
    keys = ("IP", "EA", "mu", "chi", "eta", "S", "Nmax", "omega",
            "omega_plus", "omega_minus")
    if any(row.get(k) is None or not math.isfinite(row[k]) for k in keys):
        return "nonfinite_descriptor"
    return "passes"


# --------------------------------------------------------------------------- #
# sources of SMILES
# --------------------------------------------------------------------------- #
def read_qm9(path: str, flavour: str = "gdb17", col: str | None = None):
    """(id, smiles) pairs from the QM9 archive or from a CSV."""
    if path.endswith((".tar.bz2", ".tar.gz", ".tar", ".tbz2", ".tgz")):
        # Each .xyz: atom count, properties, atoms, frequencies, the GDB-17 and
        # relaxed SMILES, then the two InChIs. The SMILES line is second to last.
        k = 0 if flavour == "gdb17" else 1
        with tarfile.open(path, "r:*") as tf:
            for m in tf:
                if not m.name.endswith(".xyz"):
                    continue
                fh = tf.extractfile(m)
                if fh is None:
                    continue
                lines = fh.read().decode("utf-8", "replace").strip().split("\n")
                if len(lines) < 3:
                    continue
                parts = lines[-2].split()
                if parts:
                    yield os.path.basename(m.name)[:-4], parts[min(k, len(parts) - 1)]
    else:
        df = pd.read_csv(path)
        c = col or next((x for x in df.columns if x.lower() in
                         ("smiles", "smile", "canonical_smiles")), None)
        if c is None:
            sys.exit(f"ABORT: no SMILES column in {path}; pass --qm9-col")
        ids = (df["qm9_id"].astype(str) if "qm9_id" in df.columns
               else df.index.astype(str))
        for i, s in zip(ids, df[c]):
            yield str(i), s


# --------------------------------------------------------------------------- #
# engines
# --------------------------------------------------------------------------- #
class StubEngine:
    """Plausible energies without a model, to exercise the pipeline and the
    bookkeeping. Deterministic in the SMILES, and deliberately produces a few
    failures so the classification paths are taken."""

    name = "stub"

    def __init__(self, **_):
        self.rng = np.random.default_rng(0)

    def run(self, mol, smiles):
        import hashlib
        h = int(hashlib.sha256(smiles.encode()).hexdigest()[:8], 16)
        r = np.random.default_rng(h)
        if h % 97 == 0:
            raise RuntimeError("stub: optimization did not converge")
        e0 = -r.uniform(1000, 5000)
        ip = r.normal(8.56, 1.14)
        ea = r.normal(-0.46, 1.28)
        if h % 211 == 0:          # force a nonphysical hardness now and then
            ea = ip + 0.5
        return e0, e0 + ip, e0 - ea


class AIMNet2NSEEngine:
    """The released AIMNet2-NSE weights, through the package's ASE interface.

    The neutral is relaxed with LBFGS; the cation and the anion are evaluated as
    single points on that geometry, which is what a *vertical* IP and EA mean.
    Energies come back in eV, ASE's convention.
    """

    name = "aimnet2nse"

    def __init__(self, model="aimnet2-nse", fmax=0.01, maxsteps=500,
                 ensemble=False, device=None, **_):
        from aimnet.calculators import AIMNet2Calculator, AIMNet2ASE
        self.models = ([f"aimnet2-nse_{i}" for i in range(4)] if ensemble
                       else [model])
        self.calcs = [AIMNet2Calculator(m, device=device) for m in self.models]
        for c in self.calcs:
            if not getattr(c, "is_nse", False):
                sys.exit(f"ABORT: {self.models[0]} is not an NSE model; "
                         "the cation and anion need spin awareness.")
        self._ase = AIMNet2ASE
        self.fmax, self.maxsteps = fmax, maxsteps

    @staticmethod
    def _mult(atoms, charge):
        """Electron parity, as in the notebooks: singlet if even, doublet if odd."""
        nel = int(sum(atoms.get_atomic_numbers())) - int(charge)
        return 1 if nel % 2 == 0 else 2

    def _energy(self, atoms, charge, mult=None):
        if mult is None:
            mult = self._mult(atoms, charge)
        es = []
        for c in self.calcs:
            atoms.calc = self._ase(c, charge=charge, mult=mult)
            es.append(atoms.get_potential_energy())
        return float(np.mean(es))

    def run(self, mol, smiles):
        from ase import Atoms
        from ase.optimize import LBFGS
        conf = mol.GetConformer()
        atoms = Atoms(numbers=[a.GetAtomicNum() for a in mol.GetAtoms()],
                      positions=conf.GetPositions())
        atoms.calc = self._ase(self.calcs[0], charge=0,
                               mult=self._mult(atoms, 0))
        opt = LBFGS(atoms, logfile=None)
        if not opt.run(fmax=self.fmax, steps=self.maxsteps):
            raise RuntimeError(f"LBFGS did not reach fmax={self.fmax}")
        # Section 3.1: the three single points share the relaxed neutral
        # geometry, which is what makes IP and EA vertical.
        e0 = self._energy(atoms, 0)
        ep = self._energy(atoms, +1)
        em = self._energy(atoms, -1)
        return e0, ep, em


ENGINES = {"stub": StubEngine, "aimnet2nse": AIMNet2NSEEngine}


# --------------------------------------------------------------------------- #
# the per-molecule pipeline
# --------------------------------------------------------------------------- #
def one(smiles, engine, seed, mmff):
    """Returns (row, status). row is partial when status is not 'passes'."""
    from rdkit import Chem
    from rdkit.Chem import AllChem
    row = {"SMILES": smiles}
    t0 = time.time()

    mol = Chem.MolFromSmiles(smiles) if isinstance(smiles, str) else None
    if mol is None:
        return row, "smiles_unparsed"
    mol = Chem.AddHs(mol)
    row["NumAtoms"] = mol.GetNumAtoms()

    ps = AllChem.ETKDGv3()
    ps.randomSeed = seed
    if AllChem.EmbedMolecule(mol, ps) != 0:
        return row, "embed_failed"

    variant = "MMFF94s" if mmff == "94s" else "MMFF94"
    try:
        props = AllChem.MMFFGetMoleculeProperties(mol, mmffVariant=variant)
        if props is None:
            return row, "mmff_failed"
        ff = AllChem.MMFFGetMoleculeForceField(mol, props)
        ff.Minimize(maxIts=2000)
    except Exception:
        return row, "mmff_failed"

    try:
        e0, ep, em = engine.run(mol, smiles)
    except Exception as exc:
        row["error"] = str(exc)[:140]
        return row, "opt_failed" if "fmax" in str(exc) or "converge" in str(exc) \
            else "energy_failed"

    row.update(EN=e0, ENm1=ep, ENp1=em)
    ip, ea = ep - e0, e0 - em
    row.update(IP=ip, EA=ea, **descriptors(ip, ea))
    row["CalculationTime"] = time.time() - t0
    return row, curate(row)


# --------------------------------------------------------------------------- #
# subcommands
# --------------------------------------------------------------------------- #
def cmd_run(a):
    pairs = list(read_qm9(a.qm9, a.smiles_flavour, a.qm9_col))
    if a.limit:
        pairs = pairs[:a.limit]
    os.makedirs(a.out, exist_ok=True)
    engine = ENGINES[a.engine](model=a.model, fmax=a.fmax, maxsteps=a.maxsteps,
                               ensemble=a.ensemble, device=a.device)
    # Record the library versions: ETKDG's success rate and MMFF's parameters
    # are version-dependent, so the manuscript has to state them.
    vers = {}
    for mod in ("rdkit", "torch", "ase", "numpy", "pandas", "aimnet"):
        try:
            vers[mod] = __import__(mod).__version__
        except Exception:
            vers[mod] = None
    meta = dict(engine=engine.name, models=getattr(engine, "models", []),
                seed=a.seed, mmff=a.mmff, fmax=a.fmax, maxsteps=a.maxsteps,
                n_input=len(pairs), qm9=os.path.basename(a.qm9),
                versions=vers, python=sys.version.split()[0])
    pname = "provenance.json" if a.of == 1 else f"provenance_{a.task:04d}.json"
    json.dump(meta, open(os.path.join(a.out, pname), "w"), indent=2)
    print(f"{len(pairs):,d} molecules, engine {engine.name}, shards of {SHARD}")

    starts = list(range(0, len(pairs), SHARD))
    if a.of > 1:
        # Stride, not contiguous blocks: molecule size grows with the QM9 index,
        # so striding gives every array task the same mix of easy and hard ones.
        starts = [st for k, st in enumerate(starts) if k % a.of == a.task]
        print(f"task {a.task} of {a.of}: {len(starts)} shards")
    for start in starts:
        path = os.path.join(a.out, f"shard_{start:07d}.csv")
        if os.path.exists(path):
            continue
        rows = []
        for mid, smi in pairs[start:start + SHARD]:
            row, st = one(smi, engine, a.seed, a.mmff)
            row["qm9_id"], row["status"] = mid, st
            rows.append(row)
        tmp = path + ".part"
        pd.DataFrame(rows).to_csv(tmp, index=False)
        os.replace(tmp, path)         # atomic: a killed job leaves no half shard
        print(f"  shard {start:>7,d}  {len(rows)} molecules  "
              f"{time.strftime('%H:%M:%S')}", flush=True)
    print("done; now run the assemble subcommand")


def cmd_assemble(a):
    import glob
    shards = sorted(glob.glob(os.path.join(a.out, "shard_*.csv")))
    if not shards:
        sys.exit(f"ABORT: no shards in {a.out}; run the run subcommand first")
    df = pd.concat([pd.read_csv(s) for s in shards], ignore_index=True)
    print(f"{len(shards)} shards, {len(df):,d} molecules\n")

    print("=" * 66)
    print("CURATION, BY CRITERION")
    print("=" * 66)
    counts = df["status"].value_counts()
    for st in STATUS:
        n = int(counts.get(st, 0))
        print(f"  {st:<22s} {n:>8,d}  ({100*n/len(df):6.3f}%)")
    kept = df[df["status"] == "passes"].reset_index(drop=True)
    print(f"\n  {len(df):,d} processed  -  {len(df)-len(kept):,d} removed  "
          f"=  {len(kept):,d} curated")

    cols = ["SMILES", "NumAtoms", "EN", "ENm1", "ENp1", "IP", "EA", "mu", "chi",
            "eta", "S", "omega", "Nmax", "omega_plus", "omega_minus", "Domega",
            "CalculationTime"]
    out = kept[[c for c in cols if c in kept.columns]]
    out.to_csv(a.write, index=False)
    print(f"  wrote {a.write}")

    if not a.compare:
        return
    print("\n" + "=" * 66)
    print(f"AGREEMENT WITH {a.compare}")
    print("=" * 66)
    pub = pd.read_csv(a.compare)
    print(f"  published rows {len(pub):,d}   rebuilt rows {len(out):,d}")
    sa, sb = set(out["SMILES"]), set(pub["SMILES"])
    print(f"  SMILES in both                 {len(sa & sb):,d}")
    print(f"  only in the rebuild            {len(sa - sb):,d}")
    print(f"  only in the published file     {len(sb - sa):,d}")
    print( "  (compare as written, not canonicalized; use qm9_diff.py for that)")
    m = out.merge(pub, on="SMILES", suffixes=("_new", "_pub"))
    if len(m):
        print(f"\n  on the {len(m):,d} shared molecules:")
        for c in ("IP", "EA", "eta", "omega", "Domega"):
            if f"{c}_new" in m and f"{c}_pub" in m:
                d = (m[f"{c}_new"] - m[f"{c}_pub"]).abs()
                print(f"    {c:<8s} median |diff| {d.median():.4g}   "
                      f"max {d.max():.4g}")
        print( "\n  Domega with a large difference means the published file used a")
        print( "  different convention for it; see descriptors() in this file.")
    for c in ("IP",):
        v = out[c]
        print(f"\n  rebuilt {c}: mean {v.mean():.3f}  sd {v.std():.3f}  "
              f"range {v.min():.3f} to {v.max():.3f}")
        print( "  (the manuscript reports IP mean 8.558, sd 1.136; a wild mismatch")
        print( "   here usually means an energy-unit problem, not a chemistry one)")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run")
    r.add_argument("--qm9", required=True)
    r.add_argument("--qm9-col", default=None)
    r.add_argument("--smiles-flavour", choices=("gdb17", "relaxed"), default="gdb17")
    r.add_argument("--out", default="shards")
    r.add_argument("--engine", choices=list(ENGINES), default="aimnet2nse")
    r.add_argument("--model", default="aimnet2-nse")
    r.add_argument("--ensemble", action="store_true",
                   help="average the four released NSE members")
    r.add_argument("--device", default=None)
    r.add_argument("--seed", type=int, default=42,
                   help="ETKDG seed; the manuscript does not record the original")
    r.add_argument("--mmff", choices=("94", "94s"), default="94")
    r.add_argument("--fmax", type=float, default=0.01)
    r.add_argument("--maxsteps", type=int, default=500)
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--task", type=int, default=0,
                   help="index of this array task, 0-based")
    r.add_argument("--of", type=int, default=1,
                   help="number of array tasks sharing the work")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("assemble")
    s.add_argument("--out", default="shards")
    s.add_argument("--write", default="reactivity_dataset_rebuilt.csv")
    s.add_argument("--compare", default=None)
    s.set_defaults(func=cmd_assemble)

    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
