"""Small canonical publication shared by the consumer integration tests."""

from functools import lru_cache

import numpy as np
import pytest

from analysis.etl import binary_sources
from analysis.etl.build_canonical_pool import build
from analysis.etl.pool import ROOTS
from tscb.inputs.published_dataset import published_datasets


@lru_cache(maxsize=1)
def _build_pool(root):
    raw, out = root / "raw", root / "out"

    def source(folder, name):
        path = raw / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    source("AMPds2", "Weather_Billing.csv").write_text(
        "UNIX_TS,Pt,P,Q\n" + "".join(
            f"{1700000000 + 60*i},{9007199254740999 + i},{1.25 + i % 4},{3.125 + i % 9}\n"
            for i in range(20)))
    source("LW-precipitation", "weather.csv").write_text("snow_depth,sunshine\n1,1\n?,2\n5,4\n3,7\n")
    np.savez(source("TFB-PEMS", "PEMS03.npz"), data=np.arange(24, dtype="<f8").reshape(4, 3, 2))
    with pytest.MonkeyPatch.context() as patch:
        for folder, shape, dtype in (("SDR-CESM-ATM", (3, 5), "<f4"),
                                     ("SDR-Miranda", (3, 2, 5), "<f8"),
                                     ("SDR-QMCPack", (2, 3, 4, 5), "<f4")):
            patch.setitem(binary_sources._SDR, folder, (shape, dtype))
            (np.arange(np.prod(shape), dtype=dtype) ** 2 / 8).astype(dtype).tofile(source(folder, "field.bin"))
        build(raw, out, workers=1, only=sorted(path.name for path in raw.iterdir()))
    return {kind: tuple(published_datasets(out / name / "canonical_manifest.json"))
            for kind, name in ROOTS.items()}


@pytest.fixture(scope="session")
def published_pool(tmp_path_factory):
    return _build_pool(tmp_path_factory.getbasetemp() / "canonical-pool")
