#!/usr/bin/env python3
"""Read-only deterministic checks for a ``wiki-query`` invocation.

The checks deliberately stop at mechanically verifiable facts: artifact shape,
allowed paths, retrieval route, citations and line ranges, lifecycle labels,
query-id consistency, and matching QUERY log fields.  Semantic claim entailment
stays with the independent auditor in strict mode.

This script is installed with the ``wiki-query`` skill and is intentionally
stdlib-only; it does not need the graph-wiki Python package to be importable.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

PROFILES = frozenset({"fast", "strict"})
QUERY_SHAPES = frozenset({"direct", "gap", "premise_false"})
RETRIEVAL_MODES = frozenset({"live", "pinned"})
QUERY_MODES = frozenset({"normal", "index_only", "filtered"})
RETRIEVAL_PATHS = frozenset({"coverage_scan", "whole_read", "ladder"})
CONTENT_ROOTS = (
    "concepts",
    "entities",
    "skills",
    "references",
    "synthesis",
    "journal",
    "projects",
)
FAST_MAX_CANDIDATES = 2
FAST_MAX_BODY_PAGES = 3
FAST_ANSWER_WARNING_CHARS = 12000
QUERY_ID_RE = re.compile(r"^q-[0-9a-f]{10}$")
LINK_RE = re.compile(r"\[\[([^\[\]]+?)\]\]")
LOCATOR_RE = re.compile(r"L\s*(\d+)(?:\s*[-–]\s*L?\s*(\d+))?")
QUERY_LINE_RE = re.compile(
    r'^- \[(?P<timestamp>[^\]]+)\] QUERY '
    r'query_id="(?P<query_id>[^"]+)" '
    r'query="(?P<query>(?:\\.|[^"\\])*)" '
    r"result_pages=(?P<result_pages>\d+) "
    r"mode=(?P<mode>[a-z_]+) "
    r"retrieval=(?P<retrieval>[a-z]+) "
    r"escalated=(?P<escalated>true|false)"
    r'(?: pack_id="(?P<pack_id>[^"]+)" version=(?P<version>\d+))?'
    r'(?: run_id="(?P<run_id>[^"]+)")?'
    r"\s*$"
)


class Report:
    def __init__(self) -> None:
        self.passed: list[str] = []
        self.errors: list[dict[str, str]] = []
        self.warnings: list[dict[str, str]] = []

    def check(self, name: str, condition: bool, message: str, *, warn: bool = False) -> bool:
        if condition:
            self.passed.append(name)
            return True
        bucket = self.warnings if warn else self.errors
        bucket.append({"check": name, "message": message})
        return False

    @property
    def ok(self) -> bool:
        return not self.errors


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def parse_frontmatter(text: str) -> dict[str, str]:
    """Parse simple scalar frontmatter fields without a YAML dependency."""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    block = text[4:end]
    out: dict[str, str] = {}
    for line in block.splitlines():
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$", line)
        if match:
            out[match.group(1)] = _strip_quotes(match.group(2))
    return out


def page_visibility_labels(path: Path) -> set[str]:
    """Return visibility labels from frontmatter ``visibility`` and ``visibility/*`` tags."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return set()
    frontmatter = parse_frontmatter(text)
    labels: set[str] = set()
    visibility = (frontmatter.get("visibility") or "").strip().casefold()
    if visibility:
        labels.add(visibility)
    tags = frontmatter.get("tags") or ""
    labels.update(match.group(1).casefold() for match in re.finditer(r"visibility/([A-Za-z0-9_-]+)", tags, re.IGNORECASE))
    return labels


def blocked_visibility(context: dict) -> set[str]:
    if str(context.get("filtered", "")).casefold() != "true":
        return set()
    raw = str(context.get("blocked_tags", ""))
    labels = {match.group(1).casefold() for match in re.finditer(r"visibility/([A-Za-z0-9_-]+)", raw, re.IGNORECASE)}
    return labels or {"internal", "pii"}


def load_json(path: Path, report: Report, name: str) -> dict | None:
    if not path.is_file():
        report.check(name, False, f"missing artifact: {path.name}")
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        report.check(name, False, f"invalid JSON in {path.name}: {exc}")
        return None
    if not isinstance(value, dict):
        report.check(name, False, f"{path.name} must contain a JSON object")
        return None
    return value


def iter_content_pages(vault: Path):
    for root in CONTENT_ROOTS:
        directory = vault / root
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.md")):
            if path.is_file():
                yield path


def build_page_index(vault: Path) -> dict[str, Path]:
    index: dict[str, Path] = {}
    for path in iter_content_pages(vault):
        relative = path.relative_to(vault).with_suffix("").as_posix()
        candidates = [path.stem, relative]
        try:
            frontmatter = parse_frontmatter(path.read_text(encoding="utf-8"))
        except OSError:
            frontmatter = {}
        title = frontmatter.get("title")
        if title:
            candidates.append(title)
        for candidate in candidates:
            key = candidate.strip().casefold()
            if key:
                index.setdefault(key, path)
    return index


def _page_path(vault: Path, name: str, index: dict[str, Path]) -> Path | None:
    key = name.strip().casefold()
    return index.get(key)


def _as_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return {"true": True, "false": False}.get(value.strip().casefold())
    return None


def _parse_key_values(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    frontmatter = parse_frontmatter(text)
    if frontmatter:
        out.update(frontmatter)
    for line in text.splitlines():
        match = re.match(r"^\s*(?:[-*]\s*)?([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$", line)
        if not match:
            continue
        key, value = match.group(1), match.group(2).strip()
        if key not in out:
            out[key] = _strip_quotes(value.strip("`"))
    return out


def _line_count(path: Path) -> int:
    try:
        return len(path.read_text(encoding="utf-8").splitlines())
    except OSError:
        return 0


def _locators(text: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for match in LOCATOR_RE.finditer(text):
        start = int(match.group(1))
        end = int(match.group(2) or start)
        ranges.append((start, end))
    return ranges


def _extract_citations(answer: str) -> list[tuple[str, list[tuple[int, int]], int]]:
    citations: list[tuple[str, list[tuple[int, int]], int]] = []
    for line_number, line in enumerate(answer.splitlines(), 1):
        for match in LINK_RE.finditer(line):
            raw = match.group(1)
            target = raw.split("|", 1)[0].split("#", 1)[0].strip()
            tail = line[match.end() :]
            locator = re.match(
                r"(?:\s*,\s*|\s+)(?:L\s*\d+(?:\s*[-–]\s*L?\s*\d+)?)(?:\s*,\s*L?\s*\d+(?:\s*[-–]\s*L?\s*\d+)?)*",
                tail,
            )
            ranges = _locators(locator.group(0)) if locator else []
            citations.append((target, ranges, line_number))
    return citations


def _section(answer: str, title: str) -> str:
    lines = answer.splitlines()
    start = None
    pattern = re.compile(rf"^#*\s*{re.escape(title)}\s*$", re.IGNORECASE)
    for i, line in enumerate(lines):
        if pattern.match(line.strip()) or pattern.match(line):
            start = i + 1
            break
    if start is None:
        return ""
    end = len(lines)
    for i in range(start, len(lines)):
        if re.match(r"^#+\s+", lines[i]) or re.match(
            r"^\s*(Pages consulted|Gaps|Source code:)\s*$", lines[i], re.IGNORECASE
        ):
            end = i
            break
    return "\n".join(lines[start:end])


def _collect_profile(vault: Path, artifacts: Path, report: Report, override: str | None) -> dict:
    profile_path = artifacts / "query-profile.json"
    data = load_json(profile_path, report, "profile.json")
    if data is None:
        return {"profile": override or "fast", "question": "", "query_id": "", "missing": True}
    profile = data.get("profile")
    report.check("profile.value", profile in PROFILES, f"profile must be fast|strict, got {profile!r}")
    report.check("profile.question", bool(str(data.get("question", "")).strip()), "question must be non-empty")
    question = str(data.get("question", ""))
    report.check(
        "profile.question_clean",
        not re.match(r"^\s*(/wiki-query|wiki-query|--fast|--strict)\b", question, re.IGNORECASE),
        "question still contains the routing or profile token",
    )
    query_id = str(data.get("query_id", ""))
    report.check("profile.query_id", bool(QUERY_ID_RE.match(query_id)), f"invalid query_id: {query_id!r}")
    if override and profile != override:
        report.check("profile.override", False, f"artifact profile {profile!r} does not match requested {override!r}")
    return data


def _check_context(vault: Path, artifacts: Path, report: Report, profile_data: dict, prepass: dict | None) -> dict:
    context = load_json(artifacts / "wiki-context.json", report, "context.wiki_context")
    if context is not None:
        report.check(
            "context.vault",
            Path(str(context.get("vault_path", ""))).resolve() == vault,
            "wiki-context vault_path does not match the requested vault",
        )
        retrieval = context.get("retrieval") or {}
        mode = retrieval.get("mode")
        report.check("context.retrieval_mode", mode in RETRIEVAL_MODES, f"invalid retrieval mode: {mode!r}")
        report.check("context.qmd_object", isinstance(context.get("qmd"), dict), "wiki-context has no qmd object")
    query_text_path = artifacts / "query-context.md"
    if not query_text_path.is_file():
        report.check("context.query_context", False, "missing query-context.md")
        return {}
    values = _parse_key_values(query_text_path.read_text(encoding="utf-8"))

    def value(key: str) -> str:
        return values.get(key, "")

    query_id = value("query_id")
    report.check("context.query_id", bool(QUERY_ID_RE.match(query_id)), f"missing/invalid query_id in query-context.md: {query_id!r}")
    if profile_data.get("query_id"):
        report.check(
            "context.query_id_matches_profile",
            query_id == profile_data["query_id"],
            "query_id differs between query-profile.json and query-context.md",
        )
    report.check("context.profile", value("profile") in PROFILES, f"missing/invalid profile: {value('profile')!r}")
    report.check("context.question", bool(value("question").strip()), "query-context.md is missing question")
    report.check(
        "context.question_matches_profile",
        not profile_data.get("question") or value("question").strip() == profile_data["question"].strip(),
        "question differs between query-profile.json and query-context.md",
    )
    shape = value("query_shape")
    report.check("context.query_shape", shape in QUERY_SHAPES, f"invalid query_shape: {shape!r}")
    scale = value("vault_scale")
    report.check("context.vault_scale", scale in {"small", "large"}, f"invalid vault_scale: {scale!r}")
    retrieval_mode = value("retrieval_mode")
    report.check("context.retrieval_mode", retrieval_mode in RETRIEVAL_MODES, f"invalid retrieval_mode: {retrieval_mode!r}")
    query_mode = value("mode")
    report.check("context.mode", query_mode in QUERY_MODES, f"invalid mode: {query_mode!r}")
    index_only = _as_bool(value("index_only"))
    filtered = _as_bool(value("filtered"))
    report.check("context.index_only_bool", index_only is not None, "index_only must be true|false")
    report.check("context.filtered_bool", filtered is not None, "filtered must be true|false")
    if query_mode == "index_only":
        report.check("context.index_only_consistency", index_only is True, "mode=index_only requires index_only: true")
    elif query_mode == "filtered":
        report.check("context.filtered_consistency", filtered is True, "mode=filtered requires filtered: true")
    else:
        report.check(
            "context.normal_flags",
            index_only is False and filtered is False,
            "mode=normal requires index_only: false and filtered: false",
        )
    report.check("context.vault_pages", value("vault_pages").isdigit(), "vault_pages must be numeric")

    if prepass is not None:
        report.check("prepass.types", isinstance(prepass.get("candidates"), list), "graph-prepass candidates must be a list")
        report.check("prepass.should_read", isinstance(prepass.get("should_read"), list), "graph-prepass should_read must be a list")
        report.check("prepass.path", isinstance(prepass.get("path"), list), "graph-prepass path must be a list")
        report.check("prepass.index_only_bool", isinstance(prepass.get("index_only"), bool), "graph-prepass index_only must be boolean")
        stats = prepass.get("stats") or {}
        report.check("prepass.stats", isinstance(stats, dict) and isinstance(stats.get("indexed_pages"), int), "graph-prepass stats.indexed_pages missing")
        candidates = prepass.get("candidates") if isinstance(prepass.get("candidates"), list) else []
        should_read = prepass.get("should_read") if isinstance(prepass.get("should_read"), list) else []
        report.check(
            "prepass.should_read_count",
            0 <= len(should_read) <= 3,
            f"graph-prepass should_read must contain at most 3 pages, got {len(should_read)}",
        )
        for page in candidates:
            name = page.get("page") if isinstance(page, dict) else None
            if not name:
                report.check("prepass.candidate_page", False, f"candidate entry without page: {page!r}")
                continue
            report.check("prepass.candidate_path", not str(name).startswith("_raw/"), f"candidate leaks a _raw path: {name}")
            report.check("prepass.candidate_exists", (vault / str(name)).is_file(), f"candidate page missing: {name}")
        if shape == "direct":
            index_only_evidence = bool(prepass.get("index_only")) and bool(candidates)
            report.check(
                "prepass.direct_has_evidence",
                bool(should_read) or index_only_evidence,
                "query_shape=direct requires non-empty should_read (or index_only candidates)",
            )
        if isinstance(stats.get("indexed_pages"), int):
            candidate_count = len(candidates)
            expected_scale = "small" if (stats["indexed_pages"] <= 12 or candidate_count <= 2) else "large"
            report.check(
                "context.vault_scale_consistent",
                scale == expected_scale,
                f"vault_scale {scale!r} does not match graph pre-pass (indexed_pages={stats['indexed_pages']}, candidates={candidate_count})",
            )
        report.check(
            "context.shape_consistent",
            not (shape == "direct" and not should_read and not (prepass.get("index_only") and candidates)),
            "query_shape=direct but graph pre-pass has no should_read",
        )
    return values


def _check_candidates(vault: Path, artifacts: Path, report: Report, profile: str, context: dict, prepass: dict | None) -> dict:
    data = load_json(artifacts / "candidate-evidence.json", report, "candidates.json")
    if data is None:
        return {}
    candidates = data.get("candidates")
    report.check("candidates.list", isinstance(candidates, list), "candidates must be a list")
    if isinstance(candidates, list):
        report.check(
            "candidates.count",
            data.get("candidate_count") in (None, len(candidates)),
            "candidate_count does not match the candidate list",
        )
        limit = data.get("candidate_limit", FAST_MAX_CANDIDATES if profile == "fast" else 10)
        max_count = FAST_MAX_CANDIDATES if profile == "fast" else 10
        report.check("candidates.limit", isinstance(limit, int) and 0 < limit <= max_count, f"invalid candidate_limit: {limit!r}")
        report.check(
            "candidates.max_count",
            len(candidates) <= max_count,
            f"{profile} mode allows at most {max_count} candidates, got {len(candidates)}",
        )
        for item in candidates:
            if not isinstance(item, dict) or not item.get("page"):
                report.check("candidates.item", False, f"candidate entry without page: {item!r}")
                continue
            page = str(item["page"])
            report.check("candidates.no_raw", not page.startswith("_raw/"), f"candidate leaks a _raw path: {page}")
            report.check("candidates.exists", (vault / page).is_file(), f"candidate page missing: {page}")
            blocked = blocked_visibility(context)
            if blocked and (vault / page).is_file():
                visible = page_visibility_labels(vault / page)
                report.check(
                    "candidates.visibility",
                    not (visible & blocked),
                    f"filtered query includes blocked visibility on candidate {page}: {sorted(visible & blocked)}",
                )
    path_value = data.get("retrieval_path")
    report.check("candidates.retrieval_path", path_value in RETRIEVAL_PATHS, f"invalid retrieval_path: {path_value!r}")
    if context.get("retrieval_mode") == "live":
        shape = context.get("query_shape")
        scale = context.get("vault_scale")
        expected_path = (
            "coverage_scan"
            if shape in {"gap", "premise_false"}
            else ("whole_read" if scale == "small" else "ladder")
        )
        report.check(
            "candidates.retrieval_path_consistent",
            path_value == expected_path,
            f"retrieval_path {path_value!r} does not match query_shape={shape!r} and vault_scale={scale!r} (expected {expected_path!r})",
        )
    if profile == "fast":
        report.check(
            "candidates.fast_path",
            path_value == "ladder" if context.get("retrieval_mode") == "live" and context.get("query_shape") == "direct" and context.get("vault_scale") == "large" else True,
            "fast direct/large query should use the ladder path",
        )
    plan = artifacts / "retrieval-plan.md"
    if profile == "strict":
        report.check("candidates.plan", plan.is_file(), "strict mode requires retrieval-plan.md")
    elif plan.is_file() and plan.stat().st_size > 4096:
        report.check("candidates.plan_compact", False, "fast mode retrieval-plan.md should be compact", warn=True)
    qmd = data.get("qmd") or {}
    if isinstance(qmd, dict):
        report.check("candidates.qmd_status", isinstance(qmd.get("status"), str), "qmd.status must be a string")
    if prepass and isinstance(prepass.get("should_read"), list) and isinstance(candidates, list) and candidates:
        should = {str(x) for x in prepass["should_read"]}
        chosen = {item.get("page") for item in candidates if isinstance(item, dict)}
        report.check(
            "candidates.from_should_read",
            bool(chosen & should),
            "candidate set selects no page from graph should_read",
            warn=True,
        )
    return data


def _check_retrieval(vault: Path, artifacts: Path, report: Report, profile: str, context: dict, index: dict[str, Path]) -> dict:
    trace = load_json(artifacts / "retrieval-trace.json", report, "retrieval.trace")
    if trace is None:
        return {}
    path_value = trace.get("retrieval_path")
    report.check("retrieval.path", path_value in RETRIEVAL_PATHS, f"invalid retrieval_path: {path_value!r}")
    if context.get("retrieval_mode") == "live":
        shape = context.get("query_shape")
        scale = context.get("vault_scale")
        expected_path = (
            "coverage_scan"
            if shape in {"gap", "premise_false"}
            else ("whole_read" if scale == "small" else "ladder")
        )
        report.check(
            "retrieval.path_consistent",
            path_value == expected_path,
            f"retrieval_path {path_value!r} does not match query_shape={shape!r} and vault_scale={scale!r} (expected {expected_path!r})",
        )
    report.check("retrieval.escalated_bool", isinstance(trace.get("escalated"), bool), "escalated must be boolean")
    bodies = trace.get("bodies_read")
    report.check("retrieval.bodies_list", isinstance(bodies, list), "bodies_read must be a list")
    if isinstance(bodies, list):
        pages = [item.get("page") for item in bodies if isinstance(item, dict)]
        distinct_pages = sorted({p for p in pages if p})
        report.check("retrieval.bodies_no_raw", all(not str(p).startswith("_raw/") for p in distinct_pages), "bodies_read leaks a _raw path")
        report.check(
            "retrieval.bodies_exist",
            all((vault / str(p)).is_file() for p in distinct_pages),
            "bodies_read contains a missing page",
        )
        blocked = blocked_visibility(context)
        if blocked:
            for page in distinct_pages:
                path = vault / str(page)
                if path.is_file():
                    visible = page_visibility_labels(path)
                    report.check(
                        "retrieval.bodies_visibility",
                        not (visible & blocked),
                        f"filtered query reads blocked visibility on {page}: {sorted(visible & blocked)}",
                    )
        for item in bodies:
            if not isinstance(item, dict):
                continue
            page = item.get("page")
            line_spec = item.get("lines")
            if page and line_spec:
                path = vault / str(page)
                if path.is_file():
                    count = _line_count(path)
                    for start, end in _locators(str(line_spec)):
                        report.check(
                            "retrieval.line_range",
                            1 <= start <= end <= count,
                            f"line range {start}-{end} is outside {page} (lines={count})",
                        )
        if profile == "fast" and len(distinct_pages) > FAST_MAX_BODY_PAGES:
            report.check(
                "retrieval.fast_body_count",
                False,
                f"fast mode reads at most {FAST_MAX_BODY_PAGES} body pages, got {len(distinct_pages)}",
            )
    if context.get("index_only") == "true" or context.get("index_only") is True:
        report.check("retrieval.index_only_bodies", isinstance(bodies, list) and not bodies, "index-only query must not read page bodies")
    commands = trace.get("commands")
    report.check("retrieval.commands_list", isinstance(commands, list), "commands must be a list")
    if isinstance(commands, list):
        for command in commands:
            argv = command.get("argv") if isinstance(command, dict) else None
            if argv is not None:
                report.check(
                    "retrieval.command_no_raw",
                    all("_raw/" not in str(part) for part in argv),
                    "a recorded command references _raw/",
                )
    raw = trace.get("raw_sources_consulted")
    if raw is None:
        raw = []
    report.check("retrieval.raw_consulted", isinstance(raw, list), "raw_sources_consulted must be a list")
    report.check(
        "retrieval.raw_separation",
        not raw or profile == "strict",
        "raw-source evidence is reported in fast mode",
        warn=True,
    )
    report.check(
        "retrieval.raw_empty",
        not raw,
        "raw-source evidence present; keep it separate from compiled-wiki citations",
        warn=True,
    )
    if trace.get("escalated") is True:
        report.check(
            "retrieval.escalated_path",
            path_value == "ladder",
            "escalated=true is only valid on the large-vault ladder path",
        )
    evidence = artifacts / "evidence-pack.md"
    if profile == "strict":
        report.check("retrieval.evidence_pack", evidence.is_file(), "strict mode requires evidence-pack.md")
    elif evidence.is_file() and evidence.stat().st_size > 4096:
        report.check("retrieval.evidence_compact", False, "fast mode evidence-pack.md should be compact", warn=True)
    return trace


def _check_answer(vault: Path, artifacts: Path, report: Report, profile: str, context: dict, profile_data: dict, index: dict[str, Path]) -> dict:
    answer_path = artifacts / "query-answer.md"
    if not answer_path.is_file():
        report.check("answer.file", False, "missing query-answer.md")
        return {}
    answer = answer_path.read_text(encoding="utf-8")
    lowered = answer.casefold()
    report.check("answer.based_on_wiki", "based on the wiki" in lowered, "missing 'Based on the wiki'")
    report.check("answer.pages_consulted", re.search(r"^\s*#*\s*Pages consulted\s*$", answer, re.IGNORECASE | re.MULTILINE) is not None, "missing 'Pages consulted' section")
    report.check("answer.gaps", re.search(r"^\s*#*\s*Gaps\s*$", answer, re.IGNORECASE | re.MULTILINE) is not None, "missing 'Gaps' section")
    report.check("answer.source_code", re.search(r"^\s*Source code:\s*.+$", answer, re.IGNORECASE | re.MULTILINE) is not None, "missing 'Source code:' line")
    citations = _extract_citations(answer)
    cited: set[str] = set()
    citation_lines: list[dict[str, object]] = []
    for target, ranges, line_number in citations:
        if not target:
            continue
        path = _page_path(vault, target, index)
        if path is None:
            report.check("answer.citation_exists", False, f"citation resolves to no compiled page: {target!r} (answer line {line_number})")
            continue
        relative = path.relative_to(vault).as_posix()
        report.check("answer.citation_no_raw", not relative.startswith("_raw/"), f"citation points into _raw/: {relative}")
        report.check("answer.citation_exists", True, "")
        cited.add(relative)
        frontmatter = parse_frontmatter(path.read_text(encoding="utf-8"))
        lifecycle = frontmatter.get("lifecycle", "")
        report.check(
            "answer.citation_lifecycle",
            lifecycle not in {"archived", "retired", "superseded"},
            f"citation {relative} has terminal lifecycle {lifecycle!r}; use its successor or update the answer",
        )
        if lifecycle == "disputed":
            report.check("answer.citation_disputed", False, f"citation {relative} is disputed; preserve the date/reason", warn=True)
        if not lifecycle:
            report.check("answer.citation_lifecycle_present", False, f"citation {relative} has no lifecycle field", warn=True)
        blocked = blocked_visibility(context)
        if blocked:
            visible = page_visibility_labels(path)
            report.check(
                "answer.citation_visibility",
                not (visible & blocked),
                f"filtered answer cites blocked visibility on {relative}: {sorted(visible & blocked)}",
            )
        count = _line_count(path)
        for start, end in ranges:
            report.check(
                "answer.citation_line_range",
                1 <= start <= end <= count,
                f"citation line range {start}-{end} is outside {relative} (lines={count})",
            )
        citation_lines.append({"page": relative, "line": line_number, "ranges": ranges})
    report.check("answer.has_citations", bool(citations), "answer contains no wikilink citations")
    cited_pages = sorted(cited)
    consulted = _section(answer, "Pages consulted")
    consulted_links = {
        _page_path(vault, target, index).relative_to(vault).as_posix()
        for target, _ranges, _line in _extract_citations(consulted)
        if _page_path(vault, target, index) is not None
    }
    missing_consulted = [page for page in cited_pages if page not in consulted_links]
    report.check("answer.pages_consulted_complete", not missing_consulted, f"Pages consulted omits cited page(s): {missing_consulted}")

    shape = str(context.get("query_shape", ""))
    query_mode = str(context.get("mode", ""))
    if shape == "premise_false":
        report.check(
            "answer.premise_false",
            "预设不成立" in answer or "无证据支持" in answer,
            "premise_false answer must explicitly refuse the premise",
        )
    if query_mode == "index_only":
        report.check(
            "answer.index_only_disclaimer",
            "page bodies not read" in lowered,
            "index-only answer must state that page bodies were not read",
        )
    if "outside-wiki knowledge (not evidence)" in lowered and shape != "premise_false":
        report.check("answer.outside_wiki", False, "outside-wiki marker is only allowed for premise_false")

    if profile == "fast":
        report.check(
            "answer.fast_compact",
            len(answer) <= FAST_ANSWER_WARNING_CHARS,
            f"fast answer exceeds {FAST_ANSWER_WARNING_CHARS} characters; consider shrinking it",
            warn=True,
        )

    validation = artifacts / "answer-validation.md"
    if not validation.is_file():
        report.check("answer.validation", False, "missing answer-validation.md")
    else:
        validation_text = validation.read_text(encoding="utf-8")
        validation_links = {
            _page_path(vault, target, index).relative_to(vault).as_posix()
            for target, _ranges, _line in _extract_citations(validation_text)
            if _page_path(vault, target, index) is not None
        }
        missing = [page for page in cited_pages if page not in validation_links]
        report.check(
            "answer.validation_covers_citations",
            not missing,
            f"answer-validation.md does not link cited page(s): {missing}",
            warn=True,
        )
    return {
        "cited_pages": cited_pages,
        "cited_count": len(cited_pages),
        "citations": citation_lines,
        "length": len(answer),
    }


def _check_log(vault: Path, report: Report, profile_data: dict, context: dict, answer_info: dict, trace: dict | None) -> None:
    log = vault / "log.md"
    if not log.is_file():
        report.check("log.exists", False, "log.md not found")
        return
    query_id = profile_data.get("query_id", "")
    question = profile_data.get("question", "")
    run_id = profile_data.get("run_id", "")
    matches: list[dict[str, str]] = []
    sources = [log]
    archive = vault / "_meta" / "log"
    if archive.is_dir():
        sources.extend(sorted(archive.glob("*.md")))
    for source in sources:
        for line in source.read_text(encoding="utf-8").splitlines():
            if " QUERY " not in line:
                continue
            match = QUERY_LINE_RE.match(line)
            if (
                match
                and match.group("query_id") == query_id
                and (match.group("run_id") or "") == run_id
            ):
                matches.append({key: (value or "") for key, value in match.groupdict().items()})
    report.check(
        "log.entry_count",
        len(matches) == 1,
        f"expected exactly one QUERY log entry for {query_id} run {run_id}, found {len(matches)}",
    )
    if not matches:
        return
    entry = matches[0]
    logged_question = entry.get("query", "").replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")
    report.check("log.question", logged_question == question, "log question does not match query-profile.json")
    pages = answer_info.get("cited_count")
    report.check(
        "log.result_pages",
        pages is not None and entry.get("result_pages") == str(pages),
        f"log result_pages={entry.get('result_pages')} does not match cited page count {pages}",
    )
    report.check("log.mode", entry.get("mode") == str(context.get("mode")), "log mode does not match query-context.md")
    report.check(
        "log.retrieval",
        entry.get("retrieval") == str(context.get("retrieval_mode")),
        "log retrieval does not match query-context.md",
    )
    if trace is not None:
        report.check(
            "log.escalated",
            entry.get("escalated") == ("true" if trace.get("escalated") else "false"),
            "log escalated does not match retrieval-trace.json",
        )


def check_artifacts(
    vault: Path,
    artifacts: Path,
    *,
    stage: str = "all",
    profile_override: str | None = None,
    expect_logged: bool = False,
) -> dict:
    report = Report()
    vault = vault.expanduser().resolve()
    artifacts = artifacts.expanduser().resolve()
    report.check("vault.exists", vault.is_dir(), f"vault not found: {vault}")
    if not vault.is_dir():
        return {"ok": False, "errors": report.errors, "warnings": report.warnings, "passed": report.passed}
    report.check("artifacts.exists", artifacts.is_dir(), f"artifacts directory not found: {artifacts}")
    profile_data = _collect_profile(vault, artifacts, report, profile_override)
    if not profile_data.get("run_id"):
        profile_data["run_id"] = artifacts.name
    profile = str(profile_data.get("profile", profile_override or "fast"))
    context: dict = {}
    index = build_page_index(vault)
    prepass: dict | None = None
    trace: dict | None = None
    answer_info: dict = {}

    if stage in {"all", "context"}:
        prepass = load_json(artifacts / "graph-prepass.json", report, "context.graph_prepass")
        context = _check_context(vault, artifacts, report, profile_data, prepass)
    if stage in {"all", "candidates"}:
        _check_candidates(vault, artifacts, report, profile, context, prepass)
    if stage in {"all", "retrieval"}:
        trace = _check_retrieval(vault, artifacts, report, profile, context, index)
    if stage in {"all", "answer"}:
        answer_info = _check_answer(vault, artifacts, report, profile, context, profile_data, index)
    if stage == "all" and expect_logged:
        _check_log(vault, report, profile_data, context, answer_info, trace)

    return {
        "ok": report.ok,
        "profile": profile,
        "stage": stage,
        "vault": str(vault),
        "artifacts": str(artifacts),
        "query_id": profile_data.get("query_id", ""),
        "question": profile_data.get("question", ""),
        "pages": answer_info.get("cited_pages", []),
        "result_pages": answer_info.get("cited_count"),
        "passed": report.passed,
        "errors": report.errors,
        "warnings": report.warnings,
    }


def _print_human(report: dict) -> None:
    print(f"query-check profile={report.get('profile')} stage={report.get('stage')} ok={report.get('ok')}")
    for error in report.get("errors", []):
        print(f"error [{error.get('check')}]: {error.get('message')}", file=sys.stderr)
    for warning in report.get("warnings", []):
        print(f"warning [{warning.get('check')}]: {warning.get('message')}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", required=True, type=Path, help="resolved vault path")
    parser.add_argument("--artifacts", required=True, type=Path, help="query artifacts directory")
    parser.add_argument("--stage", choices=("all", "profile", "context", "candidates", "retrieval", "answer"), default="all")
    parser.add_argument("--profile", choices=("fast", "strict"), help="expected profile; defaults to query-profile.json")
    parser.add_argument("--expect-logged", action="store_true", help="also require the QUERY line in log.md")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--pretty", action="store_true", help="pretty-print JSON")
    args = parser.parse_args(argv)
    report = check_artifacts(
        args.vault,
        args.artifacts,
        stage=args.stage,
        profile_override=args.profile,
        expect_logged=args.expect_logged,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    else:
        _print_human(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
