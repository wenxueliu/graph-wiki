from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import graph_wiki.cli as cli
import pytest


def setup_args(**overrides) -> Namespace:
    values = {
        "list_knowledge_packs": False,
        "list_agents": False,
        "project_only": True,
        "project": None,
        "copy": True,
        "skills_only": False,
        "agent": ["claude"],
        "vault": None,
        "knowledge_pack": "default",
        "refresh_knowledge_pack_marker": False,
        "remote": None,
        "force": False,
    }
    values.update(overrides)
    return Namespace(**values)


def isolate_setup_side_effects(monkeypatch, vault: Path, tmp_path: Path) -> None:
    monkeypatch.setattr(
        cli, "GLOBAL_CONFIG_DIR", tmp_path / "home" / ".graph-wiki"
    )
    monkeypatch.setattr(cli, "resolve_vault_path", lambda _vault, **_kwargs: str(vault))
    monkeypatch.setattr(cli, "write_config", lambda _vault, _pack, **_kwargs: None)
    monkeypatch.setattr(
        cli, "ensure_global_writing_profile", lambda **_kwargs: tmp_path / "WRITING.md"
    )
    monkeypatch.setattr(cli, "_maybe_configure_sync", lambda _vault, _remote: False)
    monkeypatch.setattr(
        cli,
        "compile_context_snapshot",
        lambda _vault, _pack, *, source_cwd, bindings: _vault / "_meta/context/wiki-context.json",
    )


def test_setup_skills_only_project_install_does_not_resolve_vault(
    tmp_path: Path,
    monkeypatch,
) -> None:
    installed: list[tuple[Path, str]] = []

    def fail_resolve(_vault: str | None, **_kwargs: object) -> str:
        raise AssertionError("skills-only setup must not resolve a vault")

    monkeypatch.setattr(cli, "resolve_vault_path", fail_resolve)
    monkeypatch.setattr(
        cli,
        "install_project",
        lambda path, mode, agents: installed.append((path, mode, agents)) or set(agents),
    )
    monkeypatch.setattr(cli, "list_skills", lambda: ["wiki-setup"])

    result = cli.cmd_setup(
        setup_args(project=str(tmp_path), skills_only=True, knowledge_pack=None)
    )

    assert result == 0
    assert installed == [(tmp_path.resolve(), "copy", ("claude",))]


def test_setup_skills_only_defaults_to_command_directory_without_global_install(
    tmp_path: Path,
    monkeypatch,
) -> None:
    installed: list[tuple[Path, str, tuple[str, ...]]] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        cli,
        "install_project",
        lambda path, mode, agents: installed.append((path, mode, agents)) or set(agents),
    )

    result = cli.cmd_setup(
        setup_args(
            project=None,
            project_only=False,
            skills_only=True,
            knowledge_pack=None,
            agent=["codex,gemini"],
        )
    )

    assert result == 0
    assert installed == [(tmp_path.resolve(), "copy", ("codex", "gemini"))]


def test_setup_skills_only_requires_agent_selection(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(
        cli,
        "install_project",
        lambda *_args, **_kwargs: pytest.fail("install must not run without a selection"),
    )

    result = cli.cmd_setup(
        setup_args(project=str(tmp_path), skills_only=True, agent=None, knowledge_pack=None)
    )

    assert result == 2


def test_setup_parser_accepts_skills_only_and_marker_refresh() -> None:
    args = cli.build_parser().parse_args(
        [
            "setup",
            "--project",
            ".",
            "--project-only",
            "--skills-only",
            "--copy",
            "--agent",
            "claude,codex",
        ]
    )

    assert args.skills_only is True
    assert args.project_only is True
    assert args.copy is True
    assert args.agent == ["claude,codex"]

    refresh_args = cli.build_parser().parse_args(
        [
            "setup",
            "--vault",
            "/tmp/vault",
            "--knowledge-pack",
            "default",
            "--refresh-knowledge-pack-marker",
        ]
    )
    assert refresh_args.knowledge_pack == "default"
    assert refresh_args.refresh_knowledge_pack_marker is True


def test_setup_agent_selection_has_no_noninteractive_default(monkeypatch) -> None:
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)

    assert cli._select_setup_agents(None) == ()
    assert cli._parse_setup_agents(["claude,codex", "pi"]) == ("claude", "codex", "pi")
    assert cli._parse_setup_agents(["all"]) == cli.SETUP_AGENT_NAMES


def test_all_setup_agents_are_project_scoped() -> None:
    assert {scope for _name, _label, scope in cli.SETUP_AGENTS} == {"project"}


def test_interactive_agent_selection_supports_multiple_choices(monkeypatch) -> None:
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "1,4,13")

    assert cli._select_setup_agents(None) == ("claude", "codex", "pi")


def test_noninteractive_setup_requires_explicit_agent_choice(monkeypatch) -> None:
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)

    result = cli.cmd_setup(setup_args(agent=None, skills_only=False))

    assert result == 2


def test_noninteractive_setup_requires_explicit_layout_choice(monkeypatch) -> None:
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)

    result = cli.cmd_setup(setup_args(knowledge_pack=None, skills_only=False))

    assert result == 2


def test_interactive_knowledge_pack_selection_is_single_choice(monkeypatch, capsys) -> None:
    answers = iter(("default,book-knowledge", "2"))
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    selected = cli._select_setup_knowledge_pack(None)

    assert selected == "default"
    assert "single-choice" in capsys.readouterr().out


def test_setup_agent_selection_rejects_unknown_or_mixed_sentinels() -> None:
    with pytest.raises(ValueError, match="unknown agent"):
        cli._parse_setup_agents(["claude,unknown"])
    with pytest.raises(ValueError, match="cannot be combined"):
        cli._parse_setup_agents(["all", "claude"])
    with pytest.raises(ValueError, match="cannot be combined"):
        cli._parse_setup_agents(["none", "claude"])


def test_install_skills_preserves_directory_level_link_to_canonical_source(
    monkeypatch, tmp_path: Path,
) -> None:
    source = tmp_path / "canonical-skills"
    skill = source / "example"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Example\n", encoding="utf-8")
    target = tmp_path / "project" / ".claude" / "skills"
    target.parent.mkdir(parents=True)
    target.symlink_to(source, target_is_directory=True)
    monkeypatch.setattr(cli, "skills_dir", lambda: source)

    installed = cli.install_skills(target, "project Claude", mode="symlink")

    assert installed == 1
    assert skill.is_dir()
    assert not skill.is_symlink()
    assert (target / "example" / "SKILL.md").read_text(encoding="utf-8") == "# Example\n"


def test_install_skills_rejects_target_inside_canonical_source(
    monkeypatch, tmp_path: Path,
) -> None:
    source = tmp_path / "canonical-skills"
    (source / "example").mkdir(parents=True)
    monkeypatch.setattr(cli, "skills_dir", lambda: source)

    with pytest.raises(RuntimeError, match="inside canonical source"):
        cli.install_skills(source / "nested", "unsafe target", mode="symlink")


def test_install_skills_ignores_invalid_source_directory_and_removes_its_link(
    monkeypatch, tmp_path: Path,
) -> None:
    source = tmp_path / "canonical-skills"
    valid = source / "valid"
    valid.mkdir(parents=True)
    (valid / "SKILL.md").write_text("# Valid\n", encoding="utf-8")
    invalid = source / "removed-skill"
    invalid.mkdir()
    target = tmp_path / "agent-skills"
    target.mkdir()
    stale_link = target / invalid.name
    stale_link.symlink_to(invalid, target_is_directory=True)
    monkeypatch.setattr(cli, "skills_dir", lambda: source)

    installed = cli.install_skills(target, "test agent", mode="symlink")

    assert installed == 1
    assert (target / "valid" / "SKILL.md").is_file()
    assert not stale_link.is_symlink()


def test_install_skills_removes_link_to_deleted_canonical_skill(
    monkeypatch, tmp_path: Path,
) -> None:
    source = tmp_path / "canonical-skills"
    valid = source / "valid"
    valid.mkdir(parents=True)
    (valid / "SKILL.md").write_text("# Valid\n", encoding="utf-8")
    target = tmp_path / "agent-skills"
    target.mkdir()
    stale_link = target / "deleted-skill"
    stale_link.symlink_to(source / "deleted-skill", target_is_directory=True)
    monkeypatch.setattr(cli, "skills_dir", lambda: source)

    cli.install_skills(target, "test agent", mode="symlink")

    assert not stale_link.is_symlink()


def test_list_skills_only_returns_directories_with_skill_marker(
    monkeypatch, tmp_path: Path,
) -> None:
    source = tmp_path / "skills"
    (source / "valid").mkdir(parents=True)
    (source / "valid" / "SKILL.md").write_text("# Valid\n", encoding="utf-8")
    (source / "empty").mkdir()
    monkeypatch.setattr(cli, "skills_dir", lambda: source)

    assert cli.list_skills() == ["valid"]


def test_project_skill_install_only_targets_selected_agents(
    monkeypatch, tmp_path: Path,
) -> None:
    installed: list[tuple[Path, str]] = []
    monkeypatch.setattr(
        cli,
        "install_skills",
        lambda target, _label, **kwargs: installed.append(
            (target, kwargs.get("mode", "symlink"))
        )
        or 1,
    )
    monkeypatch.setattr(cli, "bootstrap_dir", lambda: None)

    result = cli.install_project(tmp_path, "copy", ("cursor", "kiro"))

    assert result == {"cursor", "kiro"}
    assert installed == [
        (tmp_path / ".cursor/skills", "copy"),
        (tmp_path / ".kiro/skills", "copy"),
        (tmp_path / ".agents/skills", "copy"),
    ]


def test_project_skill_install_supports_all_agents_and_deduplicates_shared_dir(
    monkeypatch,
    tmp_path: Path,
) -> None:
    installed: list[Path] = []
    monkeypatch.setattr(
        cli,
        "install_skills",
        lambda target, _label, **_kwargs: installed.append(target) or 1,
    )
    monkeypatch.setattr(cli, "bootstrap_dir", lambda: None)

    result = cli.install_project(tmp_path, "copy", cli.SETUP_AGENT_NAMES)

    assert result == set(cli.SETUP_AGENT_NAMES)
    assert installed == [
        tmp_path / ".claude/skills",
        tmp_path / ".cursor/skills",
        tmp_path / ".windsurf/skills",
        tmp_path / ".pi/skills",
        tmp_path / ".cac/skills",
        tmp_path / ".kiro/skills",
        tmp_path / ".agents/skills",
    ]


def test_install_project_uses_relative_links_for_source_checkout(
    monkeypatch, tmp_path: Path,
) -> None:
    skills = tmp_path / ".skills"
    skills.mkdir()
    monkeypatch.setattr(cli, "skills_dir", lambda: skills)
    monkeypatch.setattr(cli, "bootstrap_dir", lambda: None)
    monkeypatch.setattr(cli, "_is_linked_skill_mirror", lambda *_args: True)
    calls: list[tuple[Path, str]] = []
    monkeypatch.setattr(
        cli,
        "install_skills",
        lambda target, _label, **kwargs: calls.append(
            (target, kwargs.get("mode", "symlink"))
        )
        or 1,
    )

    cli.install_project(tmp_path, "symlink", ("claude",))
    assert calls == [(tmp_path / ".claude/skills", "relative")]

    project = tmp_path / "project"
    project.mkdir()
    calls.clear()
    cli.install_project(project, "symlink", ("claude",))
    assert calls == [(project / ".claude/skills", "symlink")]


def test_install_skills_relative_mode_creates_relative_link(
    monkeypatch, tmp_path: Path,
) -> None:
    source = tmp_path / ".skills" / "demo"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")
    monkeypatch.setattr(cli, "skills_dir", lambda: source.parent)

    target = tmp_path / ".claude" / "skills"
    cli.install_skills(target, "test", mode="relative")

    link = target / "demo"
    assert link.is_symlink()
    assert not link.readlink().is_absolute()
    assert (link / "SKILL.md").is_file()


def test_generic_skills_are_copied_even_when_other_targets_are_symlinks(
    monkeypatch, tmp_path: Path,
) -> None:
    installed: list[tuple[Path, str]] = []
    monkeypatch.setattr(
        cli,
        "install_skills",
        lambda target, _label, **kwargs: installed.append(
            (target, kwargs.get("mode", "symlink"))
        )
        or 1,
    )
    monkeypatch.setattr(cli, "bootstrap_dir", lambda: None)

    cli.install_project(tmp_path, "symlink", ("claude",))

    assert installed == [
        (tmp_path / ".claude/skills", "symlink"),
        (tmp_path / ".agents/skills", "copy"),
    ]


def test_existing_generic_skills_mirror_is_left_untouched(
    monkeypatch, tmp_path: Path,
) -> None:
    source = tmp_path / ".skills"
    (source / "alpha").mkdir(parents=True)
    (source / "alpha" / "SKILL.md").write_text("alpha\n", encoding="utf-8")
    project = tmp_path / "project"
    generic = project / ".agents/skills"
    generic.mkdir(parents=True)
    (generic / "alpha").symlink_to(source / "alpha")
    installed: list[Path] = []
    monkeypatch.setattr(cli, "skills_dir", lambda: source)
    monkeypatch.setattr(
        cli,
        "install_skills",
        lambda target, _label, **_kwargs: installed.append(target) or 1,
    )
    monkeypatch.setattr(cli, "bootstrap_dir", lambda: None)

    cli.install_project(project, "symlink", ("codex",))

    assert generic not in installed


def test_project_bootstrap_only_targets_selected_agents(
    monkeypatch, tmp_path: Path,
) -> None:
    boot = tmp_path / "bootstrap"
    for source, _destination in cli.BOOTSTRAP_FILES:
        path = boot / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"bootstrap: {source}\n", encoding="utf-8")
    project = tmp_path / "project"
    monkeypatch.setattr(cli, "bootstrap_dir", lambda: boot)
    monkeypatch.setattr(cli, "install_skills", lambda *_args, **_kwargs: 1)

    result = cli.install_project(project, "copy", ("claude",))

    assert result == {"claude"}
    assert (project / "AGENTS.md").is_file()
    assert (project / "CLAUDE.md").exists()
    assert not (project / "GEMINI.md").exists()
    assert not (project / ".hermes.md").exists()
    for _source, destination in cli.BOOTSTRAP_FILES[1:]:
        assert not (project / destination).exists()


def test_project_bootstrap_supports_multiple_selected_agents(
    monkeypatch, tmp_path: Path,
) -> None:
    boot = tmp_path / "bootstrap"
    for source, _destination in cli.BOOTSTRAP_FILES:
        path = boot / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"bootstrap: {source}\n", encoding="utf-8")
    project = tmp_path / "project"
    monkeypatch.setattr(cli, "bootstrap_dir", lambda: boot)
    monkeypatch.setattr(cli, "install_skills", lambda *_args, **_kwargs: 1)

    cli.install_project(project, "copy", ("cursor", "gemini"))

    assert (project / ".cursor/rules/graph-wiki.mdc").is_file()
    assert (project / "GEMINI.md").exists()
    assert not (project / ".windsurf/rules/graph-wiki.md").exists()
    assert not (project / "CLAUDE.md").exists()


def test_vault_argument_is_resolved_to_an_absolute_path(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    resolved = cli.resolve_vault_path("~/wiki-vault")

    assert resolved == str((Path.home() / "wiki-vault").resolve())
    assert Path(resolved).is_absolute()


def test_artifacts_create_uses_unique_invocation_directories(tmp_path: Path) -> None:
    first = cli.create_artifacts_run("wiki-ingest", base_dir=tmp_path)
    second = cli.create_artifacts_run("wiki-ingest", base_dir=tmp_path)

    assert first["run_id"] != second["run_id"]
    assert first["artifacts_dir"] != second["artifacts_dir"]
    for result in (first, second):
        artifacts_dir = Path(str(result["artifacts_dir"]))
        assert artifacts_dir.is_dir()
        assert artifacts_dir.parent == tmp_path.resolve()
        assert result["run_id"] == artifacts_dir.name


def test_artifacts_create_rejects_unsafe_workflow_name(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="workflow"):
        cli.create_artifacts_run("../wiki-ingest", base_dir=tmp_path)


def test_interactive_setup_vault_defaults_to_current_directory(
    tmp_path: Path, monkeypatch,
) -> None:
    prompts: list[str] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt: prompts.append(prompt) or "",
    )

    resolved = cli._select_setup_vault(None)

    assert resolved == str(tmp_path.resolve())
    assert str(tmp_path.resolve()) in prompts[0]


def test_interactive_setup_vault_accepts_user_input(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "my-vault")

    assert cli._select_setup_vault(None) == str((tmp_path / "my-vault").resolve())


def test_project_setup_copies_packaged_env_template_only_when_missing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    template = tmp_path / "packaged.env.example"
    template.write_text("OBSIDIAN_VAULT_PATH=\n", encoding="utf-8")
    project = tmp_path / "project"
    monkeypatch.setattr(cli, "_env_example_path", lambda: template)

    assert cli.ensure_project_env(project) is True
    assert (project / ".env").read_text(encoding="utf-8") == template.read_text(encoding="utf-8")

    (project / ".env").write_text("OBSIDIAN_VAULT_PATH=/custom\n", encoding="utf-8")
    assert cli.ensure_project_env(project) is False
    assert (project / ".env").read_text(encoding="utf-8") == "OBSIDIAN_VAULT_PATH=/custom\n"


def test_project_setup_applies_vault_override_to_new_env(tmp_path: Path, monkeypatch) -> None:
    template = tmp_path / "packaged.env.example"
    template.write_text("# config\nOBSIDIAN_VAULT_PATH=\n", encoding="utf-8")
    project = tmp_path / "project"
    monkeypatch.setattr(cli, "_env_example_path", lambda: template)

    cli.ensure_project_env(project, {"OBSIDIAN_VAULT_PATH": "/tmp/my-vault"})

    assert (project / ".env").read_text(encoding="utf-8") == (
        '# config\nOBSIDIAN_VAULT_PATH="/tmp/my-vault"\n'
    )


def test_project_setup_applies_windows_vault_override_to_new_env(
    tmp_path: Path,
    monkeypatch,
) -> None:
    template = tmp_path / "packaged.env.example"
    template.write_text("OBSIDIAN_VAULT_PATH=\n", encoding="utf-8")
    project = tmp_path / "project"
    monkeypatch.setattr(cli, "_env_example_path", lambda: template)

    cli.ensure_project_env(
        project,
        {"OBSIDIAN_VAULT_PATH": r"C:\Users\alice\vault"},
    )

    assert (project / ".env").read_text(encoding="utf-8") == (
        'OBSIDIAN_VAULT_PATH="C:\\Users\\alice\\vault"\n'
    )


def test_env_example_declares_stable_context_bindings() -> None:
    template = (Path(__file__).resolve().parents[1] / ".env.example").read_text(
        encoding="utf-8"
    )

    for key in (
        "OBSIDIAN_KNOWLEDGE_PACK",
        "OBSIDIAN_OWNER_RULES_PATH",
        "OBSIDIAN_WRITING_PROFILE_PATH",
        "OBSIDIAN_VAULT_METADATA_DIR",
        "OBSIDIAN_TAXONOMY_PATH",
        "OBSIDIAN_CONTEXT_SNAPSHOT",
    ):
        assert f"{key}=" in template
    assert "WIKI_STAGED_WRITES=false" in template


def test_env_example_defaults_config_dir_to_project_local() -> None:
    template = (Path(__file__).resolve().parents[1] / ".env.example").read_text(
        encoding="utf-8"
    )

    assert "\nGRAPH_WIKI_CONFIG_DIR=.graph-wiki\n" in template


def test_project_env_template_keeps_config_inside_project(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "project"
    monkeypatch.delenv("GRAPH_WIKI_CONFIG_DIR", raising=False)

    cli.ensure_project_env(project)

    assert cli.config_dir(start=project) == (project / ".graph-wiki").resolve()


def test_setup_writes_config_into_project_local_dir_from_template(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "project"
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.delenv("GRAPH_WIKI_CONFIG_DIR", raising=False)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", tmp_path / "home" / ".graph-wiki")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(cli, "resolve_vault_path", lambda _vault, **_kwargs: str(vault))
    monkeypatch.setattr(cli, "_maybe_configure_sync", lambda _vault, _remote: False)
    monkeypatch.setattr(
        cli, "install_project", lambda _path, _mode, agents: set(agents)
    )
    monkeypatch.setattr(
        cli,
        "compile_context_snapshot",
        lambda *_args, **_kwargs: project / "context.json",
    )

    result = cli.cmd_setup(
        setup_args(project=str(project), knowledge_pack="default")
    )

    assert result == 0
    assert (project / ".graph-wiki" / "config").is_file()
    assert not (tmp_path / "home" / ".graph-wiki" / "config").exists()


def test_stable_context_config_uses_selected_pack_and_vault_paths(
    tmp_path: Path, monkeypatch,
) -> None:
    config_home = tmp_path / "home" / ".graph-wiki"
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", config_home)
    vault = tmp_path / "vault"

    values = cli._stable_context_config(str(vault), "book-knowledge")

    assert values["OBSIDIAN_KNOWLEDGE_PACK"] == "book-knowledge"
    assert values["OBSIDIAN_OWNER_RULES_PATH"] == str(vault / "AGENTS.md")
    assert values["OBSIDIAN_WRITING_PROFILE_PATH"] == str(config_home / "WRITING.md")
    assert values["OBSIDIAN_CONTEXT_SNAPSHOT"] == str(
        vault / "_meta/context/wiki-context.json"
    )


def test_existing_project_env_fills_only_missing_or_blank_context_bindings(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    env = project / ".env"
    env.write_text(
        "OBSIDIAN_VAULT_PATH=/existing-vault\n"
        "OBSIDIAN_KNOWLEDGE_PACK=\n"
        "OBSIDIAN_OWNER_RULES_PATH=/custom/owner.md\n"
        "UNRELATED=value\n",
        encoding="utf-8",
    )
    defaults = {
        "OBSIDIAN_KNOWLEDGE_PACK": "default",
        "OBSIDIAN_OWNER_RULES_PATH": "/default/AGENTS.md",
        "OBSIDIAN_CONTEXT_SNAPSHOT": "/default/context.json",
    }

    effective = cli.ensure_project_context_bindings(project, defaults)

    assert effective == {
        "OBSIDIAN_KNOWLEDGE_PACK": "default",
        "OBSIDIAN_OWNER_RULES_PATH": "/custom/owner.md",
        "OBSIDIAN_CONTEXT_SNAPSHOT": "/default/context.json",
    }
    content = env.read_text(encoding="utf-8")
    assert 'OBSIDIAN_KNOWLEDGE_PACK="default"' in content
    assert "OBSIDIAN_OWNER_RULES_PATH=/custom/owner.md" in content
    assert 'OBSIDIAN_CONTEXT_SNAPSHOT="/default/context.json"' in content
    assert "UNRELATED=value" in content


def test_setup_with_explicit_pack_preserves_existing_pack(
    tmp_path: Path,
    monkeypatch,
) -> None:
    vault = tmp_path / "vault"
    cli.scaffold_vault(vault, cli.load_knowledge_pack("software-knowledge"))
    isolate_setup_side_effects(monkeypatch, vault, tmp_path)

    result = cli.cmd_setup(
        setup_args(project=str(tmp_path / "project"), knowledge_pack="software-knowledge")
    )

    assert result == 0
    marker = json.loads((vault / "_meta" / "knowledge-pack.json").read_text())
    assert marker["name"] == "software-knowledge"


def test_setup_rejects_incomplete_knowledge_pack_marker_without_refresh(
    tmp_path: Path,
    monkeypatch,
) -> None:
    vault = tmp_path / "vault"
    cli.scaffold_vault(vault, cli.load_knowledge_pack("software-knowledge"))
    marker_path = vault / "_meta" / "knowledge-pack.json"
    marker = json.loads(marker_path.read_text())
    marker.pop("profile_sha256")
    marker_path.write_text(json.dumps(marker))
    isolate_setup_side_effects(monkeypatch, vault, tmp_path)

    result = cli.cmd_setup(
        setup_args(project=str(tmp_path / "project"), knowledge_pack="software-knowledge")
    )

    assert result == 1
    unchanged = json.loads(marker_path.read_text())
    assert unchanged["name"] == "software-knowledge"
    assert "profile_sha256" not in unchanged


def test_env_example_declares_retrieval_mode_defaults() -> None:
    template = (Path(__file__).resolve().parents[1] / ".env.example").read_text(
        encoding="utf-8"
    )

    assert "\nWIKI_RETRIEVAL_MODE=live\n" in template
    assert "\nWIKI_PACK_CHANNEL=release\n" in template


# ── Re-run detection ────────────────────────────────────────────────────────
def isolated_config_dir(monkeypatch, tmp_path: Path) -> Path:
    monkeypatch.delenv("GRAPH_WIKI_CONFIG_DIR", raising=False)
    home = tmp_path / "home" / ".graph-wiki"
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", home)
    return home


def write_config_file(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(f'{key}="{value}"\n' for key, value in values.items()),
        encoding="utf-8",
    )


def stored_config(vault: Path, *, version: str | None = None) -> dict[str, str]:
    return {
        "OBSIDIAN_VAULT_PATH": str(vault),
        "OBSIDIAN_KNOWLEDGE_PACK": "default",
        "GRAPH_WIKI_VERSION": cli.__version__ if version is None else version,
    }


def test_setup_parser_accepts_force() -> None:
    args = cli.build_parser().parse_args(["setup", "--force"])

    assert args.force is True


def test_detect_setup_state_reports_fresh_project(
    tmp_path: Path, monkeypatch,
) -> None:
    isolated_config_dir(monkeypatch, tmp_path)

    state = cli._detect_setup_state(tmp_path / "project")

    assert state.has_config is False
    assert state.version_status == "never"
    assert state.vault == ""
    assert state.needs_full_rerun is True


def test_detect_setup_state_reports_version_and_missing_skills(
    tmp_path: Path, monkeypatch,
) -> None:
    home = isolated_config_dir(monkeypatch, tmp_path)
    project = tmp_path / "project"
    vault = tmp_path / "vault"
    skills = project / ".claude" / "skills"
    (skills / "wiki-setup").mkdir(parents=True)
    write_config_file(home / "config", stored_config(vault, version="0.0.1"))

    state = cli._detect_setup_state(project)

    assert state.has_config is True
    assert state.version_status == "stale"
    assert state.vault == str(vault)
    assert state.knowledge_pack == "default"
    assert "claude" in state.installed_agents
    gaps = {rel: names for rel, names in state.missing_skills}
    assert ".claude/skills" in gaps
    assert "wiki-query" in gaps[".claude/skills"]
    assert state.needs_full_rerun is True


def test_noninteractive_rerun_refuses_overwrite_without_force(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    home = isolated_config_dir(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    vault = tmp_path / "vault"
    vault.mkdir()
    config = home / "config"
    write_config_file(config, stored_config(vault))
    original = config.read_text(encoding="utf-8")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(
        cli, "write_config", lambda *_a, **_k: pytest.fail("must not overwrite config")
    )

    result = cli.cmd_setup(
        setup_args(project=str(project), agent=None, knowledge_pack=None)
    )

    assert result == 2
    assert config.read_text(encoding="utf-8") == original
    captured = capsys.readouterr()
    assert "Setup already ran" in captured.out
    assert "--force" in captured.err


def test_rerun_reuses_stored_vault_and_pack_on_force(
    tmp_path: Path, monkeypatch,
) -> None:
    home = isolated_config_dir(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    vault = tmp_path / "vault"
    vault.mkdir()
    write_config_file(home / "config", stored_config(vault))
    captured: dict[str, str] = {}
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)

    def fake_resolve(vault_path: str, pack: str) -> object:
        captured["vault"] = vault_path
        captured["pack"] = pack
        return cli.load_knowledge_pack("default")

    monkeypatch.setattr(cli, "_resolve_setup_knowledge_pack", fake_resolve)
    monkeypatch.setattr(cli, "scaffold_vault", lambda *_a, **_k: True)
    monkeypatch.setattr(cli, "install_project", lambda *_a, **_k: set())
    monkeypatch.setattr(cli, "compile_context_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(
        cli, "ensure_global_writing_profile", lambda **_k: tmp_path / "WRITING.md"
    )
    monkeypatch.setattr(cli, "_maybe_configure_sync", lambda *_a: False)
    monkeypatch.setattr(cli, "write_config", lambda *_a, **_k: home / "config")

    result = cli.cmd_setup(
        setup_args(
            project=str(project), agent=None, knowledge_pack=None, force=True
        )
    )

    assert result == 0
    assert captured == {"vault": str(vault), "pack": "default"}


def test_interactive_rerun_can_cancel(
    tmp_path: Path, monkeypatch,
) -> None:
    home = isolated_config_dir(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    vault = tmp_path / "vault"
    vault.mkdir()
    write_config_file(home / "config", stored_config(vault))
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "3")
    monkeypatch.setattr(
        cli, "write_config", lambda *_a, **_k: pytest.fail("cancel must not write")
    )

    result = cli.cmd_setup(
        setup_args(project=str(project), agent=None, knowledge_pack=None)
    )

    assert result == 0


def test_interactive_rerun_can_update_skills_only(
    tmp_path: Path, monkeypatch,
) -> None:
    home = isolated_config_dir(monkeypatch, tmp_path)
    project = tmp_path / "project"
    vault = tmp_path / "vault"
    (project / ".claude" / "skills" / "wiki-setup").mkdir(parents=True)
    write_config_file(home / "config", stored_config(vault))
    installed: list[tuple[str, ...]] = []
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "2")
    monkeypatch.setattr(
        cli,
        "install_project",
        lambda _path, _mode, agents: installed.append(agents) or set(agents),
    )
    monkeypatch.setattr(
        cli, "write_config", lambda *_a, **_k: pytest.fail("skills-only must not write config")
    )

    result = cli.cmd_setup(
        setup_args(project=str(project), agent=None, knowledge_pack=None)
    )

    assert result == 0
    assert "claude" in installed[0]


def test_interactive_rerun_can_overwrite(
    tmp_path: Path, monkeypatch,
) -> None:
    home = isolated_config_dir(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    vault = tmp_path / "vault"
    vault.mkdir()
    write_config_file(home / "config", stored_config(vault, version="0.0.1"))
    written: list[tuple[str, str]] = []
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "1")
    monkeypatch.setattr(
        cli,
        "write_config",
        lambda vault_path, pack, **_k: written.append((vault_path, pack)),
    )
    monkeypatch.setattr(cli, "scaffold_vault", lambda *_a, **_k: False)
    monkeypatch.setattr(cli, "install_project", lambda *_a, **_k: set())
    monkeypatch.setattr(cli, "compile_context_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(
        cli, "ensure_global_writing_profile", lambda **_k: tmp_path / "WRITING.md"
    )
    monkeypatch.setattr(cli, "_maybe_configure_sync", lambda *_a: False)

    result = cli.cmd_setup(
        setup_args(project=str(project), agent=None, knowledge_pack=None)
    )

    assert result == 0
    assert written == [(str(vault), "default")]


def test_interactive_rerun_reports_version_mismatch(
    tmp_path: Path, monkeypatch, capsys,
) -> None:
    home = isolated_config_dir(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    vault = tmp_path / "vault"
    write_config_file(home / "config", stored_config(vault, version="0.0.1"))
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "3")

    cli.cmd_setup(setup_args(project=str(project), agent=None, knowledge_pack=None))

    output = capsys.readouterr().out
    assert "version mismatch" in output
    assert "Setup version:     0.0.1" in output


def test_skills_only_without_agent_uses_detected_targets(
    tmp_path: Path, monkeypatch,
) -> None:
    project = tmp_path / "project"
    (project / ".claude" / "skills" / "wiki-setup").mkdir(parents=True)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    installed: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        cli,
        "install_project",
        lambda _path, _mode, agents: installed.append(agents) or set(agents),
    )

    result = cli.cmd_setup(
        setup_args(
            project=str(project), skills_only=True, agent=None, knowledge_pack=None
        )
    )

    assert result == 0
    assert installed and "claude" in installed[0]


def test_write_config_preserves_unmanaged_entries_and_backs_up(
    tmp_path: Path, monkeypatch,
) -> None:
    home = isolated_config_dir(monkeypatch, tmp_path)
    monkeypatch.setenv("GRAPH_WIKI_CONFIG_DIR", str(home))
    target = home / "config"
    target.parent.mkdir(parents=True, exist_ok=True)
    original = (
        "# owner comment\n"
        'USER_EXTRA="keep-me"\n'
        'OBSIDIAN_KNOWLEDGE_PACK="old-pack"\n'
        "BARE=value\n"
    )
    target.write_text(original, encoding="utf-8")

    cli.write_config(str(tmp_path / "vault"), "default", start=tmp_path)

    content = target.read_text(encoding="utf-8")
    assert "# owner comment" in content
    assert 'USER_EXTRA="keep-me"' in content
    assert "BARE=value" in content
    assert 'OBSIDIAN_KNOWLEDGE_PACK="default"' in content
    assert 'OBSIDIAN_VAULT_PATH="' in content
    backup = home / "config.bak"
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == original


def test_explicit_agent_flag_reruns_without_prompt(
    tmp_path: Path, monkeypatch,
) -> None:
    home = isolated_config_dir(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    vault = tmp_path / "vault"
    vault.mkdir()
    write_config_file(home / "config", stored_config(vault))
    written: list[tuple[str, str]] = []
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(
        "builtins.input",
        lambda _prompt: pytest.fail("explicit --agent must not prompt"),
    )
    monkeypatch.setattr(
        cli,
        "write_config",
        lambda vault_path, pack, **_k: written.append((vault_path, pack)),
    )
    monkeypatch.setattr(cli, "scaffold_vault", lambda *_a, **_k: False)
    monkeypatch.setattr(cli, "install_project", lambda *_a, **_k: {"claude"})
    monkeypatch.setattr(cli, "compile_context_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(
        cli, "ensure_global_writing_profile", lambda **_k: tmp_path / "WRITING.md"
    )
    monkeypatch.setattr(cli, "_maybe_configure_sync", lambda *_a: False)

    result = cli.cmd_setup(
        setup_args(
            project=str(project), agent=["claude"], knowledge_pack=None
        )
    )

    assert result == 0
    assert written == [(str(vault), "default")]


def test_interactive_rerun_default_prefers_full_setup_when_version_differs(
    tmp_path: Path, monkeypatch,
) -> None:
    home = isolated_config_dir(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    vault = tmp_path / "vault"
    vault.mkdir()
    write_config_file(home / "config", stored_config(vault, version="0.0.1"))
    written: list[tuple[str, str]] = []
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    monkeypatch.setattr(
        cli,
        "write_config",
        lambda vault_path, pack, **_k: written.append((vault_path, pack)),
    )
    monkeypatch.setattr(cli, "scaffold_vault", lambda *_a, **_k: False)
    monkeypatch.setattr(cli, "install_project", lambda *_a, **_k: set())
    monkeypatch.setattr(cli, "compile_context_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(
        cli, "ensure_global_writing_profile", lambda **_k: tmp_path / "WRITING.md"
    )
    monkeypatch.setattr(cli, "_maybe_configure_sync", lambda *_a: False)

    result = cli.cmd_setup(
        setup_args(project=str(project), agent=None, knowledge_pack=None)
    )

    assert result == 0
    assert written == [(str(vault), "default")]
