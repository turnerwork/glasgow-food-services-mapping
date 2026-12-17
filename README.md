# Glasgow food services mapping tool

Streamlit map of the Glasgow food directory, with ward child-poverty, data-zone SIMD, and Priority Places for Food layers.

From this folder, in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
streamlit run app.py
```

The app reads the files in `output/`:

- `glasgow_food_directory.csv` — project points
- `glasgow_wards.geojson` — Glasgow City electoral wards
- `glasgow_datazones.geojson` — 2011 data zones
- `glasgow_child_poverty_ahc_relative_ward.csv` — relative child poverty after housing costs (the map layer). The before-housing-costs table is `glasgow_child_poverty_bhc_relative_ward.csv`; change `POVERTY_CSV` at the top of `app.py` to use it instead
- `glasgow_simd_2020v2.csv` — SIMD 2020v2 rank and decile
- `glasgow_ppfi_v2.1.csv` — Priority Places for Food Index v2.1 combined decile for Glasgow City data zones. Decile 1 is the most deprived. Source: [HASP dataset 5276](https://data.hasp.ac.uk/browser/dataset/5276/0)

Colours, category choices, and table columns are set at the top of `app.py`.

# Glasgow food directory scraper

Exports the public **Find local food services** directory from the [Glasgow Community Food Network](https://glasgowfood.net/community-food-hub/find-local-food-services) map to:

- `output/glasgow_food_directory.csv`
- `output/glasgow_food_directory.xlsx`

The script calls the same public JSON endpoints the map page already uses in the browser. It does not need an API key.

## What it collects

Each radio button on the map is queried separately, because the map can hide a second service at the same pin while **All** is selected. The **All** button itself is the pair `food-and-nutrition` and `money`; both of those are queried too.

| Map label | Category value |
| --- | --- |
| All | `food-and-nutrition` and `money` |
| Community Garden | `community-garden` |
| Food Delivery | `food-delivery` |
| Foodbank | `foodbank` |
| Free Meals | `free-meals` |
| Lunch Club | `lunch-club` |
| Community Cafe | `community-cafe` |
| Breakfast Club | `breakfast-club` |
| Allotments | `allotments` |
| Community Food Shops | `community-food-shops` |
| Community Food Education | `community-food-education` |
| Community Cooking | `community-cooking` |
| Community Growing | `community-growing` |
| Money advice | `money` |
| GCFN Member | `gcfn-member` |

Every category is requested from both endpoints:

1. **ALISS** — `https://api.aliss.org/v4/services/`
2. **GCFN members** — `https://glasgowfood.net/memberslist`

Results are paged (`page_size=1000`) until the reported count is reached. Services are deduplicated by ALISS id when one is present, otherwise by name plus primary address. Categories from every query that returned a service are combined. The `categories` column lists assigned categories. `matched_map_filters` lists the radio buttons that included that service. Unselected parent labels in the ALISS category tree are left out.

The search is centred on the map's own default: postcode `G11AB`, latitude `55.86521`, longitude `-4.26990`. The default radius is **12.5 km** (12,500 metres). That reaches the far edges of Baillieston and North East, which are about 12.4 km from the centre. The original map page uses 10 km, which stops short of those two wards. Pass `--radius 10000` to match the page exactly. Venues outside Glasgow City are left out, including ones inside the 12.5 km circle. Glasgow venues stay. So does a service whose recorded base is more than 20 km away, including every address it lists, and a GCFN member based outside the city. CAP Debt Help, Community Spaces, Gambling Support Service and Social Bite Cafes already have a Glasgow venue, so their venues elsewhere in the country are left out.

## Data sources and licence

ALISS (A Local Information System for Scotland) service data is licensed under the [Creative Commons Attribution 4.0 International licence (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/).

**Please attribute ALISS** when you use or share this export:

> Contains information from ALISS (A Local Information System for Scotland), licensed under CC BY 4.0. https://www.aliss.org/ — https://creativecommons.org/licenses/by/4.0/

The ALISS response also carries its own attribution lines (for example National Statistics, the Scottish Charity Register, and National Records of Scotland). Those lines are copied onto the **Attribution** sheet of the Excel file each time you run the script. The same short note is stored in the `attribution` column of both the CSV and the spreadsheet.

GCFN member rows come from Glasgow Community Food Network's public members endpoint, the one the map uses for the **GCFN Member** filter. That endpoint is separate from the ALISS licence. The map page explains that food-related and money-advice listings are drawn from ALISS: [Map information](https://glasgowfood.net/community-food-hub/find-local-food-services/map-information).

## Setup

From this folder, in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

If activation is blocked, run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` once in that window, then activate again.

Command Prompt uses `.\.venv\Scripts\activate.bat` instead of the PowerShell activate script.

## Run

```powershell
python scraper.py
```

Useful options:

```powershell
python scraper.py --radius 10000
python scraper.py --output-dir .
python scraper.py --delay 1
```

- `--radius` — search radius in metres (default `12500`).
- `--output-dir` — where to write the two files (default `output`).
- `--delay` — seconds to pause before each HTTP request (default `0.75`).

A full run is a few dozen requests and usually takes around a minute. Progress is printed as each category finishes.

## Output

`glasgow_food_directory.csv` is UTF-8 with a BOM so Excel on Windows opens names and descriptions correctly.

`glasgow_food_directory.xlsx` has three sheets:

- **Directory** — one row per venue. A service with several addresses has one row for each address.
- **Attribution** — licence, ALISS attribution lines returned with the data, and the search parameters used.
- **Queries** — one row per endpoint and category, with the count returned and any error.

Useful columns include name, organisation, description, categories, the map filters that matched, street address, locality, postcode, latitude, longitude, phone, email, website, ALISS URL, social links, charity number, community groups, and whether the row is a GCFN member. Each venue of a multi-location service is its own row, with the same name and its own address and coordinates.

## Polite use

Please leave the delay at 0.75 seconds or higher. The script retries a failed request up to three times, then records the failure on the Queries sheet and carries on with the other categories. It stops paging if a page repeats, so a stuck `next` link cannot spin.

This is a read-only export of public endpoints for local directory use. It is not an official ALISS or Glasgow Community Food Network feed. Re-run it when you want a fresh copy; listings change.

## Requirements

- Python 3.10 or newer
- Packages in `requirements.txt`: `requests`, `pandas`, `openpyxl`
