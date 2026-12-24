# Fluvial seismology

Use these workflows to prepare seismic waveforms, compare instrument and hammer recordings, and explore how river flow and sediment transport contribute to seismic spectra. Bring your own waveform files and station metadata.

## Notebook guide

| Folder and notebook | Purpose |
| --- | --- |
| [Download waveforms](notebooks/preparation/download_waveforms.ipynb) | Download the selected historical waveform interval over the network. |
| [Organize miniSEED files](notebooks/preparation/format_mseed_files.ipynb) | Rename, move, or copy working files. Includes rollback options. |
| [Clip miniSEED recordings](notebooks/preparation/clip_miniseed.ipynb) | Extract shorter waveform windows from local recordings. |
| [Compare calibration recordings](notebooks/instrument_calibration/instrument_calibration.ipynb) | Compare waveforms and spectrograms from calibration recordings. |
| [Pick hammer arrivals in R](notebooks/instrument_calibration/pick_hammer_arrivals_r.ipynb) | Explore automatic first-arrival picking with STA/LTA and kurtosis. Requires R and rpy2. |
| [1. Classical hammer picker](notebooks/instrument_calibration/pick_hammer_arrivals.ipynb) | Start here. See what changed from the R approach, find an onset and check the sign of a paired lag. |
| [2. Train a timing CNN](notebooks/instrument_calibration/train_hammer_cnn.ipynb) | Train on one recording group and compare the predicted times with saved marks on another. |
| [3. Selective hybrid picker](notebooks/instrument_calibration/pick_hammer_hybrid.ipynb) | Compare classical and CNN timing with a rule that uses the CNN only for unresolved arrivals. |
| [Test arrival pickers](notebooks/instrument_calibration/test_arrival_pickers.ipynb) | Compare candidate arrival picking methods on example shot recordings. |
| [Estimate Green’s function velocities](notebooks/instrument_calibration/estimate_greens_velocities.ipynb) | Compare manually marked arrivals and estimate velocities from travel times and distances. |
| [Estimate N11 hammer P-wave velocity](notebooks/instrument_calibration/estimate_n11_hammer_p_wave_velocity.ipynb) | Estimate velocity from paired hammer arrivals and flag inconsistent picks for review. |
| [Download and inspect waveforms](notebooks/spectral_analysis/download_and_plot_waveforms.ipynb) | Download recordings and inspect their waveforms and spectra. |
| [Plot waveform spectra](notebooks/spectral_analysis/plot_waveform_spectra.ipynb) | Plot signals and spectra from local recordings. |
| [Screen waveforms](notebooks/spectral_analysis/screen_waveforms.ipynb) | Screen recordings with the shared Python scripts. |
| [Plot probabilistic power spectral densities](notebooks/spectral_analysis/plot_ppsd.ipynb) | Explore the distribution of spectral power and its variation over time. |
| [Compare observed and model spectra](notebooks/spectral_analysis/compare_observed_and_model_spectra.ipynb) | Compare observed waveform spectra with experimental Python flow and bedload model curves. |
| [Compare river spectra in Python](notebooks/modelling/river_spectra.ipynb) | Compare power conventions, plot forward models and fit a catalogue with PyEnvSeis. Opens with synthetic results. |
| [Explore river process models in R](notebooks/modelling/fluvial_models_rpy2.ipynb) | Explore turbulence, bedload, and inversion with eseis through rpy2. |
| [Explore waveform screening](notebooks/exploratory/screen_waveforms_inline.ipynb) | Screen waveforms with functions defined in the notebook. |
| [Explore Fourier analysis](notebooks/exploratory/explore_fourier_analysis.ipynb) | Practice Fourier transforms and filtering with example signals. |

## Run the Python river example

The [river notebook](notebooks/modelling/river_spectra.ipynb) uses the
PyEnvSeis 0.1.0a5 preview, imported as `fluvialseis`. From this repository's
root, install it in your notebook environment. Adjust the path if the
PyEnvSeis checkout has a different name or location.

```sh
python -m pip install ../FluvialSeis matplotlib jupyterlab
```

Run all cells with the paths empty for the synthetic walkthrough. For local
MiniSEED support run `python -m pip install "../FluvialSeis[miniseed]"`.
Set `station_2416_path` in the first code cell to a file, ZIP or folder.
Use `station_2416_segment_index` to choose a continuous segment or leave
it at `None` for the longest one. Gaps stay separate.

- **Calibrated** is the default for the 350 Hz station 2416 copies. Set
  `station_2416_xml` to the [recording-date StationXML](https://service.earthscope.org/fdsnws/station/1/query?net=ZE&sta=2416&loc=--&cha=GPZ&start=2024-07-26&end=2024-07-27T00:30:00&level=response&format=xml).
  The notebook uses the native response and Fourier Hann resampling
  correction to estimate velocity power density from 1 to 100 Hz.
  Confirm the original output scale and resampling history before using
  this calculation with other files.
- **Historical** uses `method = "historical"` for the original R example,
  including its assumed µm/s conversion, power convention and illustrative
  catalogue fits. It needs no StationXML for the historical assumption.

The example model curves illustrate the scale comparison. They do not
establish river depth or sediment transport. Keep field outputs local.

## Scripts

`scripts/processing/` contains waveform acquisition, screening, calibration plots, spectra, waveform helpers, seismic amplitude ratios, and the two R spectrogram-processing routines.

The newer spectral tools include a [PPSD export to NPZ](scripts/processing/export_ppsd_npz.py), an [experimental Python port of the eseis spectrum estimator](scripts/processing/signal_spectrum.py), and a [Welch PSD helper](scripts/processing/welch_psd.py). The observed/model spectrum notebook imports the Python spectrum estimator.

[`scripts/models/`](scripts/models/) contains R functions for turbulence, bedload, and spectral inversion. The rpy2 notebook calls the installed `eseis` package. Source these local R files explicitly to use them.

See [getting started](../docs/getting_started.md), [source environments](config/source_environments/README.md), and the [data guide](data/README.md) before running a workflow.

## Source status and limitations

These are research workflows with historical station/date settings. They have not been validated end to end in this repository.

Several research notebooks retain local file paths. Set them to your waveform and marker files before running selected cells. Unfinished upstream snippets in the arrival and Fourier notebooks are retained as text. See [source provenance](../docs/provenance.md) for the upstream revision.

### Run the regression checks

From the repository root, use the Python environment from the setup guide. The
script tests need ObsPy. The R checks exercise the local spectrogram and
clipping functions with base R.

```sh
python -m unittest discover -s tests -p 'test_fluvial_*.py' -v
python -m unittest discover -s tests -p 'test_hammer*.py' -v
Rscript tests/test_fluvial_r.R
```

The checks use synthetic inputs. For field analysis, match the miniSEED trace
ID and time coverage to the station metadata and field log before estimating
response-corrected spectra or pairing arrivals.

### Export and compare spectra

From the repository root, give the PPSD exporter a miniSEED file or quoted glob, the matching StationXML response, and a UTC interval with complete one-hour segments:

```sh
python -m fluvial_seismology.scripts.processing.export_ppsd_npz \
  "path/to/waveforms/*.mseed" path/to/stations.xml \
  --seed-id ZE.2416..GPZ --start 2024-07-26T12:00:00 --end 2024-07-26T14:00:00
```

The NPZ in the run's `tables/` directory stores `period_s`, ascending `frequency_hz`, and `mean_acceleration_psd_db` for the same bins. The export uses the recorded sample rate and skips gaps. For older files from the upstream exporter, the key `freq` contains periods in seconds. [ObsPy PPSD documentation](https://docs.obspy.org/packages/autogen/obspy.signal.spectral_estimation.PPSD.get_mean.html)

The Welch helper accepts one merged trace, its instrument response, and a frequency band inside the response filter passband. With density scaling, it returns velocity PSD in dB relative to `1 (m/s)²/Hz`. To express acceleration PSD in those units, subtract `20 × log10(2πf)` at each positive frequency `f` in Hz. Compare the same channel and overlapping passband. PPSD averages the distribution of segment values in dB, while Welch averages segment power before taking the logarithm. The experimental Python spectrum estimator returns linear power. Its numerical equivalence to the R implementation has yet to be established.

The local R spectrogram uses the estimator's frequency bins in Hz. It retains
the legacy `stats::spectrum` power scaling and leaves windows with missing
samples blank.

### Pick hammer arrivals from two recordings

Run the [offline picker](scripts/processing/hammer_pairs.py) from the repository root with ObsPy installed. Supply the original receiver first, the calibration receiver second and a new CSV path in an existing directory.

```sh
python -m fluvial_seismology.scripts.processing.hammer_pairs \
  path/to/original.mseed path/to/calibration.mseed proposals.csv
```

Each file must contain one continuous 1,000 Hz trace. The two channels need distinct IDs, aligned sample grids and more than one second of shared data. Use full recordings. The picker processes only the overlap, tapers the outer 5% at each end and needs background before a strike. Closely spaced hits and weak arrivals can be missed.

The [default settings](scripts/processing/hammer_picker.py) come from a small hammer pilot. Each receiver independently uses a 15–150 Hz zero-phase filter and STA/LTA (20 and 1,000 ms, thresholds 8 and 4). For each trigger, the picker estimates the background mean and standard deviation from 320 to 120 ms before it. It requires an RMS amplitude at least 14 times that standard deviation over the interval from 50 ms before to 200 ms after the trigger.

The picker searches the raw samples from 120 ms before the trigger to 160 ms after it. It looks for three consecutive samples at least two background standard deviations from the mean, with at least one sample reaching five deviations in the 12 samples starting at onset. It keeps the first qualifying time. To prevent a weak trigger from blocking a stronger arrival, it considers candidates in order of decreasing RMS contrast and keeps picks more than one second apart.

To override individual defaults, pass `--config path/to/settings.json` with a JSON object such as `{"onset_sigma": 3}`. Complete nine-field JSON files from the original picker retain their earlier behavior. To reproduce that behavior with partial settings, include `"rank_by_contrast": false` and `"confirmation_sigma": 0` along with the previous thresholds.

Review `refinement_status` before using a time. An `onset` is a proposed receiver arrival. For `edge`, `flat_reference` or `unresolved`, the CSV keeps the trigger time for inspection. The zero-based sample index refers to the full source file identified by its SHA-256. Read `utc_ns` and `trigger_ns` as integer UTC nanoseconds since the Unix epoch to preserve precision.

By default the CSV contains independent picks. If the field setup supports a delay bound, add `--max-delay-ms` followed by that value. Only mutually unique neighbors within the inclusive bound receive a pair ID. **CSV lag is original minus calibration** in nanoseconds. A positive value means the original receiver recorded the later arrival. Verify the pairing, clocks and waveforms before interpreting a lag. The CSV does not establish the impact time, source position or wave phase.

#### Review weak arrivals with a second receiver

To look for a weak arrival that the default picker missed, run the same two files again with a new output path.

```sh
python -m fluvial_seismology.scripts.processing.hammer_pairs \
  path/to/original.mseed path/to/calibration.mseed review.csv --receiver-assist
```

The [experimental mode](scripts/processing/hammer_assist.py) keeps all classical times. An unpaired classical onset on either receiver can support one weaker onset on the other within 100 ms. The weaker trace must have its own trigger and confirmed onset, with RMS contrast of at least 5 and below 14. The strongest eligible candidate wins. All picks on each receiver remain more than one second apart.

Keep this mode off for routine picking. In a replay of four previously examined recordings, more additions were unmatched than matched within 100 ms of a saved arrival. Unmatched picks may include unmarked strikes.

Filter `refinement_status` for `assisted_onset` and check these rows against both waveforms. A common disturbance can trigger both receivers. The 100 ms search window also limits the lags you can observe among these additions. Assistance requires the default picker settings. The separate `--max-delay-ms` option controls which pairs the CSV labels.

### Score two receivers together

The experimental [pair classifier](scripts/processing/hammer_pair_cnn.py) assigns a review score to a waveform window. It leaves arrival times unchanged. With the CNN dependencies installed and a locally trained pair classifier, run

```python
from fluvial_seismology.scripts.processing.hammer_pair_cnn import load_model
from fluvial_seismology.scripts.processing.hammer_pair_review import score_recordings

model = load_model("pair_model.safetensors")
rows = score_recordings(model, "original.mseed", "calibration.mseed")
```

The [review function](scripts/processing/hammer_pair_review.py) uses the classical picker with receiver assistance enabled, excludes the outer three seconds of the shared interval and pairs proposals within 100 ms. It returns every eligible row with a `score` and the window center in `center_ns`. Both receivers in a pair share one score. A singleton uses a window centered on its own pick. Use the same input order and file requirements as the classical command.

In a retrospective N10–N13 test, each recording was scored by three models fitted on the other three recordings. Averaging their scores and retaining scores of 0.5 or higher gave 559 of 604 saved marks within 100 ms, compared with 548 for the classical picker. The filter lost four existing matches. When limited to 790 receiver rows, ranking by signal strength and ranking by CNN score each recovered 565 marks. Keep the classical default. The scores measure resemblance to the training examples and cannot confirm hammer strikes.

See [training and interpretation](../docs/getting_started.md#train-a-two-receiver-classifier) for the input format and limitations.

### Compare the classical picker with a timing CNN

Follow the [local setup and training guide](../docs/getting_started.md#pick-hammer-arrivals-locally) to run the three numbered notebooks. Each opens with saved synthetic plots. To use your own files, edit the first code cell and run the notebook from the top. The [CNN](scripts/processing/hammer_cnn.py) receives 801 raw samples around each classical trigger. Four convolution layers look for local changes in the waveform. A final layer assigns one score per millisecond from 200 ms before to 200 ms after the trigger. The highest score proposes a receiver arrival. The classical detector still controls which events are considered.

The pilot compared the methods on complete recordings as well as individual windows. The CNN came close to more saved marks within 100 ms, but fewer picks landed within 5 ms. The classical picker remains the default. The saved marks were provisional and the pilot used only two recording groups. Review new recordings independently before using these proposals to estimate travel times.

### Train the experimental first-motion CNN

The experimental [first-motion CNN](scripts/processing/hammer_first_motion.py) estimates an arrival time for the first trace in a window. With two synchronized traces, the second provides context. Exchange their order to time the other receiver. The default picker still runs independently.

Split by recording before extracting windows. For each training trigger, supply 881 samples at 1 kHz centered on that trigger, including 40 samples on each side for random shifts. Use shape (examples, channels, samples). A label of 200 means motion started at the trigger. For a reviewed interval pass the first and last plausible indices, at most 10 ms apart. Exclude unresolved windows. For a point target or interval, add the signed offset in milliseconds to 200. If you have reviewed absences, encode those as 401 for both bounds and enable `allow_null=True`. Missing marks alone cannot establish absence.

```python
from fluvial_seismology.scripts.processing.hammer_first_motion import fit_first_motion

# Use CPU tensors from training recordings only. Equal bounds give a point target.
# Divide each event's weight across its receivers and repeated triggers.
model, losses = fit_first_motion(windows, earliest, latest, weights, seed=11)
# At inference the model takes 801 samples centered on each new trigger.
offset_ms = model(new_windows).argmax(dim=1) - 200
```

### Try selective hybrid timing

Use the experimental hybrid before applying the spacing rule. Pass one trigger-centered window per proposal in the same order. The first channel must be the receiver being timed. The hybrid keeps the classical time unless the CNN places at least half its probability within 5 ms of its peak and the local AIC estimate agrees within 8 ms. Resolved onsets must also differ from the CNN estimate by at least 15 ms. A null prediction leaves the proposal unchanged.

```python
from fluvial_seismology.scripts.processing.hammer_first_motion import retime_hybrid

# Use [model] for one trained timer or supply several models from the same fold.
hybrid = retime_hybrid(proposals, new_windows, [model])
# Compare AIC timing on exactly the same selection.
control = retime_hybrid(proposals, new_windows, [model], timer="aic")
```

Across four previously studied recordings, the classical picker placed both arrivals within 5 ms of the saved marks for 147 of 272 uniquely paired events. Replacing every eligible time with the single-trace CNN gave 103 pairs. The two-trace version gave 38. Selectively using the single-trace estimate gave 151, while a local variance change estimate on the same selection gave 152. The selection used both methods. These comparisons measure agreement with provisional marks. They do not establish strike identity or accuracy on an independent field session.

### Review hammer arrival pairs

For the manual notebooks, confirm the two marker lists and the distance list refer to the same strikes in the same order before enabling `shot_order_reviewed`. Equal file lengths alone cannot detect a shifted pairing. In the R experiment, use `max_first_arrival_delay_s` only when geometry, clock alignment, and the expected travel times support a bound. The notebook proposes mutually unique pairs within that bound and leaves missing or ambiguous picks blank. Review the proposals against the field log before interpreting a velocity.

Positive R delay means arrival at node B follows node A. The envelope calculation requires a common time grid across both traces. Keep the broadband first-arrival delays separate from the frequency-dependent envelope delays. Verify sensor positions and path geometry before interpreting either as a velocity.

## Setup notes for older notebooks

- The rpy2 modelling notebook has alternative experiments, repeated velocity scaling, and cells that depend on earlier manual selections. R-only cells use `%%R`.
- Model water depth (`h_w`) and sediment flux (`q_s`) are different quantities from salt-dilution water discharge. Document the intended comparison and units for each analysis.
- Some optional waveform helpers import `amp`, `ampCorrect`, and `intensityLocate`, which are absent from the source snapshot.
- The formatting notebook includes move and rollback operations. Its input paths point to working copies under `data/processed/staging/`; copy source data there before choosing the relevant cells. Do not run all formatting alternatives sequentially.
- Launch package modules from the repository root with `python -m ...`.

To export a selected Python figure, pass `result_path("fluvial_seismology", "figures/descriptive_name.png")` to its save method. The shared helper creates the run directory and its initial record. Complete inputs, settings, and outcome in that record.
