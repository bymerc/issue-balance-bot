"""Shared Git commit/rebase/push helper with retry & backoff for multi-workflow concurrency safety."""
from __future__ import annotations

import argparse
import subprocess
import time
from pathlib import Path
from typing import Sequence

RETRYABLE_PUSH_TOKENS = (
    "cannot lock ref",
    "non-fast-forward",
    "fetch first",
    "[rejected]",
    "remote rejected",
    "failed to push some refs",
)


def git_commit_and_push(
    root: Path,
    paths: Sequence[str],
    message: str,
    max_attempts: int = 5,
    branch: str = "main",
    user_name: str = "issue-balance-bot",
    user_email: str = "bot@issue-balance.local",
) -> bool:
    """Stage `paths`, commit if changed, then rebase-pull and push with retries.

    Returns True if a new commit was pushed, False if there were no staged changes.
    """
    clean_paths = [str(p).strip() for p in paths if str(p).strip()]
    if not clean_paths:
        return False

    subprocess.run(["git", "config", "user.name", user_name], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", user_email], cwd=root, check=True)
    subprocess.run(["git", "add", "-A", "--", *clean_paths], cwd=root, check=True)

    diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=root)
    if diff.returncode == 0:
        return False

    subprocess.run(["git", "commit", "-m", message], cwd=root, check=True)

    for attempt in range(1, max_attempts + 1):
        pull_res = subprocess.run(
            ["git", "pull", "--rebase", "--autostash", "origin", branch],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if pull_res.returncode != 0:
            subprocess.run(["git", "rebase", "--abort"], cwd=root, capture_output=True)
            print(f"[git_sync pull {attempt}/{max_attempts}] failed:\n{pull_res.stdout}{pull_res.stderr}")
            if attempt == max_attempts:
                pull_res.check_returncode()
            time.sleep(min(15, 2 ** (attempt - 1)))
            continue

        push_res = subprocess.run(
            ["git", "push", "origin", f"HEAD:{branch}"],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if push_res.returncode == 0:
            if push_res.stdout or push_res.stderr:
                print(f"{push_res.stdout}{push_res.stderr}", end="")
            return True

        err_text = f"{push_res.stdout}{push_res.stderr}"
        print(f"[git_sync push {attempt}/{max_attempts}] failed:\n{err_text}")
        retryable = any(tok in err_text.lower() for tok in RETRYABLE_PUSH_TOKENS)
        if not retryable or attempt == max_attempts:
            push_res.check_returncode()
        time.sleep(min(15, 2 ** (attempt - 1)))

    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Commit, rebase-pull, and push with retries")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--message", "-m", required=True)
    parser.add_argument("--paths", nargs="+", required=True)
    parser.add_argument("--branch", default="main")
    parser.add_argument("--max-attempts", type=int, default=5)
    args = parser.parse_args()

    pushed = git_commit_and_push(
        root=args.root,
        paths=args.paths,
        message=args.message,
        max_attempts=args.max_attempts,
        branch=args.branch,
    )
    print("pushed" if pushed else "no_changes")


if __name__ == "__main__":
    main()
