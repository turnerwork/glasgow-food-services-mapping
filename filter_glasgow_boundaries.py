"""
Filter full UK / Scotland boundary files down to Glasgow City GeoJSON.

Wards come from the ONS May 2026 ward boundaries (field LAD26NM).

Data zones come from the Scottish Government GeoPackage of 2011 data zone
boundaries. The local authority name is not on that layer, so the script
keeps the zones whose code appears in the 2011 lookup CSV with LA_Name
equal to Glasgow City.

GeoJSON, Shapefile, and GeoPackage paths all go through geopandas.
Change the paths and field names below after inspecting a different file.
"""

from __future__ import annotations

import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd

# ---------------------------------------------------------------------------
# Change these after inspecting a new file. Names are case-sensitive.
# ---------------------------------------------------------------------------

PLACE_NAME = "Glasgow City"

# Full UK ward boundaries (generalised, May 2026). LAD26NM is the local authority.
WARDS_PATH = Path("data_sources/WD_MAY_2026_UK_BGC_2047635963419899022.geojson")
WARDS_FILTER_FIELD = "LAD26NM"
WARDS_LAYER = None  # set this when the ward file is a GeoPackage with several layers

# Data zone boundaries. dzcode joins to DZ2011_Code on the lookup CSV.
DATAZONES_PATH = Path("data_sources/sg_datazone_2011_v2020-10-16.gpkg")
DATAZONES_LAYER = "sg_datazone_2011_bdry"
DATAZONES_CODE_FIELD = "dzcode"

DATAZONE_LOOKUP_PATH = Path("data_sources/2011_data_zone_lookup.csv")
DATAZONE_LOOKUP_CODE_FIELD = "DZ2011_Code"
DATAZONE_LOOKUP_FILTER_FIELD = "LA_Name"
# Copied onto the boundary output so each feature carries the name used to filter it.
DATAZONE_LOOKUP_COLUMNS = ("LA_Code", "LA_Name")

OUTPUT_DIR = Path("output")
WARDS_OUTPUT = OUTPUT_DIR / "glasgow_wards.geojson"
DATAZONES_OUTPUT = OUTPUT_DIR / "glasgow_datazones.geojson"

# RFC 7946 GeoJSON uses WGS84. Boundaries stored in British National Grid are
# reprojected on the way out.
OUTPUT_CRS = "EPSG:4326"


def main() -> int:
    wards_kept, wards_total = write_wards()
    zones_kept, zones_total = write_datazones()
    print(f"Wards: kept {wards_kept} of {wards_total} features -> {WARDS_OUTPUT}")
    print(f"Data zones: kept {zones_kept} of {zones_total} features -> {DATAZONES_OUTPUT}")
    if wards_kept == 0 or zones_kept == 0:
        return 1
    return 0


def write_wards() -> tuple[int, int]:
    wards = load_spatial(WARDS_PATH, WARDS_LAYER)
    kept = filter_by_value(wards, WARDS_FILTER_FIELD, PLACE_NAME)
    _warn_if_no_geometry(kept, WARDS_PATH)
    write_geojson(kept, WARDS_OUTPUT)
    return len(kept), len(wards)


def write_datazones() -> tuple[int, int]:
    zones = load_spatial(DATAZONES_PATH, DATAZONES_LAYER)
    codes = glasgow_codes_from_lookup()
    if DATAZONES_CODE_FIELD not in zones.columns:
        raise SystemExit(
            f"{DATAZONES_PATH} has no column {DATAZONES_CODE_FIELD!r}. "
            f"Columns: {list(zones.columns)}"
        )

    code_series = _text(zones[DATAZONES_CODE_FIELD])
    kept = zones.loc[code_series.isin(codes)].copy()
    missing = codes - set(code_series)
    if missing:
        print(
            f"Warning: {len(missing)} Glasgow City codes from the lookup "
            f"are not in {DATAZONES_PATH.name}."
        )

    lookup = _read_lookup()
    attach = [column for column in DATAZONE_LOOKUP_COLUMNS if column in lookup.columns]
    if attach:
        extra = lookup[[DATAZONE_LOOKUP_CODE_FIELD, *attach]].drop_duplicates(
            DATAZONE_LOOKUP_CODE_FIELD
        )
        extra[DATAZONE_LOOKUP_CODE_FIELD] = _text(extra[DATAZONE_LOOKUP_CODE_FIELD])
        kept = kept.merge(
            extra,
            left_on=DATAZONES_CODE_FIELD,
            right_on=DATAZONE_LOOKUP_CODE_FIELD,
            how="left",
        )
        if DATAZONE_LOOKUP_CODE_FIELD != DATAZONES_CODE_FIELD:
            kept = kept.drop(columns=[DATAZONE_LOOKUP_CODE_FIELD])

    write_geojson(kept, DATAZONES_OUTPUT)
    return len(kept), len(zones)


def glasgow_codes_from_lookup() -> set[str]:
    lookup = _read_lookup()
    field = DATAZONE_LOOKUP_FILTER_FIELD
    code_field = DATAZONE_LOOKUP_CODE_FIELD
    for column in (field, code_field):
        if column not in lookup.columns:
            raise SystemExit(
                f"{DATAZONE_LOOKUP_PATH} has no column {column!r}. "
                f"Columns: {list(lookup.columns)}"
            )
    matched = lookup.loc[_text(lookup[field]) == PLACE_NAME, code_field]
    codes = {code for code in _text(matched) if code}
    if not codes:
        sample = sorted(set(_text(lookup[field]).dropna()))[:15]
        raise SystemExit(
            f"No rows in {DATAZONE_LOOKUP_PATH.name} where {field} is {PLACE_NAME!r}. "
            f"Example values: {sample}"
        )
    return codes


def load_spatial(path: Path, layer: str | None) -> gpd.GeoDataFrame:
    """Read a GeoJSON, Shapefile, or GeoPackage. A layer name is used for GeoPackages."""
    if not path.exists():
        raise SystemExit(f"File not found: {path}")

    kwargs = {}
    if layer and path.suffix.lower() == ".gpkg":
        kwargs["layer"] = layer
    elif layer and path.suffix.lower() not in {".geojson", ".json", ".shp"}:
        kwargs["layer"] = layer

    try:
        frame = gpd.read_file(path, **kwargs)
    except Exception as exc:
        raise SystemExit(f"Could not read {path}: {exc}") from exc

    if not isinstance(frame, gpd.GeoDataFrame):
        raise SystemExit(f"{path} did not contain a spatial table.")
    return frame


def filter_by_value(frame: gpd.GeoDataFrame, field: str, value: str) -> gpd.GeoDataFrame:
    if field not in frame.columns:
        raise SystemExit(
            f"No column {field!r}. Columns: {list(frame.columns)}"
        )
    kept = frame.loc[_text(frame[field]) == value].copy()
    if kept.empty:
        sample = sorted(set(_text(frame[field]).dropna()))[:15]
        raise SystemExit(
            f"No features where {field} is {value!r}. Example values: {sample}"
        )
    return kept


def write_geojson(frame: gpd.GeoDataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    output = frame
    if _has_geometry(frame) and frame.crs is not None and str(frame.crs) != OUTPUT_CRS:
        source_crs = frame.crs
        output = frame.to_crs(OUTPUT_CRS)
        print(f"Reprojected {path.name} from {source_crs} to {OUTPUT_CRS}.")
    elif _has_geometry(frame) and frame.crs is None:
        print(f"Warning: {path.name} has geometry but no CRS, so it was not reprojected.")
    output.to_file(path, driver="GeoJSON")


def _read_lookup() -> pd.DataFrame:
    if not DATAZONE_LOOKUP_PATH.exists():
        raise SystemExit(f"File not found: {DATAZONE_LOOKUP_PATH}")
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return pd.read_csv(DATAZONE_LOOKUP_PATH, encoding=encoding, dtype=str)
        except UnicodeDecodeError as exc:
            last_error = exc
    raise SystemExit(f"Could not read {DATAZONE_LOOKUP_PATH}: {last_error}")


def _text(series: pd.Series) -> pd.Series:
    return (
        series.astype("string")
        .str.replace("\xa0", " ", regex=False)
        .str.replace(r"\s+", " ", regex=True)
        .str.strip()
    )


def _has_geometry(frame: gpd.GeoDataFrame) -> bool:
    if frame.empty or "geometry" not in frame:
        return False
    geometry = frame.geometry
    return bool((~geometry.isna() & ~geometry.is_empty).any())


def _warn_if_no_geometry(frame: gpd.GeoDataFrame, path: Path) -> None:
    if _has_geometry(frame):
        return
    print(
        f"Note: {path.name} has no polygon geometry. "
        f"{WARDS_OUTPUT.name} keeps the Glasgow City ward records "
        "(codes and names) from this lookup."
    )


if __name__ == "__main__":
    sys.exit(main())
