"""Read and write Sense data under data/ (git-ignored).

Files are gzip CSV with ISO timestamps that keep their UTC offset, so a reload
gives back the same instants, including the repeated hour in November.

- data/raw/<dataset>/       gridstatus / API output as pulled (full days)
- data/processed/<dataset>/ normalized frames that build_snapshot reads
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path

import pandas as pd

from sense.timeutil import series_to_ct

TIME_COLUMNS = (
    "interval_start",
    "interval_end",
    "published_at",
    "issued_at",
    "valid_time",
    "Interval Start",
    "Interval End",
    "Publish Time",
    "Time",
)

DATASETS = ("actual_load", "load_forecast", "wind", "solar", "weather", "load_15min")


def save_frame(df: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    # By position, not name: raw ERCOT frames can repeat a column name (INC-010).
    for i in range(out.shape[1]):
        col = out.iloc[:, i]
        if isinstance(col.dtype, pd.DatetimeTZDtype):
            out.isetitem(i, col.map(lambda t: t.isoformat() if pd.notna(t) else ""))
    out.to_csv(path, index=False, compression="gzip")
    return path


def load_frame(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, compression="gzip")
    for col in df.columns:
        if col in TIME_COLUMNS:
            df[col] = series_to_ct(df[col].replace("", pd.NA))
    return df


def dataset_path(root: Path, dataset: str, start: pd.Timestamp, end: pd.Timestamp) -> Path:
    return root / dataset / f"{dataset}_{start:%Y%m%d}_{end:%Y%m%d}.csv.gz"


@dataclass
class SenseData:
    """Normalized frames. Each has a ``published_at`` (or ``issued_at``) column."""

    actual_load: pd.DataFrame
    load_forecast: pd.DataFrame
    wind: pd.DataFrame
    solar: pd.DataFrame
    weather: pd.DataFrame
    load_15min: pd.DataFrame | None = None

    @classmethod
    def load(cls, processed_dir: Path) -> SenseData:
        frames = {}
        for f in fields(cls):
            files = sorted((processed_dir / f.name).glob("*.csv.gz"))
            if not files:
                if f.name == "load_15min":
                    frames[f.name] = None
                    continue
                raise FileNotFoundError(
                    f"No processed {f.name} data in {processed_dir / f.name}. "
                    "Run `python -m sense pull` (and `python -m sense weather`) first."
                )
            frames[f.name] = (
                pd.concat([load_frame(p) for p in files], ignore_index=True)
                .drop_duplicates()
                .reset_index(drop=True)
            )
        return cls(**frames)
