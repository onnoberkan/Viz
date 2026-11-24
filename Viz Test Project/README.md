# Viz Test

`Viz Test.app` is built from the copied Python files in `Source/`. It has a separate bundle identifier, window title, annotation database, and cache from `00 Viz.app`.

Version 3.6.0 adds complete, portable markings export/import, including all neuron comments, saved sorts, feature results, and histories. Version 3.5.14 preserves the recording quality flag when accepting or re-accepting a unit. Version 3.5.13 adds Only bad recordings and clears the Good recording flag for rejected single-unit sorts. Version 3.5.12 opens Crop Data on the active neuron and keeps its ECoG list, main view, and Spectra aligned when switching neurons. Version 3.5.11 includes a good_recording boolean in every JSON recording entry. Version 3.5.10 adds an editable Good recording checkbox to Crop Data, synchronized with the main window and saved recording flag. Version 3.5.9 adds a Next patient button beside the Crop Data export button. Version 3.5.8 also defaults every exported recording to Span, including recordings that have not been reopened. Version 3.5.7 opens every recording in Crop Data at Span, including recordings with older saved crop choices, while retaining all tremor segment times. Version 3.5.6 adds Span as the default range and a scrollable panel for every EMG channel, with separate tremor controls and lists. Version 3.5.5 combines sorting and single-unit review in one scrollable window with Accept unit and Reject unit buttons. Version 3.5.4 added whole-recording ranges by default, optional first-N-spike crops, v2 JSON range metadata, and single-unit decisions without required checkboxes.

## Open it

Double-click `../Viz Test.app`. Viz Test looks for a local `raw_UCSF` folder using its saved path, nearby folders, and macOS Spotlight. If it cannot find one, choose the folder when prompted on first launch. The choice is saved in a local `../Viz Test Support` folder, which Viz Test creates as needed. The launcher rejects write-mode Python file opens for MAP, MPX, and PLX recordings. Its annotation database and cache live in `../Viz Test Support`, so changes made in the test app do not affect the original app's settings.

Viz Test 3.5.3 includes Viz_v2's PLX reader, MAP/MPX/PLX filters, per-channel plot height handles, updated patient metadata, and saved PLX sorts and flags. The imported PLX sorts remain subject to the test app's single-unit review and crop rules. Viz_v2's database was read without modifying it, and existing Viz Test MAP/MPX annotations were preserved. The annotation backup is `../Viz Test Support/Workspace/00 Viz/Data/recording_flags.before-v2-20261111-144341.db`.

Double-click (or double-tap on a trackpad) a non-electrode trace to open it in a larger inspection window. The new window starts with the same visible time range and voltage scale, supports plot pan and zoom, and has Restore view and Full recording buttons. Electrode traces retain their Sort spikes selection behavior.

In the main traces and enlarged recording window, hold **Shift** while scrolling over a plot to zoom only in recorded time. In **Spectra**, the same gesture zooms only in frequency. The vertical voltage or power range stays fixed.

In **Spectra**, tick **60 Hz notch** to calculate the displayed spectra after filtering each continuous recording run at 60 Hz. It filters the data used for the spectrum; it does not modify the recording files or change the channel quality labels. Untick it to see the original spectra again.

Click a channel in the Spectra list to highlight its plotted curve while keeping the current zoom. You can also click a curve to highlight its channel in the list; the name appears above the plot. The count and names of checked channels appear in a scrollable area below the plot.

For a PLX recording, click **Label Channels** in Spectra. Assign Spike, ECoG, EMG, or Other to each channel and click **Save**. Each choice is saved for the patient and applies to the same named channel in all that patient's PLX neuron recordings. Channels absent from the current recording retain their saved labels. Earlier per-recording labels are carried forward automatically. Crop Data uses the patient-wide labels to list spike, ECoG, and EMG channels; spike channels without a compatible saved sort appear as **sort needed**. The **Field inputs** button in Spectra uses channels labeled ECoG. The exported `good_channels.json` includes the matching saved choices in every recording's `channel_labels` list, with that recording's own channel IDs. Relabeling a cropped spike channel as something else makes that crop inactive without erasing its saved times.

Each neuron recording has a **Neuron notes** text box below its traces. Click **Save note** to store the text. Unsaved edits are also saved when you change recordings or close Viz Test. Notes are kept in `../Viz Test Support/Workspace/00 Viz/Data/recording_flags.db`, keyed to the recording, and load again when you reopen it. Saving a note does not change the raw recording files.

## Recording filters

**Only good recordings** shows recordings with the Good recording flag checked. **Only bad recordings** shows every recording not marked good, including unchecked recordings and recordings without a saved marking. These two filters are mutually exclusive and combine with the MAP, MPX, and PLX filters. Leave both unchecked to show all recordings.

Saving a **Rejected** single-unit decision unchecks **Good recording**. Saving **Accepted** preserves the recording’s existing good/not-good marking, including when re-accepting an already accepted unit. A recording can therefore have an accepted single unit while remaining not good for another reason. This applies to both new sorts and reviews of previously saved sorts, and the JSON `good_recording` value reflects the saved flag. On the first launch of this version, existing rejections that still match their saved sort and selected cluster are also unmarked as good. This correction is recorded in the flag history and runs once, preserving later manual changes to the Good recording checkbox. Reviews, notes, ECoG choices, and tremor segments are retained.

## Crop Data review

The **Good recording** checkbox shows the saved marking for the selected recording. Tick or untick it to save a change immediately. It uses the same flag as the main window and restores when switching recordings or reopening Viz Test. When **Only good recordings** or **Only bad recordings** is active, the main list refreshes after closing Crop Data so the recording being reviewed stays available until then.

Click **Next patient**, beside **Export good_channels.json**, to continue reviewing the next patient's recordings. It follows the main patient list and its current filters, keeps your saved ECoG and tremor markings, and opens the next patient's Crop Data window at its first recording. The button is disabled at the last patient in that list.

Open a participant and click **Crop Data**. The pop-up lists all of that participant's recordings, including formats hidden by the main-window filters. For each recording:

Crop Data opens on the neuron currently selected in the main window. Switching neurons in Crop Data also switches the main view and any open Spectra window. The ECoG list is rebuilt from that selected neuron's recorded channels and saved labels; channels absent from that neuron are omitted. For example, UCSF_160's right-side recordings can show ECoG channel 4 while left-side recordings without that channel do not. Saved good ECoG choices remain shared by matching channel name within the patient.

1. **Crop To** starts at **Span**, the saved segment selected for spike sorting. If no segment has been set, it covers the full recording. EMG plots automatically display this interval. Choose **Whole recording** to inspect all data, or **First N spikes in selected cluster** to limit it to the first N spikes of a compatible saved sort (at least 2). Click **Apply range** after changing the mode or count. The main traces, enlarged views, and all EMG plots follow the range; Spectra uses the whole recording. If fewer than N spikes are available, a warning appears and no spike crop is applied. Choose a smaller count or another mode. Every time a recording is opened or selected in Crop Data, its range resets to Span, including older saved Whole recording and first-N-spike choices. You can apply either alternative while reviewing the recording; switching recordings or reopening Crop Data starts at Span again. Changing the range preserves ECoG choices and original tremor times. Span mode follows subsequent saved span edits; unlocking the span in the main window temporarily shows the full trace so the span can be resized.
2. Check each good ECoG channel. These choices apply to the whole patient and appear on every recording of that patient; the export lists the matching channels for each recording.
3. Scroll through the **EMG channels** section. Every EMG channel has its own waveform, **Add tremor segment** and **Remove selected segment** buttons, and list of tremor segments. Drag a shaded segment or its edges to adjust it. Each channel's annotations save separately for the current recording and appear immediately when reopened, while waveforms load. The lists retain the original saved times, including segments outside the displayed range. Scrolling over a waveform moves through the page; Control-scroll zooms that waveform within the chosen range.

Exports use Span for all recordings by default, including recordings that have not been reopened and still have older Whole recording or first-N-spike choices saved. If you explicitly apply an alternative range to the recording currently selected in Crop Data, the export honors that recording's current choice. Each EMG channel's exported tremor intervals are clipped independently to the exported range; the saved original segment times are retained.

Changes save to Viz Test's separate annotation database. The original recordings stay read-only. Click **Export good_channels.json** to export every discovered recording, its saved spike channel and cluster counts, patient-level ECoG choices, channel labels, unit review, and EMG tremor segments.

The complete export format is `viz-test-good-channels-v4`. The analysis `recordings` list retains the v3 fields and adds `neuron_notes` and `recording_relative_path`. Each recording includes:

- `good_recording`: true if the recording is marked **Good recording**, otherwise false. Recordings without a saved marking export false. This reads the same saved flag as Crop Data and the main window, including recordings that have not been opened during the session. Re-export existing JSON files to include this field.
- `crop.mode`: `span`, `whole_recording`, or `first_n_spikes`.
- `crop.requested_spikes`: N for a first-N-spike crop; null for Span and whole recordings.
- `crop.interval_seconds`: `{ "start": ..., "end": ... }` for a usable range. Span uses the current saved spike-sorting segment; whole recordings use 0 through the recording duration. An unavailable recording or an invalid/incomplete requested crop has a null interval.
- `status`: `span_ready`, `span_unavailable`, `whole_recording`, `crop_ready`, `insufficient_spikes`, or a status explaining an outdated/missing sort or label.
- `single_unit_analysis_ready`: true for a current accepted saved cluster using Span, the whole recording, or a valid requested crop. There is no 1,000-spike minimum for this flag.

`first_1000_spikes_seconds` remains as a compatibility field and is populated only for a valid crop of exactly 1,000 spikes. Consumers should use `crop.interval_seconds` and the v3 mode/status values. Full recordings retain every saved tremor interval; Span and valid spike crops clip exported tremor intervals to the chosen range, separately for each EMG channel. The database retains the original segment times. Existing JSON exports must be regenerated.

For `.mpx` recordings, `spike_channels` lists recorded SPK channels. For `.plx` recordings, it lists recorded channels labeled Spike, including saved sorted channels if a file is temporarily unavailable. A listed channel alone does not indicate that its unit review has been accepted.

## Single-unit review

Open **Sort spikes** for a spike channel. The window contains sorting controls, trace, waveforms, and PCA, followed by the **Single-unit review · 3 ms ISI** graphs and notes in the same scrollable page. Click **Sort**, choose a cluster, and scroll down to inspect its interspike-interval histogram, spike amplitudes, and cardiac reference (when available). The 0–3 ms region stays shaded; short intervals are not discarded. The cluster selector, **Sort**, **Accept unit**, and **Reject unit** remain visible while scrolling. Ordinary scrolling over a graph moves through the page; hold Control while scrolling over a graph to zoom.

Click **Accept unit** or **Reject unit** to save the selected cluster and review notes and return to the recording. For an unchanged saved cluster, these buttons update only its review; rerunning the sort or changing clusters saves the new selection with the decision. The saved decision appears when reopened. Clusters below 1,000 spikes display a warning but can still be accepted and use the whole recording or a smaller crop. Earlier review notes and assessments are retained. Reviews become stale if the saved sort or selected cluster changes.

Crop Data displays the single-unit review state. An accepted cluster can be exported using Span, the whole recording, or a valid first-N-spike crop, including clusters below 1,000 spikes. `single_unit_analysis_ready` requires a current compatible saved sort and an accepted decision; an incomplete or stale requested crop makes it false. This flag records the app's review and range state, not a separate certification of study eligibility.

## Share all markings with a collaborator

Use **Crop Data → Export good_channels.json** or **File → Export all markings…**. Both create a complete v4 export for the entire discovered library, not just the selected patient. The current neuron note is saved first. Finish and save any open sorting or feature window before exporting.

The export includes every saved annotation table: good/not-good recording flags and history; neuron notes (including multiline comments); selected channels and automatic-channel preferences; patient and legacy channel roles; good ECoG choices; saved sorting spans; original, unclipped tremor intervals and crop annotations; every current saved spike sort (times, labels, selected cluster, waveforms, PCA features and native sample locations); sort history; single-unit decisions, review notes and assessments; calculated spike features and migration markers. Original text, timestamps, BLOBs, and history counters are retained in the backup. The `recordings` analysis list still uses Span by default and clips tremor intervals as before; restoration uses the complete backup rows, so it does not lose the original interval times or older crop choices. Manually not-good recordings remain not good even when their unit sort is accepted.

The same export creates a **Viz-Test-Source-3.6.0-build-83-….zip** beside the JSON. This source-only archive includes the current source, pinned build requirements, build script, tests and this README. It contains no recordings or annotation database. A copy of that source archive is also embedded in the JSON. The installed app carries its own source archive so later exports from that build share the matching code. Local source edits are included in source-run exports; rebuild the app after editing source if exporting from the installed app.

Send your collaborator **both the JSON and the source ZIP**, plus the original recordings separately in the same relative `raw_UCSF` patient/hemisphere layout. No commit or push is needed to share the ZIP. They should:

1. Extract the source ZIP to its own folder on an Apple silicon Mac with Python 3.12. In Terminal, change into the extracted `Viz Test Project` folder and run `./rebuild-viz-test.sh`. This creates `Viz Test.app` beside it.
2. Open that app and select their own `raw_UCSF` folder if prompted. Wait for the patient library to load.
3. Choose **File → Import markings…** and select your complete v4 `good_channels.json`.
4. Wait for recording verification and restoration. Viz compares every original recording using SHA-256, then opens the imported review copy. Different absolute folder locations and filesystem dates are supported; recording contents and relative paths must match. A missing or different recording, damaged/truncated JSON, or unsupported annotation schema stops import without activating a partial copy.
5. Inspect comments in **Neuron notes**, saved sorting and decisions in **Sort spikes**, and channel/tremor/recording markings in **Crop Data**. The imported copy is remembered when the app restarts.

Each import creates a **separate** folder under `Viz Test Support/Review copies/`. Existing local markings and previous imports are never merged or overwritten. **File → Use my local markings** returns to the original workspace. **File → Choose saved markings…** reopens any completed imported copy, including edits made to it later. Copies can themselves be exported. An import report retains the original row checksums and any source-signature adjustments; histories stay unchanged. Current sorts are connected to the collaborator's verified identical recordings; sorts already stale at export remain stale. Feature-result tokens follow a current sort's local signature without recalculating the saved feature values.

Export takes a consistent temporary database snapshot and streams the JSON. Verification and import run in the background with a Cancel button. These files can be large because they include all saved waveforms and sort history. Allow room for the JSON plus a temporary database copy during export and a restored database during import. Existing files at a chosen export filename are kept; Viz creates a distinct filename instead of replacing them. Keep the full JSON as exported: older v3 summary files and re-formatted v4 files cannot be imported by this streaming reader. All new JSON remains standard JSON and can be read by analysis tools; use Viz's importer for large files to keep memory use bounded. The source recordings are only read, never copied into the JSON or modified.

## Build from a clone

On an Apple silicon Mac, pull the repository, install Python 3.12, and run from Terminal:

```sh
cd "/path/to/Viz/Viz Test Project"
./rebuild-viz-test.sh
```

The script creates `.venv` on its first run, installs the pinned Python packages, and builds `Viz Test.app` **beside** the project folder. It signs the app locally with an ad hoc signature. It targets Apple silicon (`arm64`); other Macs need a change to the build script. Internet access is needed for the first dependency install. Close Viz Test before rebuilding because the script replaces the built app. It preserves the neighboring `Viz Test Support` folder.

The recordings and annotations are **not** in Git. Obtain the MAP, MPX, and PLX files separately and keep them in their `raw_UCSF` patient-folder layout. Viz Test creates `Viz Test Support` beside the app and project and saves each computer's recording location there. If automatic discovery does not find the library, select it once when prompted. The app creates its own annotation database and cache there; these are local to each collaborator. Existing sorts, notes, crop decisions, channel labels, and other annotations do not travel through Git. Use the complete export and import described below to share them.

## Pull and rebuild after source changes

With Viz Test closed, pull the latest changes in `Viz Test Project` and run `./rebuild-viz-test.sh` from that folder. Commit changes to `Source/`, `requirements-build.txt`, `rebuild-viz-test.sh`, and this README. The project `.gitignore` excludes the virtual environment, build products, backup app/source copies, caches, and database files. Do not add `raw_UCSF`, `Viz Test Support`, or exported patient data to the repository.

The original `00 Viz` source, app, and raw recordings are not changed during rebuilding. The older test source and app backups on this Mac remain local and are excluded from Git.

## Initial verification

The packaged 3.5.3 app found 94 patient folders in `raw_UCSF` and opened representative MAP, MPX, and PLX recordings without reader errors. It displayed the real `UCSF_193_STN_neuron_1.plx` waveform and loaded its imported sort with 1,605 selected-cluster spikes. The first 1,000 define a crop from 0.0565 to 43.8593 seconds. Source GUI checks covered the PLX filter, plot height resizing, notes, enlarged non-electrode trace, Spectra selection, and Shift-scroll zoom in all three windows. The channel-label UI check opened 11 dropdowns for a real PLX recording, saved Spike/ECoG/EMG choices in an isolated support folder, and confirmed that Crop Data listed those roles. Export and crop-invalidation checks passed. Code signing and SQLite integrity checks passed. Every older Viz Test row in flags, sorts, notes, crops, ECoG choices, and single-unit reviews remained unchanged. The pre-label annotation backup is `../Viz Test Support/Workspace/00 Viz/Data/recording_flags.before-channel-labels-20261117.db`. Viz Test discovers 531 recordings: 126 MAP, 74 MPX, and 331 PLX. Files under `excluded` are intentionally skipped.
