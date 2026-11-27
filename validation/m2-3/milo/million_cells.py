"""Generate the million-cell synthetic embedding used in the memory test."""

import argparse

import anndata as ad
import numpy as np
import pandas as pd


def write_fixture(path):
    n = 1_000_000
    rng = np.random.default_rng(723)
    donor = rng.integers(0, 24, n)
    obs = pd.DataFrame(
        {
            "donor": pd.Categorical(donor.astype(str)),
            "condition": pd.Categorical(np.where(donor < 12, "a", "b")),
        },
        index=[f"c{i}" for i in range(n)],
    )
    cells = ad.AnnData(obs=obs, shape=(n, 0))
    cells.obsm["X_pca"] = rng.normal(size=(n, 3)).astype(np.float32)
    cells.write_h5ad(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    write_fixture(parser.parse_args().output)
