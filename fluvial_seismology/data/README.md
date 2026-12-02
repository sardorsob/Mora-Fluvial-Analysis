# Seismic data

No waveform recordings are included. The inventory contains only column headings. Add authorized input locations and provenance when recordings become available.

The migrated path expressions use the following local conventions:

- `raw/seismic_data/NO<station>/<channel>/`: node waveform files.
- `raw/infrasound_data/<station>/`: infrasound recordings.
- `raw/instrument_metadata/`: instrument-response XML.
- Other `raw/` directories: calibration and original-node recordings, as specified by the selected notebook's input cells.
- `processed/downloaded_waveforms/`: waveform files downloaded and resampled by the acquisition examples.
- `processed/staging/`: working copies for the file-formatting notebook's move/copy/rollback operations.
- Other `processed/` directories: renamed/calibrated input files referenced by the source workflows.

Preserve original field recordings and filenames. Review each notebook's chosen station, channel, period, and file patterns before running. Use `examples/` only for small documented examples suitable for Git. Raw/processed data are ignored; their approved storage location can be recorded in [inventory.csv](inventory.csv).

## Weather and river discharge

The [collector](../scripts/processing/download_weather.py) saves original responses and a manifest with station IDs, requested dates, download status, row counts and checksums. The default study periods are inclusive.

| Year | Start | End |
| --- | --- | --- |
| 2023 | May 12 | September 18 |
| 2024 | June 6 | September 26 |
| 2025 | April 25 | November 25 |
| 2026 | May 20 | December 31 |

From the repository root, preview the full collection or request a short pilot.

```sh
python -m fluvial_seismology.scripts.processing.download_weather --plan
python -m fluvial_seismology.scripts.processing.download_weather \
  --dates 2024-08-08 2024-08-11 \
  --output fluvial_seismology/data/raw/weather_pilot
```

Use a new output directory. Repeat `--year` or `--source` to select specific years and feeds. Weather requests include the three days before each study period. The collector keeps the original end date in the manifest and caps requests at the last completed Pacific day.

| Feed | Data |
| --- | --- |
| [Mount Rainier Geology](https://waterdata.morageology.com/plotbuilder.php) | Longmire `MORAWXLM` and Paradise `OSOPVC` station CSVs with UTC and local timestamps. Both exports returned HTTP 403 in the pilot. |
| [NOAA daily summaries](https://www.ncei.noaa.gov/access/search/datasets/daily-summaries/) | Longmire `USC00454764` and Paradise Ranger Station `USC00456898`. Daily precipitation, minimum and maximum temperature, snowfall, snow depth, and available flags. |
| [USGS Nisqually River near National](https://waterdata.usgs.gov/monitoring-location/USGS-12082500/) | Daily mean discharge in ft³/s for gauge context. The pilot worked without a key. Set `USGS_API_KEY` if needed for the USGS request limit. |

Each source stays separate. The collector preserves provider timestamps and blank values. Daily weather has daily resolution. Gauge discharge describes the USGS station, which is distinct from the salt-trial reaches. Check coverage before aligning any series with seismic records.

A failed or empty request gives a nonzero exit status. Successful downloads from the same run remain available and the manifest lists each outcome. To retrieve the two verified feeds without requesting MORA exports, use `--source noaa --source usgs`.
