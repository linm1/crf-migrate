# CRF-Migrate

CRF-Migrate moves SDTM annotations from an annotated CRF (aCRF) to a new version of the blank CRF. When a study's CRF changes, you would normally have to re-place every annotation by hand. CRF-Migrate reads the old aCRF, finds the matching fields in the new CRF, lets you review and fix the pairings, and writes a new annotated PDF.

It runs on your own computer as a local web app. Your PDFs stay on your machine.

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Streamlit](https://img.shields.io/badge/streamlit-1.49%2B-red)

![Phase 3: matches waiting for review](docs/screenshots/04_phase3_match.png)

## What it does

- **Reads your existing aCRF.** It pulls out every SDTM annotation with its form, visit, nearby field label and style. It also picks up the arrow connectors that point from an annotation to a field.
- **Reads the new blank CRF.** It finds each form and its fields: text fields, dates, checkboxes and section headers.
- **Matches annotations to fields.** Same label on the same form is an exact match and is approved for you. Similar labels become fuzzy matches. When no label fits, it falls back to the annotation's position on the page. Anything that is not exact waits for your review.
- **Lets you fix the pairings.** The Re-pair window shows the old page and the new page side by side, with suggested fields and a search by form. **Zoom to box** zooms both pages in on the annotation.
- **Writes the new aCRF.** You get a PDF with the approved annotations and arrows in place, plus a QC report that lists what was written, skipped or still waiting for review.
- **Adapts to your CRF style through profiles.** Rules for sorting annotations, finding form names and visits, matching thresholds and output style all live in a profile, which you edit in the app. No code changes are needed.
- **Lets you edit in bulk.** Each phase can export its records to CSV and import them back after you edit them in Excel.
- **Keeps each study separate.** Every workspace keeps its own files, and you can switch, rename or delete workspaces from the sidebar.
- **Has light and dark themes.**

## Requirements

- Python 3.10 or newer
- Streamlit 1.49 or newer, below 1.56. This is installed for you. 1.49 is the first version with the large Re-pair window.
- A recent version of Chrome, Edge, Firefox or Safari

## Install

```bash
git clone https://github.com/linm1/CRF-Migrate.git
cd CRF-Migrate

python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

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
| Classification | Rules that sort each annotation into `sdtm_mapping`, `domain_label`, `not_submitted`, `note` or `_exclude`. Rules run from top to bottom and the first one that matches wins. Use the **Rule Tester** below the list to try a piece of text before you save. |
| Visits | Patterns that turn page header text into visit names |
| Form Name | How the form name is found on each page, for example the largest bold text in the top part of the page |
| Matching | The four match thresholds: exact, fuzzy same form, fuzzy across forms, and position fallback |
| Style | Font, size and colors of the output annotations, or **Use source annotation style** to keep the original look |
| YAML | The whole profile as YAML, with **Download YAML** |

**Duplicate** copies the current profile so you can make your own. **Import** loads a profile from a YAML file. Your changes are kept as a draft until you click **Save**.

### 2. Phase 1: Extract annotations

![Phase 1: annotations from the source aCRF](docs/screenshots/02_phase1_annotations.png)

Upload the source aCRF and click **Extract Annotations & Fields**. The counts show how many annotations were found and how they were sorted. Go through them page by page on the **SDTM Annotations** tab, open one to fix its text, category, form or visit, and use **Add New Annotation** for anything that was missed. The **CRF Fields** tab shows the fields found on the source pages.

### 3. Phase 2: Extract fields

![Phase 2: fields from the target CRF](docs/screenshots/03_phase2_fields.png)

Upload the new blank CRF and click **Extract Fields**. Check the forms and fields that were found and fix or add any that are wrong.

### 4. Phase 3: Match

Click **Run Matching**. The top cards show the exact match rate and how many matches there are of each type. By default the list shows only the matches that need you: fuzzy, position-only and unmatched. Use the **Match Type** and **Status** filters to see the others. If exact matches are waiting for approval, for example after a CSV import, **Batch Approve Exact** approves all of them at once.

Click the re-pair button on a row to open the **Re-pair field** window:

![Re-pair window zoomed to the annotation](docs/screenshots/05_phase3_repair.png)

- On the left you see the source page (before) and the target page (after), with the annotation and the field you picked marked on them. **Zoom to box** zooms in on them, and **Show full page** zooms back out.
- On the right, pick a field from **Top Suggestions**, or choose a form under **Browse By Form** and filter its fields.
- Click **Confirm** to keep your pick, or **Skip** to leave the match as it is.

### 5. Phase 4: Output

![Phase 4: output aCRF and QC counts](docs/screenshots/06_phase4_output.png)

Click **Generate**. Only approved matches are written. The cards show how many annotations were written, skipped, unmatched, still waiting for re-pairing, or moved slightly to fit their field. A line below them shows how many arrows were written. Look through the result in the preview, then click **Download PDF** and **Download QC report (JSON)**.

If you change something in an earlier phase, the later phases are cleared and you run them again.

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
| `*_export.csv` | Written when you click **Export CSV** |

Under **Workspace** in the sidebar, click **Change** to start a new session, switch to another one, rename it or delete it.

## Dark mode

![Dark theme](docs/screenshots/07_dark_mode.png)

Use **Use dark theme** / **Use light theme** at the top of the sidebar to switch.

## Opening the output in other PDF viewers

The output PDF works with Adobe Acrobat. In Kofax Power PDF you can edit, move and resize the annotations, but an annotation's border can change to its text color when you resize it ([issue #9](https://github.com/linm1/crf-migrate/issues/9)).

## For contributors

```bash
pip install -e ".[dev]"
pytest
```

The app starts from `app.py`. The pages are in `ui/`, the extraction, matching and writing code is in `src/`, and the profiles are in `profiles/`. Design notes and investigations are in `docs/`.

## License

CRF-Migrate uses PyMuPDF, which is licensed under **AGPL-3.0**. If AGPL does not work for you, `pypdf` (BSD-3-Clause) can replace it, but annotations would be copied less exactly.

All other project code is provided as is, for internal or research use.
