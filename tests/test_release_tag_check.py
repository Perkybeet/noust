# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A release is published only from a signed ``vX.Y.Z`` tag whose commit is on ``main``.

``scripts/verify_release_tag.py`` is the first job of ``release.yml`` and of ``obs.yml``. It is run
here against real repositories, signed with real SSH keys, because what it judges is what git and
``ssh-keygen`` say; and the workflows are read to see that every job waits for it and that it reads
its signers from ``main``.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"

SPEC = importlib.util.spec_from_file_location(
    "verify_release_tag", ROOT / "scripts" / "verify_release_tag.py"
)
assert SPEC is not None and SPEC.loader is not None
check = importlib.util.module_from_spec(SPEC)
sys.modules["verify_release_tag"] = check
SPEC.loader.exec_module(check)

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("ssh-keygen") is None,
    reason="needs git and ssh-keygen",
)


def _run(cwd: Path, *argv: str) -> str:
    result = subprocess.run(
        list(argv), cwd=cwd, capture_output=True, text=True, timeout=60, check=True
    )
    return result.stdout.strip()


def _key(directory: Path, name: str) -> Path:
    key = directory / name
    _run(directory, "ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(key))
    return key


class Repository:
    """A repository with a main branch, a maintainer's key and a stranger's."""

    def __init__(self, root: Path) -> None:
        self.root = root / "repo"
        self.root.mkdir()
        self.maintainer = _key(root, "maintainer")
        self.stranger = _key(root, "stranger")
        self.signers = root / "release-signers"
        public = (root / "maintainer.pub").read_text(encoding="utf-8").strip()
        self.signers.write_text(f'Perkybeet namespaces="git" {public}\n', encoding="utf-8")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Maintainer")
        self.git("config", "user.email", "maintainer@example.org")
        self.git("config", "gpg.format", "ssh")
        self.git("config", "commit.gpgsign", "false")
        self.commit("first")

    def git(self, *argv: str) -> str:
        return _run(self.root, "git", *argv)

    def commit(self, message: str) -> str:
        (self.root / "file").write_text(message, encoding="utf-8")
        self.git("add", "file")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def signed_tag(self, name: str, key: Path | None = None, at: str = "HEAD") -> None:
        self.git(
            "-c", f"user.signingkey={key or self.maintainer}", "tag", "-s", name, "-m", name, at
        )

    def verify(self, tag: str, **kwargs: Any) -> str:
        cwd = Path.cwd()
        try:
            import os

            os.chdir(self.root)
            return str(check.verify(tag, signers=self.signers, main="main", **kwargs))
        finally:
            os.chdir(cwd)


@pytest.fixture
def repo(tmp_path: Path) -> Repository:
    return Repository(tmp_path)


@pytest.mark.allow_subprocess
class TestTheTag:
    def test_a_signed_release_tag_on_main_is_accepted(self, repo: Repository) -> None:
        repo.signed_tag("v1.2.3")

        assert repo.verify("v1.2.3") == repo.git("rev-parse", "HEAD")

    @pytest.mark.parametrize(
        "name",
        ["main", "v1.2", "v1.2.3-rc1", "v01.2.3", "1.2.3", "v1.2.3\n", "v1.2.3;id", "refs/tags/v1"],
    )
    def test_anything_but_a_release_tag_name_is_refused_before_git_is_asked(
        self, repo: Repository, name: str
    ) -> None:
        with pytest.raises(check.Refused, match="not a release tag"):
            repo.verify(name)

    def test_a_commit_given_as_the_tag_is_refused(self, repo: Repository) -> None:
        with pytest.raises(check.Refused, match="not a release tag"):
            repo.verify(repo.git("rev-parse", "HEAD"))

    def test_a_lightweight_tag_is_refused(self, repo: Repository) -> None:
        repo.git("tag", "v1.2.3")

        with pytest.raises(check.Refused, match="lightweight"):
            repo.verify("v1.2.3")

    def test_an_annotated_tag_without_a_signature_is_refused(self, repo: Repository) -> None:
        repo.git("tag", "-a", "v1.2.3", "-m", "v1.2.3")

        with pytest.raises(check.Refused, match="not signed"):
            repo.verify("v1.2.3")

    def test_a_tag_signed_by_another_key_is_refused(self, repo: Repository) -> None:
        repo.signed_tag("v1.2.3", key=repo.stranger)

        with pytest.raises(check.Refused, match="not signed by an allowed signer"):
            repo.verify("v1.2.3")

    def test_a_signed_tag_object_under_another_name_is_refused(self, repo: Repository) -> None:
        repo.signed_tag("v1.2.3")
        signed = repo.git("rev-parse", "refs/tags/v1.2.3")
        repo.git("update-ref", "refs/tags/v9.9.9", signed)

        with pytest.raises(check.Refused, match=r"signed as 'v1\.2\.3'"):
            repo.verify("v9.9.9")

    def test_the_commit_is_handed_to_the_jobs_after_it(
        self, repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo.signed_tag("v1.2.3")
        output = tmp_path / "output"
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
        monkeypatch.chdir(repo.root)

        assert check.main(["v1.2.3", "--signers", str(repo.signers), "--main", "main"]) == 0
        assert output.read_text(encoding="utf-8") == f"commit={repo.git('rev-parse', 'HEAD')}\n"

    def test_a_tag_that_does_not_exist_is_refused(self, repo: Repository) -> None:
        with pytest.raises(check.Refused, match="not a tag"):
            repo.verify("v9.9.9")

    def test_a_signed_tag_on_a_commit_outside_main_is_refused(self, repo: Repository) -> None:
        repo.git("switch", "-q", "-c", "side")
        repo.commit("not reviewed")
        repo.signed_tag("v1.2.3")
        repo.git("switch", "-q", "main")

        with pytest.raises(check.Refused, match="not on main"):
            repo.verify("v1.2.3")

    def test_a_tag_on_another_commit_than_the_run_was_started_for_is_refused(
        self, repo: Repository
    ) -> None:
        first = repo.git("rev-parse", "HEAD")
        repo.commit("second")
        repo.signed_tag("v1.2.3")

        with pytest.raises(check.Refused, match="this run was started for"):
            repo.verify("v1.2.3", expect_commit=first)

    def test_an_empty_signers_file_refuses_every_tag(self, repo: Repository) -> None:
        repo.signed_tag("v1.2.3")
        repo.signers.write_text("", encoding="utf-8")

        with pytest.raises(check.Refused, match="missing or empty"):
            repo.verify("v1.2.3")


def _workflow(name: str) -> dict[str, Any]:
    data = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    if True in data:
        data["on"] = data.pop(True)
    assert isinstance(data, dict)
    return data


def _needs(job: dict[str, Any]) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


def _waits_for(jobs: dict[str, Any], name: str) -> set[str]:
    found: set[str] = set()
    pending = _needs(jobs[name])
    while pending:
        current = pending.pop()
        if current not in found:
            found.add(current)
            pending.extend(_needs(jobs[current]))
    return found


@pytest.mark.parametrize("name", ["release.yml", "obs.yml"])
class TestTheWorkflows:
    def test_every_job_waits_for_the_tag_check(self, name: str) -> None:
        jobs = _workflow(name)["jobs"]

        assert "tag" in jobs
        for job in set(jobs) - {"tag"}:
            assert "tag" in _waits_for(jobs, job), f"{name}: {job} does not wait for the tag check"

    def test_the_check_and_its_signers_are_read_from_main_never_from_the_tag(
        self, name: str
    ) -> None:
        job = _workflow(name)["jobs"]["tag"]
        checkout = next(step for step in job["steps"] if "actions/checkout" in step.get("uses", ""))
        run = "\n".join(step.get("run", "") for step in job["steps"])

        assert checkout["with"]["ref"] == "main"
        assert checkout["with"]["fetch-depth"] == 0
        assert "scripts/verify_release_tag.py" in run
        assert "--signers .github/release-signers" in run
        assert "--fetch origin" in run and "--main origin/main" in run
        assert "${{" not in run, "the tag reaches the shell as a variable, never as text"

    def test_the_tag_check_has_no_condition_and_no_secret(self, name: str) -> None:
        job = _workflow(name)["jobs"]["tag"]

        assert "if" not in job
        assert "secrets." not in yaml.safe_dump(job)


def test_the_signers_file_names_the_maintainers_release_key() -> None:
    lines = (ROOT / ".github" / "release-signers").read_text(encoding="utf-8").splitlines()

    assert len(lines) == 1
    assert lines[0].startswith('Perkybeet namespaces="git" ssh-ed25519 ')


def test_obs_stages_the_commit_the_check_verified_not_the_name_again() -> None:
    jobs = _workflow("obs.yml")["jobs"]
    checkout = next(s for s in jobs["stage"]["steps"] if "actions/checkout" in s.get("uses", ""))

    assert jobs["tag"]["outputs"]["commit"] == "${{ steps.check.outputs.commit }}"
    assert checkout["with"]["ref"] == "${{ needs.tag.outputs.commit }}"


def test_obs_writes_its_password_only_in_a_job_that_runs_nothing_of_the_release() -> None:
    """The package is staged in a job without the secret; the job with it uploads, with main's scripts."""
    jobs = _workflow("obs.yml")["jobs"]
    publish_checkout = next(
        s for s in jobs["publish"]["steps"] if "actions/checkout" in s.get("uses", "")
    )
    assert publish_checkout["with"]["ref"] == "main"
    with_secret = [n for n, j in jobs.items() if "secrets.OBS_PASS" in yaml.safe_dump(j)]

    assert with_secret == ["publish"]
    publish = jobs["publish"]
    text = yaml.safe_dump(publish)
    assert "stage.sh" not in text and "path: release" not in text
    assert "actions/download-artifact" in text
    assert "stage" in _needs(publish)
    assert "OBS_PASS" not in yaml.safe_dump(jobs["stage"])
