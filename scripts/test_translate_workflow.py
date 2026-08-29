#!/usr/bin/env python3
"""Regression checks for the phase-only translation workflow publisher."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "translate.yml"
CURRICULUM_WORKFLOW = ROOT / ".github" / "workflows" / "curriculum.yml"
TRANSLATION_TARGET_STEP = "      - name: Enforce the translation publication boundary"
PREPARE_STEP = "      - id: set"
CONFIGURE_REMOTE_STEP = "      - name: Configure translation publication remote"
RESTORE_STEP = "      - name: Restore this language's cache + output from configured branch"
PUBLISH_STEP = "      - name: Publish this phase slice to configured branch (race-safe)"
CURRICULUM_AUDIT_STEP = "      - name: audit published Simplified Chinese lessons"
TEST_REPOSITORY = "example/curriculum"
TEST_TRANSLATION_REF = "localized-content"


def run(
    *args: str,
    cwd: Path,
    env: dict[str, str] | None = None,
    capture: bool = False,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=cwd,
        env=env,
        check=check,
        text=True,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
    )


def workflow_step_script(workflow: Path, marker: str) -> str:
    lines = workflow.read_text(encoding="utf-8").splitlines()
    start = lines.index(marker)
    run_line = next(i for i in range(start, len(lines)) if lines[i] == "        run: |")
    body: list[str] = []
    for line in lines[run_line + 1 :]:
        if line and not line.startswith("          "):
            break
        body.append(line[10:] if line else "")
    return textwrap.dedent("\n".join(body))


def step_script(marker: str) -> str:
    return workflow_step_script(WORKFLOW, marker)


def publish_script() -> str:
    return step_script(PUBLISH_STEP)


def create_publisher_fixture(root: Path) -> tuple[Path, Path, Path]:
    source = root / "source"
    origin = root / "origin.git"
    remote = root / "translation.git"
    runner_temp = root / "runner"
    source.mkdir()
    runner_temp.mkdir()

    run("git", "init", "--bare", "--initial-branch=main", str(origin), cwd=root)
    run("git", "init", "--bare", "--initial-branch=main", str(remote), cwd=root)
    run("git", "init", "--initial-branch=main", cwd=source)
    run("git", "config", "user.name", "test", cwd=source)
    run("git", "config", "user.email", "test@example.com", cwd=source)
    (source / ".gitignore").write_text(
        "i18n/*/phases/\ni18n/*/.cache/\n", encoding="utf-8"
    )
    (source / "README.md").write_text("English source\n", encoding="utf-8")
    run("git", "add", ".gitignore", "README.md", cwd=source)
    run("git", "commit", "-m", "initial", cwd=source)
    run("git", "remote", "add", "origin", str(origin), cwd=source)
    run("git", "push", "origin", "main", cwd=source)

    translated = source / "i18n/fr/phases/01-foundations/lesson.md"
    translated.parent.mkdir(parents=True)
    translated.write_text("traduit\n", encoding="utf-8")
    cache = source / "i18n/fr/.cache/01-foundations.json"
    cache.parent.mkdir(parents=True)
    cache.write_text("{}\n", encoding="utf-8")
    return source, remote, runner_temp


def publisher_env(remote: Path, runner_temp: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "GH_TOKEN": "test",
            "GITHUB_REPOSITORY": TEST_REPOSITORY,
            "AIFS_TRANSLATION_REPOSITORY": TEST_REPOSITORY,
            "AIFS_TRANSLATION_REF": TEST_TRANSLATION_REF,
            "LANG_CODE": "fr",
            "PHASE": "01-foundations",
            "RUNNER_TEMP": str(runner_temp),
            "TRANSLATION_TEST_REMOTE_URL": str(remote),
            "TRANSLATION_PUBLISH_RETRY_DELAY": "0",
        }
    )
    return env


def configure_translation_remote(source: Path, env: dict[str, str]) -> None:
    run(
        "bash",
        "-euo",
        "pipefail",
        "-c",
        step_script(CONFIGURE_REMOTE_STEP),
        cwd=source,
        env=env,
    )


class TranslateWorkflowContractTest(unittest.TestCase):
    def test_curriculum_rejects_invalid_translation_ref_before_remote_access(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            call_log = root / "git-calls"
            real_git = shutil.which("git")
            self.assertIsNotNone(real_git)
            fake_git = fake_bin / "git"
            fake_git.write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' \"$*\" >> \"$GIT_CALL_LOG\"\n"
                'if [ "$1" = check-ref-format ]; then\n'
                f"  exec {shlex.quote(real_git)} \"$@\"\n"
                "fi\n"
                "exit 97\n",
                encoding="utf-8",
            )
            fake_git.chmod(fake_git.stat().st_mode | stat.S_IXUSR)
            env = os.environ.copy()
            env.update(
                {
                    "AIFS_TRANSLATION_REPOSITORY": TEST_REPOSITORY,
                    "AIFS_TRANSLATION_REF": "../not-a-branch",
                    "GIT_CALL_LOG": str(call_log),
                    "PATH": str(fake_bin) + os.pathsep + env["PATH"],
                }
            )

            result = run(
                "bash",
                "-euo",
                "pipefail",
                "-c",
                workflow_step_script(CURRICULUM_WORKFLOW, CURRICULUM_AUDIT_STEP),
                cwd=ROOT,
                env=env,
                capture=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            calls = call_log.read_text(encoding="utf-8")
            self.assertIn("check-ref-format", calls)
            self.assertNotIn("ls-remote", calls)
            self.assertNotIn("fetch", calls)

    def test_third_party_actions_are_pinned_to_commit_shas(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        actions = re.findall(r"^\s*uses:\s+(actions/[^@\s]+)@([^#\s]+)", workflow, re.M)

        self.assertTrue(actions)
        for action, revision in actions:
            with self.subTest(action=action):
                self.assertRegex(revision, r"^[0-9a-f]{40}$")

    def test_write_token_is_not_persisted_in_translation_remote(self) -> None:
        configure = step_script(CONFIGURE_REMOTE_STEP)
        publish = publish_script()
        workflow = WORKFLOW.read_text(encoding="utf-8")
        before_publish = workflow[: workflow.index(PUBLISH_STEP)]

        self.assertNotIn("GH_TOKEN", configure)
        self.assertNotIn("x-access-token", configure)
        self.assertNotIn("${{ github.token }}", before_publish)
        self.assertIn("GH_TOKEN: ${{ github.token }}", workflow[workflow.index(PUBLISH_STEP):])
        self.assertIn("http.https://github.com/.extraheader", publish)
        self.assertNotIn("remote set-url", publish)
        self.assertNotIn("pushurl", publish)
        self.assertNotIn("credential.helper", publish)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run("git", "init", cwd=root)
            env = os.environ.copy()
            env.update(
                {
                    "AIFS_TRANSLATION_REPOSITORY": TEST_REPOSITORY,
                    "GH_TOKEN": "credential-canary",
                }
            )
            run(
                "bash",
                "-euo",
                "pipefail",
                "-c",
                configure,
                cwd=root,
                env=env,
            )
            config = (root / ".git/config").read_text(encoding="utf-8")
            remote = run(
                "git",
                "remote",
                "get-url",
                "aifs-translations",
                cwd=root,
                capture=True,
            ).stdout.strip()

            self.assertEqual(
                remote, f"https://github.com/{TEST_REPOSITORY}.git"
            )
            self.assertNotIn("credential-canary", config)
            self.assertNotIn("x-access-token", config)

    def test_trigger_and_manual_scope_remain_phase_only(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('- "phases/**/docs/en.md"', workflow)
        self.assertIn('- "languages.json"', workflow)
        self.assertIn('- "scripts/translate_lessons.py"', workflow)
        self.assertIn('- "scripts/audit_translations.py"', workflow)
        self.assertIn('- ".github/translate-requirements.txt"', workflow)
        self.assertIn('- ".github/workflows/translate.yml"', workflow)
        self.assertIn("REQUESTED_PHASE: ${{ github.event.inputs.phase }}", workflow)
        self.assertIn("grep -Fqx -- \"$REQUESTED_PHASE\"", workflow)
        self.assertNotIn("certifications/", workflow)
        self.assertIn("python3 scripts/audit_translations.py", workflow)
        self.assertIn('--phase "$PHASE"', workflow)
        self.assertIn("--translation-root .", workflow)

    def test_publication_uses_the_site_and_audit_translation_source(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        configure = step_script(CONFIGURE_REMOTE_STEP)
        restore = step_script(RESTORE_STEP)
        publish = publish_script()

        self.assertIn(
            "AIFS_TRANSLATION_REPOSITORY: "
            "${{ vars.AIFS_TRANSLATION_REPOSITORY || github.repository }}",
            workflow,
        )
        self.assertIn(
            "AIFS_TRANSLATION_REF: ${{ vars.AIFS_TRANSLATION_REF || 'translations' }}",
            workflow,
        )
        self.assertIn(
            "if: needs.prepare.outputs.publish_enabled == 'true'", workflow
        )
        self.assertIn("${AIFS_TRANSLATION_REPOSITORY}.git", configure)
        self.assertIn('TRANSLATION_REMOTE_REF="refs/heads/$AIFS_TRANSLATION_REF"', restore)
        self.assertIn("aifs-translations", restore)
        self.assertIn('TRANSLATION_REMOTE_REF="refs/heads/$AIFS_TRANSLATION_REF"', publish)
        self.assertIn("aifs-translations", publish)
        self.assertNotIn("origin/translations", restore + publish)
        self.assertNotIn("refs/heads/translations", restore + publish)
        self.assertNotIn("git fetch origin", restore + publish)
        self.assertNotIn("git push origin", publish)

    def test_external_translation_repository_explicitly_disables_publication(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "github-output"
            env = os.environ.copy()
            env.update(
                {
                    "AIFS_TRANSLATION_REPOSITORY": "example/shared-translations",
                    "AIFS_TRANSLATION_REF": TEST_TRANSLATION_REF,
                    "GITHUB_REPOSITORY": TEST_REPOSITORY,
                    "GITHUB_OUTPUT": str(output),
                }
            )

            result = run(
                "bash",
                "-euo",
                "pipefail",
                "-c",
                step_script(TRANSLATION_TARGET_STEP),
                cwd=ROOT,
                env=env,
                capture=True,
            )

            self.assertIn("publish_enabled=false", output.read_text(encoding="utf-8"))
            self.assertIn("external read-only source", result.stdout)

    def test_current_repository_enables_publication_and_rejects_invalid_ref(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "github-output"
            env = os.environ.copy()
            env.update(
                {
                    "AIFS_TRANSLATION_REPOSITORY": TEST_REPOSITORY,
                    "AIFS_TRANSLATION_REF": TEST_TRANSLATION_REF,
                    "GITHUB_REPOSITORY": TEST_REPOSITORY,
                    "GITHUB_OUTPUT": str(output),
                }
            )

            run(
                "bash",
                "-euo",
                "pipefail",
                "-c",
                step_script(TRANSLATION_TARGET_STEP),
                cwd=ROOT,
                env=env,
            )
            self.assertIn("publish_enabled=true", output.read_text(encoding="utf-8"))

            for invalid_ref in ("", "../not-a-branch", "refs/heads/other", "-bad", "@"):
                with self.subTest(invalid_ref=invalid_ref):
                    env["AIFS_TRANSLATION_REF"] = invalid_ref
                    result = run(
                        "bash",
                        "-euo",
                        "pipefail",
                        "-c",
                        step_script(TRANSLATION_TARGET_STEP),
                        cwd=ROOT,
                        env=env,
                        capture=True,
                        check=False,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(
                        "AIFS_TRANSLATION_REF must name a branch", result.stdout
                    )

    def test_manual_phase_rejects_traversal_that_resolves_to_a_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "phases/01-math-foundations").mkdir(parents=True)
            (root / "phases/02-ml-foundations").mkdir()
            (root / "languages.json").write_text(
                '{"languages":[{"code":"fr","ci":true}]}\n', encoding="utf-8"
            )
            output = root / "github-output"
            env = os.environ.copy()
            env.update(
                {
                    "REQUESTED": "fr",
                    "REQUESTED_PHASE": "01-math-foundations/../02-ml-foundations",
                    "GITHUB_OUTPUT": str(output),
                }
            )
            result = run(
                "bash",
                "-euo",
                "pipefail",
                "-c",
                step_script(PREPARE_STEP),
                cwd=root,
                env=env,
                capture=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unknown phase", result.stderr)

    def test_manual_language_cannot_enter_machine_translation_matrix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "languages.json").write_text(
                '{"languages":['
                '{"code":"zh","manual":true},'
                '{"code":"fr","ci":true}'
                ']}\n',
                encoding="utf-8",
            )
            output = root / "github-output"
            env = os.environ.copy()
            env.update(
                {
                    "REQUESTED": "zh",
                    "REQUESTED_PHASE": "",
                    "GITHUB_OUTPUT": str(output),
                }
            )
            result = run(
                "bash",
                "-euo",
                "pipefail",
                "-c",
                step_script(PREPARE_STEP),
                cwd=root,
                env=env,
                capture=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("no machine-managed languages selected", result.stderr)

    def test_requested_languages_keep_only_machine_managed_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "phases/01-foundations").mkdir(parents=True)
            (root / "languages.json").write_text(
                '{"languages":['
                '{"code":"zh","manual":true},'
                '{"code":"fr","ci":true}'
                ']}\n',
                encoding="utf-8",
            )
            output = root / "github-output"
            env = os.environ.copy()
            env.update(
                {
                    "REQUESTED": "zh fr",
                    "REQUESTED_PHASE": "01-foundations",
                    "GITHUB_OUTPUT": str(output),
                }
            )

            run(
                "bash",
                "-euo",
                "pipefail",
                "-c",
                step_script(PREPARE_STEP),
                cwd=root,
                env=env,
            )

            self.assertIn('langs=["fr"]', output.read_text(encoding="utf-8"))

    def test_publisher_uses_retryable_detached_worktree(self) -> None:
        script = publish_script()
        self.assertIn('git worktree remove --force "$PUBLISH_DIR"', script)
        self.assertIn('git worktree add --detach "$PUBLISH_DIR" "$BASE"', script)
        self.assertIn("BASE=$TRANSLATION_TRACKING_REF", script)
        self.assertIn("BASE=HEAD", script)
        self.assertIn(
            'git push aifs-translations "HEAD:${TRANSLATION_REMOTE_REF}"', script
        )
        self.assertIn("if ! git add -f", script)
        self.assertIn("if ! git commit", script)
        self.assertIn("if ! git push", script)
        self.assertNotIn("worktree add --force -B translations", script)

    def test_rejected_bootstrap_push_retries_and_cleans_registration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, remote, runner_temp = create_publisher_fixture(root)

            reject_once = remote / "reject-once"
            reject_once.touch()
            hook = remote / "hooks/pre-receive"
            hook.write_text(
                "#!/bin/sh\n"
                f"if [ -f {shlex.quote(str(reject_once))} ]; then\n"
                f"  rm {shlex.quote(str(reject_once))}\n"
                "  echo 'intentional first-push rejection' >&2\n"
                "  exit 1\n"
                "fi\n",
                encoding="utf-8",
            )
            hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
            env = publisher_env(remote, runner_temp)
            configure_translation_remote(source, env)

            run(
                "bash",
                "-euo",
                "pipefail",
                "-c",
                publish_script(),
                cwd=source,
                env=env,
            )

            published = run(
                "git",
                f"--git-dir={remote}",
                "show",
                f"{TEST_TRANSLATION_REF}:i18n/fr/phases/01-foundations/lesson.md",
                cwd=root,
                capture=True,
            )
            self.assertEqual(published.stdout, "traduit\n")
            published_cache = run(
                "git",
                f"--git-dir={remote}",
                "show",
                f"{TEST_TRANSLATION_REF}:i18n/fr/.cache/01-foundations.json",
                cwd=root,
                capture=True,
            )
            self.assertEqual(published_cache.stdout, "{}\n")
            default_branch = run(
                "git",
                f"--git-dir={remote}",
                "show-ref",
                "--verify",
                "--quiet",
                "refs/heads/translations",
                cwd=root,
                check=False,
            )
            self.assertNotEqual(default_branch.returncode, 0)

            translated = source / "i18n/fr/phases/01-foundations/lesson.md"
            translated.write_text("stale local copy\n", encoding="utf-8")
            run(
                "bash",
                "-euo",
                "pipefail",
                "-c",
                step_script(RESTORE_STEP),
                cwd=source,
                env=env,
            )
            self.assertEqual(translated.read_text(encoding="utf-8"), "traduit\n")
            worktrees = run("git", "worktree", "list", "--porcelain", cwd=source, capture=True)
            self.assertEqual(worktrees.stdout.count("worktree "), 1)
            self.assertFalse((runner_temp / "translation-publish").exists())

    def test_commit_failure_never_reports_publish_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, remote, runner_temp = create_publisher_fixture(root)
            hook = source / ".git/hooks/pre-commit"
            hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
            env = publisher_env(remote, runner_temp)
            configure_translation_remote(source, env)

            result = run(
                "bash",
                "-euo",
                "pipefail",
                "-c",
                publish_script(),
                cwd=source,
                env=env,
                capture=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("could not commit translation slice", result.stderr)
            self.assertIn("could not publish after retries", result.stderr)
            branch = run(
                "git",
                f"--git-dir={remote}",
                "show-ref",
                "--verify",
                "--quiet",
                f"refs/heads/{TEST_TRANSLATION_REF}",
                cwd=root,
                check=False,
            )
            self.assertNotEqual(branch.returncode, 0)


if __name__ == "__main__":
    unittest.main()
