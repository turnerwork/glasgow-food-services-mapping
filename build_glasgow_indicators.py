"""
Build Glasgow-only SIMD 2020v2, child-poverty, and Priority Places for Food tables.

SIMD deciles follow the published rank-to-decile rule for 6,976 data zones:
decile 1 is the most deprived 10% (ranks 1 to 697). The decile is calculated
from SIMD2020v2_Rank before the table is cut to Glasgow City.

Child poverty ranks are calculated on Scottish wards only (ward code starting
with S). Rank 1 is the highest FYE 2025 percentage and the last rank is the
lowest. Decile 1 is the highest 10% of those Scottish wards. Glasgow City is
kept after the Scotland-wide rank and decile exist, so the numbers stay
comparable with the rest of Scotland.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pandas as pd

SIMD_PATH = Path("data_sources/SIMD+2020v2+-+ranks.xlsx")
SIMD_SHEET = "SIMD 2020v2 ranks"
SIMD_RANK_COLUMN = "SIMD2020v2_Rank"
SIMD_DECILE_COLUMN = "IMD2020v2_Decile"
SIMD_AREA_COLUMN = "Council_area"
SIMD_AREA_VALUE = "Glasgow City"

POVERTY_PATH = Path("data_sources/children-in-low-income-families-local-area-statistics-2022-2025.ods")
POVERTY_HEADER_ROW = 9  # row 10 in the sheet; rows above are the table title and sources
POVERTY_LA_COLUMN = "Local Authority [note 2]"
POVERTY_LA_VALUE = "Glasgow City"
POVERTY_WARD_CODE_COLUMN = "Ward code"
POVERTY_PERCENT_COLUMN = "Percentage of children FYE 2025 (%) [note 3]"
POVERTY_RANK_COLUMN = "Rank_FYE2025_Scotland"
POVERTY_DECILE_COLUMN = "Decile_FYE2025_Scotland"
SCOTTISH_WARD_PREFIX = "S"

POVERTY_SHEETS = (
    ("4_AHC_Relative_Ward", "AHC relative"),
    ("11_BHC_Relative_Ward", "BHC relative"),
)

# Priority Places for Food Index v2.1. Scottish rows use 2011 data zone codes
# in the lsoa21cd column. Decile 1 is the most deprived 10% across Great Britain.
PPFI_PATH = Path("data_sources/hasp_ppfi_v2.1.csv")
PPFI_CODE_COLUMN = "lsoa21cd"
PPFI_DECILE_COLUMN = "pp_dec_combined"
DATAZONES_GEOJSON = Path("output/glasgow_datazones.geojson")

OUTPUT_DIR = Path("output")
SIMD_CSV = OUTPUT_DIR / "glasgow_simd_2020v2.csv"
PPFI_CSV = OUTPUT_DIR / "glasgow_ppfi_v2.1.csv"
SIMD_XLSX = OUTPUT_DIR / "glasgow_simd_2020v2.xlsx"
POVERTY_XLSX = OUTPUT_DIR / "glasgow_child_poverty.xlsx"


def main() -> int:
    simd = build_simd()
    poverty = {label: build_poverty_sheet(sheet) for sheet, label in POVERTY_SHEETS}
    ppfi = build_ppfi()
    write_outputs(simd, poverty)
    write_ppfi(ppfi)
    print(f"SIMD: kept {len(simd)} Glasgow City data zones -> {SIMD_CSV.name}, {SIMD_XLSX.name}")
    print(f"PPFI: kept {len(ppfi)} Glasgow City data zones -> {PPFI_CSV.name}")
    for label, frame in poverty.items():
        print(
            f"Child poverty ({label}): kept {len(frame)} Glasgow City wards "
            f"of {int(frame.attrs['scottish_wards'])} Scottish wards."
        )
    return 0


def decile_from_rank(rank: pd.Series, population: int) -> pd.Series:
    """Map rank 1 (most deprived / highest rate) onto deciles 1 to 10.

    Uses the same ceiling split as the SIMD rank-to-decile lookup:
    decile = min(10, ceil(rank * 10 / population)).
    """
    if population <= 0:
        raise ValueError("Cannot calculate deciles for an empty ranking.")
    values = rank.map(lambda value: min(10, math.ceil(value * 10 / population)))
    return values.astype("int64")


def build_simd() -> pd.DataFrame:
    frame = pd.read_excel(SIMD_PATH, sheet_name=SIMD_SHEET)
    if SIMD_RANK_COLUMN not in frame.columns or SIMD_AREA_COLUMN not in frame.columns:
        raise SystemExit(f"{SIMD_PATH.name} is missing {SIMD_RANK_COLUMN!r} or {SIMD_AREA_COLUMN!r}.")

    population = int(frame[SIMD_RANK_COLUMN].notna().sum())
    ranked = frame[SIMD_RANK_COLUMN]
    if ranked.nunique(dropna=True) != population:
        raise SystemExit("SIMD ranks are not unique, so the national decile split would be ambiguous.")

    insert_at = frame.columns.get_loc(SIMD_RANK_COLUMN) + 1
    frame.insert(insert_at, SIMD_DECILE_COLUMN, decile_from_rank(ranked, population))
    glasgow = frame.loc[frame[SIMD_AREA_COLUMN].astype(str).str.strip() == SIMD_AREA_VALUE].copy()
    glasgow = glasgow.sort_values(SIMD_RANK_COLUMN, kind="mergesort").reset_index(drop=True)
    glasgow.attrs["population"] = population
    glasgow.attrs["decile_counts"] = glasgow[SIMD_DECILE_COLUMN].value_counts().sort_index().to_dict()
    return glasgow


def build_poverty_sheet(sheet_name: str) -> pd.DataFrame:
    frame = pd.read_excel(POVERTY_PATH, sheet_name=sheet_name, header=POVERTY_HEADER_ROW, engine="odf")
    frame.columns = [_clean_header(column) for column in frame.columns]
    if "Area Code.1" not in frame.columns:
        raise SystemExit(f"{sheet_name} has no second Area Code column for the ward.")
    frame = frame.rename(columns={"Area Code": "Local authority code", "Area Code.1": POVERTY_WARD_CODE_COLUMN})
    frame = frame.dropna(how="all")

    ward_code = frame[POVERTY_WARD_CODE_COLUMN].astype(str).str.strip()
    scottish = frame.loc[ward_code.str.startswith(SCOTTISH_WARD_PREFIX)].copy()
    if scottish.empty:
        raise SystemExit(f"{sheet_name} has no ward codes starting with {SCOTTISH_WARD_PREFIX!r}.")

    percent_source = pd.to_numeric(scottish[POVERTY_PERCENT_COLUMN], errors="coerce")
    if percent_source.isna().any():
        missing = int(percent_source.isna().sum())
        raise SystemExit(f"{sheet_name} has {missing} Scottish wards with no FYE 2025 percentage.")

    # Rank on the source values. One exact tie is split by ward code so the
    # ranks still run from 1 (highest percentage) to the number of Scottish wards.
    scottish = scottish.assign(_percent_source=percent_source)
    scottish = scottish.sort_values(
        ["_percent_source", POVERTY_WARD_CODE_COLUMN],
        ascending=[False, True],
        kind="mergesort",
    )
    population = len(scottish)
    scottish[POVERTY_RANK_COLUMN] = range(1, population + 1)
    scottish[POVERTY_DECILE_COLUMN] = decile_from_rank(scottish[POVERTY_RANK_COLUMN], population)
    tied = int(scottish["_percent_source"].duplicated(keep=False).sum())

    percent_columns = [column for column in scottish.columns if "(%)" in column]
    for column in percent_columns:
        # The ODS stores these as proportions (0.30 = 30%) with a percent format.
        scottish[column] = (pd.to_numeric(scottish[column], errors="coerce") * 100).round(1)

    count_columns = [column for column in scottish.columns if column.startswith("Number of children")]
    for column in count_columns:
        numeric = pd.to_numeric(scottish[column], errors="coerce")
        if numeric.notna().all() and (numeric % 1 == 0).all():
            scottish[column] = numeric.astype("int64")

    scottish = scottish.drop(columns=["_percent_source"])
    glasgow = scottish.loc[
        scottish[POVERTY_LA_COLUMN].astype(str).str.strip() == POVERTY_LA_VALUE
    ].copy()
    glasgow = glasgow.sort_values(POVERTY_RANK_COLUMN, kind="mergesort").reset_index(drop=True)
    glasgow.attrs["scottish_wards"] = population
    glasgow.attrs["tied_percentage_rows"] = tied
    glasgow.attrs["decile_counts"] = glasgow[POVERTY_DECILE_COLUMN].value_counts().sort_index().to_dict()
    return glasgow


def glasgow_data_zone_codes() -> set[str]:
    payload = json.loads(DATAZONES_GEOJSON.read_text(encoding="utf-8"))
    return {
        feature["properties"]["dzcode"]
        for feature in payload["features"]
        if feature.get("properties", {}).get("dzcode")
    }


def build_ppfi() -> pd.DataFrame:
    """Keep the combined PPFI decile for each Glasgow City 2011 data zone."""
    frame = pd.read_csv(PPFI_PATH, usecols=[PPFI_CODE_COLUMN, PPFI_DECILE_COLUMN])
    codes = glasgow_data_zone_codes()
    kept = frame[frame[PPFI_CODE_COLUMN].isin(codes)].copy()
    kept = kept.rename(columns={PPFI_CODE_COLUMN: "Data_Zone"})
    kept[PPFI_DECILE_COLUMN] = pd.to_numeric(kept[PPFI_DECILE_COLUMN], errors="coerce")
    if kept[PPFI_DECILE_COLUMN].isna().any() or not kept[PPFI_DECILE_COLUMN].between(1, 10).all():
        raise SystemExit(f"{PPFI_PATH.name} has a Glasgow decile outside 1 to 10.")
    missing = codes - set(kept["Data_Zone"])
    if missing or kept["Data_Zone"].duplicated().any() or len(kept) != len(codes):
        raise SystemExit(
            f"{PPFI_PATH.name} does not have exactly one combined decile for each of "
            f"{len(codes)} Glasgow data zones. Missing {len(missing)}."
        )
    return kept.sort_values("Data_Zone").reset_index(drop=True)


def write_ppfi(frame: pd.DataFrame) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    frame.to_csv(PPFI_CSV, index=False, encoding="utf-8-sig")


def write_outputs(simd: pd.DataFrame, poverty: dict[str, pd.DataFrame]) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    simd.to_csv(SIMD_CSV, index=False, encoding="utf-8-sig")
    with pd.ExcelWriter(SIMD_XLSX, engine="openpyxl") as writer:
        simd.to_excel(writer, index=False, sheet_name="Glasgow SIMD 2020v2")
        simd_notes().to_excel(writer, index=False, sheet_name="Notes")
        _format_sheet(writer.sheets["Glasgow SIMD 2020v2"])

    with pd.ExcelWriter(POVERTY_XLSX, engine="openpyxl") as writer:
        for label, frame in poverty.items():
            frame.to_excel(writer, index=False, sheet_name=label)
            _format_sheet(writer.sheets[label])
            csv_name = {
                "AHC relative": "glasgow_child_poverty_ahc_relative_ward.csv",
                "BHC relative": "glasgow_child_poverty_bhc_relative_ward.csv",
            }[label]
            frame.to_csv(OUTPUT_DIR / csv_name, index=False, encoding="utf-8-sig")
        poverty_notes(poverty).to_excel(writer, index=False, sheet_name="Notes")


def simd_notes() -> pd.DataFrame:
    population = 6976
    return pd.DataFrame(
        [
            ("Source", SIMD_PATH.name),
            ("Sheet", SIMD_SHEET),
            ("Filter", f"{SIMD_AREA_COLUMN} is {SIMD_AREA_VALUE}"),
            (
                SIMD_DECILE_COLUMN,
                "Calculated from SIMD2020v2_Rank across all Scottish data zones before the Glasgow filter. "
                "Decile 1 is the most deprived 10% (ranks 1 to 697 when there are 6,976 data zones). "
                "Decile 10 is the least deprived. "
                f"Formula: min(10, ceiling(rank * 10 / {population})).",
            ),
        ],
        columns=["item", "detail"],
    )


def poverty_notes(poverty: dict[str, pd.DataFrame]) -> pd.DataFrame:
    population = next(iter(poverty.values())).attrs["scottish_wards"]
    return pd.DataFrame(
        [
            ("Source", POVERTY_PATH.name),
            ("Sheets", "4_AHC_Relative_Ward and 11_BHC_Relative_Ward"),
            (
                "Scottish wards",
                f"Ward code starts with {SCOTTISH_WARD_PREFIX!r}. "
                f"{population} wards remain, ranked from 1 (highest FYE 2025 percentage) "
                f"to {population} (lowest).",
            ),
            (
                "Ties",
                "If two wards have the same FYE 2025 percentage, the ward code that comes first alphabetically "
                "gets the better rank (the smaller number).",
            ),
            (
                POVERTY_DECILE_COLUMN,
                "Calculated from the Scottish-ward rank before the Glasgow filter. "
                "Decile 1 is the 10% of Scottish wards with the highest percentage. "
                f"Formula: min(10, ceiling(rank * 10 / {population})).",
            ),
            ("Filter", f"{POVERTY_LA_COLUMN} is {POVERTY_LA_VALUE}"),
            (
                "Percentages",
                "The source file stores percentages as proportions (0.30 displayed as 30%). "
                "They are written here as percentages rounded to 1 decimal place. "
                "Ranks use the unrounded source values.",
            ),
        ],
        columns=["item", "detail"],
    )


def _clean_header(value: object) -> str:
    return " ".join(str(value).replace("\n", " ").split())


def _format_sheet(worksheet) -> None:
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    for column in worksheet.columns:
        letter = column[0].column_letter
        width = max(len(str(cell.value)) if cell.value is not None else 0 for cell in column[:40])
        worksheet.column_dimensions[letter].width = min(max(width + 2, 12), 42)


if __name__ == "__main__":
    sys.exit(main())
