"""Build the corpus, reproducibly, from what the ecosystem is actually running.

Two sources. `llama.cpp`'s bundled templates, because that is what a large share
of local inference actually renders with and it drifts behind the model repos.
And Hugging Face itself, walked by download count, because that is what everyone
else renders with.

Deduplication is the part that matters. A dozen Qwen3 sizes ship one identical
template, and quantised re-uploads copy it again. Scoring each separately would
pad the board with a dozen identical rows, which is both uninformative and the
fastest way to have the whole thing dismissed as inflated. So the unit is the
distinct template. Every repo that ships a given template is recorded against
it as an alias, and the board reports how many models each row covers.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import pathlib
import re
import time
from dataclasses import dataclass, field

import requests

from .render import PACKAGE_ROOT, TEMPLATE_DIR

HF_API = "https://huggingface.co/api/models"
HF_RAW = "https://huggingface.co"
LLAMA_CPP_TREE = "https://api.github.com/repos/ggml-org/llama.cpp/contents/models/templates"
LLAMA_CPP_RAW = "https://raw.githubusercontent.com/ggml-org/llama.cpp/master/models/templates"

INDEX_PATH = PACKAGE_ROOT / "_index.json"

# Repos whose name says the upload is a re-encoding of someone else's weights.
# Their template is nearly always a byte copy, so they would be deduplicated
# anyway; skipping them up front just saves a few thousand requests.
_DERIVATIVE = re.compile(
    r"(?:^|[-_./])(?:gguf|awq|gptq|exl2|exl3|mlx|onnx|openvino|w8a8|w4a16|int4|int8|fp8|fp4|nf4"
    r"|nvfp4|mxfp4|bnb|4bit|8bit|quantized|imatrix|abliterated|uncensored|lora|adapter"
    r"|bf16|f16|smashed|neuralmagic)(?:$|[-_./])",
    re.IGNORECASE,
)


# Organisations that publish base models rather than derivatives. Used only to
# decide which repo gives a shared template its public name: a template that
# originated with Qwen and was inherited by two hundred fine-tunes should be
# listed under Qwen, even when a fine-tune out-downloads it that week.
_PUBLISHERS = frozenset(
    {
        "qwen", "google", "meta-llama", "mistralai", "deepseek-ai", "openai", "moonshotai",
        "zai-org", "thudm", "microsoft", "nvidia", "ibm-granite", "allenai", "tiiuae",
        "coherelabs", "cohereforai", "huggingfacetb", "liquidai", "swiss-ai", "poolside",
        "minimaxai", "stepfun-ai", "upstage", "openbmb", "bytedance-seed", "rekaai",
        "inclusionai", "baidu", "tencent", "internlm", "01-ai", "xai-org", "ai21labs",
        "nousresearch", "teknium", "bigcode", "facebook", "eleutherai", "stabilityai",
        "databricks", "snowflake", "servicenow-ai", "arcee-ai", "perplexity-ai",
        "kakaocorp", "lgai-exaone", "naver-hyperclovax", "sarvamai", "utter-project",
        "speakleash", "occiglot", "cognitivecomputations", "petals-team", "apple",
    }
)


# Scratch and joke repos. A template shipped by two dozen forks should not be
# listed on a public board under whichever of them had the rudest name.
_JUNK = re.compile(r"crap|junk|tmp|temp\b|debug|untitled|asdf|xxx|test-?\d|foobar", re.IGNORECASE)


# The same organisations with the casing the Hub API expects, used to enumerate
# releases directly. `_PUBLISHERS` above is lowercased for comparison; this list
# is what gets queried, so it also carries a few orgs that publish frontier
# models without owning a widely-copied template.
_PUBLISHERS_HUB = frozenset(
    {
        "Qwen", "google", "meta-llama", "mistralai", "deepseek-ai", "openai", "moonshotai",
        "zai-org", "THUDM", "microsoft", "nvidia", "ibm-granite", "allenai", "tiiuae",
        "CohereLabs", "CohereForAI", "HuggingFaceTB", "LiquidAI", "swiss-ai", "poolside",
        "MiniMaxAI", "stepfun-ai", "upstage", "openbmb", "ByteDance-Seed", "RekaAI",
        "inclusionAI", "baidu", "tencent", "internlm", "01-ai", "xai-org", "ai21labs",
        "NousResearch", "bigcode", "facebook", "EleutherAI", "stabilityai", "databricks",
        "Snowflake", "ServiceNow-AI", "arcee-ai", "perplexity-ai", "kakaocorp",
        "LGAI-EXAONE", "naver-hyperclovax", "sarvamai", "utter-project", "speakleash",
        "occiglot", "apple", "rednote-hilab", "PowerInfer", "Skywork", "IEITYuan",
        "TII", "OpenGVLab", "AIDC-AI", "PleIAs", "JetBrains", "Salesforce", "SakanaAI",
        "Kwaipilot", "OpenBuddy", "BAAI", "shanghai-ai-laboratory", "vivo-ai",
    }
)


def _authority(repo: str | None) -> int:
    """How canonical a repo is as the public name for a template it shares."""
    if not repo:
        return 0
    if _JUNK.search(repo):
        return -1
    return 1 if repo.split("/")[0].lower() in _PUBLISHERS else 0


@dataclass
class Entry:
    """One distinct chat template, and every repo known to ship it."""

    name: str
    source: str
    origin: str  # "llama.cpp" or "huggingface"
    repo: str | None = None
    downloads: int = 0
    aliases: list[str] = field(default_factory=list)

    @property
    def rank(self) -> tuple[int, int]:
        return (_authority(self.repo), self.downloads)

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.source.encode("utf-8")).hexdigest()

    def to_json(self) -> dict:
        return {
            "name": self.name,
            "origin": self.origin,
            "repo": self.repo,
            "downloads": self.downloads,
            "aliases": sorted(self.aliases),
            "sha256": self.digest,
        }


def _session(token: str | None) -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = "chatlint/0.2 (+https://github.com/WallisoftLabs/ChatLint)"
    if token:
        s.headers["Authorization"] = f"Bearer {token}"
    return s


def _get(session: requests.Session, url: str, tries: int = 4) -> requests.Response | None:
    """GET with backoff. Rate limiting is expected when walking thousands of repos."""
    delay = 1.0
    for _ in range(tries):
        try:
            r = session.get(url, timeout=30)
        except requests.RequestException:
            time.sleep(delay)
            delay *= 2
            continue
        if r.status_code == 404:
            return None
        if r.status_code in (429, 500, 502, 503, 504):
            wait = float(r.headers.get("Retry-After", delay))
            time.sleep(min(wait, 30))
            delay *= 2
            continue
        return r if r.ok else None
    return None


# --- discovery --------------------------------------------------------------


def discover_by_author(session: requests.Session, authors: list[str], per_author: int = 300) -> list[dict]:
    """Enumerate everything a publisher has released.

    Sorting the whole Hub by downloads finds what is popular, which is a lagging
    indicator: a frontier model released last month has fewer downloads than a
    two-year-old 7B and never surfaces. Walking the publishers directly is what
    actually catches DeepSeek-V4, GLM-5.2, MiniMax-M3 and the rest.
    """
    def one(author: str) -> list[dict]:
        out: list[dict] = []
        for offset in range(0, per_author, 100):
            url = (
                f"{HF_API}?author={author}&sort=lastModified&direction=-1"
                f"&limit=100&skip={offset}&full=false"
            )
            r = _get(session, url)
            if r is None:
                break
            try:
                batch = r.json()
            except json.JSONDecodeError:
                break
            if not batch:
                break
            for m in batch:
                rid = m.get("modelId") or m.get("id")
                if rid:
                    out.append({"repo": rid, "downloads": m.get("downloads", 0) or 0})
            if len(batch) < 100:
                break
        return out

    found: list[dict] = []
    seen: set[str] = set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        for batch in pool.map(one, authors):
            for m in batch:
                if m["repo"] in seen:
                    continue
                seen.add(m["repo"])
                found.append(m)
    return found


def discover(session: requests.Session, want: int, sort: str = "downloads") -> list[dict]:
    """Walk the Hub by `sort`, newest-first for `createdAt`, and page through."""
    found: list[dict] = []
    seen: set[str] = set()
    page_size = 100
    for offset in range(0, want * 3, page_size):
        url = (
            f"{HF_API}?pipeline_tag=text-generation&sort={sort}&direction=-1"
            f"&limit={page_size}&skip={offset}&full=false"
        )
        r = _get(session, url)
        if r is None:
            break
        try:
            batch = r.json()
        except json.JSONDecodeError:
            break
        if not batch:
            break
        for m in batch:
            rid = m.get("modelId") or m.get("id")
            if not rid or rid in seen:
                continue
            seen.add(rid)
            found.append({"repo": rid, "downloads": m.get("downloads", 0) or 0})
        if len(found) >= want:
            break
    return found[:want]


# --- one repo's template ----------------------------------------------------


def template_for(session: requests.Session, repo: str) -> str | None:
    """The chat template at `main`, from any of the three places vendors put it."""
    r = _get(session, f"{HF_RAW}/{repo}/raw/main/chat_template.jinja")
    if r is not None and r.text.strip() and "{" in r.text:
        return r.text

    for filename in ("chat_template.json", "tokenizer_config.json"):
        r = _get(session, f"{HF_RAW}/{repo}/raw/main/{filename}")
        if r is None:
            continue
        try:
            cfg = r.json()
        except json.JSONDecodeError:
            continue
        tpl = cfg.get("chat_template")
        if isinstance(tpl, str) and tpl.strip():
            return tpl
        # Some repos ship a list of named templates; the default one is wanted.
        if isinstance(tpl, list):
            for item in tpl:
                if (
                    isinstance(item, dict)
                    and item.get("name") in (None, "default")
                    and isinstance(item.get("template"), str)
                ):
                    return item["template"]
            if tpl and isinstance(tpl[0], dict) and isinstance(tpl[0].get("template"), str):
                return tpl[0]["template"]
    return None


def llama_cpp_templates(session: requests.Session | None = None) -> list[tuple[str, str]]:
    """Every template llama.cpp bundles, as (name, source).

    Deliberately does not reuse the Hub session: that one carries an
    `Authorization: Bearer hf_...` header, and GitHub rejects a Hub token as a
    malformed credential rather than ignoring it, so passing it turns every
    request into a 401 and the whole llama.cpp set silently disappears.
    """
    session = _session(None)
    r = _get(session, LLAMA_CPP_TREE)
    if r is None:
        return []
    try:
        listing = r.json()
    except json.JSONDecodeError:
        return []
    names = [e["name"] for e in listing if isinstance(e, dict) and e.get("name", "").endswith(".jinja")]

    out: list[tuple[str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(_get, session, f"{LLAMA_CPP_RAW}/{n}"): n for n in names}
        for fut in concurrent.futures.as_completed(futures):
            name = futures[fut]
            resp = fut.result()
            if resp is not None and resp.text.strip():
                out.append((name[: -len(".jinja")], resp.text))
    return sorted(out)


# --- assembly ---------------------------------------------------------------


def _slug(repo: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", repo.replace("/", "-"))


def normalise(source: str) -> str:
    """Line endings only.

    Two templates that differ solely in CRLF are the same template, and Python
    reads text files with universal newlines, so a CRLF copy written to disk
    comes back as LF. Hashing the raw bytes would file it as distinct on the way
    in and then collide with its twin on the way out, which is how a duplicate
    row reaches the board.
    """
    return source.replace("\r\n", "\n").replace("\r", "\n")


class Corpus:
    """Distinct templates, keyed by content, with every repo that ships each."""

    def __init__(self) -> None:
        self.by_digest: dict[str, Entry] = {}
        self.by_name: dict[str, Entry] = {}

    def add(self, name: str, source: str, origin: str, repo: str | None = None, downloads: int = 0) -> Entry:
        source = normalise(source)
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
        existing = self.by_digest.get(digest)
        if existing is not None:
            if repo and repo != existing.repo and repo not in existing.aliases:
                existing.aliases.append(repo)
            # Promote the more canonical repo to the row's public name: a base
            # model's publisher first, download count only as the tie-break.
            if origin == existing.origin == "huggingface" and (_authority(repo), downloads) > existing.rank:
                if existing.repo:
                    existing.aliases.append(existing.repo)
                existing.repo = repo
                existing.downloads = downloads
                existing.name = self._rename(existing, _slug(repo))
            return existing

        unique = name if name not in self.by_name else f"{name}@{digest[:6]}"
        entry = Entry(name=unique, source=source, origin=origin, repo=repo, downloads=downloads)
        self.by_digest[digest] = entry
        self.by_name[unique] = entry
        return entry

    def _rename(self, entry: Entry, wanted: str) -> str:
        if wanted == entry.name:
            return entry.name
        if wanted in self.by_name:
            wanted = f"{wanted}@{entry.digest[:6]}"
            if wanted in self.by_name:
                return entry.name
        self.by_name.pop(entry.name, None)
        self.by_name[wanted] = entry
        return wanted

    @property
    def entries(self) -> list[Entry]:
        return sorted(self.by_name.values(), key=lambda e: e.name.lower())


def build(
    want: int = 1200,
    token: str | None = None,
    include_llama_cpp: bool = True,
    extra_repos: list[str] | None = None,
    workers: int = 12,
    progress=None,
) -> Corpus:
    session = _session(token)
    corpus = Corpus()

    if include_llama_cpp:
        for name, source in llama_cpp_templates(session):
            corpus.add(name, source, origin="llama.cpp")
        if progress:
            progress(f"llama.cpp: {len(corpus.entries)} distinct templates")

    candidates: list[dict] = []
    seen: set[str] = set()

    def offer(entries: list[dict]) -> None:
        for m in entries:
            if m["repo"] in seen:
                continue
            seen.add(m["repo"])
            candidates.append(m)

    # Publishers first. Download rank finds what is popular, which misses every
    # frontier model that shipped too recently to accumulate downloads.
    offer(discover_by_author(session, sorted(_PUBLISHERS_HUB)))
    if progress:
        progress(f"publishers: {len(candidates)} repos")

    for sort in ("downloads", "trendingScore", "lastModified"):
        offer(discover(session, want, sort=sort))
    offer([{"repo": r, "downloads": 0} for r in (extra_repos or [])])

    candidates = [c for c in candidates if not _DERIVATIVE.search(c["repo"])]
    if progress:
        progress(f"hugging face: {len(candidates)} candidate repos")

    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(template_for, session, c["repo"]): c for c in candidates}
        for fut in concurrent.futures.as_completed(futures):
            meta = futures[fut]
            done += 1
            try:
                source = fut.result()
            except Exception:
                source = None
            if source:
                corpus.add(_slug(meta["repo"]), source, "huggingface", meta["repo"], meta["downloads"])
            if progress and done % 200 == 0:
                progress(f"  {done}/{len(candidates)} checked, {len(corpus.entries)} distinct templates")
    return corpus


def write(corpus: Corpus, directory: pathlib.Path | None = None, index: pathlib.Path | None = None) -> int:
    """Replace a corpus directory and the index that describes it.

    The index follows the directory. Writing templates to a scratch path while
    overwriting the package's own index would destroy the real corpus metadata,
    which is not recoverable without re-fetching.
    """
    root = directory or TEMPLATE_DIR
    if index is None:
        index = INDEX_PATH if directory is None else root.parent / "_index.json"
    root.mkdir(parents=True, exist_ok=True)
    for stale in root.glob("*.jinja"):
        stale.unlink()
    for entry in corpus.entries:
        (root / f"{entry.name}.jinja").write_text(entry.source, encoding="utf-8")
    index.write_text(
        json.dumps([e.to_json() for e in corpus.entries], indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return len(corpus.entries)


def load_index() -> dict[str, dict]:
    """The index, keyed by template name. Empty if the corpus was never fetched."""
    if not INDEX_PATH.exists():
        return {}
    try:
        raw = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    if not isinstance(raw, list):
        return {}
    return {e["name"]: e for e in raw if isinstance(e, dict) and "name" in e}
