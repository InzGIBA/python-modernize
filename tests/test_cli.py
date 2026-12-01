"""CLI integration tests: scanning, formats, exit codes, suppression, diff scoping, fix mode."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from tests.conftest import LEGACY_MAIN, git, json_lines, make_project, run


# ---------------------------------------------------------------- scan / formats
def test_scan_is_read_only_and_reports_expected_rules(project: Path) -> None:
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    code, out = run(["--format", "compact"], cwd=project)
    assert code == 0
    assert out.text.startswith("app/main.py:")
    for rule in ("functools-cache", "typing-generic-builtin", "typing-optional", "dict-merge"):
        assert rule in out.text, rule
    assert "logging-warn" not in out.text  # suppressed by `# noqa` (G010 is a same-fix Ruff lint)
    assert "pickle-protocol" in out.text
    assert "summary: " in out.text and "suppressed by noqa: 1 site" in out.text
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before


def test_text_report_layout(project: Path) -> None:
    code, out = run([], cwd=project)
    assert code == 0
    lines = out.lines
    assert lines[0] == "format 1"
    assert lines[1].startswith(
        "basis: sample Python 3.11 (pyproject.toml requires-python); catalog covers Python 3.8-3.15"
    )
    assert any(line.startswith("functools-cache  since 3.9  1 site") for line in lines)
    assert any("MachineApplicable" in line for line in lines)
    assert lines[-1].startswith("summary: ") and "Ruff messages not supplied" in lines[-1]


def test_check_exit_codes(project: Path) -> None:
    assert run(["--check"], cwd=project)[0] == 1
    assert (
        run(["--check", "--rule", "pattern-matching"], cwd=project)[0] == 0
    )  # guideline-only: no findings
    assert run(["--rule", "does-not-exist"], cwd=project)[0] == 2
    assert run(["--write-keep"], cwd=project)[0] == 2
    assert run(["--fix", "--check"], cwd=project)[0] == 2
    assert run(["--verify"], cwd=project)[0] == 2
    assert run(["--diff", "-", "--ruff-messages", "-"], cwd=project)[0] == 2


def test_version_gate_follows_project_floor(project: Path) -> None:
    # Python 3.9 floor: 3.10/3.11 rules are gated out (except in lazy annotation positions).
    (project / "pyproject.toml").write_text(
        (project / "pyproject.toml").read_text(encoding="utf-8").replace('">=3.11"', '">=3.9"'),
        encoding="utf-8",
    )
    _, out = run(
        ["--rule", "functools-cache,datetime-utcnow,int-bit-count", "--format", "compact"],
        cwd=project,
    )
    assert "functools-cache" in out.text
    assert "datetime-utcnow" not in out.text and "int-bit-count" not in out.text


def test_json_lines_are_ruff_shaped_with_summary(project: Path) -> None:
    _, out = run(["--format", "json"], cwd=project)
    records = json_lines(out)
    summary = records[-1]
    assert (
        summary["reason"] == "modernize-summary" and summary["sites_reported"] == len(records) - 1
    )
    first = records[0]
    for key in ("code", "message", "filename", "location", "end_location", "fix", "modernize"):
        assert key in first
    assert first["code"].startswith("python_modernize::")
    assert first["modernize"]["fingerprint"] and len(first["modernize"]["fingerprint"]) == 16
    assert (
        first["spans"][0]["suggested_replacement"] is None
    )  # cargo-compatible: top-level span carries no replacement
    assert (
        first["children"][0]["level"] == "help"
        and first["children"][0]["spans"][0]["suggested_replacement"]
    )
    for record in records[:-1]:
        json.loads(json.dumps(record))


def test_github_annotations(project: Path) -> None:
    _, out = run(["--format", "github"], cwd=project)
    lines = out.lines
    assert lines and all(line.startswith("::warning file=app/main.py,line=") for line in lines)
    assert ",title=functools-cache::" in out.text and "[since 3.9, MachineApplicable, " in out.text


def test_summary_table_and_collapse(project: Path) -> None:
    many = LEGACY_MAIN + "\n" + "\n".join(f"v{i} = {{**a, **b}}  # {i}" for i in range(60))
    (project / "app" / "main.py").write_text(many, encoding="utf-8")
    _, out = run([], cwd=project)
    assert "hint: >50 sites matched; narrow with" in out.text
    assert "dict-merge" in out.text and "fixable" in out.text
    _, narrowed = run(["--rule", "dict-merge"], cwd=project)
    assert "hint:" not in narrowed.text and narrowed.text.count("{**a, **b}") >= 60


def test_since_and_limit(project: Path) -> None:
    _, out = run(["--since", "3.10", "--format", "compact"], cwd=project)
    assert "functools-cache" not in out.text and "typing-optional" in out.text
    _, limited = run(["--limit", "1", "--format", "compact"], cwd=project)
    assert len([line for line in limited.lines if line.startswith("app/")]) == 1


# ---------------------------------------------------------------- suppression
def test_inline_keep_requires_reason(project: Path) -> None:
    (project / "app" / "main.py").write_text(
        "import functools\n"
        "# python-modernize: keep functools-cache — cache_info is asserted in tests\n"
        "@functools.lru_cache(maxsize=None)\n"
        "def fib(n):\n"
        "    return n\n"
        "# python-modernize: keep functools-cache\n"
        "@functools.lru_cache(maxsize=None)\n"
        "def bad(n):\n"
        "    return n\n",
        encoding="utf-8",
    )
    _, out = run(["--format", "compact"], cwd=project)
    assert "app/main.py:7:2: functools-cache" in out.text
    assert "app/main.py:3:2: functools-cache" not in out.text
    assert "missing a reason" in out.text


def test_config_disable_enable_and_unknown_rule_warning(project: Path) -> None:
    (project / ".python-modernize.toml").write_text(
        'disable = ["typing-optional", "not-a-rule"]\nexclude = ["app/skip.py"]\n', encoding="utf-8"
    )
    (project / "app" / "skip.py").write_text(
        "import functools\n\n\n@functools.lru_cache(maxsize=None)\ndef f(n):\n    return n\n",
        encoding="utf-8",
    )
    _, out = run(["--format", "compact"], cwd=project)
    assert "typing-optional" not in out.text
    assert "app/skip.py" not in out.text
    assert "unknown rule `not-a-rule` in `.python-modernize.toml`" in out.text
    _, enabled = run(["--format", "compact", "--enable", "typing-optional"], cwd=project)
    assert "typing-optional" in enabled.text  # CLI enable overrides the file-level disable


def test_off_by_default_rules_are_probed_and_enableable(project: Path) -> None:
    (project / "app" / "main.py").write_text('x = f"a={a!r}"\n', encoding="utf-8")
    _, out = run(["--format", "compact"], cwd=project)
    assert (
        "1 rule off by default (1 site) [f-string-self-documenting: 1; pass --enable <id>]"
        in out.text
    )
    _, enabled = run(["--format", "compact", "--enable", "f-string-self-documenting"], cwd=project)
    assert "f-string-self-documenting" in enabled.text and '-> f"{a=!r}"' in enabled.text


def test_required_version_mismatch_is_a_config_error(project: Path) -> None:
    (project / ".python-modernize.toml").write_text('required-version = "9.9"\n', encoding="utf-8")
    code, _out = run([], cwd=project)
    assert code == 2


def test_write_keep_then_check_is_clean(project: Path) -> None:
    code, out = run(["--write-keep", "--reason", "initial adoption baseline"], cwd=project)
    assert code == 0 and "wrote 8 new keep entries" in out.text
    config = (project / ".python-modernize.toml").read_text(encoding="utf-8")
    assert "[[keep-entry]]" in config and 'reason = "initial adoption baseline"' in config
    assert run(["--check"], cwd=project)[0] == 0
    code, again = run(["--write-keep", "--reason", "initial adoption baseline"], cwd=project)
    assert "wrote 0 new keep entries" in again.text
    # Changing the idiom at a kept site changes its fingerprint -> stale-fingerprint warning + finding returns.
    main = project / "app" / "main.py"
    main.write_text(
        main.read_text(encoding="utf-8").replace("return {**a, **b}", "return {**a, **b, **c}"),
        encoding="utf-8",
    )
    code, out = run(["--check", "--format", "compact"], cwd=project)
    assert code == 1
    assert "stale-fingerprint in .python-modernize.toml: `dict-merge` at app/main.py:16" in out.text
    assert "app/main.py:16:12: dict-merge" in out.text


# ---------------------------------------------------------------- ruff dedup
def test_ruff_messages_dedup_same_fix_lints_only(project: Path) -> None:
    _, plain = run(["--format", "compact"], cwd=project)
    sites = [line for line in plain.lines if "typing-generic-builtin" in line]
    row = int(sites[0].split(":")[1])
    ruff_json = json.dumps(
        [
            {
                "code": "UP006",
                "message": "Use `dict` instead of `Dict`",
                "filename": "app/main.py",
                "location": {"row": row, "column": 1},
                "end_location": {"row": row, "column": 80},
            },
            {
                "code": "FURB140",
                "message": "unrelated risk-only lint",
                "filename": "app/main.py",
                "location": {"row": 10, "column": 1},
                "end_location": {"row": 10, "column": 40},
            },
        ]
    )
    _, out = run(["--format", "compact", "--ruff-messages", "-"], stdin=ruff_json, cwd=project)
    assert "Ruff messages not supplied" not in out.text
    assert "suppressed by Ruff: " in out.text
    assert len([line for line in out.lines if "typing-generic-builtin" in line]) < len(sites)
    assert any(
        "functools-cache" in line for line in out.lines
    )  # `risk` relations never hide findings


# ---------------------------------------------------------------- diff scoping
def test_diff_working_tree_and_revision(tmp_path: Path) -> None:
    project = make_project(tmp_path / "sample")
    git(project, "init", "-q")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "init")
    main = project / "app" / "main.py"
    main.write_text(
        main.read_text(encoding="utf-8").replace(
            "@functools.lru_cache(maxsize=None)", "@functools.lru_cache(maxsize=128)", 1
        ),
        encoding="utf-8",
    )
    git(project, "add", "-A")
    git(project, "commit", "-qm", "bounded cache")
    main.write_text(
        main.read_text(encoding="utf-8")
        + "\n\n@functools.lru_cache(maxsize=None)\ndef late(n):\n    return n\n",
        encoding="utf-8",
    )
    git(project, "add", "-A")
    git(project, "commit", "-qm", "legacy helper")
    (project / "app" / "untracked.py").write_text(
        "import functools\n\n\n@functools.lru_cache(maxsize=None)\ndef u(n):\n    return n\n",
        encoding="utf-8",
    )
    index_before = (project / ".git" / "index").read_bytes()
    _, out = run(["--diff", "--format", "compact"], cwd=project)
    assert {line.split(":")[0] for line in out.lines if ": functools-cache" in line} == {
        "app/untracked.py"
    }
    assert (project / ".git" / "index").read_bytes() == index_before  # never mutates .git/index
    _, rev = run(["--diff", "HEAD~1", "--format", "compact"], cwd=project)
    assert {line.split(":")[0] for line in rev.lines if ": functools-cache" in line} == {
        "app/main.py",
        "app/untracked.py",
    }
    assert "app/main.py:27:2: functools-cache" in rev.text
    _, stdin = run(
        ["--diff", "-", "--format", "compact"],
        stdin=git(project, "diff", "-U0", "HEAD~1", "HEAD"),
        cwd=project,
    )
    assert "app/main.py:27:2: functools-cache" in stdin.text
    _, stdin_ctx = run(
        ["--diff", "-", "--format", "compact"],
        stdin=git(project, "diff", "-U3", "HEAD~1", "HEAD"),
        cwd=project,
    )
    assert (
        "app/main.py:27:2: functools-cache" in stdin_ctx.text
    )  # context lines are handled at any level


def test_diff_disambiguates_a_path_argument(tmp_path: Path) -> None:
    project = make_project(tmp_path / "sample")
    git(project, "init", "-q")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "init")
    main = project / "app" / "main.py"
    main.write_text(
        main.read_text(encoding="utf-8").replace("protocol=4))", "protocol=4))  # touched"),
        encoding="utf-8",
    )
    _, out = run(["--diff", "app", "--format", "compact"], cwd=project)
    assert "app/main.py:24:36: pickle-protocol" in out.text and "error" not in out.stderr
    _, nested = run(
        ["--diff", "--format", "compact", "app"], cwd=project
    )  # `--diff` + positional path also works
    assert "pickle-protocol" in nested.text


def test_fix_requires_clean_git_tree(tmp_path: Path) -> None:
    project = make_project(tmp_path / "sample")
    git(project, "init", "-q")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "init")
    (project / "app" / "main.py").write_text(LEGACY_MAIN + "\nDIRTY = 1\n", encoding="utf-8")
    code, out = run(["--fix"], cwd=project)
    assert code == 2 and "refusing to run `--fix` on a dirty Git working tree" in out.stderr
    assert run(["--fix", "--dry-run"], cwd=project)[0] == 0
    assert run(["--fix", "--allow-dirty", "--dry-run"], cwd=project)[0] == 0


def test_pyproject_rules(tmp_path: Path) -> None:
    project = make_project(
        tmp_path / "sample",
        extra_pyproject='classifiers = ["Programming Language :: Python :: 3.8"]\nlicense = {text = "MIT"}\n\n[build-system]\nrequires = ["setuptools>=61", "wheel"]\nbuild-backend = "setuptools.build_meta:__legacy__"\n\n[tool.ruff]\ntarget-version = "py38"\n',
    )
    _, out = run(["--format", "compact"], cwd=project)
    for rule in (
        "pyproject-classifiers-eol",
        "pyproject-license-spdx",
        "pyproject-drop-wheel-requirement",
        "pyproject-legacy-build-backend",
        "pyproject-tool-target-mismatch",
    ):
        assert rule in out.text, rule
    run(["--fix"], cwd=project)
    text = (project / "pyproject.toml").read_text(encoding="utf-8")
    assert (
        "wheel" not in text and "3.8" not in text and "classifiers" not in text
    )  # exact rules applied, empty key removed
    assert (
        'target-version = "py38"' in text
    )  # `check` rules stay untouched without `--allow-maybe-incorrect`
    tomllib.loads(text)


def test_text_rules_scan_ci_and_scripts(tmp_path: Path) -> None:
    project = make_project(tmp_path / "sample")
    (project / ".github" / "workflows").mkdir(parents=True)
    (project / ".github" / "workflows" / "ci.yml").write_text(
        'jobs:\n  build:\n    strategy:\n      matrix:\n        python-version: "3.8"\n',
        encoding="utf-8",
    )
    (project / "scripts").mkdir(parents=True)
    (project / "scripts" / "install.sh").write_text("python setup.py install\n", encoding="utf-8")
    _, out = run(["--format", "compact"], cwd=project)
    assert ".github/workflows/ci.yml:5:9: ci-eol-python" in out.text
    assert "scripts/install.sh:1:1: pip-install-editable-flag" in out.text


# ---------------------------------------------------------------- explain / why / guidelines
def test_guidelines_filters_and_formats() -> None:
    _, compact = run(
        ["guidelines", "list", "--python", "3.11", "--impact", "high", "--format", "compact"]
    )
    assert compact.lines[0].startswith("python-modern-guidelines (")
    assert "python <= 3.11, impact = high" in compact.lines[0]
    assert any(
        line.startswith("pattern-matching [3.10,C4] Use structural pattern matching")
        for line in compact.lines
    )
    assert compact.lines[1].startswith("asyncio-taskgroup [3.11,C4]")  # since descending
    _, text = run(["guidelines", "list", "--python", "3.9", "--class", "c1"])
    assert "hint: run `python-modernize explain" in text.text
    assert "typing-optional" not in text.text and "functools-cache [3.9, C1" in text.text
    _, js = run(["guidelines", "list", "--python", "3.15", "--format", "json"])
    rows = json.loads(js.text)
    assert rows and {"id", "since", "class", "impact", "track", "summary"} <= rows[0].keys()
    assert all(row["class"] == "C4" for row in rows if row["id"] == "t-strings")


def test_explain_multiple_ids_sections() -> None:
    _, out = run(["explain", "functools-cache", "typing-optional", "pyproject-license-spdx"])
    text = out.text
    assert text.count("\n---\n") == 2
    assert "Rule: functools-cache (track: ast, class: C1, impact: medium)" in text
    assert "Minimum Python version: 3.9" in text and "Ruff lints: UP033 (same-fix)" in text
    assert "https://docs.python.org/3/library/functools.html#functools.cache" in text
    assert "Behavioral differences:" in text and "docs:      https://" in text
    assert "Rule: pyproject-license-spdx (track: pyproject)" in text
    assert run(["explain", "nope"])[0] == 2 and run(["explain"])[0] == 2


def test_why_reports_gates(project: Path) -> None:
    _, hit = run(["why", "functools-cache", "app/main.py:10"], cwd=project)
    assert "Tracing rule `functools-cache` at app/main.py:10" in hit.text
    assert "context: file = `app/main.py`, Python 3.11" in hit.text
    assert (
        "Result: rule `functools-cache` MATCHED on line 10:2 [MachineApplicable] -> `functools.cache`"
        in hit.text
    )
    _, miss = run(["why", "functools-cache", "app/main.py:8"], cwd=project)
    assert "rejected by AST root-kind gate" in miss.text
    _, gate = run(["why", "datetime-utc", "app/main.py:1"], cwd=project)
    assert "MATCHED" not in gate.text or "version gate" in gate.text
    (project / "pyproject.toml").write_text(
        (project / "pyproject.toml").read_text(encoding="utf-8").replace('">=3.11"', '">=3.9"'),
        encoding="utf-8",
    )
    _, gated = run(["why", "datetime-utcnow", "app/main.py:1"], cwd=project)
    assert "rejected by version gate — rule `datetime-utcnow` requires Python 3.11" in gated.text
    _, guideline = run(["why", "pattern-matching", "app/main.py:1"], cwd=project)
    assert "guideline-only (`C4`) knowledge rule" in guideline.text
    assert run(["why", "nope", "app/main.py:1"], cwd=project)[0] == 2
    assert run(["why", "functools-cache", "app/main.py:999"], cwd=project)[0] == 2


@pytest.mark.parametrize("flag", [["--version"], ["--help"]])
def test_cli_basics(flag: list[str]) -> None:
    code, out = run(flag)
    assert code == 0 and out.text
