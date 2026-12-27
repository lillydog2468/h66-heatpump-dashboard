"""Commit and push the published JSON, and nothing else."""

from __future__ import annotations

import subprocess
from pathlib import Path

from poller.export import PUBLISHED_FILES

ALLOWED_PUBLISH = tuple(f"docs/data/{name}" for name in PUBLISHED_FILES)
ELECTRICITY_PUBLISH = "docs/data/electricity.json"


class PublishError(Exception):
    pass


def _run(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=False,
        capture_output=True,
        text=True,
    )


def _ensure_allowlist(paths: list[str], *, extra: tuple[str, ...] = ()) -> list[str]:
    allowed = set(ALLOWED_PUBLISH) | set(extra)
    cleaned = []
    for path in paths:
        normal = path.replace("\\", "/").lstrip("./")
        if normal not in allowed:
            raise PublishError(f"refusing to publish {path}")
        cleaned.append(normal)
    return cleaned


def publish(
    repo: Path,
    *,
    remote: str,
    branch: str,
    push: bool,
    include_electricity: bool = False,
) -> str:
    """Commit docs/data JSON if it changed. Push when asked.

    Returns 'unchanged', 'committed', or 'pushed'.
    """
    repo = repo.resolve()
    extra = (ELECTRICITY_PUBLISH,) if include_electricity else ()
    paths = _ensure_allowlist(list(ALLOWED_PUBLISH) + list(extra), extra=extra)
    probe = _run(repo, "rev-parse", "--is-inside-work-tree")
    if probe.returncode != 0:
        raise PublishError(probe.stderr.strip() or "not a git repository")

    status = _run(repo, "status", "--porcelain", "--", *paths)
    if status.returncode != 0:
        raise PublishError(status.stderr.strip() or "git status failed")
    dirty = bool(status.stdout.strip())
    if dirty:
        added = _run(repo, "add", "--", *paths)
        if added.returncode != 0:
            raise PublishError(added.stderr.strip() or "git add failed")
        staged = _run(repo, "diff", "--cached", "--name-only", "--", *paths)
        if staged.returncode != 0:
            raise PublishError(staged.stderr.strip() or "git diff failed")
        extra = [
            line.strip()
            for line in staged.stdout.splitlines()
            if line.strip() and line.strip() not in set(paths)
        ]
        if extra:
            _run(repo, "restore", "--staged", "--", *paths)
            raise PublishError(f"refusing to commit {extra}")
        committed = _run(
            repo,
            "commit",
            "-m",
            "Update heat pump readings\n\nPublished by the read-only H66 poller.",
            "--",
            *paths,
        )
        if committed.returncode != 0:
            raise PublishError(committed.stderr.strip() or committed.stdout.strip() or "git commit failed")

    if not push:
        return "committed" if dirty else "unchanged"

    ahead = _run(repo, "status", "-sb")
    first = ahead.stdout.splitlines()[0] if ahead.stdout else ""
    needs_push = dirty or "ahead" in first
    if not needs_push:
        return "unchanged"
    pushed = _run(repo, "push", remote, branch)
    if pushed.returncode != 0:
        # Someone else (for example a code change pushed from elsewhere) moved
        # the branch. Rebase our JSON commit on top of it and try once more,
        # otherwise every later publish would be rejected as non-fast-forward.
        pulled = _run(repo, "pull", "--rebase", "--autostash", remote, branch)
        if pulled.returncode != 0:
            _run(repo, "rebase", "--abort")
            raise PublishError(
                (pulled.stderr.strip() or pulled.stdout.strip() or "git pull --rebase failed")
                + " (push was rejected: "
                + (pushed.stderr.strip() or "git push failed")
                + ")"
            )
        pushed = _run(repo, "push", remote, branch)
        if pushed.returncode != 0:
            raise PublishError(pushed.stderr.strip() or "git push failed")
    return "pushed"
