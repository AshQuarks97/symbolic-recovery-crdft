# Building the data set

The file `reactivity_dataset.csv` is not contained in this repository. It is
deposited at Zenodo and identified by the SHA-256 checksum that every notebook
prints when it loads the file. The scripts collected here build it from QM9, so
that the construction described in Section 3.1 of the paper can be reproduced
rather than taken on trust.

## Scope

Version 1.1.0 and earlier released the analysis but not the generator. The
conformer embedding is stochastic and, in the original run, it was invoked
without an explicit random seed, so that the membership of the curated set was a
property of that single execution and could not be regenerated. The generator
provided here takes `--seed` and records it, together with the version of every
library, in `provenance.json` beside the shards.

## Order of operations

1. **Environment**, once, on a machine with network access. Keep it separate
   from the environment that runs the notebooks: `aimnet` brings its own torch
   and warp-lang.

       conda create -n crdft_gen python=3.12 -y
       conda activate crdft_gen
       export PYTHONNOUSERSITE=1
       python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
       python -m pip install rdkit ase aimnet pandas numpy scipy datasets

   Python 3.12 rather than 3.11: a `~/.local/lib/python3.11/site-packages`
   directory precedes the environment on `sys.path` and shadows it.

2. **`prep_qm9.py`**, on the same machine, which needs network for both steps:

       python prep_qm9.py --out qm9_smiles.csv --weights

   Writes the deduplicated SMILES list and caches the AIMNet2-NSE weights in
   `~/.cache/aimnet`. Compute nodes usually have no internet, so both must exist
   before any job starts.

3. **`timing_probe.sh`** measures the cost on 500 molecules drawn from the
   middle of QM9, where the molecules are of typical size, and extrapolates from
   it. It should be run before the full array is submitted.

4. **`run_array.sh`** is a Slurm job array. The tasks divide the work by
   `shard_index % NTASKS`, which must equal the width of `--array`; the `%N`
   concurrency limit does not enter that arithmetic. Striding is used rather than
   contiguous blocks because molecular size grows with the QM9 index.

5. **`assemble.sh`** merges the shards, prints the curation table by criterion,
   writes the CSV and reports its SHA-256 checksum together with the minimum
   value of `|IP + 3EA|`.

## Notes

Shards are written to a `.part` file and then renamed, so that an interrupted
task cannot leave behind a partial shard that a later run would treat as
complete. Resubmitting the same `sbatch` skips every shard already present on
disk.

The scripts call the interpreter of the environment by its absolute path and do
not run `conda activate`, since `conda` is a shell function defined in
`.bashrc`, which a batch job never sources.

The partitions used must mount `$HOME`, because the generation requires the
environment, the cached weights and the SMILES list, all of which reside
there.
