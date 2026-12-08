from services.agent.git_commit_links import commit_url, attach_commit_links
import subprocess

SHA = "a" * 40

def test_providers():
    for remote, expected in [("https://secret@github.com/a/b.git", "https://github.com/a/b/commit/"), ("git@bitbucket.org:a/b.git", "https://bitbucket.org/a/b/commits/"), ("ssh://git@gitlab.com/a/sub/b.git", "https://gitlab.com/a/sub/b/-/commit/")]:
        assert commit_url(remote, SHA) == expected + SHA

def test_invalid():
    for remote in ["", "file:///a/b", "https://unknown.example/a/b", "https://github.com/a/../b"]:
        assert commit_url(remote, SHA) is None
    assert commit_url("https://github.com/a/b", "bad") is None

def test_local_remote(tmp_path):
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    history = {"commits": [{"sha": SHA}]}
    attach_commit_links(tmp_path, history)
    assert history["commits"][0]["commit_url"] is None
    subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin", "git@github.com:a/b.git"], check=True)
    attach_commit_links(tmp_path, history)
    assert history["commits"][0]["commit_url"] == "https://github.com/a/b/commit/" + SHA
