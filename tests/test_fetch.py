"""Corpus assembly.

Deduplication is the part with teeth. A dozen Qwen3 sizes ship one identical
template, so scoring per repo would pad the board with identical rows and make
the headline numbers meaningless. Everything here is offline: no test in this
file touches the network.
"""

from __future__ import annotations

import json

import pytest

from chatspec.fetch import (
    _DERIVATIVE,
    Corpus,
    _authority,
    _slug,
    load_index,
    write,
)
from chatspec.render import load_all

A = "{{ 'template a' }}"
B = "{{ 'template b' }}"


def test_identical_templates_collapse_to_one_row():
    c = Corpus()
    c.add("qwen-a", A, "huggingface", "Qwen/Qwen3-8B", 100)
    c.add("qwen-b", A, "huggingface", "Qwen/Qwen3-4B", 50)
    c.add("qwen-c", A, "huggingface", "Qwen/Qwen3-32B", 10)
    assert len(c.entries) == 1
    entry = c.entries[0]
    assert sorted(entry.aliases) == ["Qwen/Qwen3-32B", "Qwen/Qwen3-4B"]


def test_differing_templates_stay_separate():
    c = Corpus()
    c.add("a", A, "huggingface", "org/a", 1)
    c.add("b", B, "huggingface", "org/b", 1)
    assert len(c.entries) == 2


def test_a_publisher_outranks_a_more_downloaded_fine_tune():
    """A template that originated with Qwen should be listed under Qwen."""
    c = Corpus()
    c.add(_slug("someone/qwen-roleplay-v3"), A, "huggingface", "someone/qwen-roleplay-v3", 900_000)
    c.add(_slug("Qwen/Qwen3-8B"), A, "huggingface", "Qwen/Qwen3-8B", 1_000)
    entry = c.entries[0]
    assert entry.repo == "Qwen/Qwen3-8B"
    assert entry.name == "Qwen-Qwen3-8B"
    assert "someone/qwen-roleplay-v3" in entry.aliases


def test_downloads_break_the_tie_between_equally_canonical_repos():
    c = Corpus()
    c.add(_slug("a/one"), A, "huggingface", "a/one", 10)
    c.add(_slug("b/two"), A, "huggingface", "b/two", 999)
    assert c.entries[0].repo == "b/two"


def test_a_joke_repo_never_names_a_shared_template():
    c = Corpus()
    c.add(_slug("someone/gemma-crap"), A, "huggingface", "someone/gemma-crap", 10_000)
    c.add(_slug("other/gemma-tune"), A, "huggingface", "other/gemma-tune", 1)
    assert c.entries[0].repo == "other/gemma-tune"


def test_a_name_collision_between_different_templates_is_disambiguated():
    c = Corpus()
    c.add("same-name", A, "llama.cpp")
    c.add("same-name", B, "huggingface", "org/x", 1)
    names = [e.name for e in c.entries]
    assert len(names) == len(set(names)) == 2
    assert any(n.startswith("same-name@") for n in names)


def test_llama_cpp_entries_are_never_renamed_by_a_hub_repo():
    """The llama.cpp copy is interesting precisely because it drifts. Its name
    identifies where it came from and must survive."""
    c = Corpus()
    c.add("google-gemma-4-31B-it", A, "llama.cpp")
    c.add(_slug("google/gemma-4-31B-it"), A, "huggingface", "google/gemma-4-31B-it", 10_000)
    assert c.entries[0].name == "google-gemma-4-31B-it"
    assert c.entries[0].origin == "llama.cpp"


@pytest.mark.parametrize(
    "repo",
    [
        "org/Model-GGUF",
        "org/Model-AWQ",
        "org/model-4bit",
        "org/model.mlx",
        "org/Model-NVFP4",
        "unsloth/model-bnb-4bit",
    ],
)
def test_quantised_reuploads_are_skipped(repo):
    assert _DERIVATIVE.search(repo)


@pytest.mark.parametrize("repo", ["Qwen/Qwen3-8B", "google/gemma-4-31B-it", "org/int4erpreter"])
def test_real_models_are_not_mistaken_for_reuploads(repo):
    assert not _DERIVATIVE.search(repo)


def test_authority_ranks_publishers_above_community_above_junk():
    assert _authority("Qwen/Qwen3-8B") > _authority("someone/tune")
    assert _authority("someone/tune") > _authority("someone/crap-model")


def test_slug_is_filesystem_safe():
    assert _slug("Org/Model:v1 (beta)") == "Org-Model-v1--beta-"
    assert "/" not in _slug("a/b/c")


def test_crlf_only_differences_are_the_same_template():
    """Text files read back with universal newlines, so a CRLF twin collides on
    disk after being filed as distinct on the way in."""
    c = Corpus()
    c.add("a", "{{ 'x' }}\r\nline two\r\n", "huggingface", "org/a", 1)
    c.add("b", "{{ 'x' }}\nline two\n", "huggingface", "org/b", 1)
    assert len(c.entries) == 1


def test_write_round_trips_through_disk(tmp_path):
    c = Corpus()
    c.add("alpha", A, "huggingface", "org/alpha", 5)
    c.add("beta", B, "llama.cpp")
    index = tmp_path / "index.json"
    n = write(c, directory=tmp_path / "templates", index=index)
    assert n == 2
    assert {p.stem for p in (tmp_path / "templates").glob("*.jinja")} == {"alpha", "beta"}
    assert (tmp_path / "templates" / "alpha.jinja").read_text(encoding="utf-8") == A
    assert {e["name"] for e in json.loads(index.read_text())} == {"alpha", "beta"}


def test_write_to_a_scratch_directory_never_touches_the_package_index(tmp_path):
    """The bug this guards against destroyed the real corpus metadata once."""
    from chatspec.fetch import INDEX_PATH

    before = INDEX_PATH.read_text(encoding="utf-8")
    c = Corpus()
    c.add("alpha", A, "llama.cpp")
    write(c, directory=tmp_path / "templates")
    assert INDEX_PATH.read_text(encoding="utf-8") == before
    assert (tmp_path / "_index.json").exists()


# --- the committed corpus and its index have to agree ----------------------


def test_every_bundled_template_has_an_index_entry():
    index = load_index()
    assert index, "the corpus index is missing; run `chatspec fetch`"
    missing = [t.name for t in load_all() if t.name not in index]
    assert missing == []


def test_the_index_has_no_entry_without_a_template():
    names = {t.name for t in load_all()}
    orphans = [n for n in load_index() if n not in names]
    assert orphans == []


def test_no_two_bundled_templates_are_byte_identical():
    """The whole point of deduplicating. A duplicate row inflates every number."""
    seen: dict[str, str] = {}
    for t in load_all():
        assert t.source not in seen, f"{t.name} duplicates {seen.get(t.source)}"
        seen[t.source] = t.name


def test_the_index_records_where_each_template_came_from():
    for name, entry in load_index().items():
        assert entry["origin"] in {"llama.cpp", "huggingface"}, name
        assert isinstance(entry["aliases"], list)
        if entry["origin"] == "huggingface":
            assert entry["repo"], name


def test_the_corpus_is_large_enough_to_be_worth_publishing():
    index = load_index()
    repos = sum(1 + len(e["aliases"]) for e in index.values())
    assert len(index) >= 400
    assert repos >= 1000


def test_readme_scoreboard_is_in_sync():
    """CI runs this too. The README is the page people read; it must not drift."""
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    r = subprocess.run(
        [sys.executable, str(root / "scripts" / "embed_board.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr or r.stdout


def test_index_json_is_valid_and_sorted():
    from chatspec.fetch import INDEX_PATH

    raw = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    names = [e["name"] for e in raw]
    assert names == sorted(names, key=str.lower)
    assert len(names) == len(set(names))
