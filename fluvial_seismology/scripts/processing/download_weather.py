"""Download source weather and gauge records for the seismic study periods."""

import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


WINDOWS = {
    2023: (date(2023, 5, 12), date(2023, 9, 18)),
    2024: (date(2024, 6, 6), date(2024, 9, 26)),
    2025: (date(2025, 4, 25), date(2025, 11, 25)),
    2026: (date(2026, 5, 20), date(2026, 12, 31)),
}
PACIFIC = ZoneInfo("America/Los_Angeles")
SOURCES = ("mora", "noaa", "usgs")
MAX_RESPONSE_BYTES = 10 * 1024 * 1024


def requests_for_window(start, end, last_day, sources):
    """Plan one request per station and product, retaining the target dates."""
    if start > end:
        raise ValueError("Start date must be on or before end date.")
    effective_end = min(end, last_day)
    if effective_end < start:
        return []

    requests = (
        ("mora", "longmire", "MORAWXLM", "csv"),
        ("mora", "paradise", "OSOPVC", "csv"),
        ("noaa", "longmire", "USC00454764", "csv"),
        ("noaa", "paradise", "USC00456898", "csv"),
        ("usgs", "nisqually_near_national", "USGS-12082500", "json"),
    )
    products = []
    for source, site, station, extension in requests:
        if source not in sources:
            continue
        fetch_start = start if source == "usgs" else start - timedelta(days=3)
        if source == "mora":
            endpoint = "https://waterdata.morageology.com/csv.php"
            query = dict(g=station, s=fetch_start, e=effective_end)
        elif source == "noaa":
            endpoint = "https://www.ncei.noaa.gov/access/services/data/v1"
            query = dict(
                dataset="daily-summaries", stations=station, startDate=fetch_start,
                endDate=effective_end, dataTypes="PRCP,TMAX,TMIN,SNOW,SNWD",
                includeAttributes="true", units="metric", format="csv",
            )
        else:
            endpoint = "https://api.waterdata.usgs.gov/ogcapi/v1/collections/daily/items"
            query = dict(
                f="json", monitoring_location_id=station, parameter_code="00060",
                statistic_id="00003", time=f"{fetch_start}/{effective_end}", limit=1000,
            )
        products.append(dict(
            source=source, site=site, station=station, requested_start=str(start),
            requested_end=str(end), fetch_start=str(fetch_start), fetch_end=str(effective_end),
            path=f"{source}/{site}/{start}_{end}.{extension}",
            url=f"{endpoint}?{urlencode(query)}",
        ))
    return products


def response_rows(body, product):
    """Check the provider payload and count rows without changing source bytes."""
    source = product["source"]
    if source == "usgs":
        payload = json.loads(body)
        if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
            raise ValueError("Expected a USGS FeatureCollection.")
        features = payload["features"]
        if any(link.get("rel") == "next" for link in payload.get("links", [])):
            raise ValueError("USGS response has another page. Request a shorter window.")
        for feature in features:
            row = feature["properties"]
            if (row["monitoring_location_id"], row["parameter_code"], row["statistic_id"]) != (
                product["station"], "00060", "00003"
            ):
                raise ValueError("USGS response contains a different station or measurement.")
            if not product["fetch_start"] <= row["time"] <= product["fetch_end"]:
                raise ValueError("USGS response contains a day outside the request.")
        return len(features)

    headers = {"GMT Datetime", "Local Datetime"} if source == "mora" else {"STATION", "DATE"}
    reader = csv.reader(io.StringIO(body.decode("utf-8-sig")))
    for header in reader:
        header = [value.strip() for value in header]
        if headers.issubset(header):
            break
    else:
        raise ValueError(f"Expected {source.upper()} CSV headers: {', '.join(sorted(headers))}.")

    if source == "noaa":
        station_column, date_column = header.index("STATION"), header.index("DATE")
    rows = 0
    for row in reader:
        if not row or not any(value.strip() for value in row):
            continue
        if len(row) != len(header):
            raise ValueError("CSV row width differs from the header.")
        if source == "noaa":
            if row[station_column] != product["station"]:
                raise ValueError("NOAA response contains a different station.")
            if not product["fetch_start"] <= row[date_column] <= product["fetch_end"]:
                raise ValueError("NOAA response contains a day outside the request.")
        rows += 1
    return rows


def collect(products, output):
    """Write successful responses and a receipt that records unsuccessful sources."""
    output.mkdir(parents=True)
    results = []
    for product in products:
        result = dict(product)
        request = Request(product["url"])
        if product["source"] == "usgs" and (key := os.environ.get("USGS_API_KEY")):
            request.add_unredirected_header("X-Api-Key", key)
        try:
            with urlopen(request, timeout=30) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
                result["content_type"] = response.headers.get("Content-Type")
            if len(body) > MAX_RESPONSE_BYTES:
                raise ValueError("Response exceeds the download limit. Request a shorter window.")
            count = response_rows(body, product)
            if count:
                target = output / product["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(body)
                result.update(status="downloaded", rows=count, sha256=hashlib.sha256(body).hexdigest())
            else:
                result.update(status="empty", rows=0)
        except HTTPError as error:
            result.update(status="failed", error=f"HTTP {error.code}")
        except (URLError, TimeoutError, csv.Error, ValueError, TypeError, KeyError) as error:
            result.update(status="failed", error=str(error))
        results.append(result)
        print(f'{product["source"]}/{product["site"]} {product["requested_start"]}: '
              f'{result["status"]} ({result.get("rows", result.get("error"))})', file=sys.stderr)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    windows = parser.add_mutually_exclusive_group()
    windows.add_argument("--year", action="append", type=int, choices=WINDOWS)
    windows.add_argument("--dates", nargs=2, type=date.fromisoformat, metavar=("START", "END"))
    parser.add_argument("--source", action="append", choices=SOURCES, help="Repeat to select multiple sources.")
    parser.add_argument("--output", type=Path, help="New output directory for this run.")
    parser.add_argument("--plan", action="store_true", help="Print requests without downloading.")
    args = parser.parse_args()
    if not args.plan and args.output is None:
        parser.error("--output is required unless using --plan")

    selected = [args.dates] if args.dates else [WINDOWS[year] for year in dict.fromkeys(args.year or WINDOWS)]
    last_day = datetime.now(PACIFIC).date() - timedelta(days=1)
    try:
        products = [
            product for start, end in selected
            for product in requests_for_window(start, end, last_day, args.source or SOURCES)
        ]
    except ValueError as error:
        parser.error(str(error))
    if not products:
        parser.error("No requested window includes a completed Pacific calendar day.")

    receipt = dict(
        planned_at_utc=datetime.now(timezone.utc).isoformat(),
        date_convention="Inclusive request dates. Latest requested observation day is capped at yesterday in America/Los_Angeles.",
        windows=[dict(start=str(start), end=str(end)) for start, end in selected],
    )
    if args.plan:
        print(json.dumps(dict(receipt, requests=products), indent=2))
        return 0

    try:
        results = collect(products, args.output)
    except FileExistsError:
        parser.error("Output directory already exists. Choose a new directory.")
    (args.output / "manifest.json").write_text(
        json.dumps(dict(receipt, requests=results), indent=2) + "\n", encoding="utf-8"
    )
    return int(any(item["status"] != "downloaded" for item in results))


if __name__ == "__main__":
    raise SystemExit(main())
