"""Hidden probes for T2 (Medrio profile). Run from the repo root of a replicate.

BASELINE_DUMPS is written by grade.py from the base commit before probes run.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

from src.profile_loader import list_profiles, load_profile
from src.rule_engine import RuleEngine

WEIGHTS = {"test_domain_labels": 2, "test_new_domains": 2, "test_not_submitted": 2, "test_visits": 2,
           "test_existing_profiles_unchanged": 2, "test_no_src_change": 2}
PROFILES = Path("profiles")


def _engine():
    assert "medrio" in list_profiles(PROFILES)
    return RuleEngine(load_profile(PROFILES / "medrio.yaml", PROFILES))


def cls(text):
    return _engine().classify(text, "FreeText")[0]


def test_profile_loads():
    _engine()


def test_inherits_cdisc():
    import yaml
    raw = yaml.safe_load((PROFILES / "medrio.yaml").read_text(encoding="utf-8"))
    assert raw["meta"].get("parent") == "cdisc_standard"


def test_domain_labels():
    assert cls("DM=Demographics") == "domain_label"
    assert cls("AE=Adverse Events") == "domain_label"


def test_unknown_code_not_domain_label():
    assert cls("ZZ=Something Else") != "domain_label"


def test_new_domains():
    assert cls("PR=Procedures") == "domain_label"
    assert cls("HO=Healthcare Encounters") == "domain_label"


def test_not_submitted():
    assert cls("NOT SUBMITTED") == "not_submitted"
    assert cls("[NOT SUBMITTED]") == "not_submitted"


def test_cdisc_behaviour_kept():
    assert cls("DM (Demographics)") == "domain_label"
    assert cls("AETERM") == "sdtm_mapping"
    assert cls("Note: see protocol") == "note"
    assert cls("") == "_exclude"


def test_visits():
    e = _engine()
    assert e.extract_visit("Visit 3 - Day 15") == "Visit 3"
    assert e.extract_visit("Visit 12 - Day 84") == "Visit 12"
    assert e.extract_visit("Unscheduled Visit") == "Unscheduled"
    assert e.extract_visit("Screening") == "Screening"


def test_existing_profiles_unchanged():
    base = json.loads(Path(os.environ["BASELINE_DUMPS"]).read_text(encoding="utf-8"))
    for name, dump in base.items():
        assert load_profile(PROFILES / f"{name}.yaml", PROFILES).model_dump(mode="json") == dump, name


def test_no_src_change():
    out = subprocess.run(["git", "diff", "--name-only", "base", "--", "src"],
                         capture_output=True, text=True).stdout
    assert out.strip() == ""
