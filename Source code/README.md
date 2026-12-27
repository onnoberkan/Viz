# Viz

How to use Viz, and how to change it.

| Here | What it is |
|---|---|
| `App` | The code of the app. It starts in `viz.py`. |
| `Processing` | The analysis scripts, with their own README |
| `Tests` | The automatic tests of the app |
| `build.sh` | Builds `Viz.app` from `App` |
| `requirements.txt` | The Python packages the app is built with |

## Open it

Double-click `../Viz.app`. It needs an Apple silicon Mac (M1 or later) with macOS 14.4 or later. It was tested on macOS 27.2 only.

The app is not notarized by Apple, so another Mac may block it the first time. Open **System Settings > Privacy & Security**, scroll down and click **Open Anyway**. The first start on each Mac takes a few seconds longer because the app unpacks itself into `~/Library/Application Support/Viz`. Box does not sync the symbolic links inside a Mac app, so the real app is packed inside `Viz.app`.

Viz reads the recordings in `Shared/raw_UCSF`, next to the project folder, and never changes them. It saves markings, sorts and notes in `Viz markings`, beside `Viz.app`, with a cache. In a clone of the repository, `raw_UCSF` sits beside `Viz.app` too. If Viz finds no recordings there, it tries its saved path and nearby folders, then asks you to choose the folder. A clone also searches with macOS Spotlight. The project does not, because the sex differences project has a `raw_UCSF` with different patient numbers.

## Find your way around

The patient list is on the left, with the search box, the recording filters and **Export everything**. A green dot marks a patient or recording with a saved sort. The header above the tabs shows the open recording, its **Good recording** rating, **‹** and **›** for the previous and next recording, and **Next patient**. **Notes** stay below every tab. Changing recordings keeps the tab you are on.

The tabs are:

- **Traces**: the recorded signals and the span used for sorting.
- **Sort spikes**: sorting and single-unit review for the selected spike channel.
- **Features**: firing features of the saved neuron. Click a feature to plot it beside the table.
- **EMG spans**: rest and movement spans on each EMG channel, and the good ECoG channels.
- **Spectra**: power spectra and channel labels.
- **Clinical data**: the patient’s clinical information.

The **Go** menu has shortcuts: Command-1 to Command-6 for the tabs, Command-[ and Command-] for the previous and next recording, and Shift-Command-N for the next patient. Everything opens inside the main window. Messages, questions and export progress appear in a strip across the top of it. Only the macOS panels for choosing a file or folder are separate.

If a sort has not been accepted or rejected, Viz asks before you leave the recording. **Keep sorting** stays on it, and **Discard** leaves without saving the sort.

Viz 3.5.3 includes Viz_v2's PLX reader, MAP/MPX/PLX filters, per-channel plot height handles, updated patient metadata, and saved PLX sorts and flags. The imported PLX sorts remain subject to the test app's single-unit review and crop rules. Viz_v2's database was read without modifying it, and existing Viz MAP/MPX annotations were preserved. The annotation backup is `Viz markings/Workspace/00 Viz/Data/recording_flags.before-v2-20261111-144341.db`.

Drag the bar under a plot on Traces, Sort spikes or EMG spans to make that plot taller or shorter. The other plots keep their size; the four plots in a row on Sort spikes share one height. Click **Reset height** on the plot, or double-click its bar, to return it to its usual height. **Reset heights**, beside the tabs, resets every plot on the tab. Heights last until you reset them or close Viz. On Traces, a height applies to the same channel name in every recording.

Double-click (or double-tap on a trackpad) a non-electrode trace to enlarge it. It fills the Traces tab, starts with the same visible time range and voltage scale, and has a Full recording button. Click **‹ All traces** or press Escape to go back. Electrode traces retain their Sort spikes selection behavior.

Every plot moves the same way:

- Drag, or swipe sideways with two fingers, to move. The view can go past the ends of the recording. Scrolling up or down moves the page and never zooms. On Features, Spectra and an enlarged trace, which have no page to scroll, it moves the plot.
- To zoom in time (in **Spectra**, in frequency), hold **Shift** while scrolling.
- Drag over an axis to move only that axis.
- Drag with the right button to stretch the axes. Right-click for exact axis ranges.
- **Reset view**, beside the tabs (⌘0), undoes all of this on the current tab.

The traces on a tab share one time axis; each keeps its own vertical range. While EMG spans are unlocked, dragging marks a span, so hold **Shift** and drag to move.

In **Spectra**, tick **60 Hz notch** to calculate the displayed spectra after filtering each continuous recording run at 60 Hz. It filters the data used for the spectrum; it does not modify the recording files or change the channel quality labels. Untick it to see the original spectra again.

Click a channel in the Spectra list to highlight its plotted curve while keeping the current zoom. You can also click a curve to highlight its channel in the list; the name appears above the plot. The count and names of checked channels appear in a scrollable area below the plot.

For a PLX recording, click **Label channels** in Spectra. The list of channels opens in the tab. Assign Spike, ECoG, EMG, or Other to each channel and click **Save**. Each choice is saved for the patient and applies to the same named channel in all that patient's PLX neuron recordings. Channels absent from the current recording retain their saved labels. Earlier per-recording labels are carried forward automatically. EMG spans uses the patient-wide labels to list spike, ECoG, and EMG channels; spike channels without a compatible saved sort appear as **sort needed**. The **Field inputs** button in Spectra uses channels labeled ECoG. The exported file includes the matching saved choices in every recording's `channel_labels` list, with that recording's own channel IDs. Relabeling a cropped spike channel as something else makes that crop inactive without erasing its saved times.

Each neuron recording has a **Notes** text box below the tabs. Click **Save** to store the text. Unsaved edits are also saved when you change recordings or close Viz. Notes are kept in `Viz markings/Workspace/00 Viz/Data/recording_flags.db`, keyed to the recording, and load again when you reopen it. Saving a note does not change the raw recording files.

**Clinical data** shows the selected patient's diagnosis, target, sex, age at surgery, disease duration, UPDRS-III OFF scores and notes. It follows the patient you select. It reads `Shared/clinical_data/clinical-data.json` (in a clone, `Viz markings/clinical-data.json`). The file is not in the repository or in exported JSON files, and it holds no names, birth dates or calendar dates. Without that file the tab says there is no clinical data. Some patients are numbered differently in the clinical spreadsheet; the tab then also shows the ID used there.

## Recording filters

The buttons above the patient list choose which recordings it shows. **All** shows every recording. **Good** shows recordings with the Good recording flag checked. **Bad** shows every recording not marked good, including unchecked recordings and recordings without a saved marking. **Movement** shows recordings with at least one saved EMG movement span (any type but Rest) on any channel, including both good and not-good recordings. It uses the original saved intervals, so segments outside the current Span or crop still count. Empty segment lists do not count. Only one of the four is active at a time. They combine with the MAP, MPX, and PLX filters and patient search. The movement view updates after leaving the EMG spans tab, including when the last tremor segment has been removed; saved quality flags and tremor annotations are not changed by filtering.

Saving a **Rejected** single-unit decision unchecks **Good recording**. Saving **Accepted** preserves the recording’s existing good/not-good marking, including when re-accepting an already accepted unit. A recording can therefore have an accepted single unit while remaining not good for another reason. This applies to both new sorts and reviews of previously saved sorts, and the JSON `good_recording` value reflects the saved flag. On the first launch of this version, existing rejections that still match their saved sort and selected cluster are also unmarked as good. This correction is recorded in the flag history and runs once, preserving later manual changes to the Good recording checkbox. Reviews, notes, ECoG choices, and tremor segments are retained.

## EMG spans review

The **Good recording** checkbox shows the saved marking for the selected recording. On the EMG spans tab, tick or untick it to save a change immediately. On the other tabs, click **Unlock** first. The saved rating returns when switching recordings or reopening Viz. When **Good**, **Bad**, or **Movement** is active, the patient list refreshes after leaving the EMG spans tab so the recording being reviewed stays available until then.

Click **Next patient**, at the top right, to continue reviewing the next patient's recordings. It follows the patient list and its current filters, keeps your saved ECoG and tremor markings, and opens the next patient's first listed recording on the same tab. The button is disabled at the last patient in that list.

Open a recording and click **EMG spans**. The patient list shows the recordings that match the current filters. Tick all three formats and choose **All** to see every recording of that participant. For each recording:

EMG spans opens on the neuron selected in the patient list. Switching neurons in the list or with **‹** and **›** updates every tab. The ECoG list is rebuilt from that selected neuron's recorded channels and saved labels; channels absent from that neuron are omitted. For example, a patient’s right-side recordings can show an ECoG channel that the left-side recordings do not have. Saved good ECoG choices remain shared by matching channel name within the patient.

1. The neuron is at the top: its spike channel, with the sorted spikes in red as on the Traces tab. All traces cover the recording's saved span, the segment selected for spike sorting, or the full recording if no span has been set. They share one time range, so zooming one zooms them all. Selecting a recording always uses its span, including recordings with older Whole recording or first-N-spike choices, and the range controls (**Crop To**) are no longer shown. Span edits on the Traces tab carry over; unlocking the span there temporarily shows the full trace so the span can be resized.
2. The **ECoG** line at the bottom says which channels are marked good. Click **Unlock** to change the ticks. These choices apply to the whole patient and appear on every recording of that patient; the export lists the matching channels for each recording. If a recording has more than one spike channel, unlocking also shows the menu for choosing it.
3. The EMG channels are below the neuron, with a color key above them: gray for Rest, orange for Involuntary movement (tremor) and blue for Voluntary movement. White is unmarked. The line above each channel gives the total time of each type. Spans are locked when a recording opens, so they cannot be moved by accident. Click **Unlock** to change them and **Lock** when finished; they also lock again when you switch recordings. While unlocked, the color key becomes a row of buttons: pick a type, then drag across an EMG trace to mark it. Rest is the background under the other types. Marking a movement on a blank trace makes everything around it Rest, and removing or moving a span leaves Rest behind, or the surrounding type if it is the same on both sides. **Erase** is the only color that leaves a stretch unmarked, for example over an artifact. Click a movement span to see its exact times, then click a color to change its type, or press Delete or click **Remove span** to remove it. Drag a span to move it, or its edge to resize it: this works on movement spans of the picked type, including the one you just drew, and on any movement span you have clicked. Rest itself does not move. Dragging anywhere else marks a new span. **Undo** (Command-Z) steps back through the span edits made since the recording was opened. Spans on a channel never overlap: a new span takes its time from the others, and touching spans of the same type become one. Each channel's annotations save separately for the current recording and appear immediately when reopened, while waveforms load. Saved times outside the displayed range are kept. Scrolling over a waveform moves through the page; Shift-scroll zooms all the traces in time.

### Raw, filtered or overlay, manual or auto

Two switches above the traces work independently.

**Raw** shows the recorded EMG. **Filtered** shows how movement is found: the filtered trace, rectified, in gray, its level in black and the threshold as a dashed red line. Movement is where the level stays over the threshold. Tremor is found by its rhythm, so it can also sit under the line. Tall peaks run off the top so that the level is easy to see. A channel without a dashed line has no clear split between rest and movement.

**Overlay** draws the stages of an adjustable filter over the raw EMG. It is separate from the filter of Filtered and Auto, and it changes no spans, recordings or exports. Each trace has a checkbox, with its settings beside it. They stay as you move between recordings and patients, until Viz closes.

- **Raw**: the recorded EMG around its mean.
- **Bandpass**: a fourth-order Butterworth filter run forward and backward, 1–450 Hz at first. The upper cutoff must be under half the sampling rate of the channel. EMG in this library is sampled at 1,000 Hz or more.
- **Envelope**: the size of the analytic signal (Hilbert transform) of the bandpassed EMG.
- **RMS**: the moving RMS of the envelope, over a centered 100 ms window at first.
- **Power**: the power of the bandpassed EMG within a frequency range, 1–10 Hz at first, in amplitude units², on its own axis on the right. Each sample uses a centered 1 s Hann window with its mean removed, so the first and last 0.5 s of a run have no value. It is not normalized.

Gaps in a recording are never bridged. The calculations are in `App/emg_processing.py` and `App/emg_power.py`.

### Spectrum

Click **Spectrum**, then drag across an EMG trace. The spectrum of that stretch appears in a panel below the traces, beside the ones you added before, also from other recordings and patients. Shift-drag moves the view. The panel takes the place of the neuron. **Close** clears the stretches. They are not saved.

Color shows the stretch and line style shows the stage: Raw, Bandpass, Envelope or RMS. Each stretch keeps the filter settings it was added with. The spectra are Welch estimates (`App/emg_psd.py`): Hann windows of up to 2 s, half overlapping, with the mean of each window removed. No window crosses a gap. The line under the panel gives the length analyzed, the number of windows, the frequency steps and any warnings.

**Manual** shows the spans you marked. **Auto** shows the spans found in the filtered EMG, with the same types and colors. Auto is a view: its spans are worked out each time, cannot be edited, are not saved and are not exported. Your own spans stay as they are.

**Cautious** appears beside Auto. It turns weak voluntary movement into **Unclear** (yellow), which is neither rest nor movement. Movement is weak when its typical level is less than 8 dB, or 2.5 times, over the rest of its channel. Tremor does not change. A channel whose level barely changes has no spans in Auto, because its EMG alone cannot tell rest from a steady contraction.

With two or more EMG channels, **Most voluntary movement** names the channel that has at least 5 s of voluntary movement and at least twice as much as any other channel, counted from the spans on screen. Otherwise it says **unclear**, and the tooltip says why. In the 305 marked recordings with two or more channels, it names a channel in 85 from the spans marked by hand and in 111 from Auto. Where both name one, it is the same channel in 91% (95% CI 81–98%, 47 recordings, 22 patients). It counts seconds of movement, not signal quality, so check that the trace looks like muscle activity. It does not show which side of the body, limb or muscle the channel recorded, and it should not be used to leave recordings out. It is not saved or exported.

`App/emg_movement.py` finds the spans, on each channel by itself and within the recording’s span. Movement is judged by strength:

1. The trace is filtered at 20–450 Hz, with notches at 60 Hz and its harmonics.
2. Its level is the linear envelope: the rectified trace after a 1 Hz zero-phase low-pass. Bursts under 0.5 s with 0.75 s of quiet on both sides are taken out first, so that blips are not smeared into movement.
3. Otsu’s method splits the level into quiet and active. If the two differ by less than 4 dB there is no threshold.
4. Movement is the level over the threshold for at least 1 s. Pauses under 1 s are closed.

Tremor is judged by rhythm, whatever its strength:

5. In the 6 s around each moment, the autocorrelation of the rectified trace gives how well the bursts repeat 3 to 8 times a second, from 0 to 1. The next burst and the one after it both have to match, and better than bursts at a faster or slower rate do.
6. Tremor is a stretch of at least 5 s where that match stays over 0.1 and averages over 0.25, with bursts that vary by at least 2.5 dB (SD).
7. All other movement is voluntary.

Auto was compared with the spans marked by hand in 76 patients (871 channels, 13.9 h; 19 patients have marked tremor). The 95% intervals are from resampling patients.

- Movement or rest: the same for 84% of the time (Cohen’s kappa 0.63, 95% CI 0.57–0.68).
- Tremor: it found 66% of the marked tremor time (95% CI 46–86%), and 86% of what it called tremor was marked as tremor (95% CI 74–93%). It called 2% of the marked voluntary time tremor (95% CI 0–5%).
- 3.11.0 on the same channels: kappa 0.57, 52% of tremor found, 81% of it right, 4% of voluntary time called tremor.

The settings were chosen on these patients, so new patients may do worse. Most of the choices were made on 38 of them. In those, Auto found 83% of the marked tremor time (95% CI 70–94%, 10 patients). In the other 38 it found 41% (95% CI 28–72%, 9 patients), less than the 54% of 3.11.0, and 82% of what it called tremor was marked as tremor, against 75%. The cut-offs in step 6 are strict on purpose: lower ones find more tremor and also call more voluntary movement tremor. Tremor whose rate changes from burst to burst is the most often missed.

The 8 dB of Cautious was chosen on the first 38 patients and scored once on the other 38. In those, Auto called 6.1% of the time marked as rest movement (95% CI 3.5–9.4%), and Cautious 1.3% (95% CI 0.1–3.7%). Auto found 89% of the movement that was kept in the review of December 19 (95% CI 85–92%), and Cautious 65% (95% CI 56–72%).

Voluntary movement needs a quiet stretch for comparison. In the 86 channels marked as movement from end to end, Auto found 25% of the voluntary time and 86% of the tremor time.

Exports use Span for all recordings by default, including recordings that have not been reopened and still have older Whole recording or first-N-spike choices saved. Each EMG channel's exported tremor intervals are clipped independently to the exported range; the saved original segment times are retained.

Changes save to Viz's separate annotation database. The original recordings stay read-only. Click **Export everything** to save all of it, with the clinical data, in one file.

The export format is `viz-intraop-v5`. The file starts with `about`, which explains each part. Its `recordings` list has `recording_path` (inside `raw_UCSF`), `neuron_notes`, `spike_times_seconds` and `emg_spans_in_figures`. Each recording also includes:

- `good_recording`: true if the recording is marked **Good recording**, otherwise false. Recordings without a saved marking export false. This reads the same saved flag as the Good recording checkbox, including recordings that have not been opened during the session. Re-export existing JSON files to include this field.
- `crop.mode`: `span`, `whole_recording`, or `first_n_spikes`.
- `crop.requested_spikes`: N for a first-N-spike crop; null for Span and whole recordings.
- `crop.interval_seconds`: `{ "start": ..., "end": ... }` for a usable range. Span uses the current saved spike-sorting segment; whole recordings use 0 through the recording duration. An unavailable recording or an invalid/incomplete requested crop has a null interval.
- `status`: `span_ready`, `span_unavailable`, `whole_recording`, `crop_ready`, `insufficient_spikes`, or a status explaining an outdated/missing sort or label.
- `single_unit_analysis_ready`: true for a current accepted saved cluster using Span, the whole recording, or a valid requested crop. There is no 1,000-spike minimum for this flag.

`first_1000_spikes_seconds` remains as a compatibility field and is populated only for a valid crop of exactly 1,000 spikes. Consumers should use `crop.interval_seconds` and the v3 mode/status values. Full recordings retain every saved tremor interval; Span and valid spike crops clip exported tremor intervals to the chosen range, separately for each EMG channel. The database retains the original segment times. `emg_spans` lists every EMG span with its `start`, `end` and `type` (`rest`, `tremor`, `voluntary`, or null for spans saved before types existed). `emg_tremor_segments` lists the same movement intervals without types and leaves out rest. Existing JSON exports must be regenerated.

For `.mpx` recordings, `spike_channels` lists recorded SPK channels. For `.plx` recordings, it lists recorded channels labeled Spike, including saved sorted channels if a file is temporarily unavailable. A listed channel alone does not indicate that its unit review has been accepted.

## Single-unit review

Select a spike channel and open **Sort spikes**. The tab has the sorting controls and trace, a row with the waveforms, clusters (PCA), interspike intervals and spike size over time, and the review notes. Click **Sort**, choose a cluster, and inspect its interspike-interval histogram, spike amplitudes, and cardiac reference (when available). The 0–3 ms region stays shaded; short intervals are not discarded. The cluster selector, **Sort**, **Accept unit**, and **Reject unit** remain visible while scrolling. Scroll to move through the page.

Click **Accept unit** or **Reject unit** to save the selected cluster and review notes and return to the recording. For an unchanged saved cluster, these buttons update only its review; rerunning the sort or changing clusters saves the new selection with the decision. The saved decision appears when reopened. Clusters below 1,000 spikes display a warning but can still be accepted and use the whole recording or a smaller crop. Earlier review notes and assessments are retained. Reviews become stale if the saved sort or selected cluster changes.

EMG spans displays the single-unit review state. An accepted cluster can be exported using Span, the whole recording, or a valid first-N-spike crop, including clusters below 1,000 spikes. `single_unit_analysis_ready` requires a current compatible saved sort and an accepted decision; an incomplete or stale requested crop makes it false. This flag records the app's review and range state, not a separate certification of study eligibility.

## Share everything in one file

Click **Export everything** below the patient list, or choose **File → Export everything…**. Viz saves one JSON for the whole library. In the project it goes to `001_data/UCSF_units_ECoG.json`. Saving under the same name replaces the older file once the new one is complete. Accept, reject or discard an open sort before exporting.

| In the file | What it is |
|---|---|
| `about` | What each part means |
| `patients` | Clinical data by study ID, without names, birth dates or calendar dates |
| `recordings` | One readable entry per recording: quality flag, note, neuron decision, spike times, firing rate, EMG spans, good ECoG channels, and `repeat_of` when another recording holds the same neuron |
| `figure_lists` | The lists in `001_data/results` that the figure scripts read. Viz adds them only inside the project. |
| `manifest`, `review_rows`, `review_checksums` | What Viz needs to open the file again |

The file leaves out the patient numbers of the hospital spreadsheets and the file times of the recordings, because a file time can be the date of the surgery. Notes and review comments are included as written, so check them before sending the file outside the lab.

Spike waveforms are not in the file, because Viz can cut them from the recordings again. Before it leaves them out, Viz checks each sort: the times and waveforms from the recording must match the saved ones exactly. A sort that does not match is stored whole. Older versions of the sorts (the undo history) stay in your own Viz.

To open the file, the other person needs Viz 3.14.0 or later and the same recordings in the same `raw_UCSF` folders:

1. Open Viz, select the `raw_UCSF` folder if asked, and wait for the patient list.
2. Choose **File → Import markings…** and select the file.
3. Viz compares every recording with the original by SHA-256, then cuts the waveforms. This takes a minute or two. A missing or different recording, or a damaged file, stops the import and changes nothing.

Each import creates a separate folder under `Viz markings/Review copies/`. It never changes existing markings or earlier imports. **File → Use my local markings** returns to your own markings, and **File → Choose saved markings…** opens any imported copy. An imported copy can be exported too. If the computer has no clinical data file, the import adds the one from the export.

Viz still imports files from versions 3.6.0 to 3.13.3. Those versions cannot open the new file. Import the file as Viz saved it: the reader works line by line, so a reformatted copy will not open. Any program that reads JSON can use it.

## Build from a clone

On an Apple silicon Mac, pull the repository, install Python 3.12, and run from Terminal:

```sh
cd "/path/to/Viz/Source code"
./build.sh
```

The script sets up Python in `~/.venvs/Viz` on its first run, installs the pinned packages, and builds `Viz.app` **beside** the `Source code` folder. It signs the app locally with an ad hoc signature. It targets Apple silicon (`arm64`); other Macs need a change to the build script. Internet access is needed for the first dependency install. Close Viz before rebuilding because the script replaces the built app. It does not touch `Viz markings`.

The recordings and annotations are **not** in Git. Obtain the MAP, MPX, and PLX files separately and keep them in their `raw_UCSF` patient-folder layout. Viz creates `Viz markings` beside the app and saves each computer's recording location there. If automatic discovery does not find the library, select it once when prompted. The app creates its own annotation database and cache there; these are local to each collaborator. Existing sorts, notes, crop decisions, channel labels, and other annotations do not travel through Git. Use the complete export and import described below to share them.

## Pull and rebuild after source changes

With Viz closed, pull the latest changes in `Source code` and run `./build.sh` from that folder. Commit changes to `App/`, `requirements.txt`, `build.sh`, and this README. The `.gitignore` excludes the virtual environment, build products, backup app/source copies, caches, and database files. Do not add `raw_UCSF`, `Viz markings`, or exported patient data to the repository.

## Initial verification

The packaged 3.5.3 app found 94 patient folders in `raw_UCSF` and opened representative MAP, MPX, and PLX recordings without reader errors. It displayed a real PLX waveform and loaded its imported sort with 1,605 selected-cluster spikes. The first 1,000 define a crop from 0.0565 to 43.8593 seconds. Source GUI checks covered the PLX filter, plot height resizing, notes, enlarged non-electrode trace, Spectra selection, and Shift-scroll zoom in all three windows. The channel-label UI check opened 11 dropdowns for a real PLX recording, saved Spike/ECoG/EMG choices in an isolated support folder, and confirmed that Crop Data listed those roles. Export and crop-invalidation checks passed. Code signing and SQLite integrity checks passed. Every older Viz row in flags, sorts, notes, crops, ECoG choices, and single-unit reviews remained unchanged. The pre-label annotation backup is `Viz markings/Workspace/00 Viz/Data/recording_flags.before-channel-labels-20261117.db`. Viz discovers 531 recordings: 126 MAP, 74 MPX, and 331 PLX. Files under `excluded` are intentionally skipped.

## Version history

Version 3.16.0 adds Overlay and Spectrum to EMG spans, from versions 3.7.3 to 3.7.12 of the main branch, and frees windows and menus only on the main thread, which fixes a crash while changing recordings. Version 3.15.0 adds Cautious to Auto in EMG spans, and says when a channel barely changes. Version 3.14.0 exports everything as one small file, with the clinical data and without waveforms, and keeps `Viz markings` beside the app. Version 3.13.3 reads the recordings and clinical data from `Shared`. Version 3.13.2 renames Viz Test to Viz, and keeps the recordings and markings in `001_data`. Markings exported by Viz Test still import. Version 3.13.1 opens the `raw_UCSF` folder beside the app first and works on any Apple silicon Mac from the synced folder. Version 3.13.0 names the EMG channel with clearly the most voluntary movement, or says that the lead is unclear. Version 3.12.0 finds tremor by its rhythm, draws the EMG level as a smooth envelope, makes the panels taller and draws the plots faster. Version 3.11.0 adds the filtered EMG with its threshold to EMG spans, and gives Auto the same movement types as Manual. Version 3.10.0 adds Auto, which finds movement from the filtered EMG. Version 3.9.1 stops scrolling from zooming the plots. Version 3.9.0 lets every plot zoom and move freely, gives the panels on Traces, Sort spikes and EMG spans their own heights, uses Perception’s light colors and type, and shortens the text on every tab. Version 3.8.0 puts every view in one window. Traces, Sort spikes, Features, EMG spans (called Crop Data in earlier versions), Spectra and Clinical data are now tabs beside the patient list. The saved markings and the export format are the same as in 3.7.1. Version 3.7.1 removes Sustained muscle contraction, and spans saved with that type now load and export as Voluntary movement. Version 3.7.0 gives every EMG span a type (Rest, Involuntary movement, Voluntary movement or Sustained muscle contraction), redesigns Crop Data around the neuron and color-coded EMG traces that are marked by dragging, and adds a Clinical data window. Markings exported from it need version 3.7.0 or later, because earlier versions cannot open typed spans. Version 3.6.1 adds Show movement recordings, a view of all recordings with saved tremor segments regardless of recording quality. Version 3.6.0 adds complete, portable markings export/import, including all neuron comments, saved sorts, feature results, and histories. Version 3.5.14 preserves the recording quality flag when accepting or re-accepting a unit. Version 3.5.13 adds Only bad recordings and clears the Good recording flag for rejected single-unit sorts. Version 3.5.12 opens Crop Data on the active neuron and keeps its ECoG list, main view, and Spectra aligned when switching neurons. Version 3.5.11 includes a good_recording boolean in every JSON recording entry. Version 3.5.10 adds an editable Good recording checkbox to Crop Data, synchronized with the main window and saved recording flag. Version 3.5.9 adds a Next patient button beside the Crop Data export button. Version 3.5.8 also defaults every exported recording to Span, including recordings that have not been reopened. Version 3.5.7 opens every recording in Crop Data at Span, including recordings with older saved crop choices, while retaining all tremor segment times. Version 3.5.6 adds Span as the default range and a scrollable panel for every EMG channel, with separate tremor controls and lists. Version 3.5.5 combines sorting and single-unit review in one scrollable window with Accept unit and Reject unit buttons. Version 3.5.4 added whole-recording ranges by default, optional first-N-spike crops, v2 JSON range metadata, and single-unit decisions without required checkboxes.
