from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_workspaces_root
from app.db.client import close_db, db_read, init_db
from app.main import app


@pytest.fixture
def project(tmp_path, monkeypatch):
    repo = tmp_path / "project"
    repo.mkdir()
    (repo / ".git").mkdir()
    (repo / "AGENTS.md").write_text("project rules")
    monkeypatch.setenv("AGENTHUB_DATA_DIR", str(repo / ".agenthub-data"))
    monkeypatch.delenv("AGENTHUB_WORKSPACES_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    close_db()
    yield repo
    close_db()


def create(client, **options):
    return client.post("/api/conversations", json={"mode": "single", "agentIds": ["ag_pm"], **options})


def workspace(cid):
    with db_read() as db:
        return db.execute("SELECT * FROM workspaces WHERE conversation_id=?", (cid,)).fetchone()


def test_no_project_folders_are_independent_and_survive_root_change(project, monkeypatch):
    with TestClient(app) as client:
        ids = [create(client).json()["conversation"]["id"] for _ in range(2)]
        root = Path.home() / ".agenthub" / "workspaces"
        assert get_workspaces_root() == root
        for cid in ids:
            assert Path(workspace(cid)["root_path"]) == root / cid
            assert (root / cid).is_dir()
        (root / ids[0] / "keep.txt").write_text("keep")
    close_db()
    monkeypatch.setenv("AGENTHUB_WORKSPACES_DIR", str(project.parent / "other"))
    init_db()
    assert (Path(workspace(ids[0])["root_path"]) / "keep.txt").read_text() == "keep"


@pytest.mark.parametrize("marker", ["directory", "file"])
def test_no_project_rejects_git_ancestor_but_allows_bound_project(project, monkeypatch, marker):
    if marker == "file":
        (project / ".git").rmdir()
        (project / ".git").write_text("gitdir: ../repo/.git/worktrees/demo")
    monkeypatch.setenv("AGENTHUB_WORKSPACES_DIR", str(project / "nested" / "scratch"))
    with TestClient(app) as client:
        failed = create(client)
        assert failed.status_code == 400
        assert "AGENTHUB_WORKSPACES_DIR" in failed.json()["error"]
        assert not (project / "nested").exists()
        assert client.get("/api/conversations").json()["conversations"] == []
        local = create(client, boundPath=str(project)).json()["conversation"]
        assert local["workspaceMode"] == "local"
        assert Path(local["workspaceBoundPath"]) == project

def test_unbinding_existing_local_project_preserves_uploads_outside_checkout(project):
    with TestClient(app) as client:
        cid = create(client, boundPath=str(project)).json()["conversation"]["id"]
        old = Path(workspace(cid)["root_path"])
        (old / "uploads").mkdir()
        (old / "uploads" / "example").write_text("attachment")
        result = client.patch(f"/api/conversations/{cid}/workspace", json={"boundPath": None})
        assert result.status_code == 200
        root = Path(workspace(cid)["root_path"])
        assert root == get_workspaces_root() / cid
        assert (root / "uploads" / "example").read_text() == "attachment"
        assert not (root / "AGENTS.md").exists()
        assert (project / "AGENTS.md").is_file()


def test_switch_keeps_files_and_history_but_drops_native_sessions_and_grants(project):
    from app.db.client import db_tx
    from app.services.fs_service import get_workspace_for_conversation
    from app.services.workspace_utils import get_effective_cwd

    with TestClient(app) as client:
        cid = create(client).json()["conversation"]["id"]
        url = f"/api/conversations/{cid}/workspace"
        root = Path(workspace(cid)["root_path"])
        (root / "sandbox.txt").write_text("sandbox")
        with db_tx() as db:
            db.execute("INSERT INTO messages(id, conversation_id, role, parts, status, created_at) VALUES('m',?,'user','[]','complete',1)", (cid,))
            db.execute("INSERT INTO tool_approval_grants VALUES('g',?,'bash','test','test',1)", (cid,))
            db.execute("INSERT INTO provider_instances(id,driver_kind,display_name,created_at,updated_at) VALUES('p','workbuddy','WorkBuddy',1,1)")
            db.execute("""INSERT INTO provider_sessions(id,conversation_id,agent_id,provider_instance_id,driver_kind,
                       continuation_key,native_thread_id,workspace_cwd,created_at,updated_at)
                       VALUES('s',?,'ag_pm','p','workbuddy','key','native',?,1,1)""", (cid, str(root)))
        assert client.patch(url, json={"boundPath": str(project)}).status_code == 409
        assert client.patch(url, json={"boundPath": "relative", "confirmed": True}).status_code == 400
        assert workspace(cid)["mode"] == "sandbox"
        assert client.patch(url, json={"boundPath": str(project), "confirmed": True}).status_code == 200
        assert Path(get_effective_cwd(get_workspace_for_conversation(cid))) == project
        with db_read() as db:
            assert not db.execute("SELECT * FROM provider_sessions WHERE conversation_id=?", (cid,)).fetchone()
            assert not db.execute("SELECT * FROM tool_approval_grants WHERE conversation_id=?", (cid,)).fetchone()
            assert db.execute("SELECT id FROM messages WHERE conversation_id=?", (cid,)).fetchone()
        assert client.patch(url, json={"boundPath": None, "confirmed": True}).status_code == 200
        assert Path(get_effective_cwd(get_workspace_for_conversation(cid))) == root
        assert (root / "sandbox.txt").read_text() == "sandbox"
        assert not (project / "sandbox.txt").exists()


def test_switch_blocked_during_agent_and_background_tasks(project):
    from app.db.client import db_tx

    with TestClient(app) as client:
        cid = create(client).json()["conversation"]["id"]
        url = f"/api/conversations/{cid}/workspace"
        with db_tx() as db:
            db.execute("INSERT INTO agent_runs(id,conversation_id,agent_id,status,started_at) VALUES('r',?,'ag_pm','running',1)", (cid,))
        assert client.patch(url, json={"boundPath": str(project), "confirmed": True}).status_code == 409
        with db_tx() as db:
            db.execute("DELETE FROM agent_runs WHERE id='r'")
            db.execute("""INSERT INTO background_tasks(id,conversation_id,kind,title,command_or_tool,status,created_at,updated_at)
                         VALUES('bg',?,'bash','test','test','running',1,1)""", (cid,))
        assert client.patch(url, json={"boundPath": str(project), "confirmed": True}).status_code == 409
        assert workspace(cid)["mode"] == "sandbox"
        with db_tx() as db:
            db.execute("DELETE FROM background_tasks WHERE id='bg'")
