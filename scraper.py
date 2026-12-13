"""
Export the Glasgow Community Food Network "Find local food services" directory.

This script re-uses the same public endpoints the Glasgow Community Food Network
map uses. The page at

    https://glasgowfood.net/community-food-hub/find-local-food-services

loads services in the browser from:

    https://api.aliss.org/v4/services/
    https://glasgowfood.net/memberslist

No API key is required. ALISS data is licensed under CC BY 4.0. Attribute ALISS
when you share the export. See README.md and the Attribution sheet in the
workbook for the full notice.

The map's "All" radio button sends two category values, "food-and-nutrition" and
"money", as separate requests. Each other radio button is its own category.
Co-located services can be hidden on the map while "All" is selected, so this
script queries every radio category as well as that broader pair.
"""

from __future__ import annotations

import argparse
import html
import logging
import math
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

# Search defaults copied from the map page (defaultPostCode / defaultLatLng).
# The page uses 10 km, which stops short of Baillieston and North East.
# 12.5 km covers those ward edges (about 12.4 km from G1 1AB).
MAP_PAGE = "https://glasgowfood.net/community-food-hub/find-local-food-services"
ALISS_URL = "https://api.aliss.org/v4/services/"
MEMBERS_URL = "https://glasgowfood.net/memberslist"
POSTCODE = "G11AB"
LATITUDE = 55.86521
LONGITUDE = -4.26990
DEFAULT_RADIUS_METRES = 12500
# A service whose first venue is further away than this was not found because
# that venue sits in a neighbouring town. ALISS has recorded a distant base,
# or the organisation is a GCFN member based outside the city. Every venue of
# that service stays in the directory.
DISTANT_BASE_KM = 20
# These networks list a centre in Glasgow and the same service across the
# country. Only the Glasgow centre belongs on this map.
GLASGOW_ONLY_NETWORKS = frozenset({
    "CAP Debt Help",
    "Community Spaces",
    "Gambling Support Service",
    "Social Bite Cafes",
})
PAGE_SIZE = 1000
MAX_PAGES = 50
DEFAULT_DELAY_SECONDS = 0.75
REQUEST_TIMEOUT_SECONDS = 60
MAX_ATTEMPTS = 3
# May 2026 UK ward boundaries. A venue point inside a ward supplies both the
# ward name and the local authority. Rows with no coordinates are left blank.
WARD_BOUNDARY_PATH = Path(
    "data_sources/WD_MAY_2026_UK_BGC_2047635963419899022.geojson"
)
# Source locations that are missing or outside Scotland. Coordinates are the
# postcode centroids; ward and local authority still come from the boundary file.
LOCATION_OVERRIDES = {
    "Roots to Recovery": {
        "postal_code": "G40 2HG",
        "latitude": 55.854592,
        "longitude": -4.230487,
    },
    "PDA Goes Green Community Fridge": {
        "postal_code": "G41 1QE",
        "latitude": 55.843233,
        "longitude": -4.263364,
    },
    # "13 Jura Drive" with no town was geocoded to Milton Keynes. This Jura Drive
    # is Old Kilpatrick. Coordinates are the G60 5EH postcode centroid.
    "Old Kilpatrick Food Parcels": {
        "postal_code": "G60 5EH",
        "locality": "Old Kilpatrick",
        "latitude": 55.917097,
        "longitude": -4.443570,
    },
}
_COORD_SUFFIX = re.compile(r"\s*\([+-]?\d+(?:\.\d+)?,\s*[+-]?\d+(?:\.\d+)?\)\s*$")
_LOCATION_COORD = re.compile(r"\s*\(([+-]?\d+(?:\.\d+)?),\s*([+-]?\d+(?:\.\d+)?)\)\s*$")
_POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", re.IGNORECASE)
_SERVICE_ID = re.compile(
    r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE,
)
USER_AGENT = (
    "glasgow-food-directory-scraper/1.0 "
    "(public directory export of the Glasgow Community Food Network map)"
)

# Radio buttons on the map, in page order. "money" is the value behind
# the map's "Money advice" label, stored here as "Money Advice" so it matches
# the other category names. "gcfn-member" is served mainly by memberslist.
MAP_CATEGORIES: list[tuple[str, str]] = [
    ("community-garden", "Community Garden"),
    ("food-delivery", "Food Delivery"),
    ("foodbank", "Foodbank"),
    ("free-meals", "Free Meals"),
    ("lunch-club", "Lunch Club"),
    ("community-cafe", "Community Cafe"),
    ("breakfast-club", "Breakfast Club"),
    ("allotments", "Allotments"),
    ("community-food-shops", "Community Food Shops"),
    ("community-food-education", "Community Food Education"),
    ("community-cooking", "Community Cooking"),
    ("community-growing", "Community Growing"),
    ("money", "Money Advice"),
    ("gcfn-member", "GCFN Member"),
]
# The "All" button's value is "food-and-nutrition, money". Money is already
# a radio category; this is the other half of that broader search.
BROAD_CATEGORIES = ["food-and-nutrition"]
FILTER_LABELS = dict(MAP_CATEGORIES)

ATTRIBUTION = (
    "ALISS service data is licensed under CC BY 4.0 "
    "(https://creativecommons.org/licenses/by/4.0/). "
    "Please attribute ALISS (A Local Information System for Scotland), "
    "https://www.aliss.org/. "
    "GCFN member records come from the public members list used by the "
    "Glasgow Community Food Network Find Local Food Services map "
    "(https://glasgowfood.net/)."
)

COLUMNS = [
    "name",
    "organisation",
    "categories",
    "category_slugs",
    "matched_map_filters",
    "description",
    "summary",
    "venue_name",
    "street_address",
    "locality",
    "region",
    "postal_code",
    "country",
    "latitude",
    "longitude",
    "ward",
    "local_authority",
    "formatted_address",
    "additional_locations",
    "location_count",
    "phone",
    "email",
    "url",
    "referral_url",
    "aliss_url",
    "facebook",
    "instagram",
    "twitter",
    "charity_number",
    "community_groups",
    "service_areas",
    "accessibility_features",
    "gcfn_member",
    "is_claimed",
    "last_updated",
    "last_reviewed",
    "id",
    "service_slug",
    "organisation_id",
    "sources",
    "attribution",
]

log = logging.getLogger("glasgow_food_directory")


def clean_text(value: object) -> str:
    """Flatten HTML entities and messy whitespace into a single readable string."""
    if value is None:
        return ""
    text = html.unescape(str(value)).replace("\xa0", " ")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def meaningful_text(value: object) -> str:
    """Drop placeholder addresses such as ', , ' that contain no letters or numbers."""
    text = clean_text(value)
    if not re.search(r"[\w]", text, flags=re.UNICODE):
        return ""
    return text


def norm(value: object) -> str:
    """Loose comparison key: lower case, punctuation removed, spaces collapsed."""
    text = clean_text(value).casefold()
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def as_float(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def yes_no(value: object) -> str:
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return ""


def prefer(current: str, new: str) -> str:
    """Keep the longer non-empty value so a later, fuller record can fill gaps."""
    current = current or ""
    new = new or ""
    if not current.strip():
        return new
    if not new.strip():
        return current
    return new if len(new) > len(current) else current


def prefer_flag(current: str, new: str) -> str:
    return current or new or ""


def prefer_newer(current: str, new: str) -> str:
    if not current:
        return new or ""
    if not new:
        return current
    return new if new > current else current


def is_selected(item: dict) -> bool:
    """ALISS category trees include unselected parents. Keep assigned labels only."""
    if "selected" not in item:
        return True
    return bool(item.get("selected"))


def collect_labels(items: object) -> list[str]:
    if not isinstance(items, list):
        return []
    labels: list[str] = []
    for item in items:
        if isinstance(item, str):
            text = clean_text(item)
        elif isinstance(item, dict) and is_selected(item):
            text = clean_text(item.get("name") or item.get("slug") or "")
        else:
            continue
        if text:
            labels.append(text)
    return labels


def join_unique(values: set[str]) -> str:
    return "; ".join(sorted(values, key=str.casefold))


def format_location(location: dict) -> str:
    address = meaningful_text(location.get("formatted_address"))
    lat = as_float(location.get("latitude"))
    lon = as_float(location.get("longitude"))
    if lat is not None and lon is not None:
        coords = f"({lat}, {lon})"
        return f"{address} {coords}".strip() if address else coords
    return address


class ServiceRecord:
    """One deduplicated directory row, built up as each query is merged in."""

    def __init__(self) -> None:
        self.id = ""
        self.service_slug = ""
        self.name = ""
        self.organisation = ""
        self.organisation_id = ""
        self.charity_number = ""
        self.description = ""
        self.summary = ""
        self.venue_name = ""
        self.street_address = ""
        self.locality = ""
        self.region = ""
        self.postal_code = ""
        self.country = ""
        self.latitude: float | None = None
        self.longitude: float | None = None
        self.formatted_address = ""
        self.additional_locations: set[str] = set()
        self.location_count = 0
        self.phone = ""
        self.email = ""
        self.url = ""
        self.referral_url = ""
        self.aliss_url = ""
        self.facebook = ""
        self.instagram = ""
        self.twitter = ""
        self.category_names: set[str] = set()
        self.category_slugs: set[str] = set()
        self.matched_filters: set[str] = set()
        self.community_groups: set[str] = set()
        self.service_areas: set[str] = set()
        self.accessibility_features: set[str] = set()
        self.gcfn_member = False
        self.is_claimed = ""
        self.last_updated = ""
        self.last_reviewed = ""
        self.sources: set[str] = set()

    def absorb(self, other: ServiceRecord) -> None:
        if not self.id:
            self.id = other.id
        self.service_slug = prefer(self.service_slug, other.service_slug)
        self.name = prefer(self.name, other.name)
        self.organisation = prefer(self.organisation, other.organisation)
        self.organisation_id = prefer(self.organisation_id, other.organisation_id)
        self.charity_number = prefer(self.charity_number, other.charity_number)
        self.description = prefer(self.description, other.description)
        self.summary = prefer(self.summary, other.summary)
        self.phone = prefer(self.phone, other.phone)
        self.email = prefer(self.email, other.email)
        self.url = prefer(self.url, other.url)
        self.referral_url = prefer(self.referral_url, other.referral_url)
        self.aliss_url = prefer(self.aliss_url, other.aliss_url)
        self.facebook = prefer(self.facebook, other.facebook)
        self.instagram = prefer(self.instagram, other.instagram)
        self.twitter = prefer(self.twitter, other.twitter)
        self.is_claimed = prefer_flag(self.is_claimed, other.is_claimed)
        self.last_updated = prefer_newer(self.last_updated, other.last_updated)
        self.last_reviewed = prefer_newer(self.last_reviewed, other.last_reviewed)
        self.category_names.update(other.category_names)
        self.category_slugs.update(other.category_slugs)
        self.matched_filters.update(other.matched_filters)
        self.community_groups.update(other.community_groups)
        self.service_areas.update(other.service_areas)
        self.accessibility_features.update(other.accessibility_features)
        self.sources.update(other.sources)
        self.gcfn_member = self.gcfn_member or other.gcfn_member
        self._absorb_place(other)

    def _absorb_place(self, other: ServiceRecord) -> None:
        if other.formatted_address and other.formatted_address != self.formatted_address:
            if self.formatted_address:
                self.additional_locations.add(other.formatted_address)
            else:
                self._copy_place(other)
        elif not self.formatted_address:
            self._copy_place(other)
        self.additional_locations.update(other.additional_locations)
        if self.formatted_address:
            self.additional_locations.discard(self.formatted_address)
        self.location_count = max(
            self.location_count,
            other.location_count,
            1 + len(self.additional_locations) if self.formatted_address else len(self.additional_locations),
        )

    def _copy_place(self, other: ServiceRecord) -> None:
        self.venue_name = other.venue_name
        self.street_address = other.street_address
        self.locality = other.locality
        self.region = other.region
        self.postal_code = other.postal_code
        self.country = other.country
        self.latitude = other.latitude
        self.longitude = other.longitude
        self.formatted_address = other.formatted_address

    def to_row(self) -> dict[str, object]:
        ordered_filters = [
            FILTER_LABELS[slug]
            for slug, _label in MAP_CATEGORIES
            if slug in self.matched_filters
        ]
        return {
            "name": self.name,
            "organisation": self.organisation,
            "categories": join_unique(self.category_names),
            "category_slugs": join_unique(self.category_slugs),
            "matched_map_filters": "; ".join(ordered_filters),
            "description": self.description,
            "summary": self.summary,
            "venue_name": self.venue_name,
            "street_address": self.street_address,
            "locality": self.locality,
            "region": self.region,
            "postal_code": self.postal_code,
            "country": self.country,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "formatted_address": self.formatted_address,
            "additional_locations": join_unique(self.additional_locations),
            "location_count": self.location_count,
            "phone": self.phone,
            "email": self.email,
            "url": self.url,
            "referral_url": self.referral_url,
            "aliss_url": self.aliss_url,
            "facebook": self.facebook,
            "instagram": self.instagram,
            "twitter": self.twitter,
            "charity_number": self.charity_number,
            "community_groups": join_unique(self.community_groups),
            "service_areas": join_unique(self.service_areas),
            "accessibility_features": join_unique(self.accessibility_features),
            "gcfn_member": "yes" if self.gcfn_member else "no",
            "is_claimed": self.is_claimed,
            "last_updated": self.last_updated,
            "last_reviewed": self.last_reviewed,
            "id": self.id,
            "service_slug": self.service_slug,
            "organisation_id": self.organisation_id,
            "sources": join_unique(self.sources),
            "attribution": ATTRIBUTION,
        }


class Directory:
    """Deduplicate by ALISS id, then by name plus primary address."""

    def __init__(self) -> None:
        self.records: list[ServiceRecord] = []
        self.by_id: dict[str, ServiceRecord] = {}
        self.by_exact: dict[tuple[str, str, str, str], ServiceRecord] = {}
        self.by_name_postcode: dict[tuple[str, str], list[ServiceRecord]] = {}

    def add(self, incoming: ServiceRecord) -> None:
        existing = self._find(incoming)
        if existing is None:
            self.records.append(incoming)
            self._index(incoming)
            return
        existing.absorb(incoming)
        self._index(existing)

    def _find(self, incoming: ServiceRecord) -> ServiceRecord | None:
        if incoming.id and incoming.id in self.by_id:
            return self.by_id[incoming.id]

        exact = exact_key(incoming)
        if exact and exact in self.by_exact:
            found = self.by_exact[exact]
            if incoming.id and found.id and incoming.id != found.id:
                return None
            return found

        name_postcode = name_postcode_key(incoming)
        if not name_postcode:
            return None
        for found in self.by_name_postcode.get(name_postcode, []):
            if incoming.id and found.id and incoming.id != found.id:
                continue
            if streets_compatible(incoming.street_address, found.street_address):
                return found
        return None

    def _index(self, record: ServiceRecord) -> None:
        if record.id:
            self.by_id[record.id] = record
        exact = exact_key(record)
        if exact:
            self.by_exact[exact] = record
        name_postcode = name_postcode_key(record)
        if name_postcode:
            bucket = self.by_name_postcode.setdefault(name_postcode, [])
            if record not in bucket:
                bucket.append(record)


def exact_key(record: ServiceRecord) -> tuple[str, str, str, str] | None:
    name = norm(record.name)
    if not name:
        return None
    street = norm(record.street_address)
    locality = norm(record.locality)
    postcode = norm(record.postal_code).replace(" ", "")
    # Without an address, include the organisation so two unnamed-location
    # services that share a title are not collapsed into one row.
    if not street and not postcode:
        return (name, norm(record.organisation), locality, "")
    return (name, street, locality, postcode)


def name_postcode_key(record: ServiceRecord) -> tuple[str, str] | None:
    name = norm(record.name)
    postcode = norm(record.postal_code).replace(" ", "")
    if not name or not postcode:
        return None
    return (name, postcode)


def streets_compatible(left: str, right: str) -> bool:
    a = norm(left)
    b = norm(right)
    if not a or not b:
        return True
    return a == b or a.startswith(b) or b.startswith(a)


def organisation_fields(service: dict) -> tuple[str, str, str]:
    organisation = service.get("organisation") or {}
    if isinstance(organisation, dict):
        return (
            clean_text(organisation.get("name")),
            clean_text(organisation.get("id")),
            clean_text(organisation.get("charity_number")),
        )
    if organisation:
        return clean_text(organisation), "", ""
    return "", "", ""


def service_to_record(service: dict, source: str, query_category: str) -> ServiceRecord | None:
    if not isinstance(service, dict):
        return None
    organisation_name, organisation_id, charity_number = organisation_fields(service)
    # Some GCFN member rows leave the service name blank and only fill the organisation.
    name = clean_text(service.get("name")) or organisation_name
    if not name:
        log.warning("Skipping a %s record with no name (category %s).", source, query_category)
        return None

    record = ServiceRecord()
    record.id = clean_text(service.get("id"))
    record.service_slug = clean_text(service.get("slug"))
    record.name = name
    record.organisation = organisation_name
    record.organisation_id = organisation_id
    record.charity_number = charity_number
    record.description = clean_text(service.get("description") or service.get("description_formatted"))
    record.summary = clean_text(service.get("summary"))
    record.phone = clean_text(service.get("phone"))
    record.email = clean_text(service.get("email"))
    record.url = clean_text(service.get("url"))
    record.referral_url = clean_text(service.get("referral_url"))
    record.aliss_url = clean_text(service.get("aliss_url") or service.get("permalink"))
    record.facebook = clean_text(service.get("facebook"))
    record.instagram = clean_text(service.get("instagram"))
    record.twitter = clean_text(service.get("twitter"))
    record.is_claimed = yes_no(service.get("is_claimed"))
    record.last_updated = clean_text(service.get("last_updated"))
    record.last_reviewed = clean_text(service.get("last_reviewed"))
    record.sources.add(source)

    for item in service.get("categories") or []:
        if not isinstance(item, dict) or not is_selected(item):
            continue
        label = clean_text(item.get("name"))
        slug = clean_text(item.get("slug"))
        if label:
            record.category_names.add(label)
        if slug:
            record.category_slugs.add(slug)

    # The radio button that returned this row is itself a category, including
    # when the payload's category list is thin (common on the members endpoint).
    if query_category in FILTER_LABELS:
        record.matched_filters.add(query_category)
        record.category_slugs.add(query_category)
        record.category_names.add(FILTER_LABELS[query_category])

    record.community_groups.update(collect_labels(service.get("community_groups")))
    record.service_areas.update(collect_labels(service.get("service_areas")))
    record.accessibility_features.update(collect_labels(service.get("accessibility_features")))

    if service.get("gcfn") or "gcfn-member" in record.category_slugs or source.startswith("GCFN"):
        record.gcfn_member = True

    _apply_locations(record, service.get("locations"))
    return record


def _apply_locations(record: ServiceRecord, locations: object) -> None:
    if not isinstance(locations, list):
        return
    usable = [loc for loc in locations if isinstance(loc, dict)]
    if not usable:
        return
    primary = next(
        (loc for loc in usable if as_float(loc.get("latitude")) is not None and as_float(loc.get("longitude")) is not None),
        usable[0],
    )
    record.venue_name = meaningful_text(primary.get("name"))
    record.street_address = meaningful_text(primary.get("street_address"))
    record.locality = meaningful_text(primary.get("locality"))
    record.region = meaningful_text(primary.get("region") or primary.get("state"))
    record.postal_code = meaningful_text(primary.get("postal_code"))
    record.country = meaningful_text(primary.get("country"))
    record.latitude = as_float(primary.get("latitude"))
    record.longitude = as_float(primary.get("longitude"))
    record.formatted_address = format_location(primary)
    record.location_count = len(usable)
    for location in usable:
        if location is primary:
            continue
        formatted = format_location(location)
        if formatted:
            record.additional_locations.add(formatted)


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
    return session


def request_json(
    session: requests.Session,
    url: str,
    params: dict[str, object],
    delay_seconds: float,
) -> dict:
    """GET one JSON page, pausing between attempts and retrying transient failures."""
    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        time.sleep(delay_seconds)
        try:
            response = session.get(url, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
            if response.status_code == 429 or response.status_code >= 500:
                raise requests.HTTPError(
                    f"HTTP {response.status_code} for {response.url}",
                    response=response,
                )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError(f"Expected a JSON object from {response.url}")
            return payload
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            wait = 2 ** attempt
            log.warning(
                "Request failed (attempt %s/%s) %s category=%s page=%s: %s. Waiting %ss.",
                attempt,
                MAX_ATTEMPTS,
                url,
                params.get("category"),
                params.get("page"),
                exc,
                wait,
            )
            time.sleep(wait)
    assert last_error is not None
    raise last_error


def fetch_category(
    session: requests.Session,
    url: str,
    source: str,
    category: str,
    radius: int,
    delay_seconds: float,
) -> tuple[list[dict], dict | None, dict[str, object]]:
    """Follow ALISS-style pagination until count is exhausted or a page repeats."""
    collected: list[dict] = []
    seen_signatures: set[str] = set()
    meta: dict | None = None
    reported_count: object = ""
    pages = 0
    status = "ok"

    for page in range(1, MAX_PAGES + 1):
        params = {
            "lat": LATITUDE,
            "ln": LONGITUDE,
            "q": "",
            "category": category,
            "postcode": POSTCODE,
            "page_size": PAGE_SIZE,
            "radius": radius,
            "format": "json",
            "page": page,
        }
        try:
            payload = request_json(session, url, params, delay_seconds)
        except (requests.RequestException, ValueError) as exc:
            status = f"partial: {exc}" if collected else f"failed: {exc}"
            log.error("%s category=%s stopped on page %s: %s", source, category, page, exc)
            break

        pages = page
        if meta is None and isinstance(payload.get("meta"), dict):
            meta = payload["meta"]

        data = payload.get("data") or []
        if not isinstance(data, list):
            status = "failed: response data was not a list"
            log.error("%s category=%s page=%s did not return a list.", source, category, page)
            break

        reported_count = payload.get("count") if payload.get("count") is not None else ""
        if payload.get("error") and not data:
            status = f"failed: {payload.get('error')}"
            log.warning("%s category=%s reported an API error: %s", source, category, payload.get("error"))
            break
        if not data:
            break

        signature = page_signature(data[0])
        if signature in seen_signatures:
            log.warning(
                "%s category=%s repeated page %s; stopping so a stuck 'next' link cannot loop.",
                source,
                category,
                page,
            )
            count_value = payload.get("count")
            if isinstance(count_value, int) and len(collected) < count_value:
                status = "partial: repeated page before the reported count was reached"
            break
        seen_signatures.add(signature)
        collected.extend(item for item in data if isinstance(item, dict))

        # Stop once we have the reported total. If the count says more rows
        # remain, request the next page even when `next` is missing. A repeated
        # first record, an empty page, or MAX_PAGES ends that follow-up.
        count_value = payload.get("count")
        if isinstance(count_value, int) and len(collected) >= count_value:
            break
        count_says_more = isinstance(count_value, int) and len(collected) < count_value
        if not payload.get("next") and not count_says_more:
            break

    log.info(
        "%s category=%s pages=%s returned=%s reported_count=%s status=%s",
        source,
        category,
        pages,
        len(collected),
        reported_count,
        status,
    )
    stats = {
        "endpoint": source,
        "category": category,
        "reported_count": reported_count,
        "records_returned": len(collected),
        "pages_fetched": pages,
        "status": status,
    }
    return collected, meta, stats


def page_signature(service: dict) -> str:
    service_id = clean_text(service.get("id"))
    if service_id:
        return f"id:{service_id}"
    locations = service.get("locations") or []
    postcode = ""
    if isinstance(locations, list) and locations and isinstance(locations[0], dict):
        postcode = clean_text(locations[0].get("postal_code"))
    return f"name:{norm(service.get('name'))}|{norm(postcode)}"


def collect_directory(
    radius: int,
    delay_seconds: float,
) -> tuple[Directory, dict | None, list[dict[str, object]]]:
    directory = Directory()
    query_log: list[dict[str, object]] = []
    attribution_meta: dict | None = None
    session = build_session()
    categories = [slug for slug, _label in MAP_CATEGORIES] + BROAD_CATEGORIES
    endpoints = [(ALISS_URL, "ALISS"), (MEMBERS_URL, "GCFN members list")]

    for url, source in endpoints:
        for category in categories:
            services, meta, stats = fetch_category(
                session, url, source, category, radius, delay_seconds
            )
            query_log.append(stats)
            if attribution_meta is None and meta:
                attribution_meta = meta
            for service in services:
                record = service_to_record(service, source, category)
                if record is not None:
                    directory.add(record)
    return directory, attribution_meta, query_log


def directory_frame(directory: Directory, radius_metres: int = DEFAULT_RADIUS_METRES) -> pd.DataFrame:
    rows = [record.to_row() for record in directory.records]
    frame = pd.DataFrame(rows, columns=COLUMNS)
    if frame.empty:
        return frame
    frame = apply_location_overrides(frame)
    frame = expand_locations(frame)
    frame = assign_admin_geography(frame)
    frame = within_search_radius(frame, radius_metres)
    frame = frame.sort_values(by="name", key=lambda series: series.str.casefold(), kind="mergesort")
    return frame.reset_index(drop=True)


def within_search_radius(frame: pd.DataFrame, radius_metres: int = DEFAULT_RADIUS_METRES) -> pd.DataFrame:
    """Keep Glasgow venues, and the two kinds of service that belong outside the city.

    A neighbouring venue inside the search radius is dropped when it is outside
    Glasgow City. Rows with no coordinates stay. A service whose recorded base
    is more than 20 km away is kept in full, as is a GCFN member based outside
    the city.
    """
    limit_km = radius_metres / 1000
    distances = [
        _distance_from_centre_km(latitude, longitude)
        for latitude, longitude in zip(frame["latitude"], frame["longitude"], strict=True)
    ]
    distant_bases = {
        _service_base_id(service_id)
        for service_id, distance in zip(frame["id"], distances, strict=True)
        if _is_recorded_base(service_id) and distance is not None and distance > DISTANT_BASE_KM
    }
    keep = []
    for service_id, distance, authority, member in zip(
        frame["id"], distances, frame["local_authority"], frame["gcfn_member"], strict=True
    ):
        text = "" if service_id is None or (isinstance(service_id, float) and pd.isna(service_id)) else str(service_id).strip()
        unkeyed_distant = text == "" and distance is not None and distance > DISTANT_BASE_KM
        distant_service = _service_base_id(service_id) in distant_bases or unkeyed_distant
        in_glasgow = _is_glasgow_authority(authority)
        member_outside = _is_gcfn_member(member) and not in_glasgow and distance is not None and distance <= limit_km
        keep.append(distance is None or in_glasgow or distant_service or member_outside)
    kept = frame.loc[keep].copy()
    return _drop_national_network_venues(kept)


def _drop_national_network_venues(frame: pd.DataFrame) -> pd.DataFrame:
    """Keep only the Glasgow centre of a network that already has one."""
    names = frame["name"].map(lambda value: "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value).strip())
    in_glasgow = frame["local_authority"].map(_is_glasgow_authority)
    drop = pd.Series(False, index=frame.index)
    for network in GLASGOW_ONLY_NETWORKS:
        rows = names.eq(network)
        if rows.any() and in_glasgow[rows].any():
            drop = drop | (rows & ~in_glasgow)
    return frame.loc[~drop].copy()


def _is_glasgow_authority(value: object) -> bool:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return False
    return str(value).strip() == "Glasgow City"


def _is_gcfn_member(value: object) -> bool:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return False
    return str(value).strip().lower() == "yes"


def _is_recorded_base(value: object) -> bool:
    """True for the original venue row, which keeps the service id with no location suffix."""
    text = "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value).strip()
    return bool(text) and text == _service_base_id(value)


def _distance_from_centre_km(latitude: object, longitude: object) -> float | None:
    lat = as_float(latitude)
    lon = as_float(longitude)
    if lat is None or lon is None or math.isnan(lat) or math.isnan(lon):
        return None
    earth_km = 6371.0088
    phi1 = math.radians(LATITUDE)
    phi2 = math.radians(lat)
    dphi = math.radians(lat - LATITUDE)
    dlmb = math.radians(lon - LONGITUDE)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2) ** 2
    return 2 * earth_km * math.asin(math.sqrt(a))


def expand_locations(frame: pd.DataFrame) -> pd.DataFrame:
    """Give every venue its own row. The source record keeps the first venue on the row and the rest in additional_locations."""
    expanded = frame.copy()
    used_ids = set(expanded["id"].dropna().astype(str))
    seen: dict[str, set[tuple]] = {}
    for _, row in expanded.iterrows():
        base = _service_base_id(row["id"])
        seen.setdefault(base, set()).add(_place_key(row["latitude"], row["longitude"], row["formatted_address"]))

    added: list[pd.Series] = []
    for _, row in expanded.iterrows():
        text = row["additional_locations"] if isinstance(row["additional_locations"], str) else ""
        if not text.strip():
            continue
        base = _service_base_id(row["id"])
        if str(row["id"]).strip() != base:
            continue
        for part in text.split(";"):
            fragment = part.strip()
            if not fragment:
                continue
            address, postcode, latitude, longitude = _parse_location_fragment(fragment)
            key = _place_key(latitude, longitude, fragment)
            if key in seen.setdefault(base, set()):
                continue
            seen[base].add(key)
            copy = row.copy()
            copy["id"] = _next_location_id(base, used_ids)
            copy["venue_name"] = ""
            copy["street_address"] = address
            copy["locality"] = ""
            copy["postal_code"] = postcode
            copy["latitude"] = latitude
            copy["longitude"] = longitude
            copy["country"] = "GB" if latitude is not None else copy["country"]
            copy["ward"] = ""
            copy["local_authority"] = ""
            copy["formatted_address"] = fragment
            copy["additional_locations"] = ""
            copy["location_count"] = 1
            added.append(copy)
    if added:
        expanded = pd.concat([expanded, pd.DataFrame(added)], ignore_index=True)
    bases = expanded["id"].map(_service_base_id)
    counts = bases.value_counts()
    for idx, row in expanded.loc[bases.map(counts).gt(1)].iterrows():
        if str(row["id"]).strip() != _service_base_id(row["id"]):
            continue
        formatted = row["formatted_address"] if isinstance(row["formatted_address"], str) else ""
        primary_address, primary_postcode, _, _ = _parse_location_fragment(formatted)
        if primary_address:
            expanded.at[idx, "street_address"] = primary_address
            expanded.at[idx, "locality"] = ""
            if primary_postcode:
                expanded.at[idx, "postal_code"] = primary_postcode
    expanded["street_address"] = expanded["street_address"].map(
        lambda value: _tidy_address(value) if isinstance(value, str) else value
    )
    expanded["additional_locations"] = ""
    expanded["location_count"] = 1
    return expanded


def _service_base_id(value: object) -> str:
    text = "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value).strip()
    match = _SERVICE_ID.match(text)
    return match.group(1) if match else text


def _place_key(latitude: object, longitude: object, address: object) -> tuple:
    lat = as_float(latitude)
    lon = as_float(longitude)
    if lat is not None and lon is not None:
        return ("xy", round(lat, 5), round(lon, 5))
    text = "" if address is None or (isinstance(address, float) and pd.isna(address)) else str(address)
    return ("addr", re.sub(r"\s+", " ", text).casefold())


def _parse_location_fragment(fragment: str) -> tuple[str, str, float | None, float | None]:
    match = _LOCATION_COORD.search(fragment)
    latitude = longitude = None
    address = fragment
    if match:
        latitude = float(match.group(1))
        longitude = float(match.group(2))
        address = fragment[: match.start()].strip(" ,")
    postcode = ""
    found = list(_POSTCODE.finditer(address))
    if found:
        last = found[-1]
        compact = re.sub(r"\s+", "", last.group(1).upper())
        postcode = f"{compact[:-3]} {compact[-3:]}"
        if address[last.end():].strip(" ,") == "":
            address = address[: last.start()].strip(" ,")
    return _tidy_address(address), postcode, latitude, longitude


def _tidy_address(value: str) -> str:
    text = re.sub(r",\s*,+", ", ", value)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip(" ,")


def _next_location_id(base: str, used: set[str]) -> str:
    number = 2
    while True:
        candidate = f"{base}-{number}"
        if candidate not in used:
            used.add(candidate)
            return candidate
        number += 1


def apply_location_overrides(frame: pd.DataFrame) -> pd.DataFrame:
    """Replace a few known bad or missing venue locations using their postcode."""
    corrected = frame.copy()
    for name, fix in LOCATION_OVERRIDES.items():
        mask = corrected["name"].astype(str).str.strip().eq(name)
        if not mask.any():
            continue
        corrected.loc[mask, "latitude"] = fix["latitude"]
        corrected.loc[mask, "longitude"] = fix["longitude"]
        corrected.loc[mask, "postal_code"] = fix["postal_code"]
        corrected.loc[mask, "country"] = "GB"
        if fix.get("locality"):
            corrected.loc[mask, "locality"] = fix["locality"]
        corrected.loc[mask, "formatted_address"] = corrected.loc[mask, "formatted_address"].map(
            lambda value, postcode=fix["postal_code"], latitude=fix["latitude"], longitude=fix["longitude"]: (
                _address_with_postcode(value, postcode, latitude, longitude)
            )
        )
        log.info("Set %s from postcode %s.", name, fix["postal_code"])
    return corrected


def _address_with_postcode(value: object, postcode: str, latitude: float, longitude: float) -> str:
    text = "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)
    text = _COORD_SUFFIX.sub("", text).strip(" ,")
    if postcode not in text:
        text = f"{text}, {postcode}" if text else postcode
    return f"{text} ({latitude}, {longitude})"


def assign_admin_geography(
    frame: pd.DataFrame,
    boundaries: Path = WARD_BOUNDARY_PATH,
) -> pd.DataFrame:
    """Fill ward and local_authority from the venue latitude and longitude."""
    located = frame.copy()
    located["ward"] = ""
    located["local_authority"] = ""
    if not boundaries.exists():
        log.warning("Ward boundaries not found at %s. Ward and local authority were left blank.", boundaries)
        return located

    has_point = located["latitude"].notna() & located["longitude"].notna()
    if not has_point.any():
        log.info("No venue coordinates, so ward and local authority were left blank.")
        return located

    import geopandas as gpd

    points = gpd.GeoDataFrame(
        located.loc[has_point, ["latitude", "longitude"]],
        geometry=gpd.points_from_xy(
            located.loc[has_point, "longitude"],
            located.loc[has_point, "latitude"],
        ),
        crs="EPSG:4326",
    )
    wards = gpd.read_file(boundaries)[["WD26NM", "LAD26NM", "geometry"]]
    matched = _points_in_wards(points, wards, "within")
    still_open = matched["WD26NM"].isna()
    if still_open.any():
        # A point sitting on a boundary is not "within" either polygon.
        on_edge = _points_in_wards(points.loc[still_open], wards, "intersects")
        matched.loc[on_edge.index, ["WD26NM", "LAD26NM"]] = on_edge[["WD26NM", "LAD26NM"]]

    located.loc[matched.index, "ward"] = matched["WD26NM"].fillna("").astype(str).replace({"nan": ""})
    located.loc[matched.index, "local_authority"] = matched["LAD26NM"].fillna("").astype(str).replace({"nan": ""})
    placed = int((located["ward"] != "").sum())
    log.info(
        "Placed %s of %s venues with coordinates into a ward. %s venues have no coordinates.",
        placed,
        int(has_point.sum()),
        int((~has_point).sum()),
    )
    return located


def _points_in_wards(points, wards, predicate: str):
    joined = points.sjoin(wards, how="left", predicate=predicate)
    joined = joined[~joined.index.duplicated(keep="first")]
    return joined[["WD26NM", "LAD26NM"]]


def attribution_frame(meta: dict | None, generated_at: str, radius: int) -> pd.DataFrame:
    rows: list[tuple[str, object]] = [
        ("Generated (UTC)", generated_at),
        ("Map page", MAP_PAGE),
        ("ALISS endpoint", ALISS_URL),
        ("GCFN members endpoint", MEMBERS_URL),
        ("Licence", "Creative Commons Attribution 4.0 International (CC BY 4.0)"),
        ("Licence URL", "https://creativecommons.org/licenses/by/4.0/"),
        ("Please attribute", "ALISS (A Local Information System for Scotland), https://www.aliss.org/"),
        ("Search postcode", POSTCODE),
        ("Latitude", LATITUDE),
        ("Longitude", LONGITUDE),
        ("Radius (metres)", radius),
        ("Page size", PAGE_SIZE),
        ("Note", ATTRIBUTION),
    ]
    licence = (meta or {}).get("licence")
    if licence:
        rows.append(("Licence URL returned by ALISS", licence))
    for entry in (meta or {}).get("attribution") or []:
        if isinstance(entry, dict):
            rows.append((clean_text(entry.get("text")) or "Attribution", clean_text(entry.get("url"))))
        else:
            rows.append(("Attribution", clean_text(entry)))
    return pd.DataFrame(rows, columns=["item", "detail"])


def write_outputs(
    frame: pd.DataFrame,
    queries: pd.DataFrame,
    attribution: pd.DataFrame,
    output_dir: Path,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "glasgow_food_directory.csv"
    xlsx_path = output_dir / "glasgow_food_directory.xlsx"

    frame.to_csv(csv_path, index=False, encoding="utf-8-sig")

    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        frame.to_excel(writer, index=False, sheet_name="Directory")
        attribution.to_excel(writer, index=False, sheet_name="Attribution")
        queries.to_excel(writer, index=False, sheet_name="Queries")
        _format_sheet(writer.sheets["Directory"], wide=False)
        _format_sheet(writer.sheets["Attribution"], wide=True)
        _format_sheet(writer.sheets["Queries"], wide=False)
    return csv_path, xlsx_path


def _format_sheet(worksheet, wide: bool) -> None:
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    cap = 80 if wide else 46
    for column in worksheet.columns:
        letter = column[0].column_letter
        width = 0
        for cell in column[:80]:
            if cell.value is not None:
                width = max(width, min(len(str(cell.value)), cap))
        worksheet.column_dimensions[letter].width = max(12, width + 2)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export the Glasgow Community Food Network local food directory to CSV and Excel."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="Folder for glasgow_food_directory.csv and .xlsx (default: output).",
    )
    parser.add_argument(
        "--radius",
        type=int,
        default=DEFAULT_RADIUS_METRES,
        help=f"Search radius in metres (default: {DEFAULT_RADIUS_METRES}). The map page uses 10000.",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_DELAY_SECONDS,
        help=f"Seconds to wait before each request (default: {DEFAULT_DELAY_SECONDS}).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.radius <= 0:
        log.error("--radius must be a positive number of metres.")
        return 2
    if args.delay < 0:
        log.error("--delay cannot be negative.")
        return 2

    log.info(
        "Collecting directory around %s (%s, %s), radius %sm.",
        POSTCODE,
        LATITUDE,
        LONGITUDE,
        args.radius,
    )
    directory, meta, query_log = collect_directory(args.radius, args.delay)
    generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    frame = directory_frame(directory, args.radius)
    queries = pd.DataFrame(query_log)
    attribution = attribution_frame(meta, generated_at, args.radius)
    csv_path, xlsx_path = write_outputs(frame, queries, attribution, args.output_dir)

    failures = [row for row in query_log if str(row.get("status", "")).startswith("failed")]
    gcfn_rows = int((frame["gcfn_member"] == "yes").sum()) if not frame.empty else 0
    log.info("Unique services: %s. GCFN member flag: %s.", len(frame), gcfn_rows)
    log.info("Wrote %s", csv_path.resolve())
    log.info("Wrote %s", xlsx_path.resolve())
    if failures:
        log.warning("%s category request(s) failed. See the Queries sheet.", len(failures))
    if frame.empty:
        log.error("No services were exported.")
        return 1
    return 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    sys.exit(main())
