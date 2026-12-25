"""Tests for the one-call fast query runtime."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from graph_wiki.cli import scaffold_vault
from graph_wiki.knowledge_pack import load_knowledge_pack
from graph_wiki.query_log import query_id
from graph_wiki.query_prepare import _graph_query_question


ROOT = Path(__file__).resolve().parents[1]


def _page(vault: Path) -> int:
    path = vault / "concepts" / "transformer.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        "title: Transformer Architecture\n"
        "category: concepts\n"
        "tags: [architecture]\n"
        "sources: [manual]\n"
        "created: 2026-07-01\n"
        "updated: 2026-07-01\n"
        "lifecycle: draft\n"
        "summary: Self-attention model.\n"
        "---\n"
        "# Transformer Architecture\n"
        "Transformer architecture uses self-attention.\n",
        encoding="utf-8",
    )
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if "uses self-attention" in line:
            return number
    raise AssertionError("test page body line not found")


def _answer(body_line: int) -> str:
    return (
        "Based on the wiki: Transformer Architecture uses self-attention. "
        f"[[concepts/transformer]] L{body_line}-L{body_line}\n\n"
        "## Pages consulted\n\n"
        "- [[concepts/transformer]] — lifecycle: draft; updated: 2026-07-01; full read.\n\n"
        "## Gaps\n\n- 无明显缺口\n\n"
        "Source code: not applicable\n"
    )


def _synthesizer(project: Path, prompt_log: Path, answer_file: Path) -> str:
    script = project / "fake_synthesizer.py"
    script.write_text(
        "import pathlib, sys\n"
        "prompt = sys.stdin.read()\n"
        "pathlib.Path(sys.argv[1]).write_text(prompt, encoding='utf-8')\n"
        "sys.stdout.write(pathlib.Path(sys.argv[2]).read_text(encoding='utf-8'))\n",
        encoding="utf-8",
    )
    return " ".join(
        [
            shlex.quote(sys.executable),
            shlex.quote(str(script)),
            shlex.quote(str(prompt_log)),
            shlex.quote(str(answer_file)),
        ]
    )


def _env(home: Path, *, pythonpath: Path = ROOT) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PYTHONPATH"] = str(pythonpath)
    return env


def _project(tmp_path: Path):
    project = tmp_path / "project"
    home = tmp_path / "home"
    vault = project / "vault"
    project.mkdir()
    home.mkdir()
    scaffold_vault(vault, load_knowledge_pack("default"))
    (project / ".env").write_text(
        f'OBSIDIAN_VAULT_PATH="{vault}"\nWIKI_RETRIEVAL_MODE=live\n',
        encoding="utf-8",
    )
    return project, home, vault


def test_query_run_resolves_prepares_synthesizes_and_logs_in_one_call(tmp_path: Path) -> None:
    project, home, vault = _project(tmp_path)
    body_line = _page(vault)
    answer_file = project / "answer.md"
    answer_file.write_text(_answer(body_line), encoding="utf-8")
    prompt_log = project / "synthesizer-prompt.md"
    command = _synthesizer(project, prompt_log, answer_file)
    env = _env(home)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "graph_wiki.cli",
            "query-run",
            "--invocation",
            "/wiki-query transformer architecture",
            "--synthesizer-command",
            command,
        ],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    artifacts = Path(result["artifacts"]["artifacts_dir"])
    try:
        assert result["ok"] is True
        assert result["runtime"] == "query-run"
        assert result["answer"].startswith("Based on the wiki")
        assert result["query_id"] == query_id("transformer architecture")
        assert (artifacts / "wiki-context.json").is_file()
        assert (artifacts / "query-profile.json").is_file()
        assert (artifacts / "candidate-evidence.json").is_file()
        assert (artifacts / "query-check.json").is_file()
        assert (artifacts / "query-log-check.json").is_file()
        assert (artifacts / "query-completion.md").is_file()
        assert (artifacts / "answer-validation.md").is_file()
        assert (artifacts / "query-run.json").is_file()
        assert result["timing_ms"]["context_ms"] >= 0
        assert result["timing_ms"]["prepare_ms"] >= 0
        assert result["timing_ms"]["synthesis_ms"] >= 0
        assert result["timing_ms"]["finish_ms"] >= 0
        prompt = prompt_log.read_text(encoding="utf-8")
        assert "Graph Wiki query synthesis" in prompt
        assert "transformer architecture" in prompt
        assert "uses self-attention" in prompt
        assert "line_numbered_text" in prompt
        assert f"L{body_line}: Transformer architecture uses self-attention." in prompt
        assert "Source code: not applicable" in prompt
        log = (vault / "log.md").read_text(encoding="utf-8")
        assert "QUERY" in log
        assert query_id("transformer architecture") in log
    finally:
        shutil.rmtree(artifacts, ignore_errors=True)


def _context_artifacts(tmp_path: Path) -> tuple[Path, Path, Path]:
    project = tmp_path / "project"
    vault = project / "vault"
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    project.mkdir()
    vault.mkdir()
    (vault / "log.md").write_text(
        "---\ntitle: Wiki Log\n---\n\n# Wiki Log\n\n", encoding="utf-8"
    )
    context = {
        "vault_path": str(vault),
        "retrieval": {"mode": "live", "pack_channel": "release"},
        "qmd": {"available": False, "transport": "mcp", "search_mode": "quality"},
        "link_format": "wikilink",
        "owner_rules": {"path": str(vault / "AGENTS.md"), "content": "Owner rules.\n"},
        "writing_profile": {"path": str(vault / "WRITING.md"), "content": "Writing profile.\n"},
        "optional_metadata": {
            "active_knowledge_pack": {
                "name": "default",
                "knowledge_profile": {"contract": {"name": "default"}},
            }
        },
    }
    (artifacts / "wiki-context.json").write_text(json.dumps(context), encoding="utf-8")
    return project, vault, artifacts


def test_query_run_falls_back_for_gap_queries_without_synthesizing(tmp_path: Path) -> None:
    project, vault, artifacts = _context_artifacts(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "graph_wiki.cli",
            "query-run",
            "--invocation",
            "/wiki-query zzzz-unmatched-zzzz",
            "--artifacts",
            str(artifacts),
            "--synthesizer-command",
            "false",
        ],
        cwd=project,
        env=_env(home),
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 1, proc.stderr
    result = json.loads(proc.stdout)
    assert result["ok"] is False
    assert result["status"] == "fallback"
    assert "query_shape" in result["reason"] or "coverage-scan" in result["reason"]
    assert not (artifacts / "query-synthesis-prompt.md").exists()
    assert not (artifacts / "query-answer.md").exists()
    assert "QUERY" not in (vault / "log.md").read_text(encoding="utf-8")
    assert (artifacts / "query-run.json").is_file()


def test_query_run_without_synthesizer_falls_back(tmp_path: Path) -> None:
    project, vault, artifacts = _context_artifacts(tmp_path)
    body_line = _page(vault)
    (artifacts / "wiki-context.json").write_text(
        (artifacts / "wiki-context.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (project / "answer.md").write_text(_answer(body_line), encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    env = _env(home)
    env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), "/usr/bin", "/bin"])
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "graph_wiki.cli",
            "query-run",
            "--invocation",
            "/wiki-query transformer architecture",
            "--artifacts",
            str(artifacts),
        ],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 1, proc.stderr
    result = json.loads(proc.stdout)
    assert result["status"] == "fallback"
    assert "no synthesizer configured" in result["reason"]
    assert not (artifacts / "query-answer.md").exists()


def test_query_run_rejects_strict_invocations(tmp_path: Path) -> None:
    env = _env(tmp_path / "home")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "graph_wiki.cli",
            "query-run",
            "--invocation",
            "/wiki-query --strict transformer architecture",
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 2
    assert "strict" in proc.stderr


def test_graph_query_question_separates_cjk_and_latin_runs() -> None:
    assert _graph_query_question("开发多agent要考虑哪些因素？") == "开发多 agent 要考虑哪些因素？"
    assert _graph_query_question("GPT4架构") == "GPT4 架构"
    assert _graph_query_question("plain English query") == "plain English query"
