"""graph-wiki installer CLI.

Python CLI for the pip-installed package. The standalone ``setup.py`` covers source checkouts. Skill content
lives inside the installed package (``graph_wiki/_data/skills``) instead of a
cloned repo, so this wires bundled skills into project-local AI agent directories
and writes the config resolved from ``.env`` (project ``.graph-wiki`` by default,
``~/.graph-wiki`` when unset) so the skills resolve the vault.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TypedDict

from graph_wiki import __version__
from graph_wiki import config_paths
from graph_wiki.knowledge_pack import (
    KNOWLEDGE_PACK_MARKER,
    KnowledgePackContractError,
    KnowledgePack,
    knowledge_packs_dir,
    list_knowledge_packs,
    load_knowledge_pack,
)
from graph_wiki.validate import validate_vault_pages, print_report
from graph_wiki.verify import (
    verify_completeness,
    verify_sections,
    print_report as print_verify_report,
    print_sections_report,
)

HOME = Path.home()
_IS_WINDOWS = os.name == "nt"
# Default location of the wiki state. `GRAPH_WIKI_CONFIG_DIR` (set in the
# environment or in the nearest `.env`) relocates it, so a project can keep
# `config`, `config.<name>`, and `WRITING.md` inside its own repository instead
# of the user's home directory.
GLOBAL_CONFIG_DIR = HOME / ".graph-wiki"
# Legacy alias for the default config file path. Runtime reads use
# `global_config_path()`, which honors `GRAPH_WIKI_CONFIG_DIR`.
GLOBAL_CONFIG = GLOBAL_CONFIG_DIR / "config"


def config_dir(start: Path | None = None) -> Path:
    """Resolve the config directory, walking up from `start` (default: CWD)."""
    return config_paths.resolve_config_dir(start, default=GLOBAL_CONFIG_DIR)


def config_file_path(name: str | None = None, start: Path | None = None) -> Path:
    """Path to `config` or `config.<name>` inside the resolved config directory."""
    return config_paths.config_file(name, default=GLOBAL_CONFIG_DIR, start=start)


def global_config_path(start: Path | None = None) -> Path:
    return config_file_path(start=start)

OBSOLETE_MANAGED_SKILLS = ("wiki-ingest",)


class SchemaOptions(TypedDict):
    allowed_lifecycles: frozenset[str]
    allowed_relationship_types: frozenset[str]
    required_trust_fields: tuple[str, ...]
    schema_source: str


# ── Data resolution ──────────────────────────────────────────────────────────
# Works for both a built wheel (data under <pkg>/_data) and an editable/source
# checkout (data at the repo root next to the package).
def _pkg_dir() -> Path:
    return Path(__file__).resolve().parent


def skills_dir() -> Path:
    """Return the directory holding the bundled skill folders."""
    for cand in (_pkg_dir() / "_data" / "skills", _pkg_dir().parent / ".skills"):
        if cand.is_dir():
            return cand
    raise FileNotFoundError(
        "Could not locate bundled skills. Reinstall graph-wiki "
        "(`pip install --force-reinstall graph-wiki-skills`)."
    )


def workflows_dir() -> Path:
    """Return workflow support files without depending on the caller's CWD."""
    for cand in (_pkg_dir() / "_data" / "workflows", _pkg_dir().parent / "workflows"):
        if cand.is_dir():
            return cand
    raise FileNotFoundError(
        "Could not locate bundled workflows. Reinstall graph-wiki "
        "(`pip install --force-reinstall graph-wiki-skills`)."
    )


def bootstrap_dir() -> Path | None:
    """Return the directory containing agent bootstrap context files.

    For a wheel this is ``_data/bootstrap``; for a source checkout the files are
    spread across the repo root, so we return the repo root and resolve each
    file via the repo-relative layout in ``_bootstrap_files``.
    """
    built = _pkg_dir() / "_data" / "bootstrap"
    if built.is_dir():
        return built
    repo = _pkg_dir().parent
    if (repo / "AGENTS.md").is_file():
        return repo
    return None


def list_skills() -> list[str]:
    return sorted(
        p.name
        for p in skills_dir().iterdir()
        if p.is_dir() and (p / "SKILL.md").is_file()
    )


# ── Skill installation ───────────────────────────────────────────────────────
def _remove_obsolete_managed_skills(target_dir: Path) -> None:
    """Remove only legacy skill installs recognizable as ours."""
    for name in OBSOLETE_MANAGED_SKILLS:
        candidate = target_dir / name
        if candidate.is_symlink():
            raw_target = os.readlink(candidate).replace("\\", "/")
            if raw_target.endswith((f"/.skills/{name}", f"/_data/skills/{name}")):
                candidate.unlink()
            continue
        marker = candidate / "SKILL.md"
        if not marker.is_file():
            continue
        try:
            content = marker.read_text(encoding="utf-8")
        except OSError:
            continue
        if "name: wiki-ingest" in content and "# Wiki Ingest — Packet Integration" in content:
            shutil.rmtree(candidate)


def install_skills(
    target_dir: Path,
    label: str,
    *,
    subset: tuple[str, ...] | None = None,
    mode: str = "symlink",
    quiet: bool = False,
) -> int:
    """Install bundled skills into *target_dir*. Returns the count installed."""
    src_root = skills_dir().resolve()
    target_dir = target_dir.expanduser()
    target_resolved = target_dir.resolve(strict=False)
    skill_dirs = sorted(skill for skill in src_root.iterdir() if skill.is_dir())
    selected_skills = [
        skill
        for skill in skill_dirs
        if (skill / "SKILL.md").is_file()
        and (subset is None or skill.name in subset)
    ]

    # Some projects intentionally link the whole agent skills directory to the
    # canonical .skills directory. Treat that as an already-complete install.
    # Mutating individual children in this case would replace canonical skills
    # with self-referential links.
    if target_resolved == src_root:
        if not quiet:
            print(f"✅  Already linked {len(selected_skills)} skills → {label}")
        return len(selected_skills)
    if src_root in target_resolved.parents:
        raise RuntimeError(
            f"refusing to install skills inside canonical source: {target_dir} -> {src_root}"
        )

    target_dir.mkdir(parents=True, exist_ok=True)
    # A stale, empty, or removed directory under the canonical skill root is
    # not an installable skill. Remove only target symlinks that resolve to a
    # direct child of that root without SKILL.md; never remove real user dirs.
    for candidate in target_dir.iterdir():
        if not candidate.is_symlink():
            continue
        linked = candidate.resolve(strict=False)
        if linked.parent == src_root and not (linked / "SKILL.md").is_file():
            candidate.unlink()
    if subset is None:
        _remove_obsolete_managed_skills(target_dir)
    installed = 0
    for skill in selected_skills:
        name = skill.name
        link_path = target_dir / name

        if link_path.is_symlink() and link_path.resolve(strict=False) == skill.resolve():
            installed += 1
            continue
        if link_path.is_symlink() or link_path.is_file():
            link_path.unlink()
        elif link_path.is_dir():
            # A real directory we previously copied here is safe to replace;
            # anything else is the user's and we leave it alone.
            if (link_path / "SKILL.md").exists():
                shutil.rmtree(link_path)
            else:
                print(f"   ⚠️  {link_path} is not a managed skill, skipping")
                continue

        if mode == "symlink":
            link_path.symlink_to(skill, target_is_directory=True)
        elif mode == "relative":
            link_path.symlink_to(
                os.path.relpath(skill, link_path.parent), target_is_directory=True
            )
        else:  # copy
            shutil.copytree(skill, link_path)

        if not (link_path / "SKILL.md").exists():
            raise RuntimeError(f"broken skill install: {link_path} -> {skill}")
        installed += 1

    if not quiet:
        print(f"✅  Installed {installed} skills → {label}")
    return installed


# Stable CLI names, display labels, and where setup can install each agent.
SETUP_AGENTS: tuple[tuple[str, str, str], ...] = (
    ("claude", "Claude Code", "project"),
    ("cursor", "Cursor", "project"),
    ("windsurf", "Windsurf", "project"),
    ("codex", "Codex", "project"),
    ("gemini", "Gemini CLI", "project"),
    ("antigravity", "Google Antigravity (legacy)", "project"),
    ("hermes", "Hermes", "project"),
    ("openclaw", "OpenClaw", "project"),
    ("copilot", "GitHub Copilot CLI", "project"),
    ("trae", "Trae", "project"),
    ("trae-cn", "Trae CN", "project"),
    ("kiro", "Kiro", "project"),
    ("pi", "Pi", "project"),
    ("codeagent", "CodeAgent", "project"),
    ("generic", "OpenCode / Aider / Droid / generic", "project"),
)
SETUP_AGENT_NAMES = tuple(record[0] for record in SETUP_AGENTS)


def _parse_setup_agents(raw_values: list[str] | None) -> tuple[str, ...]:
    tokens = [
        token.strip().lower()
        for raw in (raw_values or [])
        for token in raw.split(",")
        if token.strip()
    ]
    if not tokens or tokens == ["none"]:
        return ()
    if "none" in tokens:
        raise ValueError("agent 'none' cannot be combined with other selections")
    if "all" in tokens:
        if len(tokens) != 1:
            raise ValueError("agent 'all' cannot be combined with other selections")
        return SETUP_AGENT_NAMES
    unknown = sorted(set(tokens) - set(SETUP_AGENT_NAMES))
    if unknown:
        raise ValueError(
            "unknown agent(s): " + ", ".join(unknown)
            + "; run 'graph-wiki setup --list-agents'"
        )
    selected = set(tokens)
    return tuple(name for name in SETUP_AGENT_NAMES if name in selected)


def _print_setup_agents() -> None:
    print("\nAvailable agent skill targets:\n")
    for index, (name, label, scope) in enumerate(SETUP_AGENTS, 1):
        print(f"  {index:2d}. {name:12s}  {label} ({scope})")
    print(
        "\nUse --agent NAME more than once, a comma-separated list, --agent all, "
        "or --agent none."
    )


def _select_setup_agents(raw_values: list[str] | None) -> tuple[str, ...]:
    if raw_values:
        return _parse_setup_agents(raw_values)
    if not sys.stdin.isatty():
        return ()

    _print_setup_agents()
    while True:
        try:
            answer = input(
                "\n  Select agents by number/name (comma-separated; 'all' or 'none'): "
            ).strip()
        except EOFError:
            return ()
        if not answer:
            print("  No agents selected; enter names/numbers or 'none'.")
            continue
        if answer.lower() in {"all", "none"}:
            return _parse_setup_agents([answer])
        converted: list[str] = []
        invalid_number = False
        for token in answer.split(","):
            value = token.strip()
            if value.isdigit():
                index = int(value)
                if not 1 <= index <= len(SETUP_AGENTS):
                    invalid_number = True
                    break
                converted.append(SETUP_AGENTS[index - 1][0])
            else:
                converted.append(value)
        if invalid_number:
            print("  Invalid agent number; choose one from the displayed list.")
            continue
        try:
            return _parse_setup_agents(converted)
        except ValueError as exc:
            print(f"  {exc}")


def _setup_knowledge_pack_choices() -> tuple[tuple[str, str], ...]:
    return tuple(
        (name, pack.profile["description"])
        for name, pack in sorted(list_knowledge_packs().items())
    )


def _print_setup_knowledge_packs(
    choices: tuple[tuple[str, str], ...] | None = None,
) -> tuple[tuple[str, str], ...]:
    available = choices if choices is not None else _setup_knowledge_pack_choices()
    print("\nAvailable Knowledge Packs (Profile + Layout):\n")
    for index, (name, description) in enumerate(available, 1):
        print(f"  {index:2d}. {name:20s}  {description}")
    print("\nUse --knowledge-pack NAME for non-interactive setup.")
    return available


def _select_setup_knowledge_pack(
    requested_knowledge_pack: str | None, *, fallback: str = ""
) -> str:
    if requested_knowledge_pack is not None:
        return requested_knowledge_pack
    if fallback:
        return fallback
    if not sys.stdin.isatty():
        raise ValueError("non-interactive setup requires --knowledge-pack NAME")

    choices = _print_setup_knowledge_packs()
    names = {name for name, _description in choices}
    while True:
        try:
            answer = input("\n  Select one Knowledge Pack by number/name: ").strip()
        except EOFError as exc:
            raise ValueError("Knowledge Pack selection ended before a choice was made") from exc
        if not answer:
            print("  No Knowledge Pack selected; choose exactly one number or name.")
            continue
        if "," in answer:
            print("  Knowledge Pack selection is single-choice; do not use a comma-separated list.")
            continue
        if answer.isdigit():
            index = int(answer)
            if 1 <= index <= len(choices):
                return choices[index - 1][0]
            print("  Invalid Knowledge Pack number; choose one from the displayed list.")
            continue
        if answer in names:
            return answer
        print("  Unknown Knowledge Pack; choose one from the displayed list.")


# ── Command-directory install ────────────────────────────────────────────────
# Cross-agent skill directory. Every selected project installation materializes
# it as real files, so tools that read `.agents/skills` directly work without the
# package on disk.
GENERIC_SKILLS_REL = ".agents/skills"

PROJECT_AGENT_DIRS = [
    ("claude", ".claude/skills", "Claude Code"),
    ("cursor", ".cursor/skills", "Cursor"),
    ("windsurf", ".windsurf/skills", "Windsurf"),
    ("codex", ".agents/skills", "Codex"),
    ("gemini", ".agents/skills", "Gemini CLI"),
    ("antigravity", ".agents/skills", "Google Antigravity"),
    ("hermes", ".agents/skills", "Hermes"),
    ("openclaw", ".agents/skills", "OpenClaw"),
    ("copilot", ".agents/skills", "GitHub Copilot CLI"),
    ("trae", ".agents/skills", "Trae"),
    ("trae-cn", ".agents/skills", "Trae CN"),
    ("generic", ".agents/skills", "OpenCode / generic"),
    ("pi", ".pi/skills", "Pi"),
    ("codeagent", ".cac/skills", "CodeAgent"),
    ("kiro", ".kiro/skills", "Kiro"),
]

# (bootstrap-relative source path, destination relative to project dir).
# The source path is resolved against bootstrap_dir() for a wheel, or mapped to
# the repo layout for a source checkout (see _resolve_bootstrap_src).
BOOTSTRAP_FILES = [
    ("AGENTS.md", "AGENTS.md"),
    ("cursor/rules/graph-wiki.mdc", ".cursor/rules/graph-wiki.mdc"),
    ("windsurf/rules/graph-wiki.md", ".windsurf/rules/graph-wiki.md"),
    ("kiro/steering/graph-wiki.md", ".kiro/steering/graph-wiki.md"),
    ("agent/rules/graph-wiki.md", ".agent/rules/graph-wiki.md"),
    ("agent/workflows/graph-wiki.md", ".agent/workflows/graph-wiki.md"),
    ("github/copilot-instructions.md", ".github/copilot-instructions.md"),
]

# Project bootstrap files are filtered by the same explicit agent selection as
# skills. AGENTS.md is the shared framework context; the remaining files are
# agent-specific entry points or rules.
BOOTSTRAP_FILE_AGENTS: dict[str, frozenset[str]] = {
    "AGENTS.md": frozenset(SETUP_AGENT_NAMES),
    ".cursor/rules/graph-wiki.mdc": frozenset({"cursor"}),
    ".windsurf/rules/graph-wiki.md": frozenset({"windsurf"}),
    ".kiro/steering/graph-wiki.md": frozenset({"kiro"}),
    ".agent/rules/graph-wiki.md": frozenset({"antigravity"}),
    ".agent/workflows/graph-wiki.md": frozenset({"antigravity"}),
    ".github/copilot-instructions.md": frozenset({"copilot"}),
}

# AGENTS.md aliases created only for their selected agent.
AGENT_ALIASES = {
    "claude": "CLAUDE.md",
    "gemini": "GEMINI.md",
    "hermes": ".hermes.md",
}
AGENTS_ALIASES = tuple(AGENT_ALIASES.values())


def _resolve_bootstrap_src(boot_root: Path, rel: str) -> Path | None:
    """Resolve a bootstrap source path under a wheel layout or repo layout."""
    built = boot_root / rel
    if built.exists():
        return built
    # Source checkout: boot_root is the repo root; files use the repo layout.
    repo_rel = {
        "AGENTS.md": "AGENTS.md",
        "cursor/rules/graph-wiki.mdc": ".cursor/rules/graph-wiki.mdc",
        "windsurf/rules/graph-wiki.md": ".windsurf/rules/graph-wiki.md",
        "kiro/steering/graph-wiki.md": ".kiro/steering/graph-wiki.md",
        "agent/rules/graph-wiki.md": ".agent/rules/graph-wiki.md",
        "agent/workflows/graph-wiki.md": ".agent/workflows/graph-wiki.md",
        "github/copilot-instructions.md": ".github/copilot-instructions.md",
    }.get(rel)
    if repo_rel and (boot_root / repo_rel).exists():
        return boot_root / repo_rel
    return None


def _is_linked_skill_mirror(target_dir: Path, source_root: Path) -> bool:
    """Return True when *target_dir* is a symlink mirror of the bundled skills."""
    if target_dir.resolve(strict=False) == source_root:
        return True
    if not target_dir.is_dir():
        return False
    for child in target_dir.iterdir():
        if not child.is_symlink():
            continue
        resolved = child.resolve(strict=False)
        if resolved == source_root or source_root in resolved.parents:
            return True
    return False


def install_project(project_dir: Path, mode: str, agents: tuple[str, ...]) -> set[str]:
    project_dir.mkdir(parents=True, exist_ok=True)
    print(f"\n📁  Installing project-local files → {project_dir}")
    source_root = skills_dir().resolve()
    # The source checkout is version-controlled: keep its mirrors relative so
    # the tree stays clean and relocatable (guarded by .github/workflows/setup.yml).
    link_mode = (
        "relative"
        if mode == "symlink" and project_dir.resolve() == source_root.parent
        else mode
    )
    selected = set(agents)
    installed_agents: set[str] = set()
    installed_dirs: set[str] = set()
    for agent, rel, _label in PROJECT_AGENT_DIRS:
        if agent not in selected:
            continue
        if rel == GENERIC_SKILLS_REL:
            # Written once below as a self-contained copy.
            installed_agents.add(agent)
            continue
        if rel not in installed_dirs:
            install_skills(project_dir / rel, f"{rel}/", mode=link_mode)
            installed_dirs.add(rel)
        installed_agents.add(agent)

    # The shared directory is always a copy, even when every other target is a
    # symlink, so the project keeps working when the package is upgraded or
    # removed. Leave an existing symlink mirror (for example the graph-wiki
    # checkout itself) untouched.
    generic_dir = project_dir / GENERIC_SKILLS_REL
    if selected and not _is_linked_skill_mirror(generic_dir, skills_dir().resolve()):
        install_skills(generic_dir, f"{GENERIC_SKILLS_REL}/ (copied)", mode="copy")

    boot_root = bootstrap_dir()
    if boot_root is None:
        print("   ⚠️  Bootstrap files not found in package; skipping context files")
        return installed_agents

    selected_bootstrap = [
        (rel, dest)
        for rel, dest in BOOTSTRAP_FILES
        if selected & BOOTSTRAP_FILE_AGENTS[dest]
    ]
    for rel, dest in selected_bootstrap:
        src = _resolve_bootstrap_src(boot_root, rel)
        if src is None:
            continue
        dst = project_dir / dest
        if src.resolve() == dst.resolve(strict=False):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink() or dst.exists():
            if dst.is_dir() and not dst.is_symlink():
                continue
            dst.unlink()
        shutil.copyfile(src, dst)
    print(
        "✅  Installed selected bootstrap context files "
        f"({', '.join(dest for _rel, dest in selected_bootstrap)})"
    )

    # AGENTS.md aliases as relative symlinks (copy fallback for symlink-hostile FS).
    selected_aliases = [
        alias for agent, alias in AGENT_ALIASES.items() if agent in selected
    ]
    for alias in selected_aliases:
        link = project_dir / alias
        if link.is_symlink() or link.exists():
            link.unlink()
        try:
            link.symlink_to("AGENTS.md")
        except OSError:
            shutil.copyfile(project_dir / "AGENTS.md", link)
    if selected_aliases:
        print(f"✅  Linked AGENTS.md aliases ({', '.join(selected_aliases)})")
    return installed_agents


def _env_example_path() -> Path:
    """Return the packaged project configuration template."""
    for candidate in (
        _pkg_dir() / "_data" / ".env.example",
        _pkg_dir().parent / ".env.example",
    ):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "Could not locate bundled .env.example. Reinstall graph-wiki "
        "(`pip install --force-reinstall graph-wiki-skills`)."
    )


def ensure_project_env(
    project_dir: Path,
    overrides: dict[str, str] | None = None,
) -> bool:
    """Create a project-local .env from the template, applying setup overrides."""
    project_dir.mkdir(parents=True, exist_ok=True)
    target = project_dir / ".env"
    if target.exists():
        return False
    content = _env_example_path().read_text(encoding="utf-8")
    for key, value in (overrides or {}).items():
        replacement = f'{key}="{value}"'
        content, count = re.subn(
            rf"^{re.escape(key)}=.*$",
            lambda _match: replacement,
            content,
            count=1,
            flags=re.MULTILINE,
        )
        if count == 0:
            if content and not content.endswith("\n"):
                content += "\n"
            content += replacement + "\n"
    target.write_text(content, encoding="utf-8")
    print(f"✅  Created project config → {target}")
    return True


def ensure_project_context_bindings(
    project_dir: Path,
    bindings: dict[str, str],
) -> dict[str, str]:
    """Fill missing/blank stable bindings while preserving non-empty owner values."""
    target = project_dir / ".env"
    content = target.read_text(encoding="utf-8")
    effective: dict[str, str] = {}
    changed = False
    for key, default in bindings.items():
        match = re.search(rf"^{re.escape(key)}=(.*)$", content, flags=re.MULTILINE)
        if match is None:
            if content and not content.endswith("\n"):
                content += "\n"
            content += f'{key}="{default}"\n'
            effective[key] = default
            changed = True
            continue
        current = match.group(1).strip().strip('"\'')
        if current:
            effective[key] = current
            continue
        content = content[:match.start()] + f'{key}="{default}"' + content[match.end():]
        effective[key] = default
        changed = True
    if changed:
        target.write_text(content, encoding="utf-8")
        print(f"✅  Filled stable context bindings → {target}")
    return effective


# ── Config ───────────────────────────────────────────────────────────────────
def _read_config_value(key: str) -> str:
    config = global_config_path()
    if not config.is_file():
        return ""
    for line in config.read_text().splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip().strip('"')
    return ""


def _read_config() -> dict[str, str]:
    config = global_config_path()
    if not config.is_file():
        return {}
    values: dict[str, str] = {}
    for raw in config.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"')
    return values


def _nearest_env_config(
    start: Path | None = None,
) -> tuple[Path | None, dict[str, str] | None]:
    """Nearest `.env` from `start` up to `$HOME` that sets OBSIDIAN_VAULT_PATH."""
    for directory in config_paths.iter_parents(start or Path.cwd(), HOME):
        candidate = directory / ".env"
        if not candidate.is_file():
            continue
        config = _read_config_file(candidate)
        if "OBSIDIAN_VAULT_PATH" in config:
            return candidate, config
    return None, None


def _vault_from_config(config: dict[str, str]) -> Path | None:
    raw = config.get("OBSIDIAN_VAULT_PATH", "").strip()
    if not raw or raw == "/path/to/your/vault":
        return None
    return Path(raw).expanduser().resolve()


def resolve_vault_binding(
    vault_arg: str | None,
    *,
    start: Path | None = None,
) -> tuple[Path | None, dict[str, str], str]:
    """Resolve one vault for any command.

    Order: `@name` named profile -> explicit path -> nearest `.env` ->
    config-directory `config`. Returns `(vault, config_values, config_source)`;
    `vault` is `None` when nothing resolves. An empty explicit value is invalid
    and never falls through to the environment or the config directory.
    """
    if vault_arg and vault_arg.startswith("@"):
        name = vault_arg[1:]
        if not name or re.fullmatch(r"[A-Za-z0-9_-]+", name) is None:
            return None, {}, f"@{name}"
        path = config_file_path(name, start=start)
        config = _read_config_file(path)
        return _vault_from_config(config), config, str(path)
    if vault_arg is not None:
        if not vault_arg.strip():
            return None, {}, "explicit-vault"
        return Path(vault_arg).expanduser().resolve(), {}, "explicit-vault"
    env_file, config = _nearest_env_config(start)
    if config is not None:
        return _vault_from_config(config), config, str(env_file)
    config_file = global_config_path(start)
    config = _read_config_file(config_file)
    return _vault_from_config(config), config, str(config_file)


def resolve_vault_path(cli_vault: str | None, *, start: Path | None = None) -> str:
    vault, _, _ = resolve_vault_binding(cli_vault if cli_vault else None, start=start)
    if vault is not None:
        return str(vault)
    if sys.stdin.isatty():
        try:
            entered = input("  Where is your Obsidian vault? (absolute path): ").strip()
        except EOFError:
            entered = ""
        if entered:
            return str(Path(entered).expanduser().resolve())
    return ""


def _select_setup_vault(
    cli_vault: str | None, *, start: Path | None = None, fallback: str = ""
) -> str:
    """Resolve setup's vault, prompting with the project directory as default."""
    if cli_vault is not None:
        return resolve_vault_path(cli_vault, start=start)
    if fallback:
        return fallback
    if not sys.stdin.isatty():
        return resolve_vault_path(None, start=start)

    default = (start or Path.cwd()).resolve()
    try:
        entered = input(f"  Vault directory [{default}]: ").strip()
    except EOFError:
        entered = ""
    return str(Path(entered).expanduser().resolve()) if entered else str(default)


def _stable_context_config(
    vault_path: str, knowledge_pack: str, *, start: Path | None = None
) -> dict[str, str]:
    vault = Path(vault_path).expanduser().resolve()
    metadata = vault / "_meta"
    return {
        "OBSIDIAN_KNOWLEDGE_PACK": knowledge_pack,
        "OBSIDIAN_OWNER_RULES_PATH": str(vault / "AGENTS.md"),
        "OBSIDIAN_WRITING_PROFILE_PATH": str(
            config_paths.writing_profile_file(default=GLOBAL_CONFIG_DIR, start=start)
        ),
        "OBSIDIAN_VAULT_METADATA_DIR": str(metadata),
        "OBSIDIAN_TAXONOMY_PATH": str(metadata / "taxonomy.md"),
        "OBSIDIAN_CONTEXT_SNAPSHOT": str(metadata / "context" / "wiki-context.json"),
    }


def _write_config_values(target: Path, values: dict[str, str]) -> None:
    """Update managed keys in *target* while preserving everything else.

    Existing lines (comments, unrelated keys, key order) are kept verbatim;
    managed keys are replaced in place or appended when absent. The write is
    atomic so a failure leaves the previous config intact.
    """
    existing: list[str] = []
    if target.exists():
        existing = target.read_text(encoding="utf-8").splitlines()
    managed = set(values)
    seen: set[str] = set()
    output: list[str] = []
    for line in existing:
        match = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if match and match.group(1) in managed:
            key = match.group(1)
            output.append(f'{key}="{values[key]}"')
            seen.add(key)
        else:
            output.append(line)
    for key, value in values.items():
        if key not in seen:
            output.append(f'{key}="{value}"')
    fd, temporary = tempfile.mkstemp(
        prefix=f".{target.name}-", suffix=".tmp", dir=target.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write("\n".join(output).rstrip("\n") + "\n")
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def write_config(
    vault_path: str, knowledge_pack: str, *, start: Path | None = None
) -> Path:
    directory = config_dir(start)
    directory.mkdir(parents=True, exist_ok=True)
    target = config_file_path(start=start)
    # GRAPH_WIKI_REPO points at the bundled data root so skills that reference
    # framework assets (templates, references) can find them post-install.
    repo_root = skills_dir().parent
    values = {
        "OBSIDIAN_VAULT_PATH": vault_path,
        **_stable_context_config(vault_path, knowledge_pack, start=start),
        "GRAPH_WIKI_REPO": str(repo_root),
        "GRAPH_WIKI_VERSION": __version__,
    }
    if target.exists():
        # A re-run must be recoverable: keep the previous file next to the new
        # one (one rolling backup) before any managed key changes.
        backup = target.with_name(f"{target.name}.bak")
        shutil.copy2(target, backup)
        print(f"✅  Backed up previous config → {backup}")
    _write_config_values(target, values)
    print(f"✅  Config written to {target}")
    return target


def ensure_global_writing_profile(*, start: Path | None = None) -> Path:
    """Create the editable writing profile without replacing user preferences."""
    directory = config_dir(start)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "WRITING.md"
    if target.exists():
        return target
    template = skills_dir() / "llm-wiki" / "references" / "WRITING.md"
    target.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    return target


def scaffold_vault(
    vault_path: Path,
    knowledge_pack: KnowledgePack | None = None,
    *,
    refresh_knowledge_pack_marker: bool = False,
) -> bool:
    """Create the vault directory structure and special files if they don't exist yet.

    Idempotent: existing files/dirs are left untouched. Returns True if the vault
    directory itself had to be created (i.e. this is a brand new vault).
    """
    if knowledge_pack is None:
        knowledge_pack = load_knowledge_pack("default")

    created = not vault_path.is_dir()
    copier = workflows_dir() / "scripts" / "apply_knowledge_pack.py"
    with tempfile.TemporaryDirectory(prefix="graph-wiki-pack-") as output_dir:
        command = [
            sys.executable,
            str(copier),
            "apply",
            "--knowledge-packs-dir",
            str(knowledge_packs_dir()),
            "--knowledge-pack",
            knowledge_pack.name,
            "--vault",
            str(vault_path.expanduser().resolve()),
            "--output-dir",
            output_dir,
        ]
        if refresh_knowledge_pack_marker:
            command.append("--refresh-knowledge-pack-marker")
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
        )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "unknown error"
        raise KnowledgePackContractError(f"could not apply Knowledge Pack: {detail}")

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    index_md = vault_path / "index.md"
    if not index_md.exists():
        sections = "\n\n".join(
            f"## {cat.title().replace('-', ' ')}" for cat in knowledge_pack.categories
        )
        index_md.write_text(
            "---\n"
            "title: Wiki Index\n"
            "---\n\n"
            "# Wiki Index\n\n"
            f"*This index is automatically maintained. Last updated: {timestamp}*\n\n"
            f"{sections}\n"
        )

    log_md = vault_path / "log.md"
    if not log_md.exists():
        log_md.write_text(
            "---\n"
            "title: Wiki Log\n"
            "---\n\n"
            "# Wiki Log\n\n"
            f'- [{timestamp}] INIT vault_path="{vault_path}" '
            f"categories={','.join(knowledge_pack.categories)}\n"
        )

    hot_md = vault_path / "hot.md"
    if not hot_md.exists():
        hot_md.write_text(
            "---\n"
            "title: Hot Cache\n"
            f"updated: {timestamp}\n"
            "---\n\n"
            "# Hot Cache\n\n"
            "*A ~500-word semantic snapshot of recent activity. Updated after every major write operation.*\n\n"
            "## Recent Activity\n\n"
            f"- [{timestamp}] INIT — vault created at {vault_path}\n\n"
            "## Active Threads\n\n"
            "*None yet — start ingesting sources to populate.*\n\n"
            "## Key Takeaways\n\n"
            "*None yet.*\n\n"
            "## Flagged Contradictions\n\n"
            "*None yet.*\n"
        )

    manifest_json = vault_path / ".manifest.json"
    if not manifest_json.exists():
        manifest_json.write_text("{}\n")

    app_json = vault_path / ".obsidian" / "app.json"
    if not app_json.exists():
        app_json.write_text(
            json.dumps(
                {
                    "strictLineBreaks": False,
                    "showFrontmatter": False,
                    "defaultViewMode": "preview",
                    "livePreview": True,
                },
                indent=2,
            )
            + "\n"
        )

    appearance_json = vault_path / ".obsidian" / "appearance.json"
    if not appearance_json.exists():
        appearance_json.write_text(json.dumps({"baseFontSize": 16}, indent=2) + "\n")

    return created


COMPILED_CONTEXT_KEYS = (
    "OBSIDIAN_VAULT_PATH",
    "WIKI_STAGED_WRITES",
    "OBSIDIAN_LINK_FORMAT",
    "WIKI_FOLDER_INGEST_MAX_EXTRACTION_WORKERS",
    "WIKI_TEXT_DIRECT_EXTRACT_MAX_BYTES",
    "WIKI_TEXT_CHUNK_TARGET_BYTES",
    "WIKI_TEXT_CHUNK_MIN_BYTES",
    "WIKI_TEXT_CHUNK_HARD_MAX_BYTES",
    "WIKI_TEXT_CHUNK_STRATEGY",
    "WIKI_TEXT_CHUNK_OPTIONS",
    "QMD_TRANSPORT",
    "QMD_WIKI_COLLECTION",
    "QMD_PAPERS_COLLECTION",
    "QMD_CLI_SEARCH_MODE",
)


def compile_context_snapshot(
    vault_path: Path,
    knowledge_pack: str,
    *,
    source_cwd: Path,
    bindings: dict[str, str] | None = None,
) -> Path:
    """Compile stable vault contracts once during setup."""
    stable = bindings or _stable_context_config(str(vault_path), knowledge_pack)
    snapshot = Path(stable["OBSIDIAN_CONTEXT_SNAPSHOT"])
    script = workflows_dir() / "scripts" / "resolve_wiki_context.py"
    with tempfile.TemporaryDirectory(prefix="graph-wiki-context-input-") as temp_dir:
        supplied = Path(temp_dir) / "vault-input.json"
        supplied.write_text(
            json.dumps({
                "mode": "interactive",
                "vault_path": str(vault_path.resolve()),
                "overrides": stable,
            }),
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                sys.executable,
                str(script),
                "--input", str(supplied),
                "--source-cwd", str(source_cwd.resolve()),
                "--requested-keys", ",".join(COMPILED_CONTEXT_KEYS),
                "--optional-reads",
                "owner AGENTS,writing profile,taxonomy,index,hot,manifest,active knowledge pack,vault metadata,QMD collection metadata",
                "--setup-mode", "false",
                "--knowledge-packs-dir", str(knowledge_packs_dir()),
                "--output-dir", str(snapshot.parent),
                "--compile-snapshot",
            ],
            capture_output=True,
            text=True,
        )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "unknown error"
        raise KnowledgePackContractError(f"could not compile persistent wiki context: {detail}")
    print(f"✅  Compiled Wiki context → {snapshot}")
    return snapshot


def _resolve_setup_knowledge_pack(
    vault_path: str,
    requested_knowledge_pack: str | None,
) -> KnowledgePack:
    """Select setup's Pack, inheriting an initialized vault's binding.

    An initialized vault owns its Knowledge Pack selection. Setup inherits that
    selection unless the user explicitly requests another Pack.
    """
    marker: dict[str, object] | None = None
    if vault_path:
        marker_path = Path(vault_path).expanduser() / KNOWLEDGE_PACK_MARKER
        if marker_path.is_file():
            try:
                loaded = json.loads(marker_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise KnowledgePackContractError(
                    f"active Knowledge Pack marker is invalid: {marker_path}: {exc}"
                ) from exc
            if (
                not isinstance(loaded, dict)
                or loaded.get("version") != 1
                or not isinstance(loaded.get("name"), str)
            ):
                raise KnowledgePackContractError(f"active Knowledge Pack marker is invalid: {marker_path}")
            marker = loaded

    selected_name = requested_knowledge_pack
    if selected_name is None and marker is not None:
        selected_name = str(marker["name"])
    return load_knowledge_pack(selected_name or "default")


def _check_stale() -> None:
    """Warn if the installed version doesn't match when setup last ran, or if skills are missing."""
    if not global_config_path().is_file():
        _, env_config = _nearest_env_config()
        if env_config is not None and _vault_from_config(env_config) is not None:
            # A project `.env` configures the vault without setup's version marker.
            return
        print(
            f"⚠️  graph-wiki {__version__} is installed but setup has never been run.\n"
            f"   Run: graph-wiki setup --vault /path/to/your/vault",
            file=sys.stderr,
        )
        return

    setup_version = _read_config_value("GRAPH_WIKI_VERSION")
    if setup_version and setup_version != __version__:
        print(
            f"⚠️  graph-wiki upgraded {setup_version} → {__version__} but setup hasn't been re-run.\n"
            f"   New skills won't be available until you run: graph-wiki setup",
            file=sys.stderr,
        )
        return

    # Even if the version matches, check command-directory installs that exist.
    for rel in dict.fromkeys(rel for _agent, rel, _label in PROJECT_AGENT_DIRS):
        project_skills_dir = Path.cwd() / rel
        if not project_skills_dir.is_dir():
            continue
        bundled = set(list_skills())
        installed = {p.name for p in project_skills_dir.iterdir() if p.is_dir()}
        missing = bundled - installed
        if missing:
            print(
                f"⚠️  {len(missing)} skill(s) missing from {project_skills_dir} "
                f"(e.g. {', '.join(sorted(missing)[:3])}{', ...' if len(missing) > 3 else ''}).\n"
                f"   Run: graph-wiki setup",
                file=sys.stderr,
            )
            return


def _doctor_add(
    checks: list[dict[str, str]],
    *,
    name: str,
    status: str,
    detail: str,
    hint: str = "",
) -> None:
    checks.append({
        "name": name,
        "status": status,
        "detail": detail,
        "hint": hint,
    })


def _doctor_status(checks: list[dict[str, str]]) -> str:
    statuses = {check["status"] for check in checks}
    if "fail" in statuses:
        return "fail"
    if "warn" in statuses:
        return "warn"
    return "pass"


def create_artifacts_run(
    workflow: str,
    *,
    base_dir: Path | None = None,
) -> dict[str, str | int]:
    """Create one invocation-scoped artifact directory with a unique run ID."""
    normalized = workflow.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", normalized):
        raise ValueError("workflow must use 1-64 lowercase letters, digits, or hyphens")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    parent = None
    if base_dir is not None:
        parent = str(base_dir.expanduser().resolve())
        Path(parent).mkdir(parents=True, exist_ok=True)
    artifacts_dir = Path(
        tempfile.mkdtemp(
            prefix=f"graph-wiki-{normalized}-{timestamp}-",
            dir=parent,
        )
    ).resolve()
    return {
        "schema_version": 1,
        "run_id": artifacts_dir.name,
        "workflow": normalized,
        "artifacts_dir": str(artifacts_dir),
    }


def cmd_artifacts_create(args: argparse.Namespace) -> int:
    try:
        result = create_artifacts_run(args.workflow)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2 if args.pretty else None))
    return 0


def _required_vault_paths(vault: Path) -> list[Path]:
    return [
        vault / "index.md",
        vault / "log.md",
        vault / "hot.md",
        vault / ".manifest.json",
    ]


def _doctor_project_check(project_dir: Path) -> dict[str, str]:
    agents_file = project_dir / "AGENTS.md"
    if not agents_file.exists():
        return {
            "status": "warn",
            "detail": "missing shared bootstrap file: AGENTS.md",
            "hint": f"run: graph-wiki setup --project {project_dir}",
        }
    broken_aliases = [
        alias
        for alias in AGENTS_ALIASES
        if (project_dir / alias).is_symlink() and not (project_dir / alias).exists()
    ]
    if broken_aliases:
        return {
            "status": "warn",
            "detail": f"broken AGENTS aliases: {', '.join(broken_aliases)}",
            "hint": f"run: graph-wiki setup --project {project_dir}",
        }
    selected_files = [
        path
        for _source, destination in BOOTSTRAP_FILES[1:]
        if (path := project_dir / destination).exists()
    ]
    selected_aliases = [
        alias for alias in AGENTS_ALIASES if (project_dir / alias).exists()
    ]
    detail = "selected bootstrap files present"
    if selected_files or selected_aliases:
        detail += f" ({len(selected_files)} rule(s), {len(selected_aliases)} alias(es))"
    return {"status": "pass", "detail": detail, "hint": ""}


def run_doctor(*, vault_override: str | None = None, project_dir: str | None = None) -> dict[str, object]:
    checks: list[dict[str, str]] = []

    try:
        bundled = list_skills()
        _doctor_add(
            checks,
            name="bundled-skills",
            status="pass" if bundled else "fail",
            detail=f"{len(bundled)} bundled skill(s) available",
            hint="" if bundled else "reinstall graph-wiki",
        )
    except FileNotFoundError as exc:
        _doctor_add(checks, name="bundled-skills", status="fail", detail=str(exc), hint="reinstall graph-wiki")
        bundled = []

    boot = bootstrap_dir()
    _doctor_add(
        checks,
        name="bootstrap-assets",
        status="pass" if boot else "fail",
        detail=str(boot) if boot else "bootstrap files not found",
        hint="" if boot else "reinstall graph-wiki",
    )

    config = _read_config()
    config_path = global_config_path()
    config_present = config_path.is_file()
    if vault_override:
        vault = Path(vault_override).expanduser().resolve()
        config_source = "explicit-vault"
    else:
        vault, _, config_source = resolve_vault_binding(None)
    configured = config_present or vault is not None
    _doctor_add(
        checks,
        name="global-config",
        status="pass" if configured else "fail",
        detail=(
            str(config_path)
            if config_present
            else (config_source if configured else "global config not written")
        ),
        hint="" if configured else "run: graph-wiki setup --vault /path/to/your/vault",
    )

    if vault is None:
        _doctor_add(
            checks,
            name="vault-config",
            status="fail",
            detail="OBSIDIAN_VAULT_PATH is not set",
            hint="run: graph-wiki setup --vault /path/to/your/vault",
        )
    else:
        _doctor_add(
            checks,
            name="vault-config",
            status="pass",
            detail=str(vault),
            hint="",
        )

    setup_version = config.get("GRAPH_WIKI_VERSION", "") if config_present else ""
    if setup_version and setup_version != __version__:
        _doctor_add(
            checks,
            name="setup-version",
            status="warn",
            detail=f"setup ran with {setup_version}; installed package is {__version__}",
            hint="run: graph-wiki setup",
        )
    elif config_present:
        _doctor_add(
            checks,
            name="setup-version",
            status="pass",
            detail=f"setup version matches installed package ({__version__})" if setup_version else "setup version not recorded",
            hint="" if setup_version else "re-run setup to record install metadata",
        )

    if vault is not None:
        if vault.is_dir():
            _doctor_add(checks, name="vault-path", status="pass", detail="vault directory exists", hint="")
            missing_core = [str(path.relative_to(vault)) for path in _required_vault_paths(vault) if not path.exists()]
            if missing_core:
                _doctor_add(
                    checks,
                    name="vault-core-files",
                    status="warn",
                    detail=f"missing {len(missing_core)} core file(s): {', '.join(missing_core)}",
                    hint="run the wiki setup skill or create the missing files",
                )
            else:
                _doctor_add(checks, name="vault-core-files", status="pass", detail="core vault files present", hint="")

            manifest_path = vault / ".manifest.json"
            if manifest_path.exists():
                try:
                    data = json.loads(manifest_path.read_text(encoding="utf-8"))
                    sources = data.get("sources", {})
                    _doctor_add(
                        checks,
                        name="manifest-json",
                        status="pass",
                        detail=f"valid JSON with {len(sources)} tracked source(s)",
                        hint="",
                    )
                except (json.JSONDecodeError, OSError) as exc:
                    _doctor_add(
                        checks,
                        name="manifest-json",
                        status="fail",
                        detail=f"invalid manifest: {exc}",
                        hint="repair or regenerate .manifest.json",
                    )
        else:
            _doctor_add(
                checks,
                name="vault-path",
                status="fail",
                detail=f"vault directory not found: {vault}",
                hint="fix OBSIDIAN_VAULT_PATH or re-run setup",
            )

    agent_summaries: list[str] = []
    partial_installs = False
    bundled_set = set(bundled)
    project = Path(project_dir or os.getcwd()).expanduser().resolve()
    for rel in dict.fromkeys(rel for _agent, rel, _label in PROJECT_AGENT_DIRS):
        agent_dir = project / rel
        if not agent_dir.is_dir():
            continue
        installed = {p.name for p in agent_dir.iterdir() if (p.is_dir() or p.is_symlink())}
        count = len(installed & bundled_set)
        agent_summaries.append(f"{rel}: {count}/{len(bundled_set)}")
        partial_installs = partial_installs or count != len(bundled_set)

    if not agent_summaries:
        _doctor_add(
            checks,
            name="agent-installs",
            status="warn",
            detail=f"no agent skill installs found under {project}",
            hint="run: graph-wiki setup",
        )
    elif partial_installs:
        _doctor_add(
            checks,
            name="agent-installs",
            status="warn",
            detail="; ".join(agent_summaries),
            hint="re-run graph-wiki setup to fill missing skills",
        )
    else:
        _doctor_add(
            checks,
            name="agent-installs",
            status="pass",
            detail=f"command-directory installs complete: {'; '.join(agent_summaries)}",
            hint="",
        )

    if project.is_dir():
        project_check = _doctor_project_check(project)
        _doctor_add(
            checks,
            name="project-bootstrap",
            status=project_check["status"],
            detail=project_check["detail"],
            hint=project_check["hint"],
        )
    else:
        _doctor_add(
            checks,
            name="project-bootstrap",
            status="fail",
            detail=f"project directory not found: {project}",
            hint="pass an existing directory",
        )

    return {
        "status": _doctor_status(checks),
        "checks": checks,
    }


def _print_doctor(report: dict[str, object]) -> None:
    icon = {"pass": "✅", "warn": "⚠️ ", "fail": "❌"}
    print(f"graph-wiki doctor: {report['status']}")
    for check in report["checks"]:
        name = check["name"]
        status = check["status"]
        detail = check["detail"]
        hint = check["hint"]
        print(f"{icon.get(status, '•')} {name}: {detail}")
        if hint:
            print(f"   hint: {hint}")


# ── Commands ─────────────────────────────────────────────────────────────────
def _maybe_configure_sync(vault_path: Path, remote_arg: str | None) -> bool:
    """Offer (or apply) GitHub sync setup for the vault.

    Non-interactive (`--remote` passed, or no TTY and no remote given): only
    acts when a remote was explicitly supplied. Interactive: prompts, mirroring
    setup, so pip/uv installs get the same offer shell/curl installs
    always had (see #153).
    """
    from graph_wiki.sync import configure_sync, get_remote

    if get_remote(vault_path):
        return True  # already configured — nothing to do

    remote = remote_arg
    if not remote:
        if not sys.stdin.isatty():
            return False
        print()
        try:
            answer = input("  Set up GitHub sync for your vault? [y/N]: ").strip()
        except EOFError:
            answer = ""
        if answer.lower() != "y":
            return False
        try:
            remote = input("  GitHub repo URL (e.g. https://github.com/you/my-wiki.git): ").strip()
        except EOFError:
            remote = ""
        if not remote:
            return False

    try:
        messages = configure_sync(vault_path, remote)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"⚠️  GitHub sync setup skipped: {exc}", file=sys.stderr)
        return False
    for m in messages:
        print(f"✅  {m}")
    print("✅  Run `graph-wiki sync` any time to commit and push vault changes.")
    return True


@dataclass(frozen=True)
class SetupState:
    """Read-only snapshot of an existing setup, used to decide what to re-run."""

    config_path: Path
    vault: str
    knowledge_pack: str
    setup_version: str
    installed_agents: tuple[str, ...]
    missing_skills: tuple[tuple[str, tuple[str, ...]], ...]

    @property
    def has_config(self) -> bool:
        return self.config_path.is_file()

    @property
    def version_status(self) -> str:
        """One of ``never``, ``legacy``, ``stale``, or ``up_to_date``."""
        if not self.has_config:
            return "never"
        if not self.setup_version:
            return "legacy"
        return "up_to_date" if self.setup_version == __version__ else "stale"

    @property
    def needs_full_rerun(self) -> bool:
        """True when re-running setup is the recommended choice over skills only."""
        return self.version_status in {"never", "legacy", "stale"} or not self.vault


def _detect_installed_agents(project_dir: Path) -> tuple[str, ...]:
    """Agents whose project skill directory already contains bundled skills."""
    bundled = set(list_skills())
    found: set[str] = set()
    for agent, rel, _label in PROJECT_AGENT_DIRS:
        directory = project_dir / rel
        if not directory.is_dir():
            continue
        installed = {
            entry.name
            for entry in directory.iterdir()
            if entry.is_symlink() or entry.is_dir()
        }
        if installed & bundled:
            found.add(agent)
    return tuple(agent for agent in SETUP_AGENT_NAMES if agent in found)


def _missing_project_skills(
    project_dir: Path,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Bundled skills missing from each existing agent skill directory."""
    bundled = set(list_skills())
    gaps: list[tuple[str, tuple[str, ...]]] = []
    for rel in dict.fromkeys(rel for _agent, rel, _label in PROJECT_AGENT_DIRS):
        directory = project_dir / rel
        if not directory.is_dir():
            continue
        installed = {
            entry.name
            for entry in directory.iterdir()
            if entry.is_symlink() or entry.is_dir()
        }
        missing = tuple(sorted(bundled - installed))
        if missing:
            gaps.append((rel, missing))
    return tuple(gaps)


def _detect_setup_state(project_dir: Path) -> SetupState:
    """Inspect an existing setup without writing anything."""
    config_path = global_config_path(start=project_dir)
    values = _read_config_file(config_path)
    return SetupState(
        config_path=config_path,
        vault=values.get("OBSIDIAN_VAULT_PATH", "").strip(),
        knowledge_pack=values.get("OBSIDIAN_KNOWLEDGE_PACK", "").strip(),
        setup_version=values.get("GRAPH_WIKI_VERSION", "").strip(),
        installed_agents=_detect_installed_agents(project_dir),
        missing_skills=_missing_project_skills(project_dir),
    )


def _print_setup_state(state: SetupState) -> None:
    label = {
        "up_to_date": "matches installed package",
        "stale": "version mismatch",
        "legacy": "no GRAPH_WIKI_VERSION recorded (older setup)",
        "never": "not recorded",
    }[state.version_status]
    print("\n Setup already ran (detected an existing config)\n")
    print(f"   Setup version:     {state.setup_version or '(never recorded)'}")
    print(f"   Installed package: {__version__}")
    print(f"   Version check:     {label}")
    print(f"   Config:            {state.config_path}")
    print(f"   Vault:             {state.vault or '(not configured)'}")
    print(f"   Knowledge Pack:    {state.knowledge_pack or '(not recorded)'}")
    if state.installed_agents:
        rels = dict.fromkeys(
            rel
            for agent, rel, _label in PROJECT_AGENT_DIRS
            if agent in set(state.installed_agents)
        )
        print(f"   Agent skills:      {', '.join(rels)}")
    if state.missing_skills:
        gaps = ", ".join(f"{rel} ({len(names)})" for rel, names in state.missing_skills)
        print(f"   Missing skills:    {gaps}")
    else:
        print("   Missing skills:    none")


def _prompt_existing_setup(state: SetupState) -> str:
    """Ask what to do about an existing setup; returns overwrite/skills/cancel."""
    default = "1" if state.needs_full_rerun else "2"
    print("\n   1) Re-run full setup (backs up config; vault content preserved)")
    print("   2) Update skills only (config and vault untouched)")
    print("   3) Cancel")
    while True:
        try:
            answer = input(f"\n  Choose [1/2/3] (default: {default}): ").strip() or default
        except EOFError:
            return "cancel"
        if answer in {"1", "2", "3"}:
            return {"1": "overwrite", "2": "skills", "3": "cancel"}[answer]
        print("  Enter 1, 2, or 3.")


def _run_setup_skills_only(
    project_dir: Path,
    mode: str,
    *,
    raw_agents: list[str] | None,
    fallback_agents: tuple[str, ...] = (),
) -> int:
    """Install or refresh skill files without touching config or a vault."""
    if raw_agents is not None:
        try:
            selected_agents = _parse_setup_agents(raw_agents)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    else:
        selected_agents = fallback_agents or _detect_installed_agents(project_dir)
        if not selected_agents and sys.stdin.isatty():
            try:
                selected_agents = _select_setup_agents(None)
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
    if not selected_agents:
        print(
            "error: no agents selected; pass --agent NAME (repeatable) or --agent all",
            file=sys.stderr,
        )
        return 2
    installed_agents = install_project(project_dir, mode, selected_agents)
    unavailable = set(selected_agents) - installed_agents
    if unavailable:
        print(
            "⚠️  No selected install scope for: " + ", ".join(sorted(unavailable)),
            file=sys.stderr,
        )
    print(
        f"\n✅  Skills installed for: "
        f"{', '.join(sorted(installed_agents)) or 'none'}  (mode: {mode})"
    )
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    if args.list_agents:
        _print_setup_agents()
        return 0
    if args.list_knowledge_packs:
        choices = _setup_knowledge_pack_choices()
        if not choices:
            print("No Knowledge Packs found.")
        else:
            _print_setup_knowledge_packs(choices)
        return 0

    mode = "symlink" if (not _IS_WINDOWS and not args.copy) else "copy"
    project_dir = Path(args.project or os.getcwd()).expanduser().resolve()
    force = bool(getattr(args, "force", False))

    if args.skills_only:
        if args.vault or args.knowledge_pack or args.refresh_knowledge_pack_marker or args.remote:
            print(
                "error: --skills-only cannot be combined with --vault, --knowledge-pack, "
                "--refresh-knowledge-pack-marker, or --remote",
                file=sys.stderr,
            )
            return 2
        return _run_setup_skills_only(project_dir, mode, raw_agents=args.agent)

    # Detect a previous setup before selecting anything: its version decides
    # whether a full re-run is needed, and its values are reused as defaults so
    # a re-run does not demand the original flags again.
    state = _detect_setup_state(project_dir)
    explicit_change = bool(
        args.agent
        or args.vault
        or args.knowledge_pack
        or args.refresh_knowledge_pack_marker
        or args.remote
    )
    if state.has_config and not force and not explicit_change:
        _print_setup_state(state)
        if not sys.stdin.isatty():
            # Never overwrite on a non-interactive re-run without an explicit
            # choice: report the state and the two safe options instead.
            print(
                "\n  No changes made. Choose explicitly:\n"
                "    graph-wiki setup --force                # re-run full setup (config is backed up)\n"
                "    graph-wiki setup --skills-only --agent claude  # update skill files only\n",
                file=sys.stderr,
            )
            return 2
        choice = _prompt_existing_setup(state)
        if choice == "cancel":
            print("  No changes made.")
            return 0
        if choice == "skills":
            return _run_setup_skills_only(
                project_dir,
                mode,
                raw_agents=args.agent,
                fallback_agents=state.installed_agents,
            )
    elif state.has_config:
        _print_setup_state(state)
        print("  Re-running full setup (the existing config will be backed up).")

    if args.agent is None and state.has_config:
        selected_agents = state.installed_agents
    else:
        if args.agent is None and not sys.stdin.isatty():
            print(
                "error: non-interactive setup requires --agent NAME, --agent all, or --agent none",
                file=sys.stderr,
            )
            return 2
        try:
            selected_agents = _select_setup_agents(args.agent)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    try:
        selected_knowledge_pack = _select_setup_knowledge_pack(
            args.knowledge_pack,
            fallback=state.knowledge_pack if state.has_config else "",
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print("\n╔══════════════════════════════════════════════════╗")
    print("║         graph-wiki — Agent Setup              ║")
    print("╚══════════════════════════════════════════════════╝\n")

    vault_path = _select_setup_vault(
        args.vault,
        start=project_dir,
        fallback=state.vault if state.has_config else "",
    )
    try:
        knowledge_pack = _resolve_setup_knowledge_pack(vault_path, selected_knowledge_pack)
    except KnowledgePackContractError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    # Create the project `.env` before resolving any config path: its
    # GRAPH_WIKI_CONFIG_DIR (project-local by template default) decides where
    # the config, Writing Profile, and stable bindings land.
    ensure_project_env(
        project_dir,
        {"OBSIDIAN_VAULT_PATH": vault_path} if vault_path else None,
    )
    write_config(vault_path, knowledge_pack.name, start=project_dir)
    writing_profile = ensure_global_writing_profile(start=project_dir)
    if not vault_path:
        print("    → Vault path not set yet. Re-run with `--vault /path/to/vault`")
        print(f"      or edit OBSIDIAN_VAULT_PATH in {global_config_path(project_dir)}.")
    else:
        vault_dir = Path(vault_path).expanduser()
        try:
            vault_created = scaffold_vault(
                vault_dir,
                knowledge_pack=knowledge_pack,
                refresh_knowledge_pack_marker=args.refresh_knowledge_pack_marker,
            )
        except KnowledgePackContractError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"   Knowledge Pack: {knowledge_pack.name}")
        if vault_created:
            print(f"✅  Vault created at {vault_dir}")
        else:
            print(f"✅  Vault verified at {vault_dir}")

    installed_agents: set[str] = set()
    context_source_cwd = project_dir
    context_bindings = (
        _stable_context_config(vault_path, knowledge_pack.name, start=project_dir)
        if vault_path else {}
    )
    context_bindings = ensure_project_context_bindings(
        project_dir, context_bindings
    )
    if selected_agents:
        installed_agents.update(install_project(project_dir, mode, selected_agents))

    if vault_path:
        try:
            compile_context_snapshot(
                Path(vault_path).expanduser().resolve(),
                knowledge_pack.name,
                source_cwd=context_source_cwd,
                bindings=context_bindings,
            )
        except KnowledgePackContractError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    unavailable = set(selected_agents) - installed_agents
    if unavailable:
        print(
            "⚠️  No selected install scope for: " + ", ".join(sorted(unavailable)),
            file=sys.stderr,
        )
    if not selected_agents:
        print("⚠️  No agents selected; skill installation skipped.")

    sync_configured = False
    if vault_path and Path(vault_path).expanduser().is_dir():
        sync_configured = _maybe_configure_sync(Path(vault_path).expanduser(), args.remote)

    print("\n───────────────────────────────────────────────────")
    print(" Setup complete!\n")
    print(f" Agent skills:     {', '.join(sorted(installed_agents)) or 'none'}  (mode: {mode})")
    if vault_path:
        print(f" Vault:            {vault_path}")
    print(f" Writing profile:  {writing_profile.resolve()}")
    if sync_configured:
        print(" GitHub sync:      graph-wiki sync")
    print("\n Next steps:")
    print("   1. Open a project in your agent")
    print('   2. Say: "set up my wiki"\n')
    print(" In this project:")
    print("   /wiki-update    → sync knowledge into your vault")
    print("   /wiki-query     → ask questions against your wiki")
    print("   /wiki-context-pack → compile bounded context for another agent")
    print("───────────────────────────────────────────────────\n")
    return 0


def cmd_sync_setup(args: argparse.Namespace) -> int:
    from graph_wiki.sync import configure_sync

    vault_str = resolve_vault_path(args.vault)
    if not vault_str:
        print("error: no vault configured — pass --vault or run `graph-wiki setup` first", file=sys.stderr)
        return 1
    vault_path = Path(vault_str).expanduser()
    try:
        messages = configure_sync(vault_path, args.remote)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for m in messages:
        print(f"✅  {m}")
    print("✅  Run `graph-wiki sync` any time to commit and push vault changes.")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    from graph_wiki.sync import run_sync

    vault_str = resolve_vault_path(args.vault)
    if not vault_str:
        print("error: no vault configured — pass --vault or run `graph-wiki setup` first", file=sys.stderr)
        return 1
    code, message = run_sync(Path(vault_str).expanduser())
    print(message)
    return code


def cmd_graph_query(args: argparse.Namespace) -> int:
    from graph_wiki.graphrag import query
    vault, config, _source = resolve_vault_binding(args.vault)
    if vault is None:
        print("error: vault not found", file=sys.stderr)
        return 1
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return 1
    result = query(vault, args.question, top_n=args.top, max_should_read=args.max_read)
    from graph_wiki.ops import record_retrieval

    pages = result.get("should_read") or [
        candidate.get("page", "")
        for candidate in result.get("candidates", [])[: args.max_read]
    ]
    record_retrieval(vault, pages, "graph-query", config=config)
    if args.pretty:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result))
    return 0


def cmd_query_id(args: argparse.Namespace) -> int:
    from graph_wiki.query_log import normalize_question, query_id

    try:
        identifier = query_id(args.question)
        normalized = normalize_question(args.question)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        payload = {"query_id": identifier, "normalized": normalized}
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(identifier)
    return 0


def cmd_query_log_check(args: argparse.Namespace) -> int:
    from graph_wiki.query_log import check_query_log

    vault, _config, _source = resolve_vault_binding(args.vault)
    if vault is None:
        print("error: vault not found", file=sys.stderr)
        return 1
    report = check_query_log(vault, verify_ids=args.verify_ids)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    else:
        print(f"{report['entries']} QUERY line(s) in {report['log']}")
        for item in report["errors"]:
            print(f"error: line {item['line']}: {item['message']}", file=sys.stderr)
        for item in report["warnings"]:
            print(f"warning: line {item['line']}: {item['message']}", file=sys.stderr)
    return 0 if report["ok"] else 1


def cmd_query_prepare(args: argparse.Namespace) -> int:
    from graph_wiki.query_prepare import QueryPrepareError, prepare_query

    artifacts = Path(args.artifacts).expanduser().resolve()
    try:
        brief = prepare_query(
            invocation=args.invocation,
            question=args.question,
            artifacts=artifacts,
            vault_override=args.vault,
            profile_override=args.profile,
            query_shape_override=args.query_shape,
            mode_override=args.mode,
            index_only_override=args.index_only,
            filtered_override=args.filtered,
            blocked_tags_value=args.blocked_tags,
            top=args.top,
            max_read=args.max_read,
        )
    except (QueryPrepareError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(brief, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


def cmd_query_run(args: argparse.Namespace) -> int:
    from graph_wiki.query_run import query_run_command

    return query_run_command(args)


def _query_finish_vault(args: argparse.Namespace) -> Path | None:
    if args.vault:
        return _resolve_command_vault(args.vault)
    artifacts = Path(args.artifacts).expanduser().resolve()
    context_path = artifacts / "wiki-context.json"
    if context_path.is_file():
        try:
            context = json.loads(context_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"error: cannot read {context_path}: {exc}", file=sys.stderr)
            return None
        raw = str(context.get("vault_path") or "").strip()
        if raw:
            vault = Path(raw).expanduser().resolve()
            if vault.is_dir():
                return vault
    print(
        "error: vault not supplied and no usable wiki-context.json in artifacts",
        file=sys.stderr,
    )
    return None


def cmd_query_finish(args: argparse.Namespace) -> int:
    from graph_wiki.query_finish import QueryFinishError, finish_query

    vault = _query_finish_vault(args)
    if vault is None:
        return 1
    artifacts = Path(args.artifacts).expanduser().resolve()
    try:
        result = finish_query(
            vault,
            artifacts,
            check_script=Path(args.check_script) if args.check_script else None,
            pack_id=args.pack_id,
            version=args.version,
        )
    except (QueryFinishError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0 if result.get("ok") else 1


def cmd_page_sections(args: argparse.Namespace) -> int:
    from graph_wiki.page_sections import SectionError, sections_for_pages

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    try:
        result = sections_for_pages(
            vault,
            args.pages,
            terms=args.term or [],
            headings=args.heading or [],
            max_sections=args.max_sections,
        )
    except (SectionError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


def cmd_batch_plan(args: argparse.Namespace) -> int:
    from graph_wiki.batch import plan_batches
    source_dir = Path(args.source_dir).expanduser().resolve()
    vault = Path(args.vault).expanduser().resolve()
    if not source_dir.is_dir():
        print(f"error: source directory not found: {source_dir}", file=sys.stderr)
        return 1
    result = plan_batches(
        source_dir,
        vault,
        max_batch_mb=args.max_mb,
        max_batch_files=args.max_files,
        skip_unchanged=not args.no_cache,
        include_code=args.include_code,
    )
    if args.pretty:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result))
    return 0


def cmd_graph(args: argparse.Namespace) -> int:
    """Delegate to graph.py CLI (networkx-based graph queries)."""
    from graph_wiki.graph import build_graph, load_graph
    from graph_wiki.graph import find_paths, neighbors, centrality, tag_subgraph, communities, stats
    import networkx as nx  # noqa: F811 — validated by graph.py's import guard

    vault = str(Path(args.vault).expanduser().resolve())
    if not Path(vault).is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return 1

    try:
        if args.no_cache:
            G = build_graph(vault)
        else:
            G = load_graph(vault)
    except ImportError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    result: Any = None
    if args.graph_cmd == "paths":
        result = find_paths(G, args.source, args.target, args.max_len, args.relation)
    elif args.graph_cmd == "neighbors":
        result = neighbors(G, args.slug, args.radius)
    elif args.graph_cmd == "centrality":
        result = centrality(G, args.method, args.top, args.tag)
    elif args.graph_cmd == "tag-subgraph":
        sg = tag_subgraph(G, args.tag, args.min_degree)
        result = nx.node_link_data(sg)
        if args.output:
            Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2))
            print(f"Saved subgraph to {args.output}")
            return 0
    elif args.graph_cmd == "communities":
        result = communities(G)
    elif args.graph_cmd == "stats":
        result = stats(G)
    else:
        result = stats(G)

    indent = 2 if args.pretty else None
    print(json.dumps(result, ensure_ascii=False, indent=indent))
    return 0


def cmd_graph_analyse(args: argparse.Namespace) -> int:
    from graph_wiki.graph_analysis import analyse_vault
    vault = Path(args.vault).expanduser().resolve()
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return 1
    result = analyse_vault(vault, top_n=args.top)
    if args.pretty:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result))
    return 0


DEFAULT_CLAUDE_DIR = "~/.claude"
DEFAULT_BRAIN_DIR = "~/.claude/session-brain"


def _brain_dir(args: argparse.Namespace) -> Path:
    return Path(
        args.out or os.environ.get("WIKI_SESSION_BRAIN_DIR") or DEFAULT_BRAIN_DIR
    ).expanduser()


def _skip_list(args: argparse.Namespace) -> list[str]:
    raw = args.skip or os.environ.get("WIKI_SKIP_PROJECTS", "")
    return [s.strip() for s in raw.split(",") if s.strip()]


def cmd_sessions_build(args: argparse.Namespace) -> int:
    from graph_wiki.session_graph import build
    claude_dir = Path(args.claude_dir).expanduser()
    bookmarks = Path(args.bookmarks).expanduser() if args.bookmarks else \
        Path("~/.bookmark-agent/bookmarks.json").expanduser()

    def progress(message: str) -> None:
        if args.verbose:
            print(f"… {message}", file=sys.stderr)

    result = build(
        claude_dir,
        _brain_dir(args),
        k=args.k,
        min_sim=args.min_sim,
        mutual=args.mutual,
        half_life_days=args.half_life,
        full=args.full,
        since=args.since,
        skip=_skip_list(args),
        bookmarks_path=bookmarks,
        write_html=not args.no_html,
        progress=progress,
    )
    if args.json:
        print(json.dumps(result, indent=2) if args.pretty else json.dumps(result))
        return 0

    stats = result["stats"]
    print(f"{stats['sessions']} sessions ({stats['full']} with transcripts, "
          f"{stats['thin']} history-only) · {stats['edges']} links · "
          f"{stats['clusters']} topics · {stats['unclustered']} unclustered")
    print(f"read {stats['read_this_run']} this run, reused {stats['reused']} cached")
    for cluster in result["clusters"][:15]:
        flag = " [dormant]" if cluster["dormant"] else (" [hot]" if cluster["momentum"] >= 2 else "")
        print(f"  {cluster['size']:4}  {cluster['name'] or cluster['label']}{flag}")
    if result["unnamed"]:
        print(f"{result['unnamed']} unnamed topic(s) — run the session-brain skill to name them")
    print(f"-> {result['out_dir']}")
    return 0


def cmd_sessions_query(args: argparse.Namespace) -> int:
    from graph_wiki.session_query import query
    try:
        result = query(
            _brain_dir(args), args.question,
            top_n=args.top, max_load=args.max_load, half_life_days=args.half_life,
            project=args.project, cluster=args.cluster, since=args.since,
            min_score=args.min_score,
        )
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2) if args.pretty else json.dumps(result))
        return 0
    if not result["candidates"]:
        print("no matching sessions")
        return 0
    for c in result["candidates"]:
        loadable = "" if c["loadable"] else "  (no transcript)"
        print(f"{c['score']:.2f}  {c['end_ts'][:10]}  {c['project'][:18]:18}  "
              f"{(c['title'] or '(untitled)')[:52]:52}{loadable}")
        print(f"      {c['why']}")
    if result["should_load"]:
        print(f"\nload: {result['load_command']}")
    return 0


def cmd_sessions_show(args: argparse.Namespace) -> int:
    from graph_wiki.session_query import show
    try:
        result = show(_brain_dir(args), args.session_id, neighbors=args.neighbors)
    except (FileNotFoundError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2) if args.pretty else json.dumps(result))
    return 0


def cmd_sessions_clusters(args: argparse.Namespace) -> int:
    from graph_wiki.session_graph import load_graph
    try:
        _, clusters_doc = load_graph(_brain_dir(args))
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    clusters = clusters_doc.get("clusters", [])
    if args.unnamed:
        clusters = [c for c in clusters if not c.get("name")]
    clusters = clusters[:args.top]
    if args.json:
        payload = {"clusters": clusters}
        print(json.dumps(payload, indent=2) if args.pretty else json.dumps(payload))
        return 0
    for c in clusters:
        flag = " [dormant]" if c.get("dormant") else (" [hot]" if c.get("momentum", 0) >= 2 else "")
        print(f"{c['id']:3}  {c['size']:4}  {c.get('name') or c['label']}{flag}")
        print(f"      terms: {', '.join(t for t, _ in c['top_terms'][:8])}")
    return 0


def cmd_sessions_name(args: argparse.Namespace) -> int:
    from graph_wiki.session_graph import set_cluster_names
    raw = sys.stdin.read() if args.from_file == "-" else \
        Path(args.from_file).expanduser().read_text(encoding="utf-8")
    try:
        updates = json.loads(raw)
    except ValueError as exc:
        print(f"error: invalid JSON: {exc}", file=sys.stderr)
        return 1
    if not isinstance(updates, list):
        print('error: expected a JSON array of {"id": N, "name": "...", "summary": "..."}',
              file=sys.stderr)
        return 1
    try:
        result = set_cluster_names(_brain_dir(args), updates)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


def cmd_cache_check(args: argparse.Namespace) -> int:
    from graph_wiki.cache import check_sources
    vault = Path(args.vault).expanduser().resolve()
    sources = [Path(p).expanduser().resolve() for p in args.sources]
    result = check_sources(vault, sources)
    if args.pretty:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result))
    return 0


def cmd_cache_update(args: argparse.Namespace) -> int:
    from graph_wiki.cache import update_source
    vault = Path(args.vault).expanduser().resolve()
    source = Path(args.source).expanduser().resolve()
    pages = args.pages or []
    h = update_source(vault, source, pages_produced=pages)
    print(json.dumps({"path": str(source), "content_hash": h}))
    return 0


def cmd_cache_hash(args: argparse.Namespace) -> int:
    from graph_wiki.cache import hash_file
    path = Path(args.path).expanduser().resolve()
    if not path.exists():
        print(f"error: {path} does not exist", file=sys.stderr)
        return 1
    print(json.dumps({"path": str(path), "sha256": hash_file(path)}))
    return 0


def cmd_text_chunk_plan(args: argparse.Namespace) -> int:
    from graph_wiki.text_chunker import TextChunkError, plan_text_chunks

    try:
        strategy_options = _load_strategy_options(args)
        plan = plan_text_chunks(
            Path(args.source),
            target_budget=args.target_budget,
            hard_budget=args.hard_budget,
            min_budget=args.min_budget,
            chunk_strategy=args.chunk_strategy,
            strategy_options=strategy_options,
            allow_unsafe_hard_budget=args.allow_unsafe_hard_budget,
        )
    except (OSError, ValueError, TextChunkError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


def cmd_text_chunk_strategies(args: argparse.Namespace) -> int:
    from graph_wiki.text_chunker import available_chunk_strategies

    result = {"strategies": list(available_chunk_strategies())}
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


def cmd_text_chunk_read(args: argparse.Namespace) -> int:
    from graph_wiki.text_chunker import TextChunkError, read_text_chunk, unit_for_range

    try:
        unit = unit_for_range(
            start_byte=args.start_byte,
            end_byte=args.end_byte,
            expected_hash=args.expect_hash,
            allow_unsafe_hard_budget=args.allow_unsafe_hard_budget,
        )
        content = read_text_chunk(Path(args.source), unit)
    except (OSError, TextChunkError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    # Binary stdout avoids both an appended newline and platform newline
    # translation, preserving the exact UTF-8 bytes of the requested range.
    sys.stdout.buffer.write(content.encode("utf-8"))
    return 0


def cmd_text_document_plan(args: argparse.Namespace) -> int:
    from graph_wiki.ingest_documents import plan_ingest_documents
    from graph_wiki.ingest_pipeline import PipelineContractError

    try:
        result = plan_ingest_documents(
            Path(args.source), Path(args.vault),
            target_budget=args.target_budget,
            hard_budget=args.hard_budget,
            min_budget=args.min_budget,
            chunk_strategy=args.chunk_strategy,
            strategy_options=_load_strategy_options(args),
        )
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_text_document_read(args: argparse.Namespace) -> int:
    from graph_wiki.ingest_documents import (
        read_document,
        read_document_outline,
        read_document_section,
    )
    from graph_wiki.ingest_pipeline import PipelineContractError
    from graph_wiki.text_chunker import TextChunkError

    plan = Path(args.plan)
    try:
        if args.outline:
            outline = read_document_outline(plan, args.document_id)
            payload = json.dumps(
                {"document_id": args.document_id, "sections": outline},
                ensure_ascii=False,
                indent=2 if args.pretty else None,
            )
            print(payload)
            return 0
        if args.section:
            content = read_document_section(
                plan, args.document_id, args.section,
                include_subsections=args.subsections,
            )
        else:
            content = read_document(plan, args.document_id)
    except (OSError, ValueError, PipelineContractError, TextChunkError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(content.encode("utf-8"))
    return 0


def cmd_log_append(args: argparse.Namespace) -> int:
    from graph_wiki.event_fields import parse_pairs
    from graph_wiki.log_append import LogError, append_event

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    try:
        fields = parse_pairs(args.field)
        bare = frozenset(args.bare or [])
        unknown = bare - set(fields)
        if unknown:
            raise LogError(f"--bare names fields the event does not set: {sorted(unknown)}")
        result = append_event(
            vault / "log.md",
            args.event,
            fields,
            idempotency_key=args.idempotency_key,
            bare_fields=bare,
        )
    except (OSError, ValueError, LogError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(f"{result['status']}: {result['line']}")
    return 0


def cmd_text_ingest_brief(args: argparse.Namespace) -> int:
    from graph_wiki.ingest_brief import build_brief, render_brief_markdown
    from graph_wiki.ingest_pipeline import PipelineContractError

    try:
        brief = build_brief(
            Path(args.plan), args.document_id,
            candidate_limit=args.candidate_limit,
            vocabulary_limit=args.vocabulary_limit,
        )
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    markdown = render_brief_markdown(brief)
    target = Path(args.markdown).expanduser().resolve() if args.markdown else None
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8")
    if args.output:
        _emit_workflow_json(brief, pretty=args.pretty, output=args.output)
    elif target is None:
        sys.stdout.write(markdown)
    else:
        print(json.dumps({"markdown": str(target)}))
    return 0


def cmd_text_ingest_outline(args: argparse.Namespace) -> int:
    from graph_wiki.ingest_outline import build_outline, render_outline_markdown
    from graph_wiki.ingest_pipeline import PipelineContractError

    try:
        outline = build_outline(
            Path(args.plan), args.document_id,
            candidate_limit=args.candidate_limit,
        )
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    markdown = render_outline_markdown(outline)
    target = Path(args.markdown).expanduser().resolve() if args.markdown else None
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8")
    if args.output:
        _emit_workflow_json(outline, pretty=args.pretty, output=args.output)
    elif target is None:
        sys.stdout.write(markdown)
    else:
        print(json.dumps({"markdown": str(target)}))
    return 0


def cmd_text_document_finalize(args: argparse.Namespace) -> int:
    from graph_wiki.finalize import finalize_documents
    from graph_wiki.ingest_pipeline import PipelineContractError

    try:
        result = finalize_documents(
            Path(args.plan), args.document_id,
            pages_created=args.created_page,
            pages_updated=args.updated_page,
            run_lint=args.lint,
        )
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_text_document_commit(args: argparse.Namespace) -> int:
    from graph_wiki.ingest_documents import commit_document
    from graph_wiki.ingest_pipeline import PipelineContractError

    try:
        result = commit_document(
            Path(args.plan), args.document_id,
            pages_created=args.created_page,
            pages_updated=args.updated_page,
        )
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _emit_workflow_json(value: dict, *, pretty: bool, output: str | None) -> None:
    rendered = json.dumps(value, ensure_ascii=False, indent=2 if pretty else None) + "\n"
    if output is None:
        sys.stdout.write(rendered)
        return
    target = Path(output).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    try:
        temporary.write_text(rendered, encoding="utf-8")
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    print(json.dumps({"output": str(target)}))


def cmd_text_ingest_plan(args: argparse.Namespace) -> int:
    from graph_wiki.ingest_pipeline import (
        PipelineContractError,
        create_or_resume_job,
        summarize_job,
    )

    try:
        strategy_options = _load_strategy_options(args)
        job_dir, job, resumed = create_or_resume_job(
            Path(args.source), Path(args.vault),
            target_budget=args.target_budget,
            hard_budget=args.hard_budget,
            min_budget=args.min_budget,
            chunk_strategy=args.chunk_strategy,
            strategy_options=strategy_options,
            direct_extract_max_bytes=args.direct_extract_max_bytes,
            write_mode=args.write_mode,
        )
        result = summarize_job(job_dir, job)
        result["resumed"] = resumed
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_text_ingest_status(args: argparse.Namespace) -> int:
    from graph_wiki.ingest_pipeline import PipelineContractError, summarize_job

    try:
        result = summarize_job(Path(args.job))
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_text_ingest_extract(args: argparse.Namespace) -> int:
    from graph_wiki.claude_workers import run_claude_extraction_pool
    from graph_wiki.ingest_pipeline import PipelineContractError

    try:
        result = run_claude_extraction_pool(
            Path(args.job),
            max_workers=args.max_workers,
            timeout_seconds=args.worker_timeout_seconds,
            claude_executable=args.claude_executable,
        )
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 1 if result["failed"] else 0


def cmd_text_ingest_report(args: argparse.Namespace) -> int:
    from graph_wiki.ingest_pipeline import (
        PipelineContractError,
        build_completion_report,
        render_completion_report_markdown,
    )

    try:
        result = build_completion_report(Path(args.job))
        markdown_target = Path(args.markdown_output).expanduser().resolve()
        markdown_target.parent.mkdir(parents=True, exist_ok=True)
        markdown_temporary = markdown_target.with_name(
            f".{markdown_target.name}.tmp-{os.getpid()}"
        )
        try:
            markdown_temporary.write_text(
                render_completion_report_markdown(result), encoding="utf-8"
            )
            os.replace(markdown_temporary, markdown_target)
        finally:
            try:
                markdown_temporary.unlink()
            except FileNotFoundError:
                pass
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _load_bound_packet(job_dir: Path, packet_arg: str) -> tuple[dict, dict, dict, dict, str]:
    """Load one Packet and prove that it is the next writable unit for its Job source."""
    from graph_wiki.ingest_pipeline import (
        PipelineContractError,
        load_job,
        resolve_packet_path,
        validate_packet,
    )

    directory = job_dir.expanduser().resolve()
    job = load_job(directory)
    packet_path = resolve_packet_path(directory, packet_arg)
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    if not isinstance(packet, dict):
        raise PipelineContractError("Packet must be a JSON object")
    packet_source = packet.get("source", {})
    packet_unit = packet.get("unit", {})
    source = next(
        (
            item for item in job.get("sources", [])
            if item.get("source_id") == packet_source.get("source_id")
        ),
        None,
    )
    if source is None:
        raise PipelineContractError("Packet source is not present in the Job")
    validate_packet(packet, job_source=source)
    unit_id = packet_unit.get("unit_id")
    units = source.get("units", [])
    target_index = next(
        (index for index, unit in enumerate(units) if unit.get("unit_id") == unit_id),
        None,
    )
    if target_index is None:
        raise PipelineContractError("Packet unit is not present in the Job")
    unit = units[target_index]
    if unit.get("transport", "packet") != "packet":
        raise PipelineContractError("Job unit is not planned for Packet transport")
    expected_path = resolve_packet_path(directory, unit.get("packet_path", ""))
    if packet_path != expected_path:
        raise PipelineContractError("Packet path does not match the planned Job unit")
    write_mode = job.get("write_mode", "direct")
    allowed_previous = {"integrated"} if write_mode == "direct" else {
        "staged", "approved_waiting_order", "integrated",
    }
    if any(previous.get("status") not in allowed_previous for previous in units[:target_index]):
        raise PipelineContractError("Packet is not the next writable unit for its source")
    if unit.get("status") in {"integrated", "staged", "approved_waiting_order"}:
        raise PipelineContractError("Packet unit has already advanced")
    relative_packet = packet_path.relative_to(directory).as_posix()
    return job, packet, source, unit, relative_packet


def cmd_text_ingest_packet_check(args: argparse.Namespace) -> int:
    from graph_wiki.ingest_pipeline import PipelineContractError

    try:
        job, packet, source, unit, relative_packet = _load_bound_packet(
            Path(args.job), args.packet
        )
        result = {
            "status": "valid",
            "job_id": job.get("job_id"),
            "write_mode": job.get("write_mode", "direct"),
            "packet_path": relative_packet,
            "packet_id": packet.get("packet_id"),
            "source_id": source.get("source_id"),
            "unit_id": unit.get("unit_id"),
            "range": {
                key: unit.get(key)
                for key in ("start_line", "end_line", "start_byte", "end_byte")
            },
        }
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, json.JSONDecodeError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_text_ingest_unit_advance(args: argparse.Namespace) -> int:
    from graph_wiki.locks import job_lock
    from graph_wiki.ingest_pipeline import (
        PipelineContractError,
        mark_unit_integrated,
        mark_unit_staged,
        summarize_job,
        write_job,
    )

    try:
        job_dir = Path(args.job).expanduser().resolve()
        with job_lock(job_dir, purpose="advance packet unit"):
            job, _packet, source, unit, relative_packet = _load_bound_packet(
                job_dir, args.packet
            )
            write_mode = job.get("write_mode", "direct")
            if args.mode != write_mode:
                raise PipelineContractError(
                    f"advance mode {args.mode!r} does not match Job write_mode {write_mode!r}"
                )
            if args.mode == "direct":
                if args.artifact:
                    raise PipelineContractError("direct unit advance does not accept staged artifacts")
                mark_unit_integrated(
                    job, str(source.get("source_id")), str(unit.get("unit_id")), relative_packet
                )
            else:
                mark_unit_staged(
                    job, str(source.get("source_id")), str(unit.get("unit_id")), args.artifact
                )
            write_job(job_dir, job)
            result = summarize_job(job_dir, job)
            result["advanced"] = {
                "source_id": source.get("source_id"),
                "unit_id": unit.get("unit_id"),
                "status": unit.get("status"),
                "packet_path": relative_packet,
                "artifacts": list(args.artifact),
            }
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, json.JSONDecodeError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _load_bound_inline_unit(
    job_dir: Path, source_id: str, unit_id: str
) -> tuple[dict, dict, dict]:
    from graph_wiki.ingest_pipeline import bind_inline_unit, load_job

    job = load_job(job_dir)
    source, unit = bind_inline_unit(job, source_id, unit_id)
    return job, source, unit


def cmd_text_ingest_inline_check(args: argparse.Namespace) -> int:
    from graph_wiki.ingest_pipeline import PipelineContractError

    try:
        job_dir = Path(args.job).expanduser().resolve()
        job, source, unit = _load_bound_inline_unit(
            job_dir, args.source_id, args.unit_id
        )
        result = {
            "status": "valid",
            "job_id": job.get("job_id"),
            "write_mode": job.get("write_mode", "direct"),
            "transport": "inline",
            "source_id": source.get("source_id"),
            "source_path": source.get("path"),
            "content_hash": source.get("content_hash"),
            "unit_id": unit.get("unit_id"),
            "range": {
                key: unit.get(key)
                for key in ("start_line", "end_line", "start_byte", "end_byte")
            },
        }
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_text_ingest_inline_advance(args: argparse.Namespace) -> int:
    from graph_wiki.locks import job_lock
    from graph_wiki.ingest_pipeline import (
        PipelineContractError,
        mark_unit_integrated,
        mark_unit_staged,
        summarize_job,
        write_job,
    )

    try:
        job_dir = Path(args.job).expanduser().resolve()
        with job_lock(job_dir, purpose="advance inline unit"):
            job, source, unit = _load_bound_inline_unit(
                job_dir, args.source_id, args.unit_id
            )
            write_mode = job.get("write_mode", "direct")
            if args.mode != write_mode:
                raise PipelineContractError(
                    f"advance mode {args.mode!r} does not match Job write_mode {write_mode!r}"
                )
            if args.mode == "direct":
                if args.artifact:
                    raise PipelineContractError(
                        "direct inline advance does not accept staged artifacts"
                    )
                mark_unit_integrated(
                    job, str(source.get("source_id")), str(unit.get("unit_id"))
                )
            else:
                mark_unit_staged(
                    job, str(source.get("source_id")), str(unit.get("unit_id")), args.artifact
                )
            write_job(job_dir, job)
            result = summarize_job(job_dir, job)
            result["advanced"] = {
                "source_id": source.get("source_id"),
                "unit_id": unit.get("unit_id"),
                "status": unit.get("status"),
                "transport": "inline",
                "artifacts": list(args.artifact),
            }
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_text_ingest_stage_decision(args: argparse.Namespace) -> int:
    from graph_wiki.ingest_pipeline import (
        PipelineContractError,
        load_job,
        record_staging_decision,
        summarize_job,
        write_job,
    )
    from graph_wiki.locks import job_lock

    try:
        job_dir = Path(args.job).expanduser().resolve()
        with job_lock(job_dir, purpose="stage decision"):
            job = load_job(job_dir)
            advanced = record_staging_decision(
                job, args.artifact, accepted=args.accept
            )
            write_job(job_dir, job)
            result = summarize_job(job_dir, job)
            result["decision"] = {
                "artifact": args.artifact,
                "accepted": bool(args.accept),
            }
            result["advanced_units"] = [
                {"source_id": source_id, "unit_id": unit_id}
                for source_id, unit_id in advanced
            ]
        _emit_workflow_json(result, pretty=args.pretty, output=args.output)
    except (OSError, ValueError, PipelineContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_wiki_context_resolve(args: argparse.Namespace) -> int:
    """Run the bundled context resolver from any working directory."""
    try:
        script = workflows_dir() / "scripts" / "resolve_wiki_context.py"
        if not script.is_file():
            raise FileNotFoundError(f"bundled context resolver is missing: {script}")
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    command = [
        sys.executable, str(script),
        "--input", args.input,
        "--source-cwd", args.source_cwd,
        "--requested-keys", args.requested_keys,
        "--optional-reads", args.optional_reads,
        "--setup-mode", args.setup_mode,
        "--output-dir", args.output_dir,
    ]
    if args.knowledge_packs_dir is not None:
        command.extend(["--knowledge-packs-dir", args.knowledge_packs_dir])
    if args.compile_snapshot:
        command.append("--compile-snapshot")
    return subprocess.run(command, check=False).returncode


def cmd_wiki_setup_contract_build(args: argparse.Namespace) -> int:
    """Build the setup contract from bundled workflow resources."""
    try:
        root = workflows_dir()
        script = root / "scripts" / "build_setup_contract.py"
        templates = root / "templates" / "wiki-setup"
        packs = knowledge_packs_dir()
        if not script.is_file():
            raise FileNotFoundError(f"bundled setup contract builder is missing: {script}")
        if not templates.is_dir():
            raise FileNotFoundError(f"bundled setup templates are missing: {templates}")
        if not packs.is_dir():
            raise FileNotFoundError(f"bundled Knowledge Packs are missing: {packs}")
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    command = [
        sys.executable,
        str(script),
        args.phase,
        "--templates-dir",
        str(templates),
        "--knowledge-packs-dir",
        str(packs),
        "--output-dir",
        args.output_dir,
    ]
    return subprocess.run(command, check=False).returncode


def cmd_wiki_knowledge_pack_apply(args: argparse.Namespace) -> int:
    """Apply one bundled Knowledge Pack without depending on the caller's CWD."""
    try:
        root = workflows_dir()
        script = root / "scripts" / "apply_knowledge_pack.py"
        packs = knowledge_packs_dir()
        if not script.is_file():
            raise FileNotFoundError(f"bundled Knowledge Pack copier is missing: {script}")
        if not packs.is_dir():
            raise FileNotFoundError(f"bundled Knowledge Packs are missing: {packs}")
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    command = [
        sys.executable,
        str(script),
        "apply",
        "--knowledge-packs-dir",
        str(packs),
        "--knowledge-pack",
        args.knowledge_pack,
        "--vault",
        args.vault,
        "--output-dir",
        args.output_dir,
    ]
    if args.refresh_knowledge_pack_marker:
        command.append("--refresh-knowledge-pack-marker")
    return subprocess.run(command, check=False).returncode


def cmd_wiki_route_resolve(args: argparse.Namespace) -> int:
    """Run the bundled page-route resolver from any working directory."""
    try:
        script = workflows_dir() / "scripts" / "resolve_wiki_route.py"
        if not script.is_file():
            raise FileNotFoundError(f"bundled page-route resolver is missing: {script}")
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    command = [
        sys.executable, str(script),
        "--routing", args.routing,
        "--page-type", args.page_type,
    ]
    for flag, value in (
        ("--slug", args.slug),
        ("--project", args.project),
        ("--date", args.date),
        ("--output", args.output),
    ):
        if value is not None:
            command.extend([flag, value])
    return subprocess.run(command, check=False).returncode


def cmd_ast_extract(args: argparse.Namespace) -> int:
    from pathlib import Path
    from graph_wiki.ast_extractor import extract
    path = Path(args.path).expanduser().resolve()
    try:
        result = extract(path)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.pretty:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(vault_override=args.vault, project_dir=args.project)
    if args.json:
        if args.pretty:
            print(json.dumps(report, indent=2))
        else:
            print(json.dumps(report))
    else:
        _print_doctor(report)
    statuses = {check["status"] for check in report["checks"]}
    if "fail" in statuses or (args.strict and "warn" in statuses):
        return 1
    return 0


def _print_lint(report: dict[str, object]) -> None:
    print(f"graph-wiki lint: {report['status']}")
    stats = report["stats"]
    print(f"pages: {stats['pages']}  links: {stats['link_count']}")
    for name, count in stats["findings"].items():
        print(f"{name}: {count}")
    metrics = stats.get("metrics", {})
    if metrics:
        print(
            f"tokens: {metrics['total_tokens']}  avg: {metrics['average_tokens']}"
            f"  oversized: {metrics['oversized_pages']}"
        )
        consistency = metrics.get("index_consistency", {})
        if consistency.get("configured"):
            state = (
                "rebuild required"
                if consistency["rebuild_required"]
                else f"stale {consistency['stale']}, missing {consistency['missing_from_cache']}"
            )
            print(f"index: {state}")


def _print_quality(report: dict[str, object]) -> None:
    print(f"graph-wiki quality: {report['status']}")
    print(f"vault: {report['vault']}")
    stats = report["stats"]
    print(
        f"pages: {stats['pages']}  tokens: {stats['total_tokens']}"
        f"  avg: {stats['average_tokens']}  manifest: {stats['manifest_sources']}"
    )
    print("dimensions:")
    for name, dimension in report["dimensions"].items():
        signals = " ".join(
            f"{key}={value}" for key, value in dimension["signals"].items()
        )
        suffix = f"  {signals}" if signals else ""
        print(f"  {name:<13} {dimension['status']:<13}{suffix}")
    notes = [
        (name, note)
        for name, dimension in report["dimensions"].items()
        for note in dimension["notes"]
    ]
    if notes:
        print("notes:")
        for name, note in notes:
            print(f"  - {name}: {note}")
    for name in report["gate"]["failed_dimensions"]:
        print(f"failed dimension: {name}")
    for name in report["gate"]["warned_dimensions"]:
        print(f"warning dimension: {name}")
    delta = report.get("delta")
    if isinstance(delta, dict):
        totals = delta.get("totals", {})
        print(
            f"delta: {delta.get('status')}"
            f"  new={totals.get('new', 0)}"
            f"  resolved={totals.get('resolved', 0)}"
        )


def _print_page_check(report: dict[str, object]) -> None:
    print(f"graph-wiki page-check: {report['status']}")
    print(f"target: {report['target']} ({report['mode']})")
    page = report["page"]
    print(f"page: title={page['title']!r} category={page['category'] or '(missing)'}")
    validation = report["validation"]
    print(
        f"contract: {validation['status']}"
        f"  missing={len(validation['missing'])}"
        f"  warnings={len(validation['warnings'])}"
    )
    for key in (
        "path_problem",
        "target_exists",
        "duplicate_titles",
        "alias_collisions",
        "slug_collisions",
        "similar_pages",
    ):
        value = report["findings"][key]
        if isinstance(value, list):
            if not value:
                continue
            print(f"{key}:")
            for item in value:
                if key == "similar_pages":
                    print(
                        f"  - {item['path']}: {item['title']}"
                        f"  score={item['score']} reason={item['reason']}"
                    )
                elif key == "alias_collisions":
                    print(
                        f"  - {item['path']}: {item['title']}"
                        f"  ({item['kind']}: {item['matched']})"
                    )
                else:
                    print(f"  - {item['path']}: {item['title']}")
        elif value:
            print(f"{key}: {value}")
    print(f"recommendation: {report['recommendation']}")


def _print_delete(report: dict[str, object]) -> None:
    print(f"graph-wiki delete: {report['status']}")
    print(f"vault: {report['vault']}")
    print(f"page: {report['page']}  title: {report['title']}")
    print(f"mode: {report['mode']}")
    archive = report.get("archive")
    if isinstance(archive, dict):
        print(f"archive: {archive['path']}")
        print(f"archive meta: {archive['meta']}")
    redirect = report.get("redirect_to")
    if redirect:
        print(f"redirect: [[{redirect}]]")
    inbound = report.get("inbound_links") or []
    print(f"inbound links: {len(inbound)}")
    for item in inbound[:10]:
        print(f"  - {item['page']} ({item['kind']})")
    index = report.get("index") or {}
    if isinstance(index, dict):
        state = "updated" if index.get("changed") else "unchanged"
        print(f"index: {state}  entry: {index.get('entry') or '(none)'}")
    log = report.get("log") or {}
    if isinstance(log, dict) and log.get("line"):
        print(f"log: {log['line']}")
    if report["status"] == "planned":
        print("no changes written; re-run with --yes to apply")
    error = report.get("error")
    if error:
        print(f"error: {error}", file=sys.stderr)
    for note in report.get("restore_errors") or []:
        print(f"restore warning: {note}", file=sys.stderr)


def _schema_csv(config: dict[str, str], key: str) -> list[str]:
    if key not in config:
        return []
    values = [item.strip() for item in config[key].split(",")]
    if any(not item for item in values):
        raise ValueError(f"invalid {key} value: entries must not be empty")
    return values


def _schema_cli_values(values: list[str] | None, flag: str) -> list[str]:
    normalised = [item.strip() for item in values or []]
    if any(not item for item in normalised):
        raise ValueError(f"invalid {flag} value: must not be empty")
    return normalised


def _schema_source_value(
    args: argparse.Namespace,
    config: dict[str, str],
) -> str | None:
    configured_value: str | None = None
    if "OBSIDIAN_SCHEMA_SOURCE" in config:
        configured_value = config["OBSIDIAN_SCHEMA_SOURCE"].strip()
        if not configured_value:
            raise ValueError("invalid OBSIDIAN_SCHEMA_SOURCE value: must not be empty")

    cli_value = getattr(args, "schema_source", None)
    if cli_value is not None:
        value = cli_value.strip()
        if not value:
            raise ValueError("invalid --schema-source value: must not be empty")
        return value
    return configured_value


def _read_config_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


def _resolve_schema_command_context(
    vault_arg: str | None,
) -> tuple[Path, dict[str, str], str] | None:
    if vault_arg and vault_arg.startswith("@"):
        name = vault_arg[1:]
        if not name or re.fullmatch(r"[A-Za-z0-9_-]+", name) is None:
            print("error: named vault must use @ followed by letters, digits, _ or -", file=sys.stderr)
            return None
    vault, config, config_source = resolve_vault_binding(vault_arg)
    if vault is None:
        print("error: vault not configured; pass a path, @name, or run graph-wiki setup", file=sys.stderr)
        return None
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return None
    return vault, config, config_source


def _schema_options(
    args: argparse.Namespace,
    config: dict[str, str],
    config_source: str,
    *,
    default_required_trust_fields: tuple[str, ...] | None = None,
) -> SchemaOptions:
    from graph_wiki.lint import (
        ALLOWED_RELATIONSHIP_TYPES,
        TRUST_REQUIRED_FRONTMATTER,
    )
    from graph_wiki.trust import (
        ALLOWED_LIFECYCLES,
        TRUST_REQUIRED_FIELD_ALLOWLIST,
    )

    cli_lifecycles = _schema_cli_values(
        getattr(args, "allow_lifecycle", None), "--allow-lifecycle"
    )
    cli_relationships = _schema_cli_values(
        getattr(args, "allow_relationship_type", None), "--allow-relationship-type"
    )
    raw_cli_required = getattr(args, "required_trust_field", None)
    cli_required = (
        _schema_cli_values(raw_cli_required, "--required-trust-field")
        if raw_cli_required is not None
        else None
    )
    configured_lifecycles = _schema_csv(config, "OBSIDIAN_ALLOWED_LIFECYCLES")
    configured_relationships = _schema_csv(config, "OBSIDIAN_ALLOWED_RELATIONSHIP_TYPES")
    configured_required = _schema_csv(config, "OBSIDIAN_REQUIRED_TRUST_FIELDS")
    unknown_required = sorted(
        set(configured_required).union(cli_required or ()) - TRUST_REQUIRED_FIELD_ALLOWLIST
    )
    if unknown_required:
        allowed = ", ".join(sorted(TRUST_REQUIRED_FIELD_ALLOWLIST))
        unknown = ", ".join(unknown_required)
        raise ValueError(
            "invalid OBSIDIAN_REQUIRED_TRUST_FIELDS value(s): "
            f"{unknown}; allowed values: {allowed}"
        )
    required = tuple(
        cli_required
        if cli_required is not None
        else configured_required
        or list(default_required_trust_fields or TRUST_REQUIRED_FRONTMATTER)
    )
    cli_overrides = bool(
        cli_lifecycles
        or cli_relationships
        or cli_required is not None
    )
    configured_overrides = bool(
        configured_lifecycles
        or configured_relationships
        or configured_required
    )
    source = _schema_source_value(args, config)
    if not source:
        if cli_overrides and configured_overrides:
            source = f"cli+config:{config_source}"
        elif cli_overrides:
            source = f"cli:{config_source}"
        elif configured_overrides:
            source = f"config:{config_source}"
        else:
            source = "framework-defaults"
    return {
        "allowed_lifecycles": ALLOWED_LIFECYCLES.union(configured_lifecycles, cli_lifecycles),
        "allowed_relationship_types": ALLOWED_RELATIONSHIP_TYPES.union(
            configured_relationships, cli_relationships
        ),
        "required_trust_fields": required,
        "schema_source": source,
    }


def cmd_lint(args: argparse.Namespace) -> int:
    from graph_wiki.lint import lint_vault

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, config, config_source = context

    strict_trust = args.strict_trust or config.get("OBSIDIAN_TRUST_STRICT", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    try:
        schema = _schema_options(args, config, config_source)
        report = lint_vault(
            vault,
            require_trust_ledger=True,
            strict_trust=strict_trust,
            **schema,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        if args.pretty:
            print(json.dumps(report, indent=2))
        else:
            print(json.dumps(report))
    else:
        _print_lint(report)
    if report["status"] == "fail" or (args.strict and report["status"] == "warn"):
        return 1
    return 0


def cmd_quality(args: argparse.Namespace) -> int:
    from graph_wiki.quality import assess_quality

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, config, config_source = context

    strict_trust = args.strict_trust or config.get("OBSIDIAN_TRUST_STRICT", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    try:
        schema = _schema_options(args, config, config_source)
        report = assess_quality(
            vault,
            strict_trust=strict_trust,
            require_trust_ledger=args.require_trust_ledger,
            **schema,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.baseline:
        from graph_wiki.quality_delta import compare_quality, load_quality_report

        baseline_path = Path(args.baseline)
        before = load_quality_report(baseline_path)
        if before is None and baseline_path.exists():
            print(
                f"warning: baseline is not a readable quality report: {baseline_path}",
                file=sys.stderr,
            )
        report["delta"] = compare_quality(before, report)
    if args.save:
        from graph_wiki.quality_delta import save_quality_report

        vault_root = vault.resolve()
        destination = Path(args.save).expanduser().resolve()
        if destination == vault_root or vault_root in destination.parents:
            print(
                "error: quality snapshots must be stored outside the vault",
                file=sys.stderr,
            )
            return 1
        try:
            save_quality_report(destination, report)
        except OSError as exc:
            print(f"error: cannot save quality snapshot: {exc}", file=sys.stderr)
            return 1
    if args.json:
        if args.pretty:
            print(json.dumps(report, indent=2))
        else:
            print(json.dumps(report))
    else:
        _print_quality(report)
    if report["status"] == "fail" or (args.strict and report["status"] == "warn"):
        return 1
    return 0


def cmd_page_check(args: argparse.Namespace) -> int:
    from graph_wiki.page_check import check_page

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    if args.from_stdin:
        content = sys.stdin.read()
    else:
        try:
            content = Path(args.content).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"error: cannot read page content: {exc}", file=sys.stderr)
            return 1
    report = check_page(
        vault,
        target=args.path,
        content=content,
        mode=args.mode,
    )
    if args.json:
        if args.pretty:
            print(json.dumps(report, indent=2))
        else:
            print(json.dumps(report))
    else:
        _print_page_check(report)
    if report["status"] == "fail" or (args.strict and report["status"] == "warn"):
        return 1
    return 0


def cmd_page_hash(args: argparse.Namespace) -> int:
    from graph_wiki.page_write import page_hash

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    try:
        value = page_hash(vault, args.path)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"vault": str(vault), "target": args.path, "hash": value}))
    else:
        print(value)
    return 0


def cmd_file_hash(args: argparse.Namespace) -> int:
    from graph_wiki.page_write import file_hash

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    try:
        value = file_hash(vault, args.path)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"vault": str(vault), "target": args.path, "hash": value}))
    else:
        print(value)
    return 0


def cmd_special_write(args: argparse.Namespace) -> int:
    from graph_wiki.page_write import PageConflict, PageWriteError
    from graph_wiki.special_write import write_special

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    try:
        content = Path(args.content).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"error: cannot read file content: {exc}", file=sys.stderr)
        return 1
    try:
        report = write_special(
            vault,
            args.path,
            content,
            expect_hash=args.expect_hash,
        )
    except PageConflict as exc:
        payload = {
            "status": "conflict",
            "target": exc.relative,
            "expected_hash": exc.expected,
            "actual_hash": exc.actual,
            "error": str(exc),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 3
    except PageWriteError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_page_write(args: argparse.Namespace) -> int:
    from graph_wiki.page_write import PageConflict, PageWriteError, write_page

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    try:
        content = Path(args.content).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"error: cannot read page content: {exc}", file=sys.stderr)
        return 1
    try:
        report = write_page(
            vault,
            args.path,
            content,
            expect_hash=args.expect_hash,
            mode=args.mode,
            check_contract=not args.maintenance,
        )
    except PageConflict as exc:
        payload = {
            "status": "conflict",
            "target": exc.relative,
            "expected_hash": exc.expected,
            "actual_hash": exc.actual,
            "error": str(exc),
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 3
    except PageWriteError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


def cmd_delete(args: argparse.Namespace) -> int:
    from graph_wiki.page_delete import DeleteError, delete_page

    vault, config, _ = resolve_vault_binding(args.vault)
    if vault is None:
        print(
            "error: vault not configured; pass a path or run graph-wiki setup",
            file=sys.stderr,
        )
        return 1
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return 1
    link_format = (config.get("OBSIDIAN_LINK_FORMAT") or "").strip()
    try:
        report = delete_page(
            vault,
            args.page,
            hard=args.hard,
            redirect_to=args.redirect_to,
            reason=args.reason,
            apply=args.yes,
            link_format=link_format,
        )
    except DeleteError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2 if args.pretty else None))
    else:
        _print_delete(report)
    return 0 if report["status"] in ("ok", "planned") else 1


def _resolve_command_vault(vault_arg: str | None) -> Path | None:
    vault, _, _ = resolve_vault_binding(vault_arg)
    if vault is None:
        print("error: vault not configured; pass a path or run graph-wiki setup", file=sys.stderr)
        return None
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return None
    return vault


def _resolve_context_pack_vault(vault_arg: str | None) -> Path | None:
    return _resolve_command_vault(vault_arg)


def cmd_trust_record(args: argparse.Namespace) -> int:
    from graph_wiki.trust import (
        TRUST_LEDGER_RELATIVE_PATH,
        build_trust_ledger,
        check_trust_ledger,
        update_trust_ledger,
        write_trust_ledger,
    )

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, config, config_source = context
    try:
        schema = _schema_options(
            args,
            config,
            config_source,
            default_required_trust_fields=("base_confidence", "lifecycle", "updated"),
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    path = vault / TRUST_LEDGER_RELATIVE_PATH
    try:
        if args.all:
            removed_not_applicable: list[str] = []
            if path.is_file():
                previous = check_trust_ledger(
                    vault,
                    path,
                    allowed_lifecycles=schema["allowed_lifecycles"],
                    required_trust_keys=schema["required_trust_fields"],
                    schema_source=schema["schema_source"],
                )
                removed_not_applicable = sorted(
                    item["page"]
                    for item in previous["stale"]
                    if item.get("reason")
                    == "confidence_not_applicable_but_ledger_entry_exists"
                )
            ledger = build_trust_ledger(
                vault,
                reviewed_at=args.reviewed_at,
                allowed_lifecycles=schema["allowed_lifecycles"],
                required_trust_keys=schema["required_trust_fields"],
            )
            ledger["removed_not_applicable"] = removed_not_applicable
            recorded_pages = len(ledger["pages"])
        else:
            ledger = update_trust_ledger(
                vault,
                path,
                reviewed_at=args.reviewed_at,
                page_paths=args.page,
                allowed_lifecycles=schema["allowed_lifecycles"],
                required_trust_keys=schema["required_trust_fields"],
            )
            requested = {
                Path(raw).as_posix().removeprefix("./") for raw in args.page
            }
            recorded_pages = len(requested.intersection(ledger["pages"]))
        write_trust_ledger(path, ledger, vault=vault)
    except (RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    result = {
        "status": "recorded",
        "ledger_path": str(path),
        "recorded_pages": recorded_pages,
        "not_applicable_pages": list(ledger.get("not_applicable", [])),
        "removed_not_applicable": list(ledger.get("removed_not_applicable", [])),
        "reviewed_at": args.reviewed_at,
        "method": ledger["method"],
        "schema": {
            "source": schema["schema_source"],
            "allowed_lifecycles": sorted(schema["allowed_lifecycles"]),
            "required_trust_fields": list(schema["required_trust_fields"]),
        },
    }
    if args.json:
        print(json.dumps(result, indent=2 if args.pretty else None))
    else:
        print(f"recorded {result['recorded_pages']} reviewed page(s) in {path}")
        print(
            "not applicable (excluded from trust review): "
            f"{len(result['not_applicable_pages'])} page(s)"
        )
        for page in result["not_applicable_pages"]:
            print(f"  - {page}")
        print(
            "obsolete ledger entries removed: "
            f"{len(result['removed_not_applicable'])} page(s)"
        )
        for page in result["removed_not_applicable"]:
            print(f"  - {page}")
        if result["removed_not_applicable"]:
            removed = ", ".join(result["removed_not_applicable"])
            print(
                "warning: removed obsolete trust ledger entries because "
                f"base_confidence is not applicable: {removed}",
                file=sys.stderr,
            )
    return 0


def cmd_trust_check(args: argparse.Namespace) -> int:
    from graph_wiki.trust import check_trust_ledger

    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, config, config_source = context
    try:
        schema = _schema_options(
            args,
            config,
            config_source,
            default_required_trust_fields=("base_confidence", "lifecycle", "updated"),
        )
        report = check_trust_ledger(
            vault,
            allowed_lifecycles=schema["allowed_lifecycles"],
            required_trust_keys=schema["required_trust_fields"],
            schema_source=schema["schema_source"],
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2 if args.pretty else None))
    else:
        print(f"graph-wiki trust-check: {report['status']}")
        for name, count in report["counts"].items():
            print(f"{name}: {count}")
    if report["status"] == "fail" or (args.strict and report["status"] == "warn"):
        return 1
    return 0


def _print_query(result: dict[str, object]) -> None:
    print(f"answer_type: {result['answer_type']}")
    candidates = result.get("candidates", [])
    if candidates:
        print("candidates:")
        for item in candidates:
            print(f"- {item['title']} ({item['page']}) score={item['score']}")
    path = result.get("path") or []
    if path:
        print("path:")
        print(" -> ".join(path))
    path_edges = result.get("path_edges") or []
    if path_edges:
        print("path_edges:")
        for edge in path_edges:
            reverse = " (reverse)" if edge.get("direction") == "reverse" else ""
            print(
                f"- {edge['source']} -[{edge['relation']}{reverse}]-> {edge['target']}"
            )
    should_read = result.get("should_read") or []
    if should_read:
        print("should_read:")
        for page in should_read:
            print(f"- {page}")


def cmd_query(args: argparse.Namespace) -> int:
    from graph_wiki.graphrag import query

    vault, config, _source = resolve_vault_binding(args.vault)
    mode = (
        getattr(args, "mode", None)
        or config.get("WIKI_RETRIEVAL_MODE")
        or "live"
    ).strip().lower()
    if getattr(args, "channel", None) is None:
        args.channel = config.get("WIKI_PACK_CHANNEL") or "release"
    if mode == "pinned":
        return _query_pinned(args, vault=vault, config=config)
    if mode != "live":
        print(
            f"error: invalid WIKI_RETRIEVAL_MODE {mode!r}; expected live or pinned",
            file=sys.stderr,
        )
        return 1
    if vault is None:
        print("error: vault not configured; pass a path or run graph-wiki setup", file=sys.stderr)
        return 1
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return 1

    result = query(vault, args.question, top_n=args.top, max_should_read=args.max_read)
    from graph_wiki.ops import record_retrieval

    pages = result.get("should_read") or [
        candidate.get("page", "")
        for candidate in result.get("candidates", [])[: args.max_read]
    ]
    record_retrieval(vault, pages, "query", config=config)
    if args.json:
        if args.pretty:
            print(json.dumps(result, indent=2))
        else:
            print(json.dumps(result))
    else:
        _print_query(result)
    return 0


def _query_pinned(
    args: argparse.Namespace,
    *,
    vault: Path | None = None,
    config: dict[str, str] | None = None,
) -> int:
    from graph_wiki import pack as pack_mod
    from graph_wiki import pack_index

    try:
        pack_dir = _resolve_pack_arg(args)
        result = pack_index.search_index(
            pack_dir,
            args.question,
            engine=getattr(args, "engine", None),
            topk=args.top,
        )
        manifest = pack_mod.load_manifest(pack_dir)
    except (pack_mod.PackError, pack_index.PackIndexError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    candidates = [
        {
            "page": item.get("path", ""),
            "path": item.get("path", ""),
            "title": item.get("title", ""),
            "score": item.get("score", 0.0),
            "heading": item.get("heading", ""),
            "line_start": item.get("line_start", 0),
            "lifecycle": item.get("lifecycle", ""),
            "stale": bool(item.get("stale")),
            "text": item.get("text", ""),
        }
        for item in result["results"]
    ]
    payload = {
        "mode": "pinned",
        "pack_id": manifest["pack_id"],
        "version": manifest["version"],
        "channel": getattr(args, "channel", None) or pack_mod.DEFAULT_CHANNEL,
        "pack_dir": str(pack_dir),
        "engine": result["engine"],
        "index_id": result["index_id"],
        "query": args.question,
        "candidates": candidates,
        "should_read": [candidate["path"] for candidate in candidates[: args.max_read]],
        "results": result["results"],
        "count": result["count"],
    }
    if vault is not None:
        from graph_wiki.ops import record_retrieval

        record_retrieval(vault, payload["should_read"], "query-pinned", config=config)
    if args.json:
        if args.pretty:
            print(json.dumps(payload, indent=2))
        else:
            print(json.dumps(payload))
        return 0
    print(f"mode: pinned")
    print(f"pack: v{payload['version']} {payload['pack_id']}")
    print(f"channel: {payload['channel']}  engine: {payload['engine']}")
    for candidate in candidates:
        stale = " stale" if candidate["stale"] else ""
        heading = f" > {candidate['heading']}" if candidate["heading"] else ""
        print(
            f"- {candidate['title'] or candidate['path']} ({candidate['path']}{heading}) "
            f"score={candidate['score']:.4f}{stale}"
        )
    if payload["should_read"]:
        print("should_read:")
        for page in payload["should_read"]:
            print(f"- {page}")
    return 0


def cmd_context_pack(args: argparse.Namespace) -> int:
    from graph_wiki.context_pack import ContextError, build_context_pack, render_markdown

    vault, config, _source = resolve_vault_binding(args.vault)
    if vault is None:
        print("error: vault not configured; pass a path or run graph-wiki setup", file=sys.stderr)
        return 1
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return 1
    try:
        pack = build_context_pack(
            vault,
            args.topic or "",
            budget=args.budget,
            recent=args.recent,
            public_only=args.public_only,
            metadata_only=args.metadata_only,
        )
    except ContextError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    from graph_wiki.ops import record_retrieval

    record_retrieval(
        vault,
        [entry.get("path", "") for entry in pack.get("pages", [])],
        "context-pack",
        config=config,
    )
    if args.json:
        print(json.dumps(pack, indent=2 if args.pretty else None))
    else:
        print(render_markdown(pack), end="")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    """Serve the read-only graph viewer on a local HTTP port."""
    vault, config, _source = resolve_vault_binding(args.vault)
    if vault is None:
        print("error: vault not configured; pass a path or run graph-wiki setup", file=sys.stderr)
        return 1
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        return 1
    if not 0 <= args.port <= 65535:
        print("error: --port must be between 0 and 65535", file=sys.stderr)
        return 1
    if args.host not in ("127.0.0.1", "localhost", "::1", "[::1]"):
        print(
            f"warning: binding to {args.host} exposes the vault to your network; "
            "the viewer has no authentication",
            file=sys.stderr,
        )
    from graph_wiki.ops import ops_enabled
    from graph_wiki.server import run_server

    recording = bool(getattr(args, "ops", False)) or ops_enabled(config)
    if getattr(args, "no_ops", False):
        recording = False

    api_service = None
    api_enabled = bool(getattr(args, "api", False)) or bool(
        getattr(args, "api_write", False)
    )
    if api_enabled:
        from graph_wiki.api import build_api_service

        try:
            api_service = build_api_service(
                vault,
                config,
                write_enabled=bool(getattr(args, "api_write", False)),
                token=getattr(args, "api_token", None),
                host=args.host,
            )
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if api_service.token_path is not None:
            print(f"api token: {api_service.token_path}", file=sys.stderr)

    try:
        return run_server(
            vault,
            host=args.host,
            port=args.port,
            open_browser=args.open,
            verbose=args.verbose,
            ops_enabled=recording,
            ops_dir=getattr(args, "ops_dir", None),
            api=api_service,
        )
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _ops_vault_context(args: argparse.Namespace):
    context = _resolve_schema_command_context(getattr(args, "vault", None))
    if context is None:
        return None
    return context


def _print_ops_error(exc: Exception) -> int:
    print(f"error: {exc}", file=sys.stderr)
    return 1


def cmd_ops(args: argparse.Namespace) -> int:
    handlers = {
        "scan": _cmd_ops_scan,
        "report": _cmd_ops_report,
        "record": _cmd_ops_record,
        "ingest": _cmd_ops_ingest,
        "events": _cmd_ops_events,
        "install-obsidian": _cmd_ops_install_obsidian,
    }
    handler = handlers.get(getattr(args, "ops_cmd", None))
    if handler is None:
        print(
            "usage: graph-wiki ops {scan,report,record,ingest,events,install-obsidian}",
            file=sys.stderr,
        )
        return 2
    return handler(args)


def _cmd_ops_scan(args: argparse.Namespace) -> int:
    from graph_wiki.ops import OpsError, scan

    context = _ops_vault_context(args)
    if context is None:
        return 1
    vault, _config, _source = context
    try:
        summary = scan(vault, ops_dir=args.ops_dir)
    except (OpsError, OSError) as exc:
        return _print_ops_error(exc)
    if args.json:
        print(json.dumps(summary, indent=2 if args.pretty else None))
        return 0
    label = "baseline" if summary["baseline"] else "incremental"
    print(f"ops scan: {label} · pages={summary['pages']} created={summary['created']} "
          f"updated={summary['updated']} metadata_only={summary['metadata_only']} "
          f"renamed={summary['renamed']} deleted={summary['deleted']} "
          f"unchanged={summary['unchanged']} events={summary['history_events']}")
    print(f"state: {summary['ops_dir']}")
    return 0


def _cmd_ops_report(args: argparse.Namespace) -> int:
    from graph_wiki.ops import (
        OpsError,
        build_report,
        compare_reports,
        due_aging_days,
        load_report,
        render_markdown,
        save_report,
        scan,
    )

    context = _ops_vault_context(args)
    if context is None:
        return 1
    vault, config, _source = context
    if not args.no_scan:
        try:
            scan(vault, ops_dir=args.ops_dir)
        except (OpsError, OSError) as exc:
            print(f"warning: could not refresh operations inventory: {exc}", file=sys.stderr)
    aging_days = args.aging_days if args.aging_days is not None else due_aging_days(config)
    try:
        report = build_report(
            vault,
            days=args.days,
            top=args.top,
            aging_days=aging_days,
            dedupe_minutes=args.dedupe_minutes,
            ops_dir=args.ops_dir,
        )
    except (OpsError, OSError) as exc:
        return _print_ops_error(exc)
    if args.baseline:
        before = load_report(args.baseline)
        report["delta"] = compare_reports(before, report)
    if args.save:
        try:
            save_report(args.save, report, vault=vault)
        except (OpsError, OSError) as exc:
            return _print_ops_error(exc)
    rendered = render_markdown(report)
    if args.out:
        destination = Path(args.out).expanduser().resolve()
        resolved_vault = vault.resolve()
        if destination == resolved_vault or resolved_vault in destination.parents:
            print("error: operations reports must be stored outside the vault", file=sys.stderr)
            return 1
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(rendered, encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2 if args.pretty else None, ensure_ascii=False))
    else:
        print(rendered, end="")
    return 0


def _cmd_ops_record(args: argparse.Namespace) -> int:
    from graph_wiki.ops import OpsError, record_event

    context = _ops_vault_context(args)
    if context is None:
        return 1
    vault, _config, _source = context
    try:
        result = record_event(
            vault,
            event=args.event,
            page=args.page,
            source=args.source,
            client=args.client or "",
            ts=args.at,
            ops_dir=args.ops_dir,
        )
    except (OpsError, OSError) as exc:
        return _print_ops_error(exc)
    if args.json:
        print(json.dumps(result, indent=2 if args.pretty else None))
    else:
        print(f"recorded {args.event} for {args.page} ({args.source})")
    return 0


def _cmd_ops_ingest(args: argparse.Namespace) -> int:
    from graph_wiki.ops import OpsError, record_events

    context = _ops_vault_context(args)
    if context is None:
        return 1
    vault, _config, _source = context
    try:
        if args.file == "-":
            raw = sys.stdin.read()
        else:
            raw = Path(args.file).expanduser().read_text(encoding="utf-8")
    except OSError as exc:
        return _print_ops_error(exc)
    events: list[dict] = []
    parse_errors = []
    for number, line in enumerate(raw.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError as exc:
            parse_errors.append({"line": number, "error": f"invalid JSON: {exc}"})
            continue
        if not isinstance(item, dict):
            parse_errors.append({"line": number, "error": "event must be an object"})
            continue
        events.append(item)
    try:
        result = record_events(vault, events, ops_dir=args.ops_dir)
    except (OpsError, OSError) as exc:
        return _print_ops_error(exc)
    result["parse_errors"] = parse_errors
    if args.json:
        print(json.dumps(result, indent=2 if args.pretty else None))
    else:
        print(f"ingested={result['accepted']} rejected={result['rejected']} parse_errors={len(parse_errors)}")
        for error in result["errors"]:
            print(f"  rejected: {error}")
        for error in parse_errors:
            print(f"  line {error['line']}: {error['error']}")
    if args.strict and (result["rejected"] or parse_errors):
        return 1
    return 0


def _cmd_ops_events(args: argparse.Namespace) -> int:
    from graph_wiki.ops import OpsError, list_events

    context = _ops_vault_context(args)
    if context is None:
        return 1
    vault, _config, _source = context
    try:
        events = list_events(vault, days=args.days, limit=args.limit, ops_dir=args.ops_dir)
    except (OpsError, OSError) as exc:
        return _print_ops_error(exc)
    if args.json:
        print(json.dumps(events, indent=2 if args.pretty else None, ensure_ascii=False))
        return 0
    if not events:
        print("no events")
        return 0
    for event in events:
        print(
            f"{event.get('ts')}  {event.get('event'):9}  {event.get('source'):12}  "
            f"{event.get('page')}"
        )
    return 0


def _cmd_ops_install_obsidian(args: argparse.Namespace) -> int:
    from graph_wiki.ops import OpsError, install_obsidian_plugin

    context = _ops_vault_context(args)
    if context is None:
        return 1
    vault, _config, _source = context
    try:
        result = install_obsidian_plugin(
            vault,
            port=args.port,
            ops_dir=args.ops_dir,
            force=args.force,
        )
    except (OpsError, OSError) as exc:
        return _print_ops_error(exc)
    if args.json:
        print(json.dumps(result, indent=2 if args.pretty else None))
        return 0
    print(f"plugin: {result['plugin_dir']}")
    print(f"settings: {result['settings']}")
    print("next: run `graph-wiki serve --ops --port %d`, then enable the plugin in Obsidian" % result["port"])
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    for name in list_skills():
        print(name)
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    bundled = list_skills()
    print(f"graph-wiki {__version__}")
    print(f"skills:    {skills_dir()}")
    boot = bootstrap_dir()
    print(f"bootstrap: {boot if boot else '(not found)'}")
    config_path = global_config_path()
    print(
        f"config:    {config_path}"
        f"{'' if config_path.exists() else ' (not written yet)'}"
    )
    if config_path.exists():
        vp = _read_config_value("OBSIDIAN_VAULT_PATH")
        setup_ver = _read_config_value("GRAPH_WIKI_VERSION")
        print(f"vault:     {vp or '(unset)'}")
        print(f"setup ran: {setup_ver or '(never)'}")
        if vp:
            from graph_wiki.sync import get_remote
            remote = get_remote(Path(vp).expanduser())
            print(f"sync:      {remote if remote else '(not configured — run: graph-wiki sync-setup <url>)'}")
    print(f"bundled skills: {len(bundled)}")
    print()
    print(f"Command-directory skill status ({Path.cwd().resolve()}):")
    bundled_set = set(bundled)
    found_install = False
    for rel in dict.fromkeys(rel for _agent, rel, _label in PROJECT_AGENT_DIRS):
        agent_dir = Path.cwd() / rel
        if not agent_dir.is_dir():
            continue
        found_install = True
        installed = {p.name for p in agent_dir.iterdir() if p.is_dir()}
        wiki_installed = installed & bundled_set
        missing = bundled_set - installed
        status = "✅" if not missing else "⚠️ "
        print(f"  {status} {rel}: {len(wiki_installed)}/{len(bundled_set)}", end="")
        if missing:
            print("  (run: graph-wiki setup)", end="")
        print()
    if not found_install:
        print("  not installed (run: graph-wiki setup)")
    _check_stale()
    return 0


# ── Argument parsing ─────────────────────────────────────────────────────────
def _json_object(value: str) -> dict:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(f"invalid JSON object: {exc}") from exc
    if not isinstance(parsed, dict):
        raise argparse.ArgumentTypeError("value must be a JSON object")
    return parsed


def _load_strategy_options(args: argparse.Namespace) -> dict:
    path = getattr(args, "strategy_options_file", None)
    if path is None:
        return getattr(args, "strategy_options", None) or {}
    value = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("chunk strategy options file must contain a JSON object")
    return value


def _add_chunk_strategy_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--min-budget", type=int,
        help="preferred minimum unit size before a heading split (default: half target)",
    )
    parser.add_argument(
        "--chunk-strategy", default="adaptive_sections",
        help="built-in or installed custom chunk strategy (default: adaptive_sections)",
    )
    options = parser.add_mutually_exclusive_group()
    options.add_argument(
        "--strategy-options", type=_json_object, metavar="JSON",
        help="JSON object passed to the selected chunk strategy",
    )
    options.add_argument(
        "--strategy-options-file", metavar="PATH",
        help="path to a JSON object passed to the selected chunk strategy",
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="graph-wiki",
        description="Install the LLM-Wiki agent skills into your AI coding agents.",
    )
    p.add_argument("-V", "--version", action="version", version=f"graph-wiki {__version__}")
    sub = p.add_subparsers(dest="command")

    sp = sub.add_parser("setup", help="install skills into your agents and write config (default)")
    _add_setup_args(sp)
    sp.set_defaults(func=cmd_setup)

    ssp = sub.add_parser(
        "sync-setup",
        help="configure GitHub sync for your vault (git init, .gitignore, remote)",
    )
    ssp.add_argument("remote", help="GitHub (or any git host) repo URL, e.g. https://github.com/you/my-wiki.git")
    ssp.add_argument("--vault", metavar="PATH", help="absolute path to your Obsidian vault")
    ssp.set_defaults(func=cmd_sync_setup)

    syp = sub.add_parser("sync", help="commit and push pending vault changes (git add -A, commit, push)")
    syp.add_argument("--vault", metavar="PATH", help="absolute path to your Obsidian vault")
    syp.set_defaults(func=cmd_sync)

    lp = sub.add_parser("list", help="list bundled skills")
    lp.set_defaults(func=cmd_list)

    ip = sub.add_parser("info", help="show install paths, version, and config")
    ip.set_defaults(func=cmd_info)

    sv = sub.add_parser(
        "serve",
        help="serve the read-only graph viewer and the opt-in local HTTP API",
    )
    sv.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH for this viewer")
    sv.add_argument(
        "--host",
        default="127.0.0.1",
        help="bind host (default: 127.0.0.1; use 0.0.0.0 to expose to your network)",
    )
    sv.add_argument(
        "--port",
        type=int,
        default=8765,
        help="bind port (default: 8765; 0 chooses a free port)",
    )
    sv.add_argument("--open", action="store_true", help="open the viewer in the default browser")
    sv.add_argument("--verbose", action="store_true", help="log every HTTP request")
    sv.add_argument(
        "--ops",
        action="store_true",
        help="record page views and expose the local operations event endpoint",
    )
    sv.add_argument(
        "--no-ops",
        action="store_true",
        help="force operations recording off even when GRAPH_WIKI_OPS is set",
    )
    sv.add_argument(
        "--ops-dir",
        metavar="PATH",
        help="override the operations directory (default: <state>/<vault-id>/ops)",
    )
    sv.add_argument(
        "--api",
        action="store_true",
        help="enable the read-only HTTP API under /api/v1",
    )
    sv.add_argument(
        "--api-write",
        action="store_true",
        help="enable token-guarded page write/delete routes (implies --api)",
    )
    sv.add_argument(
        "--api-token",
        metavar="TOKEN",
        help=(
            "bearer token for the HTTP API; defaults to GRAPH_WIKI_API_TOKEN "
            "or a generated token stored outside the vault"
        ),
    )
    sv.set_defaults(func=cmd_serve)

    op = sub.add_parser(
        "ops",
        help="record wiki page events and report operational metrics",
    )
    op_sub = op.add_subparsers(dest="ops_cmd")

    ops_scan = op_sub.add_parser("scan", help="refresh the page inventory and change history")
    ops_scan.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then config)")
    ops_scan.add_argument("--ops-dir", metavar="PATH", help="override the operations directory")
    ops_scan.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    ops_scan.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ops_scan.set_defaults(func=cmd_ops)

    ops_report = op_sub.add_parser("report", help="build views, updates, versions, and expiry report")
    ops_report.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then config)")
    ops_report.add_argument("--days", type=int, default=30, help="report window in calendar days (default: 30)")
    ops_report.add_argument("--top", type=int, default=10, help="number of rows in top lists (default: 10)")
    ops_report.add_argument(
        "--aging-days",
        type=int,
        help="pages without a substantive change for this many days are aging (default: GRAPH_WIKI_OPS_AGING_DAYS or 365)",
    )
    ops_report.add_argument(
        "--dedupe-minutes",
        type=int,
        default=30,
        help="one view per page, client, and source inside this window (default: 30; 0 disables)",
    )
    ops_report.add_argument("--no-scan", action="store_true", help="use the existing inventory without refreshing it")
    ops_report.add_argument("--baseline", metavar="FILE", help="compare against a previous ops report")
    ops_report.add_argument("--save", metavar="FILE", help="atomically save this report outside the vault")
    ops_report.add_argument("--out", metavar="FILE", help="write the Markdown report to a file")
    ops_report.add_argument("--ops-dir", metavar="PATH", help="override the operations directory")
    ops_report.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    ops_report.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ops_report.set_defaults(func=cmd_ops)

    ops_record = op_sub.add_parser("record", help="append one validated event")
    ops_record.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then config)")
    ops_record.add_argument("--page", required=True, help="vault-relative page id, e.g. concepts/retry")
    ops_record.add_argument("--event", choices=("view", "retrieval"), default="view", help="event type (default: view)")
    ops_record.add_argument("--source", default="cli", help="event source label (default: cli)")
    ops_record.add_argument("--client", default="", help="opaque viewer or consumer id")
    ops_record.add_argument("--at", help="ISO-8601 timestamp with timezone (default: now)")
    ops_record.add_argument("--ops-dir", metavar="PATH", help="override the operations directory")
    ops_record.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    ops_record.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ops_record.set_defaults(func=cmd_ops)

    ops_ingest = op_sub.add_parser("ingest", help="import JSONL events from a file or stdin")
    ops_ingest.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then config)")
    ops_ingest.add_argument("--file", default="-", help="JSONL file, or - for stdin (default: -)")
    ops_ingest.add_argument("--strict", action="store_true", help="exit non-zero if any line is rejected")
    ops_ingest.add_argument("--ops-dir", metavar="PATH", help="override the operations directory")
    ops_ingest.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    ops_ingest.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ops_ingest.set_defaults(func=cmd_ops)

    ops_events = op_sub.add_parser("events", help="show recent raw events")
    ops_events.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then config)")
    ops_events.add_argument("--days", type=int, default=7, help="look back this many calendar days (default: 7)")
    ops_events.add_argument("--limit", type=int, default=50, help="maximum rows (default: 50)")
    ops_events.add_argument("--ops-dir", metavar="PATH", help="override the operations directory")
    ops_events.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    ops_events.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ops_events.set_defaults(func=cmd_ops)

    ops_install = op_sub.add_parser(
        "install-obsidian",
        help="install the bundled Obsidian view collector into the vault",
    )
    ops_install.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then config)")
    ops_install.add_argument("--port", type=int, default=8765, help="viewer port the plugin should call (default: 8765)")
    ops_install.add_argument("--force", action="store_true", help="reset the plugin client id")
    ops_install.add_argument("--ops-dir", metavar="PATH", help="override the operations directory")
    ops_install.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    ops_install.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ops_install.set_defaults(func=cmd_ops)

    gq = sub.add_parser(
        "graph-query",
        help="answer a question from the vault's wikilink index without reading page bodies",
    )
    gq.add_argument("vault", help="path to the Obsidian vault")
    gq.add_argument("question", help="question to answer")
    gq.add_argument("--top", type=int, default=8, help="number of candidate pages to rank (default: 8)")
    gq.add_argument("--max-read", type=int, default=3, help="max pages to return in should_read (default: 3)")
    gq.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    gq.set_defaults(func=cmd_graph_query)

    qid = sub.add_parser(
        "query-id",
        help="derive the stable QUERY log id for a question (no vault access)",
    )
    qid.add_argument("question", help="question text, routing token optional")
    qid.add_argument("--json", action="store_true", help="emit query_id and normalized text")
    qid.set_defaults(func=cmd_query_id)

    qlc = sub.add_parser(
        "query-log-check",
        help="validate the QUERY lines appended to a vault's log.md",
    )
    qlc.add_argument("--vault", metavar="PATH", help="absolute path to the Obsidian vault")
    qlc.add_argument(
        "--verify-ids",
        action="store_true",
        help="recompute every query_id from its question and report drift",
    )
    qlc.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    qlc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    qlc.set_defaults(func=cmd_query_log_check)

    qp = sub.add_parser(
        "query-prepare",
        help=(
            "prepare a live query invocation in one call: clean the invocation, derive "
            "query-id, run the GraphRAG pass, and write the pre-answer artifacts"
        ),
    )
    qp.add_argument("question", nargs="?", help="already-cleaned question")
    qp.add_argument("--invocation", help="raw user invocation (routing/profile/selector tokens are stripped)")
    qp.add_argument("--vault", help="verify the vault matches wiki-context.json")
    qp.add_argument("--artifacts", required=True, help="invocation artifacts directory")
    qp.add_argument("--profile", choices=("fast", "strict"), help="override the invocation profile")
    qp.add_argument(
        "--query-shape",
        choices=("direct", "gap", "premise_false"),
        help="semantic shape override; otherwise derived from the GraphRAG pre-pass",
    )
    qp.add_argument(
        "--mode",
        choices=("normal", "index_only", "filtered"),
        help="query visibility mode (default: normal)",
    )
    qp.add_argument("--blocked-tags", help="comma-separated visibility tags to block in filtered mode")
    qp.add_argument("--index-only", action="store_true", help="lock page-body reads off")
    qp.add_argument("--filtered", action="store_true", help="use filtered visibility")
    qp.add_argument("--top", type=int, default=8, help="candidate pages to rank (default: 8)")
    qp.add_argument("--max-read", type=int, default=3, help="should_read page cap (default: 3)")
    qp.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    qp.set_defaults(func=cmd_query_prepare)

    qr = sub.add_parser(
        "query-run",
        help=(
            "run one complete fast query in a single call: resolve context, prepare "
            "inline evidence, call one external synthesizer, validate, and log"
        ),
    )
    qr.add_argument("question", nargs="?", help="already-cleaned question")
    qr.add_argument(
        "--invocation",
        help="raw user invocation (routing/profile/selector tokens are stripped)",
    )
    qr.add_argument(
        "--artifacts",
        help=(
            "invocation artifacts directory; created automatically when omitted. "
            "An existing wiki-context.json is reused"
        ),
    )
    qr.add_argument("--vault", help="explicit vault path (conflicts with an inline selector)")
    qr.add_argument(
        "--synthesizer-command",
        help=(
            "external one-shot command receiving the prompt on stdin and returning "
            "Markdown on stdout; defaults to graph-wiki-query-synthesizer on PATH"
        ),
    )
    qr.add_argument(
        "--synthesizer-timeout",
        type=int,
        default=600,
        metavar="SECONDS",
        help="synthesizer subprocess timeout (default: 600)",
    )
    qr.add_argument(
        "--query-shape",
        choices=("direct", "gap", "premise_false"),
        help="semantic shape override; non-direct shapes fall back to the full workflow",
    )
    qr.add_argument(
        "--mode",
        choices=("normal", "index_only", "filtered"),
        help="query visibility mode (default: normal)",
    )
    qr.add_argument("--blocked-tags", help="comma-separated visibility tags to block in filtered mode")
    qr.add_argument("--index-only", action="store_true", help="lock page-body reads off")
    qr.add_argument("--filtered", action="store_true", help="use filtered visibility")
    qr.add_argument("--top", type=int, default=8, help="candidate pages to rank (default: 8)")
    qr.add_argument("--max-read", type=int, default=3, help="should_read page cap (default: 3)")
    qr.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    qr.set_defaults(func=cmd_query_run)

    qf = sub.add_parser(
        "query-finish",
        help=(
            "commit one query invocation: validate artifacts, append the run's QUERY line, "
            "re-validate with the log, and write query-completion.md"
        ),
    )
    qf.add_argument("--vault", help="vault path; otherwise read from artifacts/wiki-context.json")
    qf.add_argument("--artifacts", required=True, help="invocation artifacts directory")
    qf.add_argument("--pack-id", help="pinned pack id for the QUERY line")
    qf.add_argument("--version", type=int, help="pinned pack version for the QUERY line")
    qf.add_argument("--check-script", help="path to query_check.py (default: bundled skill script)")
    qf.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    qf.set_defaults(func=cmd_query_finish)

    ps = sub.add_parser(
        "page-sections",
        help="extract anchored Markdown sections with exact line ranges (no whole-page read)",
    )
    ps.add_argument("pages", nargs="+", help="vault-relative content page paths")
    ps.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    ps.add_argument("--term", action="append", default=[], help="query term (repeatable)")
    ps.add_argument("--heading", action="append", default=[], help="heading filter (repeatable)")
    ps.add_argument("--max-sections", type=int, default=3, help="sections per page (default: 3)")
    ps.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ps.set_defaults(func=cmd_page_sections)

    bp = sub.add_parser(
        "batch-plan",
        help="split a source directory into parallel-ingest batches, skipping unchanged files",
    )
    bp.add_argument("vault", help="path to the Obsidian vault")
    bp.add_argument("source_dir", help="directory of source documents to ingest")
    bp.add_argument("--max-mb", type=float, default=2.0, help="max MB per batch (default: 2)")
    bp.add_argument("--max-files", type=int, default=20, help="max files per batch (default: 20)")
    bp.add_argument("--no-cache", action="store_true", help="disable manifest-based skip of unchanged files")
    bp.add_argument("--include-code", action="store_true", help="include code files (default: excluded; use ast-extract instead)")
    bp.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    bp.set_defaults(func=cmd_batch_plan)

    ga = sub.add_parser(
        "graph-analyse",
        help="analyse the vault's wikilink graph: god nodes, communities, surprising connections",
    )
    ga.add_argument("vault", help="path to the Obsidian vault")
    ga.add_argument("--top", type=int, default=20, help="number of top results to return (default: 20)")
    ga.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ga.set_defaults(func=cmd_graph_analyse)

    gx = sub.add_parser(
        "graph",
        help="networkx graph queries: paths, neighbors, centrality, communities, stats",
    )
    gx.add_argument("vault", help="path to the Obsidian vault")
    gx.add_argument("--no-cache", action="store_true", help="force rebuild graph (skip .obsidian/graph.json cache)")
    gx.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    gx_sub = gx.add_subparsers(dest="graph_cmd")
    gx_p = gx_sub.add_parser("paths", help="find shortest paths between two pages")
    gx_p.add_argument("--from", dest="source", required=True, metavar="SLUG", help="source page slug")
    gx_p.add_argument("--to", dest="target", required=True, metavar="SLUG", help="target page slug")
    gx_p.add_argument("--max-len", type=int, default=4, help="max path length (default: 4)")
    gx_p.add_argument("--relation", help="filter edges by relation type")
    gx_n = gx_sub.add_parser("neighbors", help="ego-network around a page")
    gx_n.add_argument("slug", help="page slug")
    gx_n.add_argument("--radius", type=int, default=1, help="neighborhood radius (default: 1)")
    gx_c = gx_sub.add_parser("centrality", help="rank pages by centrality metric")
    gx_c.add_argument("--method", default="pagerank", choices=["pagerank", "betweenness", "degree", "in_degree", "out_degree"])
    gx_c.add_argument("--top", type=int, default=10, help="number of top results (default: 10)")
    gx_c.add_argument("--tag", help="filter to pages with this tag")
    gx_t = gx_sub.add_parser("tag-subgraph", help="extract subgraph of pages with a given tag")
    gx_t.add_argument("--tag", required=True, help="tag to filter by")
    gx_t.add_argument("--min-degree", type=int, default=1, help="minimum node degree (default: 1)")
    gx_t.add_argument("--output", help="save subgraph as node-link JSON file")
    gx_sub.add_parser("communities", help="detect communities (Louvain or greedy modularity)")
    gx_sub.add_parser("stats", help="graph statistics (nodes, edges, density, components)")
    gx.set_defaults(func=cmd_graph)

    sb = sub.add_parser(
        "sessions-build",
        help="build a topic graph over your agent session history (writes a sidecar, not the vault)",
    )
    sb.add_argument("--claude-dir", default=DEFAULT_CLAUDE_DIR,
                    help=f"agent session cache to read (default: {DEFAULT_CLAUDE_DIR})")
    sb.add_argument("--out", default=None,
                    help=f"output directory (default: $WIKI_SESSION_BRAIN_DIR or {DEFAULT_BRAIN_DIR})")
    sb.add_argument("--k", type=int, default=8, help="neighbours per session (default: 8)")
    sb.add_argument("--min-sim", type=float, default=0.08,
                    help="minimum cosine similarity for an edge (default: 0.08)")
    sb.add_argument("--mutual", action="store_true",
                    help="keep only mutual kNN edges — tighter, smaller clusters")
    sb.add_argument("--half-life", type=float, default=90.0,
                    help="recency half-life in days (default: 90)")
    sb.add_argument("--since", help="only read sessions modified on or after this ISO date")
    sb.add_argument("--skip",
                    help="comma-separated substrings of project dirs to skip (or $WIKI_SKIP_PROJECTS). "
                         "Cache dir names begin with '-', which argparse reads as a flag — pass the "
                         "bare name ('game') or use --skip=-w-game")
    sb.add_argument("--full", action="store_true", help="ignore caches and re-read every session")
    sb.add_argument("--no-html", action="store_true", help="skip writing graph.html")
    sb.add_argument("--bookmarks", help="path to bookmarks.json (default: ~/.bookmark-agent/bookmarks.json)")
    sb.add_argument("--json", action="store_true", help="emit JSON instead of a human summary")
    sb.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    sb.add_argument("-v", "--verbose", action="store_true", help="report progress to stderr")
    sb.set_defaults(func=cmd_sessions_build)

    sq = sub.add_parser(
        "sessions-query",
        help="find the sessions most relevant to a topic, ranked by similarity and recency",
    )
    sq.add_argument("question", help="topic or question to search for")
    sq.add_argument("--out", default=None, help="session-brain directory")
    sq.add_argument("--top", type=int, default=10, help="candidates to return (default: 10)")
    sq.add_argument("--max-load", type=int, default=3,
                    help="max sessions to recommend loading (default: 3)")
    sq.add_argument("--half-life", type=float, default=None,
                    help="override the recency half-life used at build time")
    sq.add_argument("--project", help="restrict to one project")
    sq.add_argument("--cluster", type=int, help="restrict to one topic cluster id")
    sq.add_argument("--since", help="only consider sessions ending on or after this ISO date")
    sq.add_argument("--min-score", type=float, default=0.05, help="drop candidates below this score")
    sq.add_argument("--json", action="store_true", help="emit JSON instead of a human summary")
    sq.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    sq.set_defaults(func=cmd_sessions_query)

    ssh = sub.add_parser(
        "sessions-show",
        help="show one session's graph node and its nearest neighbours",
    )
    ssh.add_argument("session_id", help="session id (full or unique prefix)")
    ssh.add_argument("--out", default=None, help="session-brain directory")
    ssh.add_argument("--neighbors", type=int, default=8, help="neighbours to include (default: 8)")
    ssh.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ssh.set_defaults(func=cmd_sessions_show)

    scl = sub.add_parser("sessions-clusters", help="list the discovered topic clusters")
    scl.add_argument("--out", default=None, help="session-brain directory")
    scl.add_argument("--unnamed", action="store_true", help="only clusters that still need a name")
    scl.add_argument("--top", type=int, default=20, help="max clusters to list (default: 20)")
    scl.add_argument("--json", action="store_true", help="emit JSON instead of a human summary")
    scl.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    scl.set_defaults(func=cmd_sessions_clusters)

    snm = sub.add_parser("sessions-name", help="assign names to topic clusters (durable across rebuilds)")
    snm.add_argument("--out", default=None, help="session-brain directory")
    snm.add_argument("--from", dest="from_file", required=True, metavar="FILE",
                     help='JSON array of {"id": N, "name": "...", "summary": "..."}; use - for stdin')
    snm.set_defaults(func=cmd_sessions_name)

    cc = sub.add_parser(
        "cache-check",
        help="check which sources are new/modified/unchanged vs. .manifest.json",
    )
    cc.add_argument("vault", help="path to the Obsidian vault")
    cc.add_argument("sources", nargs="+", help="source file or directory paths to check")
    cc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    cc.set_defaults(func=cmd_cache_check)

    cu = sub.add_parser(
        "cache-update",
        help="record a source's current SHA-256 hash in .manifest.json after ingestion",
    )
    cu.add_argument("vault", help="path to the Obsidian vault")
    cu.add_argument("source", help="source file or directory that was just ingested")
    cu.add_argument("--pages", nargs="*", metavar="PAGE", help="vault-relative paths of pages produced")
    cu.set_defaults(func=cmd_cache_update)

    ch = sub.add_parser(
        "cache-hash",
        help="compute the SHA-256 hash of a file or directory (no manifest I/O)",
    )
    ch.add_argument("path", help="file or directory to hash")
    ch.set_defaults(func=cmd_cache_hash)

    tcp = sub.add_parser(
        "text-chunk-plan",
        help="plan deterministic UTF-8 byte ranges for a supported text source",
    )
    tcp.add_argument("source", help=".md, .markdown, .mdx, .txt, or .rst source")
    tcp.add_argument("--target-budget", type=int, default=48_000,
                     help="preferred UTF-8 byte size per unit (default: 48000)")
    tcp.add_argument("--hard-budget", type=int, default=64_000,
                     help="absolute UTF-8 byte cap per unit (default: 64000)")
    _add_chunk_strategy_args(tcp)
    tcp.add_argument("--allow-unsafe-hard-budget", action="store_true",
                     help="explicitly allow a hard cap above the documented 64000-byte maximum")
    tcp.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tcp.set_defaults(func=cmd_text_chunk_plan)

    tcs = sub.add_parser(
        "text-chunk-strategies",
        help="list built-in, registered, and installed text chunk strategies",
    )
    tcs.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tcs.set_defaults(func=cmd_text_chunk_strategies)

    tcr = sub.add_parser(
        "text-chunk-read",
        help="verify a source hash and write exactly one planned UTF-8 byte range",
    )
    tcr.add_argument("source", help="planned text source")
    tcr.add_argument("--start-byte", type=int, required=True, help="zero-based inclusive byte offset")
    tcr.add_argument("--end-byte", type=int, required=True, help="exclusive byte offset")
    tcr.add_argument("--expect-hash", required=True, metavar="sha256:HEX",
                     help="source hash recorded by text-chunk-plan")
    tcr.add_argument("--allow-unsafe-hard-budget", action="store_true",
                     help="explicitly allow reading a planned range above 64000 bytes")
    tcr.set_defaults(func=cmd_text_chunk_read)

    tdp = sub.add_parser(
        "text-document-plan",
        help="normalize text sources into independent manifest-backed ingest documents",
    )
    tdp.add_argument("source", help="supported text file or directory to ingest")
    tdp.add_argument("--vault", required=True, help="resolved Obsidian vault path")
    tdp.add_argument("--target-budget", type=int, default=48_000)
    tdp.add_argument("--hard-budget", type=int, default=64_000)
    _add_chunk_strategy_args(tdp)
    tdp.add_argument("--output", required=True, help="atomically write the document plan")
    tdp.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tdp.set_defaults(func=cmd_text_document_plan)

    tdr = sub.add_parser(
        "text-document-read",
        help=(
            "verify and write exactly one ingest document, one named section of it, "
            "or its selectable section outline"
        ),
    )
    tdr.add_argument("plan", help="document plan JSON")
    tdr.add_argument("--document-id", required=True, help="planned ingest document id")
    tdr.add_argument(
        "--section",
        metavar="HEADING",
        help=(
            "read only the named section (exact title, or 'Parent > Child' when "
            "ambiguous); keeps a writing worker's input scoped to its own page"
        ),
    )
    tdr.add_argument(
        "--outline",
        action="store_true",
        help="list the sections of this document with their line/byte spans instead of text",
    )
    tdr.add_argument(
        "--subsections",
        action="store_true",
        help=(
            "with --section, include the section's subsections; by default a "
            "container section yields only its own introduction"
        ),
    )
    tdr.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tdr.set_defaults(func=cmd_text_document_read)

    tdc = sub.add_parser(
        "text-document-commit",
        help="atomically record one integrated ingest document in .manifest.json",
    )
    tdc.add_argument("plan", help="document plan JSON")
    tdc.add_argument("--document-id", required=True, help="planned ingest document id")
    tdc.add_argument("--created-page", action="append", default=[], metavar="PATH")
    tdc.add_argument("--updated-page", action="append", default=[], metavar="PATH")
    tdc.add_argument("--output", help="atomically write the JSON commit result")
    tdc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tdc.set_defaults(func=cmd_text_document_commit)

    lg = sub.add_parser(
        "log-append",
        help=(
            "append one structured event to log.md, idempotently and atomically "
            "(no model involved)"
        ),
    )
    lg.add_argument("vault", nargs="?", help="vault path or @name")
    lg.add_argument("--event", required=True,
                    help="event name, for example CROSS_LINK or TAG_AUDIT")
    lg.add_argument("--field", action="append", default=[], metavar="KEY=VALUE",
                    help="one field; repeat for each. true/false and digits are typed")
    lg.add_argument("--bare", action="append", default=[], metavar="KEY",
                    help="render this field unquoted (for enums such as mode=normal)")
    lg.add_argument("--idempotency-key", metavar="KEY",
                    help="skip the append when an event already carries this field's value")
    lg.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    lg.set_defaults(func=cmd_log_append)

    tib = sub.add_parser(
        "text-ingest-brief",
        help=(
            "resolve existing-page candidates, routing, page shape and tag vocabulary "
            "for one planned document (no model calls)"
        ),
    )
    tib.add_argument("plan", help="document plan JSON")
    tib.add_argument("--document-id", required=True, help="planned ingest document id")
    tib.add_argument("--markdown", help="write the agent-facing Markdown brief here")
    tib.add_argument("--candidate-limit", type=int, default=8,
                     help="maximum existing-page candidates to rank (default: 8)")
    tib.add_argument("--vocabulary-limit", type=int, default=40,
                     help="maximum tags to report from the live vault (default: 40)")
    tib.add_argument("--output", help="atomically write the JSON brief")
    tib.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tib.set_defaults(func=cmd_text_ingest_brief)

    tio = sub.add_parser(
        "text-ingest-outline",
        help=(
            "list the leaf sections of one planned document with exact spans and "
            "ranked existing-page matches (no model calls); use it instead of "
            "reading the whole source to decide the page set"
        ),
    )
    tio.add_argument("plan", help="document plan JSON")
    tio.add_argument("--document-id", required=True, help="planned ingest document id")
    tio.add_argument("--markdown", help="write the agent-facing Markdown outline here")
    tio.add_argument("--candidate-limit", type=int, default=8,
                     help="maximum existing-page candidates per section (default: 8)")
    tio.add_argument("--output", help="atomically write the JSON outline")
    tio.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tio.set_defaults(func=cmd_text_ingest_outline)

    tdf = sub.add_parser(
        "text-document-finalize",
        help=(
            "validate produced pages, update index/log/hot deterministically, "
            "then commit the document to .manifest.json last"
        ),
    )
    tdf.add_argument("plan", help="document plan JSON")
    tdf.add_argument("--document-id", required=True, help="planned ingest document id")
    tdf.add_argument("--created-page", action="append", default=[], metavar="PATH")
    tdf.add_argument("--updated-page", action="append", default=[], metavar="PATH")
    tdf.add_argument("--lint", action="store_true", help="run lint after committing")
    tdf.add_argument("--output", help="atomically write the JSON finalize result")
    tdf.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tdf.set_defaults(func=cmd_text_document_finalize)

    tip = sub.add_parser(
        "text-ingest-plan",
        help="discover text sources and atomically create or resume a deterministic ingest Job",
    )
    tip.add_argument("source", help="supported text file or directory to ingest")
    tip.add_argument("--vault", required=True, help="resolved Obsidian vault path")
    tip.add_argument("--write-mode", choices=("direct", "staged"), default="direct")
    tip.add_argument("--target-budget", type=int, default=48_000)
    tip.add_argument("--hard-budget", type=int, default=64_000)
    tip.add_argument(
        "--direct-extract-max-bytes", type=int,
        help=(
            "inline-extract complete sources at or below this size; 0 disables "
            "(default: min(16000, hard budget))"
        ),
    )
    _add_chunk_strategy_args(tip)
    tip.add_argument("--output", help="atomically write the JSON summary to this artifact path")
    tip.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tip.set_defaults(func=cmd_text_ingest_plan)

    tis = sub.add_parser(
        "text-ingest-status",
        help="summarize one ingest Job and calculate its next unit and live completion state",
    )
    tis.add_argument("job", help="ingest Job directory")
    tis.add_argument("--output", help="atomically write the JSON summary to this artifact path")
    tis.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tis.set_defaults(func=cmd_text_ingest_status)

    tie = sub.add_parser(
        "text-ingest-extract",
        help="run packet extraction through a bounded pool of isolated claude -p workers",
    )
    tie.add_argument("job", help="ingest Job directory")
    tie.add_argument("--max-workers", type=int, default=4,
                     help="maximum concurrent Claude workers (default: 4; hard max: 32)")
    tie.add_argument("--worker-timeout-seconds", type=int, default=3600,
                     help="timeout for each unit worker (default: 3600)")
    tie.add_argument("--claude-executable", default="claude",
                     help="Claude Code executable (default: claude)")
    tie.add_argument("--output", help="atomically write the JSON scheduling report")
    tie.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tie.set_defaults(func=cmd_text_ingest_extract)

    tir = sub.add_parser(
        "text-ingest-report",
        help="generate deterministic JSON and Markdown completion reports for one ingest Job",
    )
    tir.add_argument("job", help="ingest Job directory")
    tir.add_argument("--output", required=True, help="atomically write the JSON completion report")
    tir.add_argument(
        "--markdown-output", required=True,
        help="atomically write the Markdown completion report",
    )
    tir.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tir.set_defaults(func=cmd_text_ingest_report)

    tipc = sub.add_parser(
        "text-ingest-packet-check",
        help="validate one Packet against its Job and planned source/unit/path binding",
    )
    tipc.add_argument("job", help="ingest Job directory")
    tipc.add_argument("packet", help="planned Packet path, relative to the Job or absolute")
    tipc.add_argument("--output", help="atomically write the JSON result to this artifact path")
    tipc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tipc.set_defaults(func=cmd_text_ingest_packet_check)

    tiua = sub.add_parser(
        "text-ingest-unit-advance",
        help="atomically advance one validated Packet unit after page validation succeeds",
    )
    tiua.add_argument("job", help="ingest Job directory")
    tiua.add_argument("packet", help="planned Packet path, relative to the Job or absolute")
    tiua.add_argument("--mode", choices=("direct", "staged"), required=True)
    tiua.add_argument(
        "--artifact", action="append", default=[],
        help="staged review artifact path; repeat for multiple artifacts",
    )
    tiua.add_argument("--output", help="atomically write the JSON result to this artifact path")
    tiua.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tiua.set_defaults(func=cmd_text_ingest_unit_advance)

    tiic = sub.add_parser(
        "text-ingest-inline-check",
        help="validate one full-source inline unit without creating a Packet",
    )
    tiic.add_argument("job", help="ingest Job directory")
    tiic.add_argument("--source-id", required=True, help="planned inline source identifier")
    tiic.add_argument("--unit-id", required=True, help="planned logical unit identifier")
    tiic.add_argument("--output", help="atomically write the JSON result to this artifact path")
    tiic.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tiic.set_defaults(func=cmd_text_ingest_inline_check)

    tiia = sub.add_parser(
        "text-ingest-inline-advance",
        help="atomically advance one validated inline unit after page validation succeeds",
    )
    tiia.add_argument("job", help="ingest Job directory")
    tiia.add_argument("--source-id", required=True, help="planned inline source identifier")
    tiia.add_argument("--unit-id", required=True, help="planned logical unit identifier")
    tiia.add_argument("--mode", choices=("direct", "staged"), required=True)
    tiia.add_argument(
        "--artifact", action="append", default=[],
        help="staged review artifact path; repeat for multiple artifacts",
    )
    tiia.add_argument("--output", help="atomically write the JSON result to this artifact path")
    tiia.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tiia.set_defaults(func=cmd_text_ingest_inline_advance)

    tsd = sub.add_parser(
        "text-ingest-stage-decision",
        help="record one accepted/rejected staged artifact and advance its Job under the Job lock",
    )
    tsd.add_argument("job", help="ingest Job directory")
    tsd.add_argument("--artifact", required=True, help="stored staging artifact path")
    decision = tsd.add_mutually_exclusive_group(required=True)
    decision.add_argument("--accept", action="store_true", help="accept this artifact")
    decision.add_argument("--reject", action="store_true", help="reject this artifact")
    tsd.add_argument("--output", help="atomically write the JSON result to this artifact path")
    tsd.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tsd.set_defaults(func=cmd_text_ingest_stage_decision)

    arc = sub.add_parser(
        "artifacts-create",
        help="create a unique temporary artifact directory for one skill invocation",
    )
    arc.add_argument("--workflow", required=True, help="invoked skill/workflow name")
    arc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    arc.set_defaults(func=cmd_artifacts_create)

    wcr = sub.add_parser(
        "wiki-context-resolve",
        help="run the bundled workflow context resolver independently of the current directory",
    )
    wcr.add_argument("--input", required=True, help="approved vault-input.json path")
    wcr.add_argument("--source-cwd", required=True, help="source project directory used for config lookup")
    wcr.add_argument("--requested-keys", default="", help="comma-separated configuration keys")
    wcr.add_argument("--optional-reads", default="", help="comma-separated optional metadata reads")
    wcr.add_argument("--setup-mode", choices=("true", "false"), default="false")
    wcr.add_argument("--knowledge-packs-dir", default=None, help="override the bundled Knowledge Pack directory")
    wcr.add_argument("--output-dir", required=True, help="artifact output directory")
    wcr.add_argument(
        "--compile-snapshot",
        action="store_true",
        help="write the persistent compiled context selected by the resolved config",
    )
    wcr.set_defaults(func=cmd_wiki_context_resolve)

    wsc = sub.add_parser(
        "wiki-setup-contract-build",
        help="build setup contracts from bundled workflow templates and Knowledge Packs",
    )
    wsc.add_argument("phase", choices=("core", "finalize"))
    wsc.add_argument("--output-dir", required=True, help="artifact output directory")
    wsc.set_defaults(func=cmd_wiki_setup_contract_build)

    wla = sub.add_parser(
        "wiki-knowledge-pack-apply",
        help="apply a bundled Knowledge Pack independently of the current directory",
    )
    wla.add_argument("--knowledge-pack", required=True, help="bundled Knowledge Pack name")
    wla.add_argument("--vault", required=True, help="absolute target vault path")
    wla.add_argument("--output-dir", required=True, help="artifact output directory")
    wla.add_argument(
        "--refresh-knowledge-pack-marker",
        action="store_true",
        help="refresh hashes for the same Knowledge Pack name; cannot switch Packs",
    )
    wla.set_defaults(func=cmd_wiki_knowledge_pack_apply)

    wrr = sub.add_parser(
        "wiki-route-resolve",
        help="resolve one declared page type with the bundled deterministic router",
    )
    wrr.add_argument("--routing", required=True, help="routing.json or frozen page contract")
    wrr.add_argument("--page-type", required=True)
    wrr.add_argument("--slug")
    wrr.add_argument("--project")
    wrr.add_argument("--date")
    wrr.add_argument("--output")
    wrr.set_defaults(func=cmd_wiki_route_resolve)

    ap = sub.add_parser(
        "ast-extract",
        help="extract code structure (classes, functions, imports) from a file or directory — no LLM, no API calls",
    )
    ap.add_argument("path", help="file or directory to extract from")
    ap.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ap.set_defaults(func=cmd_ast_extract)

    dr = sub.add_parser(
        "doctor",
        help="check config, vault shape, bootstrap assets, and installed skills",
    )
    dr.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH for this health check")
    dr.add_argument("--project", help="also check project-local bootstrap files in this directory")
    dr.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    dr.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    dr.add_argument("--strict", action="store_true", help="exit non-zero on warnings as well as failures")
    dr.set_defaults(func=cmd_doctor)

    lt = sub.add_parser(
        "lint",
        help="lint a vault for missing frontmatter, broken links, duplicates, and orphans",
    )
    lt.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then global config)")
    lt.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    lt.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    lt.add_argument("--strict", action="store_true", help="exit non-zero on warnings as well as failures")
    lt.add_argument(
        "--strict-trust",
        action="store_true",
        help=(
            "fail lint on missing trust fields, ledger errors, stale reviews, and "
            "score mismatches (default: legacy mode, these are warnings only). "
            "Also settable per-vault via OBSIDIAN_TRUST_STRICT=1 in the config."
        ),
    )
    lt.add_argument(
        "--allow-lifecycle",
        action="append",
        metavar="VALUE",
        help="extend the framework lifecycle allowlist (repeatable)",
    )
    lt.add_argument(
        "--allow-relationship-type",
        action="append",
        metavar="VALUE",
        help="extend the framework relationship-type allowlist (repeatable)",
    )
    lt.add_argument(
        "--required-trust-field",
        action="append",
        choices=("base_confidence", "lifecycle", "lifecycle_changed", "updated"),
        help="replace default trust-field requiredness (repeatable)",
    )
    lt.add_argument(
        "--schema-source",
        help="authority locator recorded in the lint report (for example, vault/AGENTS.md)",
    )
    lt.set_defaults(func=cmd_lint)

    ql = sub.add_parser(
        "quality",
        help=(
            "aggregate structure, provenance, trust, coverage, and freshness "
            "into one gate-ready quality report"
        ),
    )
    ql.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then global config)")
    ql.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    ql.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    ql.add_argument("--strict", action="store_true", help="exit non-zero on warnings as well as failures")
    ql.add_argument(
        "--strict-trust",
        action="store_true",
        help=(
            "treat schema gaps and stale trust reviews as failures. "
            "Also settable per-vault via OBSIDIAN_TRUST_STRICT=1 in the config."
        ),
    )
    ql.add_argument(
        "--require-trust-ledger",
        action="store_true",
        help="fail when the vault has no approved trust ledger (release-gate mode)",
    )
    ql.add_argument(
        "--baseline",
        metavar="FILE",
        help="compare against a saved quality report and add a delta block",
    )
    ql.add_argument(
        "--save",
        metavar="FILE",
        help="atomically save the current report for the next --baseline comparison",
    )
    ql.add_argument(
        "--allow-lifecycle",
        action="append",
        metavar="VALUE",
        help="extend the framework lifecycle allowlist (repeatable)",
    )
    ql.add_argument(
        "--allow-relationship-type",
        action="append",
        metavar="VALUE",
        help="extend the framework relationship-type allowlist (repeatable)",
    )
    ql.add_argument(
        "--required-trust-field",
        action="append",
        choices=("base_confidence", "lifecycle", "lifecycle_changed", "updated"),
        help="replace default trust-field requiredness (repeatable)",
    )
    ql.add_argument(
        "--schema-source",
        help="authority locator recorded in the quality report (for example, vault/AGENTS.md)",
    )
    ql.set_defaults(func=cmd_quality)

    pc = sub.add_parser(
        "page-check",
        help=(
            "validate a planned page and detect canonical title/alias duplicates "
            "before writing it"
        ),
    )
    pc.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then global config)")
    pc.add_argument(
        "--path",
        required=True,
        metavar="PAGE",
        help="planned vault-relative target path, e.g. concepts/rate-limiting.md",
    )
    content_source = pc.add_mutually_exclusive_group(required=True)
    content_source.add_argument(
        "--content",
        metavar="FILE",
        help="file containing the planned page content",
    )
    content_source.add_argument(
        "--from-stdin",
        action="store_true",
        help="read the planned page content from stdin",
    )
    pc.add_argument(
        "--mode",
        choices=("create", "update"),
        help="expected write mode (default: infer from whether the target exists)",
    )
    pc.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pc.add_argument(
        "--strict",
        action="store_true",
        help="exit non-zero on canonical duplicate warnings as well as failures",
    )
    pc.set_defaults(func=cmd_page_check)

    fh = sub.add_parser(
        "file-hash",
        help="hash any vault file (or report 'absent') before a locked special write",
    )
    fh.add_argument("vault", nargs="?", help="vault path or @name")
    fh.add_argument("--path", required=True, metavar="FILE", help="vault-relative file path")
    fh.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    fh.set_defaults(func=cmd_file_hash)

    sw = sub.add_parser(
        "special-write",
        help=(
            "replace hot.md, index.md, a taxonomy file, or .manifest.json under "
            "the vault lock only if its base hash matches"
        ),
    )
    sw.add_argument("vault", nargs="?", help="vault path or @name")
    sw.add_argument(
        "--path",
        required=True,
        metavar="FILE",
        help="hot.md, index.md, _meta/taxonomy*.md, or .manifest.json",
    )
    sw.add_argument("--content", required=True, metavar="FILE", help="file with the full new content")
    sw.add_argument(
        "--expect-hash",
        required=True,
        metavar="HASH",
        help="'absent' or the sha256:<hex> returned by page-hash",
    )
    sw.set_defaults(func=cmd_special_write)

    ph = sub.add_parser(
        "page-hash",
        help="hash one live page (or report 'absent') before a locked compare-and-swap write",
    )
    ph.add_argument("vault", nargs="?", help="vault path or @name")
    ph.add_argument("--path", required=True, metavar="PAGE", help="vault-relative page path")
    ph.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    ph.set_defaults(func=cmd_page_hash)

    pw = sub.add_parser(
        "page-write",
        help=(
            "write one page under a per-page lock only if its current hash matches "
            "the hash the worker read"
        ),
    )
    pw.add_argument("vault", nargs="?", help="vault path or @name")
    pw.add_argument("--path", required=True, metavar="PAGE", help="vault-relative page path")
    pw.add_argument("--content", required=True, metavar="FILE", help="file with the full page body")
    pw.add_argument(
        "--expect-hash",
        required=True,
        metavar="HASH",
        help="'absent' for a create, or the sha256:<hex> returned by page-hash",
    )
    pw.add_argument(
        "--mode",
        choices=("create", "update"),
        help="expected write mode (default: infer from whether the target exists)",
    )
    pw.add_argument(
        "--maintenance",
        action="store_true",
        help=(
            "edit an existing content page without the page contract gate "
            "(cross-linker/tag-taxonomy use only)"
        ),
    )
    pw.add_argument("--json", action="store_true", help="emit machine-readable JSON (always JSON here)")
    pw.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pw.set_defaults(func=cmd_page_write)

    dl = sub.add_parser(
        "delete",
        help=(
            "archive or permanently remove one live knowledge page, rebuild index.md, "
            "and append a DELETE_PAGE log event"
        ),
    )
    dl.add_argument("page", metavar="PAGE", help="vault-relative page, e.g. concepts/rate-limiting.md or concepts/rate-limiting")
    dl.add_argument("--vault", help="vault path or @name (defaults via CWD .env, then global config)")
    dl.add_argument(
        "--hard",
        action="store_true",
        help="permanently unlink instead of archiving under _archives/ (unrecoverable)",
    )
    dl.add_argument(
        "--redirect-to",
        metavar="PAGE",
        help="keep a redirect stub at the old path pointing at this live page",
    )
    dl.add_argument(
        "--reason",
        default="manual delete",
        help="reason recorded in the archive metadata and the log event",
    )
    dl.add_argument(
        "--yes",
        action="store_true",
        help="apply the plan; without it the command only prints what would change",
    )
    dl.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    dl.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    dl.set_defaults(func=cmd_delete)

    vl = sub.add_parser(
        "validate",
        help="validate frontmatter completeness for pages after an ingest",
    )
    vl.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then global config)")
    pages_src = vl.add_mutually_exclusive_group(required=True)
    pages_src.add_argument(
        "--pages", nargs="+", metavar="PAGE",
        help="vault-relative page paths to validate (e.g. concepts/foo.md)",
    )
    pages_src.add_argument(
        "--from-stdin", action="store_true",
        help="read page paths from stdin (JSON array or newline-separated)",
    )
    vl.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    vl.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    vl.set_defaults(func=cmd_validate)

    vf = sub.add_parser(
        "verify",
        help="audit source-to-page completeness against the manifest (detect ingest omissions)",
    )
    vf.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then global config)")
    vf_src = vf.add_mutually_exclusive_group()
    vf_src.add_argument(
        "--sources", nargs="+", metavar="SOURCE",
        help="source paths from this ingest batch to verify",
    )
    vf_src.add_argument(
        "--from-stdin", action="store_true",
        help="read source paths from stdin (JSON array or newline-separated)",
    )
    vf.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    vf.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    vf.set_defaults(func=cmd_verify)

    vs = sub.add_parser(
        "verify-sections",
        help="emit a section-coverage checklist from a PageIndex _structure.json",
    )
    vs.add_argument("structure", help="path to a PageIndex _structure.json file")
    vs.add_argument("--pages", nargs="*", metavar="PAGE", help="produced page paths (vault-relative) for a coverage hint")
    vs.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    vs.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    vs.set_defaults(func=cmd_verify_sections)

    tr = sub.add_parser(
        "trust-record",
        help="record explicitly approved manual confidence reviews in the vault trust ledger",
    )
    tr.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then global config)")
    selection = tr.add_mutually_exclusive_group(required=True)
    selection.add_argument("--all", action="store_true", help="record every current trust-schema page")
    selection.add_argument(
        "--page",
        action="append",
        metavar="VAULT_RELATIVE_PATH",
        help="record only this explicitly reviewed page (repeatable)",
    )
    tr.add_argument("--reviewed-at", required=True, help="ISO timestamp for the approved review")
    tr.add_argument(
        "--approved",
        action="store_true",
        required=True,
        help="confirm a human approved every confidence value being recorded",
    )
    tr.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    tr.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tr.add_argument(
        "--allow-lifecycle",
        action="append",
        metavar="VALUE",
        help="extend the resolved vault lifecycle allowlist (repeatable)",
    )
    tr.add_argument(
        "--required-trust-field",
        action="append",
        choices=("base_confidence", "lifecycle", "lifecycle_changed", "updated"),
        help="replace resolved vault trust-field requiredness (repeatable)",
    )
    tr.add_argument("--schema-source", help="authority locator recorded in the result")
    tr.set_defaults(func=cmd_trust_record)

    tc = sub.add_parser(
        "trust-check",
        help="validate confidence values and material fingerprints against the manual trust ledger",
    )
    tc.add_argument("vault", nargs="?", help="vault path or @name (defaults via CWD .env, then global config)")
    tc.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    tc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    tc.add_argument("--strict", action="store_true", help="exit non-zero on warnings as well as failures")
    tc.add_argument(
        "--allow-lifecycle",
        action="append",
        metavar="VALUE",
        help="extend the framework lifecycle allowlist (repeatable)",
    )
    tc.add_argument(
        "--required-trust-field",
        action="append",
        choices=("base_confidence", "lifecycle", "lifecycle_changed", "updated"),
        help="replace default trust-field requiredness (repeatable)",
    )
    tc.add_argument(
        "--schema-source",
        help="authority locator recorded in the trust report",
    )
    tc.set_defaults(func=cmd_trust_check)

    qq = sub.add_parser(
        "query",
        help="query the configured vault without passing the raw path each time",
    )
    qq.add_argument("question", help="question to ask against the vault index")
    qq.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH for this query")
    qq.add_argument("--top", type=int, default=8, help="number of candidate pages to rank (default: 8)")
    qq.add_argument("--max-read", type=int, default=3, help="max pages to return in should_read (default: 3)")
    qq.add_argument(
        "--mode",
        choices=("live", "pinned"),
        help="retrieval mode; defaults to WIKI_RETRIEVAL_MODE, then live",
    )
    qq.add_argument("--pack", help="pack path, vN, channel, or pack id for pinned mode")
    qq.add_argument("--channel", help="pack channel for pinned mode (default: WIKI_PACK_CHANNEL or release)")
    qq.add_argument("--store", help="pack store directory for pinned mode")
    qq.add_argument("--vault-id", help="vault id inside the pack store for pinned mode")
    qq.add_argument(
        "--engine",
        choices=("sqlite", "sqlite-simple", "zvec"),
        help="pack index engine for pinned mode (default: first built index)",
    )
    qq.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    qq.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    qq.set_defaults(func=cmd_query)

    cp = sub.add_parser(
        "context-pack",
        aliases=["context"],
        help="compile a token-bounded vault slice for a downstream agent",
    )
    cp.add_argument("topic", nargs="?", help="topic to retrieve; omit only with --recent")
    cp.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    cp.add_argument(
        "--budget",
        type=int,
        default=8_000,
        help="maximum estimated output tokens, 256..100000 (default: 8000)",
    )
    cp.add_argument("--recent", action="store_true", help="select recently updated notes")
    cp.add_argument(
        "--public-only",
        action="store_true",
        help="exclude visibility/internal and visibility/pii notes",
    )
    cp.add_argument(
        "--metadata-only",
        action="store_true",
        help="emit titles, provenance, and summaries without body excerpts",
    )
    cp.add_argument("--json", action="store_true", help="emit structured JSON")
    cp.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    cp.set_defaults(func=cmd_context_pack)

    pk = sub.add_parser(
        "pack",
        help="build, verify, and search immutable knowledge packs",
    )
    pk_sub = pk.add_subparsers(dest="pack_cmd")
    pkb = pk_sub.add_parser("build", help="build a content pack and optional retrieval indexes")
    pkb.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    pkb.add_argument("--store", help="pack store directory (default: <config-dir>/packs)")
    pkb.add_argument("--channel", default="release", help="channel pointer to advance (default: release)")
    pkb.add_argument(
        "--index",
        choices=("none", "sqlite", "sqlite-simple", "zvec", "all"),
        default="sqlite",
        help="retrieval index to build with the pack (default: sqlite)",
    )
    pkb.add_argument(
        "--tokenizer",
        choices=("bigram", "simple"),
        help="SQLite tokenizer; 'simple' selects the sqlite-simple index",
    )
    pkb.add_argument("--allow-dirty", action="store_true", help="allow a dirty vault (not reproducible)")
    pkb.add_argument("--max-age-days", type=int, help="override the pack freshness policy")
    pkb.add_argument(
        "--visibility-filter",
        action="append",
        metavar="TAG",
        help="exclude pages carrying this tag (repeatable)",
    )
    pkb.add_argument("--version", type=int, help="explicit pack version (must not exist)")
    pkb.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pkb.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pkb.set_defaults(func=cmd_pack)

    pkv = pk_sub.add_parser("verify", help="verify pack identity and body hashes")
    pkv.add_argument("pack", nargs="?", help="pack path, vN, channel, or pack id")
    pkv.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    pkv.add_argument("--vault-id", help="vault id inside the pack store")
    pkv.add_argument("--store", help="pack store directory")
    pkv.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pkv.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pkv.set_defaults(func=cmd_pack)

    pkl = pk_sub.add_parser("list", help="list packs in the store")
    pkl.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    pkl.add_argument("--vault-id", help="vault id inside the pack store")
    pkl.add_argument("--store", help="pack store directory")
    pkl.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pkl.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pkl.set_defaults(func=cmd_pack)

    pks = pk_sub.add_parser("show", help="show one pack manifest")
    pks.add_argument("pack", nargs="?", help="pack path, vN, channel, or pack id")
    pks.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    pks.add_argument("--vault-id", help="vault id inside the pack store")
    pks.add_argument("--store", help="pack store directory")
    pks.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pks.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pks.set_defaults(func=cmd_pack)

    pkd = pk_sub.add_parser("diff", help="diff two packs by page content hash")
    pkd.add_argument("before", help="baseline pack path, vN, channel, or pack id")
    pkd.add_argument("after", help="target pack path, vN, channel, or pack id")
    pkd.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    pkd.add_argument("--vault-id", help="vault id inside the pack store")
    pkd.add_argument("--store", help="pack store directory")
    pkd.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pkd.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pkd.set_defaults(func=cmd_pack)

    pkst = pk_sub.add_parser("status", help="report channel/latest pack and live-vault drift")
    pkst.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    pkst.add_argument("--store", help="pack store directory")
    pkst.add_argument("--channel", default="release", help="channel to report (default: release)")
    pkst.add_argument("--pinned", help="pinned pack selector to compare with the channel")
    pkst.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pkst.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pkst.set_defaults(func=cmd_pack)

    pkm = pk_sub.add_parser("materialize", help="write a read-only page tree for grep")
    pkm.add_argument("dest", help="destination directory")
    pkm.add_argument("--pack", help="pack path, vN, channel, or pack id")
    pkm.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    pkm.add_argument("--vault-id", help="vault id inside the pack store")
    pkm.add_argument("--store", help="pack store directory")
    pkm.add_argument("--force", action="store_true", help="overwrite a non-empty destination")
    pkm.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pkm.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pkm.set_defaults(func=cmd_pack)

    pkq = pk_sub.add_parser("search", help="search a pack through its index sidecar")
    pkq.add_argument("query", help="search query")
    pkq.add_argument("--pack", help="pack path, vN, channel, or pack id")
    pkq.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    pkq.add_argument("--vault-id", help="vault id inside the pack store")
    pkq.add_argument("--store", help="pack store directory")
    pkq.add_argument(
        "--engine",
        choices=("sqlite", "sqlite-simple", "zvec"),
        help="index engine (default: auto)",
    )
    pkq.add_argument("--topk", type=int, default=10, help="number of chunks to return (default: 10)")
    pkq.add_argument("--operator", choices=("AND", "OR", "and", "or"), default="AND")
    pkq.add_argument("--include-archived", action="store_true", help="include archived pages")
    pkq.add_argument("--include-expired", action="store_true", help="include expired pages")
    pkq.add_argument("--chunks", action="store_true", help="return chunk rows instead of page aggregation")
    pkq.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pkq.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pkq.set_defaults(func=cmd_pack)

    pkc = pk_sub.add_parser("compare", help="compare both index engines for one query")
    pkc.add_argument("query", help="search query")
    pkc.add_argument("--pack", help="pack path, vN, channel, or pack id")
    pkc.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    pkc.add_argument("--vault-id", help="vault id inside the pack store")
    pkc.add_argument("--store", help="pack store directory")
    pkc.add_argument("--topk", type=int, default=5, help="number of chunks per engine (default: 5)")
    pkc.add_argument("--operator", choices=("AND", "OR", "and", "or"), default="AND")
    pkc.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pkc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pkc.set_defaults(func=cmd_pack)

    pke = pk_sub.add_parser("eval", help="evaluate retrieval engines against a fixed query set")
    pke.add_argument("--queries", required=True, help="JSON or JSONL query set")
    pke.add_argument("--pack", help="pack path, vN, channel, or pack id")
    pke.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    pke.add_argument("--vault-id", help="vault id inside the pack store")
    pke.add_argument("--store", help="pack store directory")
    pke.add_argument(
        "--engine",
        action="append",
        choices=("sqlite", "sqlite-simple", "zvec"),
        help="engine to evaluate (repeatable; default: every built index)",
    )
    pke.add_argument("--k", type=int, help="override the query set k")
    pke.add_argument("--fail-under-recall", type=float, help="exit non-zero below this recall@k")
    pke.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pke.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    pke.set_defaults(func=cmd_pack)

    ac = sub.add_parser(
        "access",
        help="build role-scoped packs and run the token-gated retrieval gateway",
    )
    ac_sub = ac.add_subparsers(dest="access_cmd")

    aci = ac_sub.add_parser("init", help="write _meta/access-policy.json with role declarations")
    aci.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    aci.add_argument(
        "--role",
        action="append",
        default=[],
        metavar="NAME",
        help="declare a role (repeatable)",
    )
    aci.add_argument("--force", action="store_true", help="replace an existing policy file")
    aci.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    aci.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    aci.set_defaults(func=cmd_access)

    acb = ac_sub.add_parser("build", help="build the Content Pack owned by one role or every role")
    acb.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    acb.add_argument("--store", help="pack store directory (default: <config-dir>/packs)")
    acb.add_argument("--role", help="role to build")
    acb.add_argument("--all", action="store_true", help="build every role in the access policy")
    acb.add_argument(
        "--index",
        choices=("none", "sqlite", "sqlite-simple", "zvec", "all"),
        default="sqlite",
        help="retrieval index to build with the pack (default: sqlite)",
    )
    acb.add_argument("--allow-dirty", action="store_true", help="allow a dirty vault")
    acb.add_argument("--max-age-days", type=int, help="override the pack freshness policy")
    acb.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    acb.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    acb.set_defaults(func=cmd_access)

    acs = ac_sub.add_parser("search", help="gateway: search every pack granted to the token")
    acs.add_argument("query", help="search query")
    acs.add_argument("--token", help="bearer token (default: $GRAPH_WIKI_ACCESS_TOKEN)")
    acs.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    acs.add_argument("--store", help="pack store directory (default: <config-dir>/packs)")
    acs.add_argument(
        "--engine",
        choices=("sqlite", "sqlite-simple", "zvec"),
        help="index engine (default: auto)",
    )
    acs.add_argument("--topk", type=int, default=10, help="number of chunks to return (default: 10)")
    acs.add_argument("--operator", choices=("AND", "OR", "and", "or"), default="AND")
    acs.add_argument(
        "--role",
        help="narrow the search to one role granted to the token",
    )
    acs.add_argument(
        "--skip-drift-check",
        action="store_true",
        help="skip the live-vault fingerprint check (policy is still verified)",
    )
    acs.add_argument("--json", action="store_true", help="emit machine-readable JSON (the default)")
    acs.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    acs.set_defaults(func=cmd_access)

    acr = ac_sub.add_parser("resolve", help="show the principal, roles, and packs a token resolves to")
    acr.add_argument("--token", help="bearer token (default: $GRAPH_WIKI_ACCESS_TOKEN)")
    acr.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    acr.add_argument("--store", help="pack store directory (default: <config-dir>/packs)")
    acr.add_argument("--skip-drift-check", action="store_true", help="skip the live-vault check")
    acr.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    acr.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    acr.set_defaults(func=cmd_access)

    acst = ac_sub.add_parser("status", help="report every role, its pack, and whether it is current")
    acst.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    acst.add_argument("--store", help="pack store directory (default: <config-dir>/packs)")
    acst.add_argument(
        "--strict",
        action="store_true",
        help="exit non-zero when any role is unbuilt or stale",
    )
    acst.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    acst.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    acst.set_defaults(func=cmd_access)

    aca = ac_sub.add_parser("audit", help="print recent gateway access records")
    aca.add_argument("--limit", type=int, default=50, help="number of records (default: 50)")
    aca.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    aca.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    aca.set_defaults(func=cmd_access)

    aci2 = ac_sub.add_parser("inventory", help="list every page the token's roles can read")
    aci2.add_argument("--token", help="bearer token (default: $GRAPH_WIKI_ACCESS_TOKEN)")
    aci2.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    aci2.add_argument("--store", help="pack store directory (default: <config-dir>/packs)")
    aci2.add_argument("--limit", type=int, default=200, help="maximum rows to return (default: 200)")
    aci2.add_argument("--offset", type=int, default=0, help="rows to skip")
    aci2.add_argument("--skip-drift-check", action="store_true", help="skip the live-vault check")
    aci2.add_argument("--json", action="store_true", help="emit machine-readable JSON (the default)")
    aci2.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    aci2.set_defaults(func=cmd_access)

    acp = ac_sub.add_parser("page", help="read one page from the token's role packs")
    acp.add_argument("path", help="vault-relative page path, e.g. concepts/retention.md")
    acp.add_argument("--token", help="bearer token (default: $GRAPH_WIKI_ACCESS_TOKEN)")
    acp.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    acp.add_argument("--store", help="pack store directory (default: <config-dir>/packs)")
    acp.add_argument("--skip-drift-check", action="store_true", help="skip the live-vault check")
    acp.add_argument("--json", action="store_true", help="emit machine-readable JSON (the default)")
    acp.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    acp.set_defaults(func=cmd_access)

    act = ac_sub.add_parser("token", help="create, revoke, or list principal tokens")
    act_sub = act.add_subparsers(dest="token_cmd")
    actc = act_sub.add_parser("create", help="create a principal and print its token once")
    actc.add_argument("--name", required=True, help="principal name")
    actc.add_argument(
        "--role",
        action="append",
        required=True,
        metavar="NAME",
        help="role from _meta/access-policy.json (repeatable for multi-role principals)",
    )
    actc.add_argument("--vault", help="override OBSIDIAN_VAULT_PATH")
    actc.add_argument("--vault-id", help="pin the token to one vault id")
    actc.add_argument("--replace", action="store_true", help="replace an existing principal")
    actc.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    actc.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    actc.set_defaults(func=cmd_access)

    actr = act_sub.add_parser("revoke", help="revoke a principal token")
    actr.add_argument("--name", required=True, help="principal name")
    actr.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    actr.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    actr.set_defaults(func=cmd_access)

    actl = act_sub.add_parser("list", help="list principals without token hashes")
    actl.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    actl.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    actl.set_defaults(func=cmd_access)

    return p


def cmd_validate(args: argparse.Namespace) -> int:
    """Validate frontmatter completeness for recently written wiki pages."""
    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, _config, _config_source = context

    if args.pages:
        page_paths = args.pages
    elif args.from_stdin:
        raw = sys.stdin.read()
        try:
            page_paths = json.loads(raw)
        except json.JSONDecodeError:
            page_paths = [line.strip() for line in raw.splitlines() if line.strip()]
    else:
        print("error: pass --pages or --from-stdin", file=sys.stderr)
        return 1

    report = validate_vault_pages(vault, page_paths)
    if args.json:
        if args.pretty:
            print(json.dumps(report, indent=2))
        else:
            print(json.dumps(report))
    else:
        print_report(report)

    if report["status"] == "fail":
        return 1
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    """Audit source→page completeness against the manifest."""
    context = _resolve_schema_command_context(args.vault)
    if context is None:
        return 1
    vault, _config, _config_source = context

    source_paths = args.sources if args.sources else None
    if source_paths is None and args.from_stdin:
        raw = sys.stdin.read()
        try:
            source_paths = json.loads(raw)
        except json.JSONDecodeError:
            source_paths = [line.strip() for line in raw.splitlines() if line.strip()]

    report = verify_completeness(vault, source_paths=source_paths)
    if args.json:
        if args.pretty:
            print(json.dumps(report, indent=2))
        else:
            print(json.dumps(report))
    else:
        print_verify_report(report)

    if report["status"] == "fail":
        return 1
    return 0


def cmd_verify_sections(args: argparse.Namespace) -> int:
    """Emit a section-coverage checklist from a PageIndex structure JSON."""
    report = verify_sections(args.structure, produced_pages=args.pages)
    if args.json:
        if args.pretty:
            print(json.dumps(report, indent=2))
        else:
            print(json.dumps(report))
    else:
        print_sections_report(report)

    if report.get("status") == "fail":
        return 1
    return 0


def _add_setup_args(sp: argparse.ArgumentParser) -> None:
    sp.add_argument(
        "--vault",
        metavar="PATH",
        help="path to your Obsidian vault (interactive default: current directory)",
    )
    sp.add_argument(
        "--project",
        nargs="?",
        const="",
        default=None,
        metavar="DIR",
        help="install selected-agent skills + bootstrap files into DIR "
        "(default: current directory)",
    )
    sp.add_argument(
        "--project-only",
        action="store_true",
        help="deprecated compatibility flag; setup is always project-local",
    )
    sp.add_argument(
        "--force",
        action="store_true",
        help="re-run setup even when a previous setup is detected; the existing "
        "config is backed up to config.bak before managed keys change",
    )
    sp.add_argument(
        "--skills-only",
        action="store_true",
        help="install skills without reading or modifying config, a vault, or integrations",
    )
    sp.add_argument(
        "--copy",
        action="store_true",
        help="copy skill files instead of symlinking (the default on Windows)",
    )
    sp.add_argument(
        "--agent",
        action="append",
        metavar="NAME",
        help="install skills for this agent; repeat, use commas, or pass 'all'/'none'",
    )
    sp.add_argument(
        "--list-agents",
        action="store_true",
        help="list selectable agent skill targets and exit",
    )
    sp.add_argument(
        "--knowledge-pack",
        metavar="NAME",
        help="use a Knowledge Pack (Profile + Layout; run with --list-knowledge-packs to see options)",
    )
    sp.add_argument(
        "--list-knowledge-packs",
        action="store_true",
        help="list available Knowledge Packs and exit",
    )
    sp.add_argument(
        "--refresh-knowledge-pack-marker",
        action="store_true",
        help="refresh hashes for the same Knowledge Pack name; cannot switch Packs",
    )
    sp.add_argument(
        "--remote",
        metavar="URL",
        help="GitHub (or any git host) repo URL for vault sync — skips the interactive "
        "prompt and configures it non-interactively (see also: graph-wiki sync-setup)",
    )


def _pack_store(value: str | None) -> Path:
    from graph_wiki import pack as pack_mod

    return Path(value).expanduser().resolve() if value else pack_mod.default_store()


def _pack_vault_id(args: argparse.Namespace) -> tuple[str | None, Path | None]:
    from graph_wiki import pack as pack_mod

    explicit = getattr(args, "vault_id", None)
    if explicit:
        return explicit, None
    vault = _resolve_command_vault(getattr(args, "vault", None))
    if vault is None:
        return None, None
    return pack_mod.vault_identity(vault, pack_mod.load_policy(vault)), vault


def _resolve_pack_arg(args: argparse.Namespace) -> Path:
    from graph_wiki import pack as pack_mod

    selector = getattr(args, "pack", None)
    if selector and Path(selector).expanduser().is_dir():
        return pack_mod.resolve_pack(selector)
    channel = getattr(args, "channel", None) or pack_mod.DEFAULT_CHANNEL
    vault_id, vault = _pack_vault_id(args)
    if vault_id is None:
        raise pack_mod.PackError("pass --vault or --vault-id to resolve a pack")
    return pack_mod.resolve_pack(
        selector,
        store=_pack_store(getattr(args, "store", None)),
        vault_id=vault_id,
        vault=vault,
        channel=channel,
    )


def _emit_pack(payload: object, args: argparse.Namespace) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))


def cmd_pack(args: argparse.Namespace) -> int:
    handlers = {
        "build": _cmd_pack_build,
        "verify": _cmd_pack_verify,
        "list": _cmd_pack_list,
        "show": _cmd_pack_show,
        "diff": _cmd_pack_diff,
        "status": _cmd_pack_status,
        "materialize": _cmd_pack_materialize,
        "search": _cmd_pack_search,
        "compare": _cmd_pack_compare,
        "eval": _cmd_pack_eval,
    }
    handler = handlers.get(getattr(args, "pack_cmd", None))
    if handler is None:
        print("usage: graph-wiki pack {build,verify,list,show,diff,status,materialize,search}", file=sys.stderr)
        return 2
    return handler(args)


def _cmd_pack_build(args: argparse.Namespace) -> int:
    from graph_wiki import pack as pack_mod
    from graph_wiki import pack_index

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    store = _pack_store(args.store)
    try:
        manifest = pack_mod.build_pack(
            vault,
            store=store,
            channel=args.channel,
            allow_dirty=args.allow_dirty,
            max_age_days=args.max_age_days,
            visibility_filter=args.visibility_filter,
            version=args.version,
        )
        pack_dir = pack_mod.resolve_pack(None, store=store, vault=vault, channel=args.channel)
    except pack_mod.PackError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    indexes: dict[str, object] = {}
    warnings: list[str] = []
    if args.index != "none":
        if args.index == "all":
            requested = ["sqlite", "sqlite-simple", "zvec"]
        elif args.index == "sqlite" and args.tokenizer:
            requested = ["sqlite-simple" if args.tokenizer == "simple" else "sqlite"]
        else:
            requested = [args.index]
        for engine in requested:
            try:
                indexes[engine] = pack_index.build_index(pack_dir, engine)
            except pack_index.PackIndexError as exc:
                if args.index == "all":
                    warnings.append(f"{engine}: {exc}")
                else:
                    print(f"error: {exc}", file=sys.stderr)
                    return 1
    payload = {
        "manifest": manifest,
        "pack_dir": str(pack_dir),
        "indexes": indexes,
        "warnings": warnings,
    }
    if args.json:
        _emit_pack(payload, args)
    else:
        counts = manifest.get("counts", {})
        print(f"pack v{manifest['version']} {manifest['pack_id']}  pages={counts.get('pages', 0)} stale={counts.get('stale', 0)}")
        print(f"path: {pack_dir}")
        for engine, meta in indexes.items():
            print(f"index[{engine}]: {meta['index_id']}  chunks={meta.get('counts', {}).get('chunks', 0)}")
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
    return 0


def _cmd_pack_verify(args: argparse.Namespace) -> int:
    from graph_wiki import pack as pack_mod

    try:
        report = pack_mod.verify_pack(_resolve_pack_arg(args))
    except pack_mod.PackError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _emit_pack(report, args)
    else:
        status = "OK" if report["ok"] else "FAILED"
        print(f"{status} pack v{report.get('version')} {report.get('pack_id')}")
        for error in report["errors"]:
            print(f"- {error}")
    return 0 if report["ok"] else 1


def _cmd_pack_list(args: argparse.Namespace) -> int:
    from graph_wiki import pack as pack_mod

    vault_id, _vault = _pack_vault_id(args)
    if vault_id is None:
        return 1
    try:
        rows = pack_mod.list_packs(_pack_store(args.store), vault_id)
    except pack_mod.PackError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _emit_pack({"vault_id": vault_id, "packs": rows}, args)
    else:
        for row in rows:
            counts = row.get("counts", {})
            print(f"v{row['version']}\t{row['pack_id']}\tpages={counts.get('pages', 0)}\t{row.get('created_at', '')}")
    return 0


def _cmd_pack_show(args: argparse.Namespace) -> int:
    from graph_wiki import pack as pack_mod

    try:
        manifest = pack_mod.load_manifest(_resolve_pack_arg(args))
    except pack_mod.PackError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _emit_pack(manifest, args)
    else:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


def _cmd_pack_diff(args: argparse.Namespace) -> int:
    from graph_wiki import pack as pack_mod

    before_arg = Path(args.before).expanduser()
    after_arg = Path(args.after).expanduser()
    try:
        if before_arg.is_dir() and after_arg.is_dir():
            before = pack_mod.resolve_pack(before_arg)
            after = pack_mod.resolve_pack(after_arg)
        else:
            vault_id, vault = _pack_vault_id(args)
            if vault_id is None:
                return 1
            store = _pack_store(args.store)
            before = pack_mod.resolve_pack(args.before, store=store, vault_id=vault_id, vault=vault)
            after = pack_mod.resolve_pack(args.after, store=store, vault_id=vault_id, vault=vault)
        report = pack_mod.diff_packs(before, after)
    except pack_mod.PackError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _emit_pack(report, args)
    else:
        print(f"added={report['counts']['added']} updated={report['counts']['updated']} removed={report['counts']['removed']}")
        for label in ("added", "updated", "removed"):
            for path in report[label]:
                print(f"{label[0].upper()}\t{path}")
    return 0


def _cmd_pack_status(args: argparse.Namespace) -> int:
    from graph_wiki import pack as pack_mod

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    try:
        report = pack_mod.status(
            vault,
            store=_pack_store(args.store),
            channel=args.channel,
            pinned=args.pinned,
        )
    except pack_mod.PackError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _emit_pack(report, args)
    else:
        print(f"vault: {report['vault_id']}  channel: {report['channel']}")
        print(f"current: v{report['version']} {report['pack_id']}")
        print(f"latest: v{report['latest_version']}  pinned: {report['pinned_version']}")
        drift = report["drift"]
        print(f"drift: changed={len(drift['changed'])} missing={len(drift['missing'])}")
        for path in drift["changed"]:
            print(f"C\t{path}")
        for path in drift["missing"]:
            print(f"M\t{path}")
    return 0


def _cmd_pack_materialize(args: argparse.Namespace) -> int:
    from graph_wiki import pack as pack_mod

    try:
        result = pack_mod.materialize(_resolve_pack_arg(args), Path(args.dest), force=args.force)
    except pack_mod.PackError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _emit_pack(result, args)
    else:
        print(f"materialized {result['pages']} pages to {result['destination']} ({result['pack_id']})")
    return 0


def _cmd_pack_search(args: argparse.Namespace) -> int:
    from graph_wiki import pack_index

    try:
        pack_dir = _resolve_pack_arg(args)
        result = pack_index.search_index(
            pack_dir,
            args.query,
            engine=args.engine,
            topk=args.topk,
            operator=args.operator,
            include_archived=args.include_archived,
            include_expired=args.include_expired,
            group_pages=not args.chunks,
        )
    except pack_index.PackIndexError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    vault, config, _source = resolve_vault_binding(getattr(args, "vault", None))
    if vault is not None:
        from graph_wiki.ops import record_retrieval

        record_retrieval(
            vault,
            [str(item.get("path", "")) for item in result.get("results", [])],
            "pack-search",
            config=config,
        )
    if args.json:
        _emit_pack(result, args)
    else:
        for item in result["results"]:
            stale = " stale" if item.get("stale") else ""
            heading = f" > {item['heading']}" if item.get("heading") else ""
            print(f"{item['score']:.4f}\t{item['path']}{heading}\tL{item['line_start']}{stale}")
    return 0


def _cmd_pack_compare(args: argparse.Namespace) -> int:
    from graph_wiki import pack_index

    try:
        pack_dir = _resolve_pack_arg(args)
        engines = pack_index.available_indexes(pack_dir)
        if not engines:
            raise pack_index.PackIndexError("pack has no indexes; build them first")
        comparison: dict[str, object] = {}
        for engine in ("sqlite", "sqlite-simple", "zvec"):
            if engine not in engines:
                continue
            started = time.perf_counter()
            pack_index.search_index(
                pack_dir,
                args.query,
                engine=engine,
                topk=args.topk,
                operator=args.operator,
            )
            cold_ms = round((time.perf_counter() - started) * 1000, 2)
            started = time.perf_counter()
            result = pack_index.search_index(
                pack_dir,
                args.query,
                engine=engine,
                topk=args.topk,
                operator=args.operator,
            )
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            comparison[engine] = {
                "cold_ms": cold_ms,
                "elapsed_ms": elapsed_ms,
                "results": result["results"],
            }
    except pack_index.PackIndexError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    path_sets = [
        {str(item["path"]) for item in payload["results"]}
        for payload in comparison.values()
    ]
    overlap = len(set.intersection(*path_sets)) if path_sets else 0
    payload = {
        "pack_dir": str(pack_dir),
        "query": args.query,
        "engines": comparison,
        "overlap": overlap,
    }
    if args.json:
        _emit_pack(payload, args)
    else:
        for engine, result in comparison.items():
            print(f"== {engine} (warm {result['elapsed_ms']}ms, cold {result['cold_ms']}ms) ==")
            for item in result["results"]:
                print(f"  {item['score']:.4f}\t{item['path']}\tL{item['line_start']}")
        print(f"overlap: {overlap}/{args.topk}")
    return 0


def _cmd_pack_eval(args: argparse.Namespace) -> int:
    from graph_wiki import pack_eval

    try:
        pack_dir = _resolve_pack_arg(args)
        query_set = pack_eval.load_query_set(Path(args.queries))
        report = pack_eval.evaluate_pack(
            pack_dir,
            query_set,
            engines=args.engine,
            k=args.k,
        )
    except pack_eval.PackEvalError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        _emit_pack(report, args)
    else:
        print(f"pack v{report['version']} {report['pack_id']}  set={report['name']}  k={report['k']}  queries={report['queries']}")
        for engine, result in report["engines"].items():
            print(
                f"{engine}: recall@{report['k']}={result['recall_at_k']:.3f} "
                f"hit={result['hit_at_k']:.3f} mrr={result['mrr_at_k']:.3f} "
                f"ndcg={result['ndcg_at_k']:.3f} "
                f"p50={result['latency_ms_p50']:.2f}ms p95={result['latency_ms_p95']:.2f}ms"
            )
    if args.fail_under_recall is not None:
        failing = [
            engine
            for engine, result in report["engines"].items()
            if result["recall_at_k"] < args.fail_under_recall
        ]
        if failing:
            print(
                f"error: recall@{report['k']} below {args.fail_under_recall}: {', '.join(failing)}",
                file=sys.stderr,
            )
            return 1
    return 0


def _access_emit(payload: object, args: argparse.Namespace) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))


def _access_token(args: argparse.Namespace) -> str:
    from graph_wiki import access as access_mod

    return args.token if getattr(args, "token", None) else os.environ.get(access_mod.TOKEN_ENV, "")


def cmd_access(args: argparse.Namespace) -> int:
    handlers = {
        "init": _cmd_access_init,
        "build": _cmd_access_build,
        "search": _cmd_access_search,
        "inventory": _cmd_access_inventory,
        "page": _cmd_access_page,
        "resolve": _cmd_access_resolve,
        "status": _cmd_access_status,
        "audit": _cmd_access_audit,
        "token": _cmd_access_token,
    }
    handler = handlers.get(getattr(args, "access_cmd", None))
    if handler is None:
        print(
            "usage: graph-wiki access {init,build,search,inventory,page,resolve,status,audit,token}",
            file=sys.stderr,
        )
        return 2
    return handler(args)


def _cmd_access_init(args: argparse.Namespace) -> int:
    from graph_wiki import access as access_mod

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    try:
        policy = access_mod.default_policy(args.role)
        path = access_mod.write_policy(vault, policy, force=args.force)
    except access_mod.AccessError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    payload = {"policy": str(path), "roles": sorted(policy["roles"])}
    if args.json:
        _access_emit(payload, args)
    else:
        print(f"wrote {path}")
        if policy["roles"]:
            print("roles: " + ", ".join(sorted(policy["roles"])))
        else:
            print("roles: (none) — add roles with `--role NAME` or edit the policy file")
        print("next: graph-wiki access build --all")
    return 0


def _cmd_access_build(args: argparse.Namespace) -> int:
    from graph_wiki import access as access_mod

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    if args.all and args.role:
        print("error: pass either --role or --all, not both", file=sys.stderr)
        return 2
    if not args.all and not args.role:
        print("error: pass --role NAME or --all", file=sys.stderr)
        return 2
    try:
        policy = access_mod.load_policy(vault)
        roles = access_mod.policy_roles(policy) if args.all else [args.role]
    except access_mod.AccessError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    results: list[dict[str, object]] = []
    failures = 0
    for role in roles:
        try:
            results.append(
                access_mod.build_role_pack(
                    vault,
                    role,
                    store=_pack_store(args.store),
                    index=args.index,
                    allow_dirty=args.allow_dirty,
                    max_age_days=args.max_age_days,
                )
            )
        except access_mod.AccessError as exc:
            failures += 1
            print(f"error: role {role}: {exc}", file=sys.stderr)
    if args.json:
        _access_emit({"vault": str(vault), "results": results, "failures": failures}, args)
    else:
        for result in results:
            print(
                f"{result['role']}\t{result['channel']}\tpack v{result['version']} "
                f"{result['pack_id']}\tvisible={result['visible_pages']} excluded={result['excluded_pages']}"
            )
            print(f"  {result['pack_dir']}")
            for engine, meta in dict(result["indexes"]).items():
                print(f"  index[{engine}]: {meta['index_id']} chunks={meta.get('counts', {}).get('chunks', 0)}")
            for warning in result["warnings"]:
                print(f"  warning: {warning}", file=sys.stderr)
            for tag in result["unknown_role_tags"]:
                print(
                    f"  warning: role tag `{tag}` matches no configured role; the page is invisible to every role",
                    file=sys.stderr,
                )
    return 1 if failures else 0


def _cmd_access_search(args: argparse.Namespace) -> int:
    from graph_wiki import access as access_mod

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    payload = access_mod.gateway_search(
        _access_token(args),
        args.query,
        vault=vault,
        store=_pack_store(args.store),
        engine=args.engine,
        topk=args.topk,
        operator=args.operator,
        skip_drift=args.skip_drift_check,
        role=args.role,
    )
    from graph_wiki.ops import record_retrieval

    record_retrieval(
        vault,
        [str(item.get("path", "")) for item in payload.get("results", [])],
        "access-search",
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


def _cmd_access_inventory(args: argparse.Namespace) -> int:
    from graph_wiki import access as access_mod

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    payload = access_mod.gateway_inventory(
        _access_token(args),
        vault=vault,
        store=_pack_store(args.store),
        skip_drift=args.skip_drift_check,
        limit=args.limit,
        offset=args.offset,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


def _cmd_access_page(args: argparse.Namespace) -> int:
    from graph_wiki import access as access_mod

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    payload = access_mod.gateway_page(
        _access_token(args),
        args.path,
        vault=vault,
        store=_pack_store(args.store),
        skip_drift=args.skip_drift_check,
    )
    from graph_wiki.ops import record_retrieval

    record_retrieval(vault, [args.path], "access-page")
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


def _cmd_access_resolve(args: argparse.Namespace) -> int:
    from graph_wiki import access as access_mod

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    policy = access_mod.load_policy(vault)
    identity = access_mod.pack_vault_id(vault)
    principal = access_mod.resolve_principal(_access_token(args), vault_id=identity)
    for role in principal["roles"]:
        access_mod.role_config(policy, role)
    packs = []
    for role in principal["roles"]:
        _pack_dir, manifest, sidecar, _snapshot = access_mod.verify_role_pack(
            vault, role, store=_pack_store(args.store), skip_drift=args.skip_drift_check
        )
        packs.append(
            {
                "role": role,
                "channel": sidecar["channel"],
                "pack_id": manifest["pack_id"],
                "pack_version": manifest["version"],
                "visible_pages": sidecar["visible_pages"],
                "excluded_pages": sidecar["excluded_pages"],
            }
        )
    payload = {
        "principal": principal["name"],
        "roles": principal["roles"],
        "vault_id": identity,
        "packs": packs,
        "drift_checked": not args.skip_drift_check,
    }
    if args.json:
        _access_emit(payload, args)
    else:
        print(f"principal: {payload['principal']}")
        print(f"roles:     {', '.join(payload['roles'])}")
        for pack in packs:
            print(
                f"  {pack['role']}: {pack['channel']} v{pack['pack_version']} "
                f"{pack['pack_id']} ({pack['visible_pages']} visible)"
            )
    return 0


def _cmd_access_status(args: argparse.Namespace) -> int:
    from graph_wiki import access as access_mod

    vault = _resolve_command_vault(args.vault)
    if vault is None:
        return 1
    report = access_mod.role_status(vault, store=_pack_store(args.store))
    healthy = all(
        entry.get("built") and entry.get("policy_current") and entry.get("content_current")
        for entry in report["roles"]
    )
    if args.json:
        _access_emit(report, args)
        return 1 if args.strict and not healthy else 0
    print(f"vault:  {report['vault_id']}")
    print(f"policy: {report['policy_sha256']}")
    for entry in report["roles"]:
        state = "not built"
        if entry.get("built"):
            state = (
                f"v{entry['version']} policy={'current' if entry.get('policy_current') else 'stale'} "
                f"content={'current' if entry.get('content_current') else 'stale'}"
            )
        detail = f"{entry['visible_pages']} visible / {entry['excluded_pages']} excluded"
        print(f"{entry['role']}\t{entry['channel']}\t{state}\t{detail}")
        if entry.get("error"):
            print(f"  error: {entry['error']}", file=sys.stderr)
        for tag in entry.get("unknown_role_tags", []):
            print(f"  warning: role tag `{tag}` matches no configured role", file=sys.stderr)
    return 1 if args.strict and not healthy else 0


def _cmd_access_audit(args: argparse.Namespace) -> int:
    from graph_wiki import access as access_mod

    rows = access_mod.read_audit(args.limit)
    if args.json:
        _access_emit(rows, args)
        return 0
    for row in rows:
        principal = row.get("principal", "-")
        role_list = row.get("roles") or ([row["role"]] if row.get("role") else [])
        roles = ",".join(role_list) or "-"
        detail = row.get("query") or row.get("path") or ""
        print(
            f"{row.get('ts', '-')}\t{row.get('outcome', '-')}\t{principal}\t{roles}\t"
            f"{row.get('count', '-')}\t{detail}"
        )
    if not rows:
        print(f"no access records in {access_mod.audit_file()}")
    return 0


def _cmd_access_token(args: argparse.Namespace) -> int:
    from graph_wiki import access as access_mod

    action = getattr(args, "token_cmd", None)
    if action == "create":
        vault = _resolve_command_vault(args.vault)
        if vault is None:
            return 1
        policy = access_mod.load_policy(vault)
        for role in args.role:
            access_mod.role_config(policy, role)
        token, record = access_mod.create_token(
            args.name, args.role, vault_id=args.vault_id, replace=args.replace
        )
        if args.json:
            _access_emit({"token": token, "principal": record}, args)
        else:
            print(token)
            print(
                f"principal {record['name']} -> roles {', '.join(record['roles'])}; "
                "store this token now, only its hash was saved",
                file=sys.stderr,
            )
        return 0
    if action == "revoke":
        record = access_mod.revoke_token(args.name)
        if args.json:
            _access_emit(record, args)
        else:
            print(f"revoked {record['name']} at {record['revoked_at']}")
        return 0
    if action == "list":
        rows = access_mod.list_principals()
        if args.json:
            _access_emit(rows, args)
        else:
            for row in rows:
                state = "revoked" if row.get("revoked_at") else "active"
                roles = ",".join(row.get("roles", []))
                print(f"{row['name']}\t{roles}\t{state}\t{row.get('created_at')}")
        return 0
    print("usage: graph-wiki access token {create,revoke,list}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    # No subcommand → default to `setup` (the common case).
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help", "-V", "--version")):
        argv = ["setup", *argv]
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    # Warn about stale installs on every command except `setup` (which fixes it),
    # `info` (which calls _check_stale itself with richer output), `doctor`, and
    # `serve` (which does not use the installed skills).
    if getattr(args, "command", None) not in ("setup", "info", "doctor", "serve", "access", None):
        _check_stale()
    try:
        return args.func(args)
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
