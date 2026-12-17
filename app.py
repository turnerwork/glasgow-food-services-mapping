"""
Glasgow food services mapping tool.

A Streamlit map of the Glasgow Community Food Network directory, with
optional ward-level child-poverty, data-zone SIMD, and Priority Places
for Food choropleths.

Adjust the settings in the CONFIG section to change colours, file paths,
the category list, or which columns appear in the table.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from pathlib import Path
from urllib.parse import quote

import folium
import geopandas as gpd
import pandas as pd
import streamlit as st
from branca.colormap import LinearColormap
from branca.element import ENV, MacroElement
from folium.template import Template
from streamlit_folium import st_folium

# ---------------------------------------------------------------------------
# CONFIG — edit these if you move files, change colours, or swap columns.
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent

DIRECTORY_CSV = ROOT / "output" / "glasgow_food_directory.csv"
WARDS_GEOJSON = ROOT / "output" / "glasgow_wards.geojson"
# 2011 data zones. The brief names the ward file twice; this is the zone file.
DATAZONES_GEOJSON = ROOT / "output" / "glasgow_datazones.geojson"
# After-housing-costs relative child poverty (FYE 2025). Switch this path to
# glasgow_child_poverty_bhc_relative_ward.csv for the before-housing-costs table.
POVERTY_CSV = ROOT / "output" / "glasgow_child_poverty_ahc_relative_ward.csv"
SIMD_CSV = ROOT / "output" / "glasgow_simd_2020v2.csv"
# Priority Places for Food Index v2.1, Glasgow City 2011 data zones.
# pp_dec_combined is the combined decile. Decile 1 is the most deprived.
PPFI_CSV = ROOT / "output" / "glasgow_ppfi_v2.1.csv"

GCPH_LOGO = ROOT / "assets" / "gcph.png"
FUEL_LOGO = ROOT / "assets" / "fuel-research.png"

# Map radio-button categories. A project matches if any selected label appears
# in its category list or in the map filters recorded by the scraper.
CATEGORY_CHOICES = [
    "Community Garden",
    "Food Delivery",
    "Foodbank",
    "Free Meals",
    "Lunch Club",
    "Community Cafe",
    "Breakfast Club",
    "Allotments",
    "Community Food Shops",
    "Community Food Education",
    "Community Cooking",
    "Community Growing",
    "Money Advice",
    "GCFN Member",
]
# ALISS lists "Money advice" and "Money Advice" as separate categories, and the
# map filter uses the lowercase form. Show and filter them as one label.
CATEGORY_ALIASES = {"money advice": "Money Advice"}

# Teal palette taken from the Glasgow Centre for Population Health footer.
TEAL = "#0C7C8C"
TEAL_DARK = "#085866"
TEAL_DEEP = "#08343C"
TEAL_SOFT = "#E5F3F5"
TEAL_MIST = "#F4FBFC"
INK = "#14343A"
MUTED = "#5C7278"
WHITE = "#FFFFFF"
LINE = "#C5DEE3"

# Choropleth: rank 1 (most deprived / highest poverty) is the darkest teal.
CHOROPLETH_COLOURS = ["#08343C", "#0C7C8C", "#7EC9D4", "#E5F6F8"]

# Same legend as branca's colour scale, with the caption set further below the bar
# so it does not sit on the colour strip.
_LEGEND_TEMPLATE = ENV.from_string(
    """
    {% macro script(this, kwargs) %}
        var {{this.get_name()}} = {};
        {% if this.color_range %}
        {{this.get_name()}}.color = d3.scale.threshold()
                  .domain({{this.color_domain}})
                  .range({{this.color_range}});
        {% else %}
        {{this.get_name()}}.color = d3.scale.threshold()
                  .domain([{{ this.color_domain[0] }}, {{ this.color_domain[-1] }}])
                  .range(['{{ this.fill_color }}', '{{ this.fill_color }}']);
        {% endif %}
        {{this.get_name()}}.x = d3.scale.linear()
                  .domain([{{ this.color_domain[0] }}, {{ this.color_domain[-1] }}])
                  .range([0, {{ this.width }} - 36]);
        {{this.get_name()}}.legend = L.control({position: 'topright'});
        {{this.get_name()}}.legend.onAdd = function (map) {var div = L.DomUtil.create('div', 'legend'); return div};
        {{this.get_name()}}.legend.addTo({{this._parent.get_name()}});
        {{this.get_name()}}.xAxis = d3.svg.axis()
            .scale({{this.get_name()}}.x)
            .orient("top")
            .tickSize(1)
            .tickValues({{ this.tick_labels }});
        {{this.get_name()}}.svg = d3.select(".legend.leaflet-control").append("svg")
            .attr("id", 'legend')
            .attr("width", {{ this.width }})
            .attr("height", {{ this.height }});
        {{this.get_name()}}.g = {{this.get_name()}}.svg.append("g")
            .attr("class", "key")
            .attr("fill", {{ this.text_color | tojson }})
            .attr("transform", "translate(16,12)");
        {{this.get_name()}}.g.selectAll("rect")
            .data({{this.get_name()}}.color.range().map(function(d, i) {
              return {
                x0: i ? {{this.get_name()}}.x({{this.get_name()}}.color.domain()[i - 1]) : {{this.get_name()}}.x.range()[0],
                x1: i < {{this.get_name()}}.color.domain().length ? {{this.get_name()}}.x({{this.get_name()}}.color.domain()[i]) : {{this.get_name()}}.x.range()[1],
                z: d
              };
            }))
          .enter().append("rect")
            .attr("height", 8)
            .attr("x", function(d) { return d.x0; })
            .attr("width", function(d) { return d.x1 - d.x0; })
            .style("fill", function(d) { return d.z; });
        {{this.get_name()}}.g.call({{this.get_name()}}.xAxis).append("text")
            .attr("class", "caption")
            .attr("y", 26)
            .attr("fill", {{ this.text_color | tojson }})
            .text({{ this.caption|tojson }});
    {% endmacro %}
    """
)

# Degrees. About 20 metres. Keeps the data-zone layer light enough to redraw.
SIMPLIFY_TOLERANCE = 0.0002

MAP_START = [55.8642, -4.2518]
MAP_ZOOM = 12

# Scotland-wide rank scales. Rank 1 is the most deprived / highest child-poverty share.
POVERTY_RANK_MAX = 355
SIMD_RANK_MAX = 6976

ALL_PROJECTS = "All projects"
OUTSIDE_WARD = "Ward outside of Glasgow"
OUTSIDE_DISTRICT = "Postal district outside of Glasgow"
NO_LOCATION = "No location provided"
SIMD_OUTSIDE = "Location outside Glasgow"
SIMD_DECILE_OPTIONS = [
    "1 (most deprived)",
    "2",
    "3",
    "4",
    "5",
    "6",
    "7",
    "8",
    "9",
    "10 (least deprived)",
    SIMD_OUTSIDE,
    NO_LOCATION,
]
# A full Glasgow outward code such as G1, G12 or G41. Drops leftovers like "G".
GLASGOW_DISTRICT_RE = re.compile(r"^G\d{1,2}$")

POVERTY_PCT = "Percentage of children FYE 2025 (%) [note 3]"
POVERTY_RANK = "Rank_FYE2025_Scotland"
POVERTY_DECILE = "Decile_FYE2025_Scotland"
SIMD_RANK = "SIMD2020v2_Rank"
SIMD_DECILE = "IMD2020v2_Decile"
PPFI_DECILE = "pp_dec_combined"
PPFI_DECILE_MAX = 10


# ---------------------------------------------------------------------------
# Page setup
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="Glasgow food services mapping tool",
    page_icon=":material/grocery:",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    f"""
    <style>
      .block-container {{
        padding-top: 1.1rem;
        padding-bottom: 2rem;
      }}
      [data-testid="stMain"] h1 {{
        color: {TEAL_DEEP};
        font-size: 2rem !important;
        letter-spacing: -0.02em;
        line-height: 1.2;
        margin-bottom: 0.15rem;
        white-space: nowrap;
      }}
      [data-testid="stMain"] [data-testid="stImage"] {{
        margin-top: 2rem;
      }}
      div[data-testid="stSidebar"] {{
        background: {TEAL_MIST};
        border-right: 1px solid {LINE};
      }}
      [data-testid="stSidebarUserContent"] {{
        margin-top: -25px;
      }}
      div[data-testid="stSidebar"] h2 {{
        color: {TEAL_DEEP};
        font-size: 1.05rem;
      }}
      .scorecard {{
        background: {WHITE};
        border: 1px solid {LINE};
        border-left: 4px solid {TEAL};
        border-radius: 10px;
        padding: 0.75rem 0.9rem 0.7rem;
        margin-bottom: 0.65rem;
      }}
      .scorecard-label {{
        color: {MUTED};
        font-size: 0.78rem;
        font-weight: 600;
        letter-spacing: 0.04em;
        text-transform: uppercase;
      }}
      .scorecard-value {{
        color: {TEAL_DEEP};
        font-size: 1.9rem;
        font-weight: 700;
        line-height: 1.15;
      }}
      .scorecard-note {{
        color: {MUTED};
        font-size: 0.78rem;
      }}
      .credit {{
        color: {MUTED};
        font-size: 0.8rem;
        margin-top: 0.4rem;
      }}
      .credit a {{ color: {TEAL}; text-decoration: none; }}
      .project-card {{
        background: {WHITE};
        border: 1px solid {LINE};
        border-radius: 12px;
        padding: 0.95rem 1.1rem 0.85rem;
        margin-bottom: 0.85rem;
      }}
      .project-card.selected {{
        border-color: {TEAL};
        box-shadow: 0 0 0 2px {TEAL_SOFT};
      }}
      .project-card h3 {{
        color: {TEAL_DEEP};
        font-size: 1.25rem;
        line-height: 1.3;
        margin: 0 0 0.2rem;
      }}
      .project-card .byline {{
        margin: 0 0 0.15rem;
      }}
      .project-card .byline a {{
        color: {TEAL};
        font-weight: 600;
      }}
      .project-card .categories {{
        color: {MUTED};
        font-size: 0.92rem;
        margin: 0 0 0.55rem;
      }}
      .project-card .summary {{
        color: {INK};
        line-height: 1.45;
        margin: 0 0 0.7rem;
      }}
      .project-card .address a {{
        color: {TEAL_DARK};
        font-weight: 650;
      }}
      .project-card .meta {{
        margin: 0.15rem 0;
        color: {INK};
      }}
      .project-card .meta span {{
        color: {MUTED};
        font-weight: 600;
      }}
      .project-card .contact {{
        margin: 0.2rem 0;
      }}
      .project-card .contact a {{
        color: {TEAL};
      }}
      div[data-testid="stButton"] button {{
        border-color: {TEAL};
        color: {TEAL_DARK};
      }}
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def _split_labels(value: object) -> set[str]:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return set()
    return {part.strip() for part in str(value).split(";") if part.strip()}


def _canonical_category(label: str) -> str:
    return CATEGORY_ALIASES.get(label.casefold(), label)


def _category_labels(categories: object, filters: object) -> set[str]:
    return {_canonical_category(label) for label in _split_labels(categories) | _split_labels(filters)}


def postal_district(postcode: object) -> str:
    """Outward code: 'G40 2HG' and 'G402HG' both become 'G40'."""
    if postcode is None or (isinstance(postcode, float) and pd.isna(postcode)):
        return ""
    compact = re.sub(r"\s+", "", str(postcode).upper())
    if not compact:
        return ""
    match = re.match(r"^([A-Z]{1,2}\d[A-Z\d]?)", compact)
    return match.group(1) if match else compact


def _district_sort_key(value: str) -> tuple:
    match = re.match(r"^([A-Z]+)(\d+)(.*)$", value)
    if not match:
        return (value, 0, "")
    return (match.group(1), int(match.group(2)), match.group(3))


def _display_text(value: object, limit: int | None = None) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if limit and len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def load_directory() -> pd.DataFrame:
    # The stamp is part of the cache key, so a corrected directory or SIMD file is picked up.
    stamp = (
        DIRECTORY_CSV.stat().st_mtime_ns,
        DATAZONES_GEOJSON.stat().st_mtime_ns,
        SIMD_CSV.stat().st_mtime_ns,
    )
    return _load_directory(stamp)


@st.cache_data(show_spinner="Loading the food directory…")
def _load_directory(source_stamp: tuple[int, int, int]) -> pd.DataFrame:
    del source_stamp
    frame = pd.read_csv(DIRECTORY_CSV)
    frame["project_name"] = frame["name"].map(lambda value: _display_text(value))
    frame["project_id"] = frame["id"].map(lambda value: "" if pd.isna(value) else str(value).strip())
    frame["categories_set"] = [
        _category_labels(categories, filters)
        for categories, filters in zip(frame["categories"], frame["matched_map_filters"])
    ]
    frame["postal_district"] = frame["postal_code"].map(postal_district)
    frame["address_line"] = [
        _address_line(street, locality, postcode, formatted)
        for street, locality, postcode, formatted in zip(
            frame["street_address"],
            frame["locality"],
            frame["postal_code"],
            frame["formatted_address"],
        )
    ]
    frame["summary_text"] = [
        _display_text(summary) or _display_text(description)
        for summary, description in zip(frame["summary"], frame["description"])
    ]
    frame["on_map"] = frame["latitude"].notna() & frame["longitude"].notna()
    frame = _attach_simd_decile(frame)
    return frame


def _attach_simd_decile(frame: pd.DataFrame) -> pd.DataFrame:
    """Give each venue the SIMD 2020 decile of the Glasgow data zone it falls in."""
    located = frame.copy()
    located["simd_decile"] = pd.Series(pd.NA, index=located.index, dtype="Int64")
    has_point = located["on_map"]
    if not has_point.any():
        return located

    points = gpd.GeoDataFrame(
        located.loc[has_point, ["latitude", "longitude"]],
        geometry=gpd.points_from_xy(
            located.loc[has_point, "longitude"],
            located.loc[has_point, "latitude"],
        ),
        crs="EPSG:4326",
    )
    zones = gpd.read_file(DATAZONES_GEOJSON)
    if zones.crs is None:
        zones = zones.set_crs("EPSG:4326")
    else:
        zones = zones.to_crs("EPSG:4326")
    simd = pd.read_csv(SIMD_CSV)
    zones = zones.merge(
        simd[["Data_Zone", SIMD_DECILE]],
        left_on="dzcode",
        right_on="Data_Zone",
        how="left",
    )
    matched = _points_in_zones(points, zones, "within")
    still_open = matched[SIMD_DECILE].isna()
    if still_open.any():
        on_edge = _points_in_zones(points.loc[still_open], zones, "intersects")
        matched.loc[on_edge.index, SIMD_DECILE] = on_edge[SIMD_DECILE]
    decile = pd.to_numeric(matched[SIMD_DECILE], errors="coerce")
    located.loc[decile.index, "simd_decile"] = decile.astype("Int64")
    return located


def _points_in_zones(points: gpd.GeoDataFrame, zones: gpd.GeoDataFrame, predicate: str) -> pd.DataFrame:
    joined = points.sjoin(zones[["geometry", SIMD_DECILE]], how="left", predicate=predicate)
    joined = joined[~joined.index.duplicated(keep="first")]
    return joined[[SIMD_DECILE]]


def _address_line(street, locality, postcode, formatted) -> str:
    parts = [_display_text(street), _display_text(locality), _display_text(postcode)]
    line = ", ".join(part for part in parts if part)
    if line:
        return line
    text = _display_text(formatted)
    text = re.sub(r"\s*\([+-]?\d+(?:\.\d+)?,\s*[+-]?\d+(?:\.\d+)?\)\s*$", "", text)
    return text.strip(" ,")


@st.cache_data(show_spinner="Loading ward and data-zone layers…")
def load_boundary_layers() -> tuple[dict, dict, float, float, float, float]:
    """Join poverty, SIMD, and PPFI onto the boundaries and return GeoJSON plus rank ranges."""
    wards = gpd.read_file(WARDS_GEOJSON)
    poverty = pd.read_csv(POVERTY_CSV)
    wards = wards.merge(
        poverty[["Ward code", POVERTY_PCT, POVERTY_RANK, POVERTY_DECILE]],
        left_on="WD26CD",
        right_on="Ward code",
        how="left",
    )
    wards["geometry"] = wards.geometry.simplify(SIMPLIFY_TOLERANCE, preserve_topology=True)
    wards["poverty_rank_label"] = wards[POVERTY_RANK].map(
        lambda value: "" if pd.isna(value) else f"{int(value)} / {POVERTY_RANK_MAX}"
    )
    ward_geo = json.loads(
        wards[
            ["WD26CD", "WD26NM", POVERTY_PCT, POVERTY_RANK, "poverty_rank_label", POVERTY_DECILE, "geometry"]
        ].to_json()
    )

    zones = gpd.read_file(DATAZONES_GEOJSON)
    simd = pd.read_csv(SIMD_CSV)
    zones = zones.merge(
        simd[["Data_Zone", SIMD_RANK, SIMD_DECILE]],
        left_on="dzcode",
        right_on="Data_Zone",
        how="left",
    )
    ppfi = pd.read_csv(PPFI_CSV)
    zones = zones.merge(
        ppfi.rename(columns={"Data_Zone": "dzcode"})[["dzcode", PPFI_DECILE]],
        on="dzcode",
        how="left",
    )
    zones["geometry"] = zones.geometry.simplify(SIMPLIFY_TOLERANCE, preserve_topology=True)
    zones["simd_rank_label"] = zones[SIMD_RANK].map(
        lambda value: "" if pd.isna(value) else f"{int(value)} / {SIMD_RANK_MAX:,}"
    )
    zones["ppfi_decile_label"] = zones[PPFI_DECILE].map(
        lambda value: "" if pd.isna(value) else str(int(value))
    )
    zone_geo = json.loads(
        zones[
            ["dzcode", "dzname", SIMD_RANK, "simd_rank_label", SIMD_DECILE, "ppfi_decile_label", "geometry"]
        ].to_json()
    )

    poverty_max = float(pd.to_numeric(wards[POVERTY_RANK], errors="coerce").max())
    simd_max = float(pd.to_numeric(zones[SIMD_RANK], errors="coerce").max())
    min_lon, min_lat, max_lon, max_lat = wards.total_bounds
    city_bounds = [[float(min_lat), float(min_lon)], [float(max_lat), float(max_lon)]]
    return ward_geo, zone_geo, poverty_max, simd_max, city_bounds


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------

def _init_filters() -> None:
    defaults = {
        "name_query": None,
        "category_filter": [],
        "ward_filter": [],
        "simd_filter": [],
        "district_filter": [],
        "la_filter": [],
        "show_projects": True,
        "show_poverty": True,
        "show_simd": False,
        "show_ppfi": False,
        "show_wards": False,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def _clear_filters() -> None:
    st.session_state.name_query = None
    st.session_state.category_filter = []
    st.session_state.ward_filter = []
    st.session_state.simd_filter = []
    st.session_state.district_filter = []
    st.session_state.la_filter = []
    if "focus" in st.query_params:
        del st.query_params["focus"]
    st.rerun()


def _restore_project_list() -> None:
    if "focus" in st.query_params:
        del st.query_params["focus"]


def _normalize_category_filter() -> None:
    current = list(st.session_state.get("category_filter") or [])
    kept: list[str] = []
    for label in current:
        canonical = _canonical_category(str(label))
        if canonical in CATEGORY_CHOICES and canonical not in kept:
            kept.append(canonical)
    if kept != current:
        st.session_state.category_filter = kept


def _keep_known_options(key: str, allowed: list[str]) -> None:
    current = list(st.session_state.get(key) or [])
    kept = [name for name in current if name in allowed]
    if kept != current:
        st.session_state[key] = kept


def _exclusive_area_layers() -> None:
    """Only one of poverty, SIMD, PPFI, or ward boundaries can be on. The last box ticked wins."""
    flags = ("show_poverty", "show_simd", "show_ppfi", "show_wards")
    current = {key: bool(st.session_state.get(key)) for key in flags}
    previous = st.session_state.get("_layer_snapshot", current)
    newly_on = [key for key in flags if current[key] and not previous.get(key, False)]
    if newly_on:
        chosen = newly_on[-1]
        for key in flags:
            st.session_state[key] = key == chosen
    st.session_state._layer_snapshot = {key: bool(st.session_state[key]) for key in flags}


def apply_filters(
    frame: pd.DataFrame,
    glasgow_wards: list[str],
    glasgow_districts: list[str],
) -> pd.DataFrame:
    """Every control on the left narrows this same frame for the map, cards, and table."""
    selected = frame
    chosen_name = st.session_state.name_query
    if chosen_name:
        selected = selected[selected["project_name"] == chosen_name]

    chosen_categories = st.session_state.category_filter
    if chosen_categories:
        wanted = set(chosen_categories)
        selected = selected[selected["categories_set"].map(lambda labels: bool(labels & wanted))]

    chosen_wards = st.session_state.ward_filter
    if chosen_wards:
        named = [ward for ward in chosen_wards if ward not in {OUTSIDE_WARD, NO_LOCATION}]
        mask = selected["ward"].isin(named) if named else pd.Series(False, index=selected.index)
        if OUTSIDE_WARD in chosen_wards:
            mask = mask | _outside_glasgow(selected, glasgow_wards)
        if NO_LOCATION in chosen_wards:
            mask = mask | _no_location(selected)
        selected = selected[mask]

    chosen_deciles = st.session_state.simd_filter
    if chosen_deciles:
        numbers = [
            number
            for label in chosen_deciles
            if (number := _simd_choice_decile(label)) is not None
        ]
        decile = pd.to_numeric(selected["simd_decile"], errors="coerce")
        mask = decile.isin(numbers) if numbers else pd.Series(False, index=selected.index)
        if SIMD_OUTSIDE in chosen_deciles:
            mask = mask | (selected["on_map"] & decile.isna())
        if NO_LOCATION in chosen_deciles:
            mask = mask | _no_location(selected)
        selected = selected[mask]

    chosen_districts = st.session_state.district_filter
    if chosen_districts:
        named = [district for district in chosen_districts if district not in {OUTSIDE_DISTRICT, NO_LOCATION}]
        mask = (
            selected["postal_district"].isin(named)
            if named
            else pd.Series(False, index=selected.index)
        )
        if OUTSIDE_DISTRICT in chosen_districts:
            district = selected["postal_district"].map(_clean_label)
            mask = mask | (district.ne("") & ~district.isin(glasgow_districts))
        if NO_LOCATION in chosen_districts:
            mask = mask | _no_location(selected)
        selected = selected[mask]

    chosen_authorities = st.session_state.la_filter
    if chosen_authorities:
        named = [authority for authority in chosen_authorities if authority != NO_LOCATION]
        mask = selected["local_authority"].isin(named) if named else pd.Series(False, index=selected.index)
        if NO_LOCATION in chosen_authorities:
            mask = mask | _no_location(selected)
        selected = selected[mask]
    return selected


def _simd_choice_decile(label: str) -> int | None:
    match = re.match(r"^(\d+)", label)
    if not match:
        return None
    number = int(match.group(1))
    if 1 <= number <= 10:
        return number
    return None


def _clean_label(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).strip()


def _no_location(frame: pd.DataFrame) -> pd.Series:
    """True where the card would show 'Address not recorded'."""
    return frame["address_line"].map(_clean_label).eq("")


def _outside_glasgow(frame: pd.DataFrame, glasgow_wards: list[str]) -> pd.Series:
    """A recorded address that falls in a ward outside Glasgow City."""
    ward = frame["ward"].map(_clean_label)
    return ward.ne("") & ~ward.isin(glasgow_wards)


def glasgow_postal_districts(directory: pd.DataFrame) -> list[str]:
    """Full Glasgow outward codes from projects that can be drawn on the map."""
    in_city = directory["on_map"] & directory["local_authority"].eq("Glasgow City")
    districts = directory.loc[in_city, "postal_district"].dropna().astype(str)
    districts = districts[districts.str.match(GLASGOW_DISTRICT_RE)]
    return sorted(set(districts), key=_district_sort_key)


def local_authority_options(directory: pd.DataFrame) -> list[str]:
    names = _options(directory["local_authority"])
    if "Glasgow City" in names:
        names = ["Glasgow City"] + [name for name in names if name != "Glasgow City"]
    return [*names, NO_LOCATION]


def _options(series: pd.Series, sort_key=None) -> list[str]:
    values = sorted({value for value in series.dropna().astype(str) if value.strip()}, key=sort_key)
    return values


# ---------------------------------------------------------------------------
# Map
# ---------------------------------------------------------------------------

def _colour_for(scale: LinearColormap, rank: object) -> str:
    number = pd.to_numeric(rank, errors="coerce")
    if pd.isna(number):
        return "#D5E2E6"
    return scale(float(number))


def _layer_style(scale: LinearColormap, rank_field: str):
    def style(feature: dict) -> dict:
        return {
            "fillColor": _colour_for(scale, feature["properties"].get(rank_field)),
            "color": WHITE,
            "weight": 0.6,
            "fillOpacity": 0.78,
        }

    return style


def _marker_html(row: pd.Series, include_website: bool = False) -> str:
    categories = ", ".join(sorted(row["categories_set"])) or "—"
    rows = [
        ("Project", row["project_name"]),
        ("Organisation", _display_text(row["organisation"]) or "—"),
        ("Categories", categories),
        ("Address", row["address_line"] or "—"),
    ]
    lines = "".join(
        f"<div style='margin-bottom:4px'><strong>{html.escape(label)}</strong><br>{html.escape(text)}</div>"
        for label, text in rows
    )
    # The hover tooltip closes as soon as the pointer leaves the marker, so a
    # website link there cannot be reached. The popup and the project card keep it.
    if include_website:
        website = _website(row["url"])
        if website:
            lines += (
                "<div style='margin-top:4px'>"
                f"<a href='{html.escape(website, quote=True)}' target='_blank' rel='noopener noreferrer'>Website</a>"
                "</div>"
            )
    return (
        f"<div class='project-tip-body' style='font-size:13px; width:300px; "
        f"white-space:normal; overflow-wrap:break-word; color:{INK}'>{lines}</div>"
    )


def _legend_style() -> folium.Element:
    return folium.Element(
        """
        <style>
          .leaflet-tile-pane {
            filter: grayscale(1) contrast(0.85) brightness(1.12);
          }
          .leaflet-tooltip.project-tip {
            width: 320px !important;
            max-width: 320px !important;
            white-space: normal !important;
          }
          .leaflet-tooltip.project-tip .project-tip-body {
            width: 300px;
            white-space: normal;
            overflow-wrap: break-word;
          }
          .leaflet-tooltip a,
          .leaflet-tooltip-interactive {
            pointer-events: auto;
          }
          .leaflet-tooltip.area-tip {
            width: auto !important;
            max-width: none !important;
            white-space: nowrap !important;
          }
          .area-tip th,
          .area-tip td {
            white-space: nowrap !important;
            font-size: 13px;
          }
          .legend.leaflet-control {
            background: rgba(255, 255, 255, 0.92);
            padding: 4px 8px 8px;
            border-radius: 6px;
            box-shadow: none;
          }
          .legend.leaflet-control svg {
            overflow: visible;
          }
          .legend.leaflet-control .tick text,
          .legend.leaflet-control .caption {
            font-size: 11px;
          }
          .legend.leaflet-control .caption {
            transform: translateY(2px);
          }
        </style>
        """
    )


def build_map(
    projects: pd.DataFrame,
    ward_geo: dict,
    zone_geo: dict,
    poverty_scale: LinearColormap,
    simd_scale: LinearColormap,
    ppfi_scale: LinearColormap,
    show_projects: bool,
    show_poverty: bool,
    show_simd: bool,
    show_ppfi: bool,
    show_wards: bool,
    city_bounds: list,
    filters_active: bool,
    focus_id: str = "",
) -> folium.Map:
    glasgow_map = folium.Map(
        location=MAP_START,
        zoom_start=MAP_ZOOM,
        tiles="OpenStreetMap",
        control_scale=True,
        max_zoom=18,
        zoom_snap=0.25,
        zoom_delta=0.25,
    )
    glasgow_map.get_root().header.add_child(_legend_style())

    if show_poverty:
        folium.GeoJson(
            ward_geo,
            name="Child poverty rank",
            style_function=_layer_style(poverty_scale, POVERTY_RANK),
            tooltip=folium.GeoJsonTooltip(
                fields=["WD26NM", POVERTY_PCT, "poverty_rank_label", POVERTY_DECILE],
                aliases=["Ward", "% of children, AHC", "Scotland rank", "Decile"],
                localize=False,
                style="white-space: nowrap;",
                class_name="area-tip",
            ),
        ).add_to(glasgow_map)
        poverty_scale.caption = "Child poverty rank (1 = highest %)"
        poverty_scale.add_to(glasgow_map)

    if show_simd:
        folium.GeoJson(
            zone_geo,
            name="SIMD rank",
            style_function=_layer_style(simd_scale, SIMD_RANK),
            tooltip=folium.GeoJsonTooltip(
                fields=["dzname", "dzcode", "simd_rank_label", SIMD_DECILE],
                aliases=["Data zone", "Code", "SIMD rank", "Decile"],
                localize=False,
                style="white-space: nowrap;",
                class_name="area-tip",
            ),
        ).add_to(glasgow_map)
        simd_scale.caption = "SIMD 2020v2 rank (1 = most deprived)"
        simd_scale.add_to(glasgow_map)

    if show_ppfi:
        folium.GeoJson(
            zone_geo,
            name="Priority Places for Food decile",
            style_function=_layer_style(ppfi_scale, "ppfi_decile_label"),
            tooltip=folium.GeoJsonTooltip(
                fields=["dzname", "dzcode", "ppfi_decile_label"],
                aliases=["Data zone", "Code", "Priority Places for Food Index decile"],
                localize=False,
                style="white-space: nowrap;",
                class_name="area-tip",
            ),
        ).add_to(glasgow_map)
        ppfi_scale.caption = "PPFI decile (1 = most deprived)"
        ppfi_scale.add_to(glasgow_map)

    if show_wards:
        folium.GeoJson(
            ward_geo,
            name="Glasgow wards",
            style_function=lambda _feature: {
                "fillColor": TEAL,
                "fillOpacity": 0.12,
                "color": TEAL_DARK,
                "weight": 1.6,
            },
            tooltip=folium.GeoJsonTooltip(
                fields=["WD26NM"],
                aliases=["Ward"],
                style="white-space: nowrap;",
                class_name="area-tip",
            ),
        ).add_to(glasgow_map)

    located = projects[projects["on_map"]]
    focused = located[located["project_id"] == focus_id] if focus_id else located.iloc[0:0]
    chosen_marker = None
    if show_projects:
        others = located[located["project_id"] != focus_id] if focus_id else located
        for _, row in others.iterrows():
            _project_marker(row, chosen=False).add_to(glasgow_map)
        if not focused.empty:
            # Drawn last, and on a higher pane, so the selected dot sits above its neighbours.
            chosen_marker = _project_marker(focused.iloc[0], chosen=True)
            chosen_marker.add_to(glasgow_map)

    # A few directory points sit far outside the city. Framing the map on every
    # point hides Glasgow, so the default view is the city boundary. An active
    # filter zooms to the matching points that are still in greater Glasgow.
    # A chosen project is framed on its own, with the other markers still drawn.
    if not focused.empty:
        _frame_map(glasgow_map, focused, city_bounds, True)
    else:
        framed = located if show_projects else located.iloc[0:0]
        _frame_map(glasgow_map, framed, city_bounds, filters_active and show_projects)
    if chosen_marker is not None:
        glasgow_map.add_child(_RevealProject(chosen_marker))
    return glasgow_map


def _project_marker(row: pd.Series, chosen: bool) -> folium.CircleMarker:
    return folium.CircleMarker(
        location=[float(row["latitude"]), float(row["longitude"])],
        radius=10 if chosen else 6,
        color=TEAL_DEEP,
        weight=1.4,
        fill=True,
        fill_color=TEAL if chosen else WHITE,
        fill_opacity=0.95,
        pane="markerPane" if chosen else "overlayPane",
        tooltip=folium.Tooltip(
            _marker_html(row),
            sticky=False,
            interactive=True,
            className="project-tip",
        ),
        popup=folium.Popup(_marker_html(row, include_website=True), max_width=360),
    )


class _RevealProject(MacroElement):
    """Keep the selected marker in front and open its popup, as if it had been clicked."""

    _template = Template(
        """
        {% macro script(this, kwargs) %}
            (function () {
                var map = {{ this._parent.get_name() }};
                var marker = {{ this.marker.get_name() }};
                function show() {
                    marker.bringToFront();
                    marker.openPopup();
                }
                map.whenReady(function () { setTimeout(show, 60); });
            })();
        {% endmacro %}
        """
    )

    def __init__(self, marker: folium.CircleMarker) -> None:
        super().__init__()
        self._name = "RevealProject"
        self.marker = marker


class _FitCity(MacroElement):
    """Fit the wards, then move one zoom-button step closer once the map has a size."""

    _template = Template(
        """
        {% macro script(this, kwargs) %}
            (function () {
                var map = {{ this._parent.get_name() }};
                var bounds = {{ this.bounds|tojson }};
                var tries = 0;
                function frame() {
                    map.invalidateSize();
                    var height = map.getSize().y;
                    tries += 1;
                    // The map box starts tall, then settles at the component height.
                    // Fitting during that tall phase lands a full step too far in.
                    if ((height < 400 || height > 560) && tries < 40) {
                        setTimeout(frame, 50);
                        return;
                    }
                    map.fitBounds(bounds, {padding: [8, 12], animate: false});
                    map.setZoom(map.getZoom() + 0.25);
                }
                map.whenReady(function () { setTimeout(frame, 0); });
            })();
        {% endmacro %}
        """
    )

    def __init__(self, bounds: list) -> None:
        super().__init__()
        self._name = "FitCity"
        self.bounds = bounds


def _fit_city(glasgow_map: folium.Map, city_bounds: list) -> None:
    # fit_bounds on its own stops one plus-button step wider than the useful city scale.
    glasgow_map.add_child(_FitCity(_city_frame_bounds(city_bounds)))


def _city_frame_bounds(city_bounds: list) -> list:
    """Ward extent plus a margin, so Canal and Linn are fully inside the map."""
    south, west = city_bounds[0]
    north, east = city_bounds[1]
    lat_span = north - south
    lon_span = east - west
    return [
        [south - lat_span * 0.06, west - lon_span * 0.02],
        [north + lat_span * 0.06, east + lon_span * 0.02],
    ]


def _frame_map(glasgow_map: folium.Map, located: pd.DataFrame, city_bounds: list, filters_active: bool) -> None:
    south, west = city_bounds[0]
    north, east = city_bounds[1]
    if not filters_active or located.empty:
        _fit_city(glasgow_map, city_bounds)
        return

    pad = 0.45
    nearby = located[
        located["latitude"].between(south - pad, north + pad)
        & located["longitude"].between(west - pad, east + pad)
    ]
    target = nearby if not nearby.empty else located
    if len(target) == 1:
        lat = float(target["latitude"].iloc[0])
        lon = float(target["longitude"].iloc[0])
        glasgow_map.fit_bounds([[lat - 0.03, lon - 0.04], [lat + 0.03, lon + 0.04]])
        return

    point_south = float(target["latitude"].min())
    point_north = float(target["latitude"].max())
    point_west = float(target["longitude"].min())
    point_east = float(target["longitude"].max())
    city_lat = north - south
    city_lon = east - west
    # A city-wide selection, such as Glasgow City, spans most of the wards.
    # Fitting the markers alone crops Canal at the top and Linn at the bottom.
    covers_city = (
        (point_north - point_south) >= city_lat * 0.55
        and (point_east - point_west) >= city_lon * 0.55
    )
    if covers_city:
        _fit_city(glasgow_map, city_bounds)
        return
    glasgow_map.fit_bounds(
        [[point_south, point_west], [point_north, point_east]],
        padding=(24, 24),
    )


# ---------------------------------------------------------------------------
# Table
# ---------------------------------------------------------------------------

def _card_line(label: str, value: str) -> str:
    if not value:
        return ""
    return (
        f"<p class='meta'><span>{html.escape(label)}:</span> {html.escape(value)}</p>"
    )


def _project_card(row: pd.Series, selected: bool) -> str:
    name = row["project_name"] or "Untitled project"
    organisation = _display_text(row["organisation"])
    byline = (
        f"<p class='byline'>By {html.escape(organisation)}</p>" if organisation else ""
    )
    categories = " · ".join(sorted(row["categories_set"]))
    category_line = (
        f"<p class='categories'>{html.escape(categories)}</p>" if categories else ""
    )
    summary = row["summary_text"]
    summary_line = f"<p class='summary'>{html.escape(summary)}</p>" if summary else ""
    address = row["address_line"] or "Address not recorded"
    focus_href = f"?focus={quote(row['project_id'], safe='')}"
    website = _website(row["url"])
    website_line = (
        f"<p class='contact'><a href='{html.escape(website, quote=True)}' target='_blank' rel='noopener noreferrer'>Visit the website</a></p>"
        if website
        else ""
    )
    phone = _display_text(row["phone"])
    phone_line = (
        f"<p class='contact'><a href='tel:{html.escape(phone, quote=True)}'>{html.escape(phone)}</a></p>"
        if phone
        else ""
    )
    email = _display_text(row["email"])
    email_line = (
        f"<p class='contact'><a href='mailto:{html.escape(email, quote=True)}'>{html.escape(email)}</a></p>"
        if email
        else ""
    )
    chosen = " selected" if selected else ""
    return f"""
    <article class="project-card{chosen}">
      <h3>{html.escape(name)}</h3>
      {byline}
      {category_line}
      {summary_line}
      <p class="address"><a href="{focus_href}" target="_self">📍 {html.escape(address)}</a></p>
      {_card_line("Ward", _display_text(row["ward"]))}
      {_card_line("Local authority", _display_text(row["local_authority"]))}
      {website_line}
      {phone_line}
      {email_line}
    </article>
    """


def render_project_list(projects: pd.DataFrame, focus_id: str) -> None:
    ordered = projects.sort_values("project_name", key=lambda series: series.str.casefold(), kind="stable")
    cards = "".join(
        _project_card(row, bool(focus_id) and row["project_id"] == focus_id)
        for _, row in ordered.iterrows()
    )
    if not cards:
        st.info("No projects match the current filters.")
        return
    st.markdown(cards, unsafe_allow_html=True)


def _website(value: object) -> str | None:
    text = _display_text(value)
    if text.lower().startswith(("http://", "https://")):
        return text
    return None


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------

def _scorecard(label: str, value: int, note: str) -> None:
    st.markdown(
        f"""
        <div class="scorecard">
          <div class="scorecard-label">{html.escape(label)}</div>
          <div class="scorecard-value">{value:,}</div>
          <div class="scorecard-note">{html.escape(note)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_header() -> None:
    title, gcph, fuel = st.columns([6.2, 1.1, 1.3], vertical_alignment="center")
    with title:
        st.markdown("# Glasgow food services mapping tool")
        st.caption(
            "Local food services interactive map, with relative child poverty, "
            "SIMD 2020, and Priority Places for Food Index layers"
        )
    with gcph:
        if GCPH_LOGO.exists():
            st.image(str(GCPH_LOGO), width=150)
    with fuel:
        if FUEL_LOGO.exists():
            st.image(str(FUEL_LOGO), width=150)


def render_sidebar(
    directory: pd.DataFrame,
    ward_options: list[str],
    district_options: list[str],
    la_options: list[str],
) -> None:
    project_names = sorted(directory["project_name"].dropna().astype(str).unique(), key=str.casefold)
    if st.session_state.name_query not in project_names and st.session_state.name_query is not None:
        st.session_state.name_query = None

    st.header("Filters")
    st.selectbox(
        "Project name",
        project_names,
        index=None,
        placeholder=ALL_PROJECTS,
        key="name_query",
    )
    st.multiselect("Category", CATEGORY_CHOICES, key="category_filter", placeholder="All categories")
    st.multiselect("Ward", ward_options, key="ward_filter", placeholder="All wards")
    st.multiselect(
        "SIMD 2020 decile of location",
        SIMD_DECILE_OPTIONS,
        key="simd_filter",
        placeholder="All deciles",
    )
    st.multiselect(
        "Postal district",
        district_options,
        key="district_filter",
        placeholder="All districts",
    )
    st.multiselect(
        "Local authority of venue",
        la_options,
        key="la_filter",
        placeholder="All local authorities",
    )
    st.button("Reset filters", on_click=_clear_filters, use_container_width=True)

    st.header("Map layers")
    st.checkbox("Project locations", key="show_projects", help="Show or hide the project markers.")
    st.checkbox(
        "Child poverty by ward",
        key="show_poverty",
        help="Relative low income, after housing costs. Darker means a higher percentage (rank 1).",
    )
    st.checkbox(
        "SIMD rank by data zone",
        key="show_simd",
        help="SIMD 2020v2. Darker means more deprived (rank 1).",
    )
    st.checkbox(
        "Priority Places for Food Index decile by data zone",
        key="show_ppfi",
        help="PPFI v2.1 combined decile. Decile 1 is the most deprived. Darker means higher priority.",
    )
    st.checkbox(
        "Glasgow City ward boundaries",
        key="show_wards",
        help="Ward outlines only. Hover a ward to see its name.",
    )
    st.caption("Only one area layer can be on at a time. Rank or decile 1 is the darkest colour.")


def render_attribution() -> None:
    with st.expander("Data sources and attribution"):
        st.markdown(
            """
            **Food projects.** Service records are from ALISS (A Local Information System for Scotland),
            licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
            Please attribute ALISS, [www.aliss.org](https://www.aliss.org/).
            GCFN member records come from the public members list used by the
            [Glasgow Community Food Network](https://glasgowfood.net/community-food-hub/find-local-food-services)
            Find Local Food Services map.

            **Boundaries and SIMD.** Ward and data-zone boundaries and SIMD 2020v2 ranks:
            © Scottish Government. Contains Ordnance Survey data © Crown copyright and database right.
            SIMD decile 1 is the most deprived 10% of Scottish data zones.

            **Child poverty.** Percentage of children aged under 16 in relative low income,
            after housing costs, financial year ending 2025, by ward.
            Source: Department for Work and Pensions, Children in Low Income Families local area statistics,
            via Stat-Xplore, with National Records of Scotland population estimates.
            Rank 1 is the highest percentage among Scottish wards.

            **Priority Places for Food.** Combined decile (`pp_dec_combined`) of the
            Priority Places for Food Index, version 2.1, for Glasgow City 2011 data zones.
            Decile 1 is the most deprived 10% of areas in Great Britain.
            Pontin, F., Oldroyd, R., Baudains, P., Ennis, E., Newing, A., & Morris, M. A. (2024)
            "Priority Places for Food Index" (Version 2.1).
            Data asset provided by the
            [Healthy & Sustainable Places Data Service](https://data.hasp.ac.uk/browser/dataset/5276/0)
            (ES/Z504336/1); originally produced by the CDRC (ES/L011840/1; ES/L011891/1).
            DOI: [10.82147/003](https://doi.org/10.82147/003).
            Licensed under the
            [UK Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/).

            **Map tiles.** © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors.
            """
        )
    st.markdown(
        "<p class='credit'>Designed by <a href='https://www.jamesturner.work' target='_blank'>www.jamesturner.work</a></p>",
        unsafe_allow_html=True,
    )


def main() -> None:
    _init_filters()
    _exclusive_area_layers()
    directory = load_directory()
    ward_geo, zone_geo, _poverty_max, _simd_max, city_bounds = load_boundary_layers()
    glasgow_wards = sorted(
        {
            feature["properties"].get("WD26NM", "")
            for feature in ward_geo["features"]
            if feature["properties"].get("WD26NM")
        },
        key=str.casefold,
    )
    districts = glasgow_postal_districts(directory)
    ward_options = [*glasgow_wards, OUTSIDE_WARD, NO_LOCATION]
    district_options = [*districts, OUTSIDE_DISTRICT, NO_LOCATION]
    la_options = local_authority_options(directory)
    project_names = set(directory["project_name"].dropna().astype(str))
    if st.session_state.name_query not in project_names and st.session_state.name_query is not None:
        st.session_state.name_query = None
    _normalize_category_filter()
    _keep_known_options("ward_filter", ward_options)
    _keep_known_options("simd_filter", SIMD_DECILE_OPTIONS)
    _keep_known_options("district_filter", district_options)
    _keep_known_options("la_filter", la_options)
    filtered = apply_filters(directory, glasgow_wards, districts)
    gcfn_members = int(
        filtered["categories_set"].map(lambda labels: "GCFN Member" in labels).sum()
    )
    project_count = int(filtered["project_name"].replace("", pd.NA).nunique(dropna=True))

    with st.sidebar:
        render_sidebar(directory, ward_options, district_options, la_options)
        st.header("Projects")
        _scorecard(
            "Total venues",
            int((~_no_location(filtered)).sum()),
            "With an address in the current filter",
        )
        _scorecard(
            "Total projects",
            project_count,
            "Projects matching the current filters",
        )
        _scorecard("GCFN members", gcfn_members, "Projects tagged GCFN Member")

    render_header()

    poverty_scale = LinearColormap(CHOROPLETH_COLOURS, vmin=1, vmax=POVERTY_RANK_MAX)
    simd_scale = LinearColormap(CHOROPLETH_COLOURS, vmin=1, vmax=SIMD_RANK_MAX)
    ppfi_scale = LinearColormap(CHOROPLETH_COLOURS, vmin=1, vmax=PPFI_DECILE_MAX)
    for scale, ticks in (
        (poverty_scale, [1, 89, 178, 267, POVERTY_RANK_MAX]),
        (simd_scale, [1, 1744, 3488, 5232, SIMD_RANK_MAX]),
        (ppfi_scale, [1, 4, 7, PPFI_DECILE_MAX]),
    ):
        scale._template = _LEGEND_TEMPLATE
        scale.tick_labels = ticks
        scale.width = 280
        scale.height = 46
    focus_id = str(st.query_params.get("focus", "") or "")
    known_ids = set(filtered["project_id"])
    if focus_id not in known_ids:
        focus_id = ""
    shown = filtered[filtered["project_id"] == focus_id] if focus_id else filtered
    filters_active = any(
        [
            bool(st.session_state.name_query),
            st.session_state.category_filter,
            st.session_state.ward_filter,
            st.session_state.simd_filter,
            st.session_state.district_filter,
            st.session_state.la_filter,
        ]
    )
    glasgow_map = build_map(
        filtered,
        ward_geo,
        zone_geo,
        poverty_scale,
        simd_scale,
        ppfi_scale,
        st.session_state.show_projects,
        st.session_state.show_poverty,
        st.session_state.show_simd,
        st.session_state.show_ppfi,
        st.session_state.show_wards,
        city_bounds,
        filters_active,
        focus_id,
    )
    map_token = hashlib.md5(
        json.dumps(
            {
                "n": int(filtered.shape[0]),
                "q": st.session_state.name_query,
                "c": st.session_state.category_filter,
                "w": st.session_state.ward_filter,
                "simd": st.session_state.simd_filter,
                "d": st.session_state.district_filter,
                "l": st.session_state.la_filter,
                "m": st.session_state.show_projects,
                "p": st.session_state.show_poverty,
                "s": st.session_state.show_simd,
                "ppfi": st.session_state.show_ppfi,
                "b": st.session_state.show_wards,
                "f": focus_id,
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()[:10]
    st_folium(
        glasgow_map,
        height=480,
        use_container_width=True,
        returned_objects=[],
        key=f"glasgow-map-{map_token}",
    )

    heading, restore = st.columns([4.2, 1.5], vertical_alignment="center")
    with heading:
        st.subheader("Projects")
    with restore:
        st.button("Restore project list", on_click=_restore_project_list, use_container_width=True)
    st.caption(
        f"{project_count:,} projects match the current filters. "
        "Click on the address of any project to see its location on the map.<br>"
        f"Use the 'Restore project list' button to return to the list of {project_count:,} projects.",
        unsafe_allow_html=True,
    )
    with st.container(height=520, border=False):
        render_project_list(shown, focus_id)
    render_attribution()


if __name__ == "__main__":
    main()
