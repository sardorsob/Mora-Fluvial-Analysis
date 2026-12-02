"""Offline checks for date boundaries, provider payloads, and partial runs."""

from datetime import date
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from fluvial_seismology.scripts.processing import download_weather as weather


class WeatherDownloadTests(unittest.TestCase):
    def products(self):
        return weather.requests_for_window(
            date(2024, 8, 8), date(2024, 8, 11), date(2024, 8, 9), weather.SOURCES
        )

    def test_request_dates_preserve_target_and_limit_future(self):
        mora, _, noaa, _, gauge = self.products()
        self.assertEqual(mora["requested_end"], "2024-08-11")
        self.assertEqual(mora["fetch_start"], "2024-08-05")
        self.assertEqual(noaa["fetch_start"], "2024-08-05")
        self.assertEqual(gauge["fetch_start"], "2024-08-08")
        self.assertTrue(all(item["fetch_end"] == "2024-08-09" for item in self.products()))
        self.assertEqual(weather.requests_for_window(
            date(2026, 12, 2), date(2026, 12, 31), date(2026, 12, 1), weather.SOURCES
        ), [])
        with self.assertRaises(ValueError):
            weather.requests_for_window(
                date(2026, 12, 31), date(2026, 12, 2), date(2026, 12, 1), weather.SOURCES
            )

    def test_csv_payload_headers_and_station(self):
        mora, _, noaa, _, _ = self.products()
        body = b"GMT Datetime,Local Datetime,Precipitation\n2024-08-08 07:00,2024-08-08 00:00,\n"
        self.assertEqual(weather.response_rows(body, mora), 1)
        with self.assertRaises(ValueError):
            weather.response_rows(b"<html>access denied</html>", mora)
        with self.assertRaises(ValueError):
            weather.response_rows(b"STATION,DATE\nMISS,2024-08-08\n", noaa)

    def test_usgs_checks_scope_and_pagination(self):
        gauge = self.products()[-1]
        payload = {
            "type": "FeatureCollection",
            "features": [{"properties": {
                "monitoring_location_id": gauge["station"], "parameter_code": "00060",
                "statistic_id": "00003", "time": "2024-08-08", "value": "516",
            }}],
        }
        self.assertEqual(weather.response_rows(json.dumps(payload).encode(), gauge), 1)
        with self.assertRaises(ValueError):
            weather.response_rows(json.dumps(dict(payload, links=[{"rel": "next"}])).encode(), gauge)
        payload["features"][0]["properties"]["time"] = "2024-08-10"
        with self.assertRaises(ValueError):
            weather.response_rows(json.dumps(payload).encode(), gauge)

    def test_failed_source_does_not_discard_successful_export(self):
        mora, _, noaa, _, _ = self.products()
        body = f'STATION,DATE,PRCP\n{noaa["station"]},2024-08-08,\n'.encode()
        response = io.BytesIO(body)
        response.headers = {"Content-Type": "text/csv"}
        denied = HTTPError(mora["url"], 403, "Forbidden", None, None)
        with TemporaryDirectory() as folder:
            output = Path(folder) / "raw"
            with patch.object(weather, "urlopen", side_effect=[denied, response]):
                failure, success = weather.collect([mora, noaa], output)
            self.assertEqual(failure["error"], "HTTP 403")
            self.assertFalse((output / mora["path"]).exists())
            self.assertEqual((output / noaa["path"]).read_bytes(), body)
            self.assertEqual(success["sha256"], hashlib.sha256(body).hexdigest())
            with self.assertRaises(FileExistsError):
                weather.collect([mora], output)
