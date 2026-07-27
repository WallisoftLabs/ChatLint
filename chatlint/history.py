"""Mine chat-template revision history to build labelled test cases.

A conformance suite that only checks properties its author imagined is
unfalsifiable. Template history fixes that. Every commit that edits a
chat_template is a labelled pair: the version before is known-broken in some
way, the version after is the vendor's own correction. A property set is
adequate only if it separates the pair and points at the right defect.

This is the suite's own test suite. Measured on the Gemma 4 pair, prefix
stability alone scored 0/13 shapes; adding structural properties took it to 6/13.
That number is the metric to improve.
"""

from __future__ import annotations

import itertools
import json
import re
from dataclasses import dataclass

import requests

from .render import PACKAGE_ROOT

API = "https://huggingface.co/api/models"
RAW = "https://huggingface.co"
# Anchored to the package, not the CWD, so an installed `chatlint --audit` finds
# the revisions it already fetched instead of silently re-downloading them into
# whatever directory it happened to be run from.
CACHE = PACKAGE_ROOT / "_cache"

# Commit titles that claim a template fix. Used for labelling, not filtering:
# pairs come from the file actually changing, so a silent fix is still caught.
FIX_HINT = re.compile(
    r"chat[ _-]?template|jinja|tool[ _-]?call|turn[ _-]?tag|prefix|eos|bos|template",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Revision:
    repo: str
    sha: str
    date: str
    title: str
    source: str


@dataclass(frozen=True)
class Pair:
    """A template before and after a vendor's own fix."""

    repo: str
    before: Revision
    after: Revision

    @property
    def name(self) -> str:
        return f"{self.repo.split('/')[-1]}@{self.after.sha[:8]}"

    @property
    def claimed_fix(self) -> bool:
        return bool(FIX_HINT.search(self.after.title))


def _cached_get(url: str, key: str) -> str | None:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / key
    if path.exists():
        text = path.read_text(encoding="utf-8")
        return None if text == "\x00MISSING" else text
    try:
        r = requests.get(url, timeout=30)
    except requests.RequestException:
        return None
    text = r.text if r.ok else "\x00MISSING"
    path.write_text(text, encoding="utf-8")
    return None if text == "\x00MISSING" else text


def list_commits(repo: str) -> list[dict]:
    raw = _cached_get(f"{API}/{repo}/commits/main", f"commits__{repo.replace('/', '__')}.json")
    if not raw:
        return []
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return []


def template_at(repo: str, sha: str) -> str | None:
    """The chat template at one revision, from either place vendors put it."""
    slug = f"{repo.replace('/', '__')}__{sha[:12]}"
    src = _cached_get(f"{RAW}/{repo}/raw/{sha}/chat_template.jinja", f"tpl__{slug}.jinja")
    if src and src.strip():
        return src
    raw = _cached_get(f"{RAW}/{repo}/raw/{sha}/tokenizer_config.json", f"tokcfg__{slug}.json")
    if not raw:
        return None
    try:
        cfg = json.loads(raw)
    except json.JSONDecodeError:
        return None
    tpl = cfg.get("chat_template")
    if isinstance(tpl, str):
        return tpl
    if isinstance(tpl, list) and tpl and isinstance(tpl[0], dict):
        return tpl[0].get("template")
    return None


def revisions(repo: str) -> list[Revision]:
    """Distinct template versions, oldest first.

    Walks every commit and keeps the ones where the template text changed, so a
    fix landed without mentioning it in the title still shows up.
    """
    commits = list(reversed(list_commits(repo)))
    out: list[Revision] = []
    for c in commits:
        src = template_at(repo, c["id"])
        if not src:
            continue
        if out and out[-1].source == src:
            continue
        out.append(
            Revision(
                repo=repo,
                sha=c["id"],
                date=str(c.get("date", ""))[:10],
                title=c.get("title", ""),
                source=src,
            )
        )
    return out


def pairs(repo: str) -> list[Pair]:
    revs = revisions(repo)
    return [Pair(repo=repo, before=a, after=b) for a, b in itertools.pairwise(revs)]


def harvest(repos: list[str]) -> list[Pair]:
    out: list[Pair] = []
    for repo in repos:
        out.extend(pairs(repo))
    return out
