"""The CLI is the product surface. Its exit codes are what CI actually reads"""

from __future__ import annotations

import json
import pathlib

import pytest
from conftest import GOOD_SOURCE

from chatspec.cli import main


@pytest.fixture()
def good_file(tmp_path: pathlib.Path) -> pathlib.Path:
    p = tmp_path / "chat_template.jinja"
    p.write_text(GOOD_SOURCE, encoding="utf-8")
    return p


@pytest.fixture()
def broken_file(tmp_path: pathlib.Path) -> pathlib.Path:
    p = tmp_path / "broken.jinja"
    p.write_text(
        "{% for m in messages %}<|start|>{{ m.role }}\n{{ m.content }}"
        "{% if m.role != 'user' %}<|end|>{% endif %}{% endfor %}",
        encoding="utf-8",
    )
    return p


def test_check_exits_zero_on_a_sound_template(good_file, capsys):
    assert main(["check", str(good_file)]) == 0
    assert "PASS" in capsys.readouterr().out


def test_check_exits_one_on_a_defect(broken_file, capsys):
    assert main(["check", str(broken_file)]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_strict_fails_a_template_that_only_warns(tmp_path, capsys):
    p = tmp_path / "dated.jinja"
    p.write_text("Today is {{ strftime_now('%Y-%m-%d') }}.\n" + GOOD_SOURCE, encoding="utf-8")
    assert main(["check", str(p)]) == 0
    assert main(["check", "--strict", str(p)]) == 1


def test_check_accepts_several_templates_and_fails_if_any_does(good_file, broken_file, capsys):
    assert main(["check", str(good_file), str(broken_file)]) == 1
    out = capsys.readouterr().out
    assert "PASS" in out and "FAIL" in out


def test_json_summary_is_machine_readable(capsys):
    assert main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["templates"] >= 60
    assert payload["shapes"] >= 13
    assert payload["checks"] == payload["templates"] * payload["shapes"] * 6
    assert set(payload["by_property"]) == {
        "renders",
        "prefix_stability",
        "time_invariance",
        "marker_balance",
        "no_repr_leak",
        "content_order",
    }


def test_scoreboard_writes_a_board(tmp_path, capsys):
    out = tmp_path / "SB.md"
    assert main(["scoreboard", "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# ChatSpec scoreboard")
    assert "| template | models | score |" in text
    assert "distinct chat templates" in text


def test_property_filter_narrows_the_report(capsys):
    assert main(["--property", "renders"]) == 0
    out = capsys.readouterr().out
    assert "renders" in out
    assert "prefix_stability   pass" not in out


def test_running_from_any_directory_finds_the_bundled_corpus(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["templates"] >= 60
