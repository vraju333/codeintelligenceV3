"""Build browser links from the selected repository, without exposing credentials."""
import re
import subprocess
from urllib.parse import urlsplit, quote


def commit_url(remote, sha):
    if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", sha or ""):
        return None
    try:
        if "://" not in remote:
            match = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):(.+)", remote)
            if not match:
                return None
            remote = "ssh://" + match[1] + "/" + match[2]
        parsed = urlsplit(remote)
        if parsed.scheme not in ("https", "http", "ssh", "git"):
            return None
        host = parsed.hostname
        suffix = {"github.com": "/commit/", "bitbucket.org": "/commits/", "gitlab.com": "/-/commit/"}.get(host)
        if not suffix:
            return None
        path = parsed.path.strip("/").removesuffix(".git")
        parts = path.split("/")
        if len(parts) < 2 or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part in (".", "..") for part in parts):
            return None
        return "https://" + host + "/" + quote(path, safe="/") + suffix + sha
    except (ValueError, TypeError):
        return None


def attach_commit_links(project, history):
    try:
        remote = subprocess.run(["git", "-C", str(project), "remote", "get-url", "origin"], capture_output=True, text=True, timeout=5, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        remote = ""
    for commit in history.get("commits", []):
        commit["commit_url"] = commit_url(remote, commit.get("sha"))

    # Read only the displayed commits from local Git; no index rebuild.
    commits = history.get("commits", [])
    shas = [c["sha"] for c in commits if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", c.get("sha", ""))]
    authors = {}
    if shas:
        try:
            raw = subprocess.run(["git", "-C", str(project), "show", "-s", "--format=%H%x00%an", *shas, "--"], capture_output=True, encoding="utf-8", errors="replace", timeout=10, check=True).stdout
            for row in raw.splitlines():
                sha, sep, author = row.partition("\x00")
                if sep and sha in shas:
                    authors[sha] = author
        except (OSError, subprocess.SubprocessError):
            pass
    for commit in commits:
        commit["author_name"] = authors.get(commit.get("sha"))
