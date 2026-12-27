# CRF-Migrate

CRF-Migrate moves SDTM annotations from an annotated CRF (aCRF) to a new version of the blank CRF. When a study's CRF changes, you would normally have to re-place every annotation by hand. CRF-Migrate reads the old aCRF, finds the matching fields in the new CRF, lets you review and fix the pairings, and writes a new annotated PDF.

It runs on your own computer as a local web app. Your PDFs stay on your machine.

New here? Open [docs/guide.html](docs/guide.html) in your browser after you download the project. It explains every feature, with pictures or diagrams for over 80% of them, and works offline.

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Streamlit](https://img.shields.io/badge/streamlit-1.49%2B-red)

![Phase 3: matches waiting for review](docs/screenshots/04_phase3_match.png)

## What it does

- **Reads your existing aCRF.** It pulls out every SDTM annotation with its form, visit, nearby field label and style. It also picks up the arrow connectors that point from an annotation to a field.
- **Reads the new blank CRF.** It finds each form and its fields: text fields, dates, checkboxes and section headers.
- **Matches annotations to fields.** When the label is the same (same spelling and case) on the same form, it is an exact match and is approved for you. Similar labels become fuzzy matches. When no label fits but the form still exists, it falls back to the annotation's position on the page. Otherwise the annotation is left unmatched. If a domain label is still unmatched after the label passes, it falls back to the same page number at its old spot (clamped to the page bounds). Anything that is not exact waits for your review.
- **Lets you fix the pairings.** The Re-pair window shows the old page and the new page side by side, with suggested fields and a search by form. **Zoom to box** zooms both pages in on the annotation.
- **Writes the new aCRF.** You get a PDF with the approved annotations and arrows in place, plus a QC report with written and skipped counts and the IDs of unmatched, re-pairing and placement-adjusted notes.
- **Adapts to your CRF style through profiles.** Rules for sorting annotations, finding form names and visits, matching thresholds and output style all live in a profile, which you edit in the app. No code changes are needed.
- **Lets you edit in bulk.** Phases 1, 2 and 3 can export their records to CSV and import them back after you edit them in Excel.
- **Keeps each study separate.** Every workspace keeps its own files, and you can switch, rename or delete workspaces from the sidebar.
- **Has light, dark and System themes.** System follows your computer's setting.

## Requirements

- Python 3.10 or newer
- Streamlit 1.49 or newer, below 1.56. This is installed for you. Version 1.49 widened Streamlit's large dialogs to 1280 px, which the Re-pair window needs.
- A recent version of Chrome, Edge, Firefox or Safari

## Install

```bash
git clone https://github.com/linm1/CRF-Migrate.git
cd CRF-Migrate

python -m venv .venv
```

Activate the environment. On Windows (Command Prompt or PowerShell):

```
.venv\Scripts\activate
```

On macOS or Linux:

```bash
source .venv/bin/activate
```

Then install:

```bash
pip install -e .
```

## Start the app

```bash
streamlit run app.py
```

Your browser opens at `http://localhost:8501`. If it doesn't, open that address yourself.

## Getting started

You need two PDFs: the **source aCRF** (the previous version, with annotations) and the **target CRF** (the new blank version). The sidebar takes you through the steps in order. A phase unlocks once the step before it is done.

### 1. Choose a profile

![Profile Editor with the Rule Tester](docs/screenshots/01_profile_editor.png)

The active profile is shown in the sidebar under **Active profile**. Click **Change** to pick a different one. `cdisc_standard` is the default and works for most CDISC-style aCRFs. `rave_medidata` and `veeva_vault` are also included.

Open **Profile Editor** to look at the rules or change them:

| Tab | What you set |
|-----|--------------|
| Domains | The SDTM domain codes the rules know about |
| Classification | Rules that sort each annotation into `sdtm_mapping`, `domain_label`, `not_submitted`, `note` or `_exclude`. Rules run from top to bottom and the first one that matches wins. Use the **Rule Tester** below the list to see which rule a piece of text hits. It uses the saved rules, so click **Save** first after you change them. |
| Visits | Patterns that turn page header text into visit names |
| Form Name | How the form name of each source annotation is found, for example the largest bold text in the top part of the page |
| Matching | How close a label must be for a fuzzy match on the same form or across forms, and the confidence scores given to exact and position-only matches |
| Style | Font sizes of the output annotations, or **Use source annotation style** to keep the original look (Text Color and Border Color are saved in the profile, but not applied by the writer in this version) |
| YAML | The whole profile as YAML, with **Download YAML** |

**Duplicate** copies the current profile so you can make your own. **Import** loads a profile from a YAML file. Your changes are kept as a draft until you click **Save**.

### 2. Phase 1: Extract annotations

![Phase 1: annotations from the source aCRF](docs/screenshots/02_phase1_annotations.png)

Upload the source aCRF and click **Extract Annotations & Fields**. The counts show how many annotations were found and how they were sorted. Go through them page by page on the **SDTM Annotations** tab, open one to fix its text, category, form or visit, and use **Add New Annotation** for anything that was missed. The **CRF Fields** tab shows the fields found on the source pages. These are kept only while the app is open, so after a restart the tab and its count are empty until you extract again.

### 3. Phase 2: Extract fields

![Phase 2: fields from the target CRF](docs/screenshots/03_phase2_fields.png)

Upload the new blank CRF and click **Extract Fields**. Check the forms and fields that were found and fix or add any that are wrong.

### 4. Phase 3: Match

Click **Run Matching**. The top cards show the exact match rate and how many matches there are of each type. The list shows only the matches that need you: fuzzy, position-only and unmatched. Use the **Match Type** and **Status** filters to see the others. If the list is empty right after your first run, pick the types you want in **Match Type**. If exact matches are waiting for approval, for example after a CSV import, **Batch Approve Exact** approves all of them at once.

Click the re-pair button on a row to open the **Re-pair field** window:

![Re-pair window zoomed to the annotation](docs/screenshots/05_phase3_repair.png)

- On the left you see the source page (before) and the target page (after), with the annotation and the field you picked marked on them. **Zoom to box** zooms in on them, and **Show full page** zooms back out.
- On the right, pick a field from **Top Suggestions**, or choose a form under **Browse By Form** and filter its fields.
- Click **Confirm** to keep your pick, or **Skip** to close the window without changing the field.

You can also re-pair a match that is already approved. Opening it sets it back to re-pairing, and it stays that way until you click **Confirm**, even if you click **Skip**.

### 5. Phase 4: Output

![Phase 4: output aCRF and QC counts](docs/screenshots/06_phase4_output.png)

Click **Generate**. Only approved matches are written, so the button appears once at least one match is approved. The cards show how many annotations were written, skipped, unmatched, still waiting for re-pairing, or moved slightly to fit their field. If the aCRF has arrows, a line below them shows how many were written. Look through the result in the preview, then click **Download PDF** and **Download QC report (JSON)**.

When you change annotations in Phase 1 or fields in Phase 2, the later phases are marked as not done, and you run them again. Their old files stay in the workspace until they are replaced, and if you reopen the workspace first, the old matches and output show up again. Run Phases 3 and 4 again before you use the output.

## Workspaces

Each workspace is a folder under `sessions/` that keeps everything for one migration:

| File | Contents |
|------|----------|
| `source_acrf.pdf`, `target_crf.pdf` | The PDFs you uploaded |
| `annotations.json`, `arrows.json` | Phase 1 results |
| `fields.json` | Phase 2 results |
| `matches.json` | Phase 3 results, including your re-pairs |
| `output_acrf.pdf`, `qc_report.json`, `arrow_matches.json` | Phase 4 results |
| `audit_log.json` | A timestamped list of what was done |
| `*_export.csv`, `*_import.csv` | Copies of the CSV files you export or import |

Under **Workspace** in the sidebar, click **Change** to start a new session, switch to another one, rename it or delete it.

## Settings and dark mode

![Dark theme with the Settings panel open](docs/screenshots/07_dark_mode.png)

Click the gear next to **CRF-MIGRATE** at the top of the sidebar to open **Settings**. Under **Theme**, pick Light, Dark or System. System follows your computer's light or dark setting and is the default the first time you start the app. Your choice is saved in `~/.crf-migrate/preferences.json` and is used the next time you open the app.

Settings also shows the folder where your workspaces are saved and the app and Streamlit versions. Click the back arrow to return to the pages.

## Opening the output in other PDF viewers

The output PDF works with Adobe Acrobat. In Kofax Power PDF you can edit, move and resize the annotations, but an annotation's border can change to its text color when you resize it ([issue #9](https://github.com/linm1/crf-migrate/issues/9)).

## For contributors

```bash
pip install -e ".[dev]"
pytest
```

The app starts from `app.py`. The pages are in `ui/`, the extraction, matching and writing code is in `src/`, the profiles are in `profiles/`, and the tests are in `tests/`.

When you change the app, update `docs/guide.html` in the same pull request: check the prose, screenshots, feature list and "What changed" section by hand, then update its fingerprints. `tests/test_guide.py` fails on unupdated fingerprints, missing or removed UI labels, broken feature links, or remote assets.

## License

CRF-Migrate uses PyMuPDF, which is licensed under **AGPL-3.0**. Check that this license works for how you use the tool.

All other project code is provided as is, for internal or research use.
