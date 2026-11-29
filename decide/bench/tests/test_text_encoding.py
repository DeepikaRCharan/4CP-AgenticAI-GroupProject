"""Text files in the bench and Sense are read and written as UTF-8 on every OS.

On Windows, Python's default text encoding is cp1252, so a UTF-8 "°" read
without ``encoding=`` comes back as "Â°". That is how every risk record in the
first live run (#21) was saved: "Austin 108Â°F". These tests make the default
cp1252 on any OS, as on Windows, and check that the readers still get the text
right.
"""

import ast
import io
import json
from pathlib import Path

import pytest

from decide.bench import FakeTools, load_cases, load_facility, load_scenario
from sense.credentials import load_env_file

REPO_ROOT = Path(__file__).resolve().parents[3]
CHECKED = ("decide/bench", "sense")  # the bench and the Sense stage, tests left out
TEXT_IO = ("open", "read_text", "write_text")


@pytest.fixture
def windows_default_encoding(monkeypatch):
    """pathlib asks io.text_encoding when no encoding is given; answer cp1252, as Windows does."""
    monkeypatch.setattr(io, "text_encoding", lambda encoding, stacklevel=2: encoding or "cp1252")


def test_the_check_reproduces_the_windows_bug(windows_default_encoding):
    path = REPO_ROOT / "decide" / "bench" / "scenarios" / "E01.json"
    assert "Â°F" in path.read_text(), "the fixture should garble an unspecified read"


def test_scenarios_keep_their_degree_signs_on_windows(windows_default_encoding):
    for case in load_cases():
        scenario = load_scenario(case["case_id"])
        assert "Â" not in json.dumps(scenario, ensure_ascii=False), case["case_id"]
    drivers = load_scenario("E01")["risk_record"]["top_drivers"]
    assert any("Austin 108°F" in d for d in drivers)
    risk = FakeTools(load_scenario("E01")).call_data("get_risk_score")
    assert "Â" not in json.dumps(risk, ensure_ascii=False)  # what the agents are shown
    assert load_facility()["curtailable_mw"] == 1.0


def test_the_env_file_loads_on_windows_even_with_a_bom(tmp_path, windows_default_encoding):
    env_file = tmp_path / ".env"
    text = "SENSE_TEST_FIRST=one\n# note: 108°F\nSENSE_TEST_SECOND=two\n"
    env_file.write_bytes(text.encode("utf-8-sig"))  # Notepad's "UTF-8 with BOM"
    env: dict[str, str] = {}
    assert load_env_file(env_file, env) == ["SENSE_TEST_FIRST", "SENSE_TEST_SECOND"]
    assert env == {"SENSE_TEST_FIRST": "one", "SENSE_TEST_SECOND": "two"}


def text_io_without_encoding(source: str) -> list[str]:
    """open/read_text/write_text calls in text mode that don't name an encoding."""
    missing = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name not in TEXT_IO or any(k.arg == "encoding" for k in node.keywords):
            continue
        modes = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
        modes += [k.value.value for k in node.keywords if k.arg == "mode" and isinstance(k.value, ast.Constant)]
        if not any("b" in m for m in modes):
            missing.append(f"line {node.lineno}: {ast.unparse(node)[:80]}")
    return missing


def test_every_text_read_and_write_names_its_encoding():
    found = {}
    for folder in CHECKED:
        for path in sorted((REPO_ROOT / folder).rglob("*.py")):
            if "tests" in path.parts:
                continue
            missing = text_io_without_encoding(path.read_text(encoding="utf-8"))
            if missing:
                found[str(path.relative_to(REPO_ROOT))] = missing
    assert not found, found


def test_the_scan_catches_a_missing_encoding():
    assert text_io_without_encoding('p.read_text()\nopen(f, "rb")\np.open(newline="")')[0].startswith("line 1")
    assert len(text_io_without_encoding('p.read_text()\nopen(f, "rb")\np.open(newline="")')) == 2
    assert text_io_without_encoding('p.read_text(encoding="utf-8")\np.open("wb")') == []
