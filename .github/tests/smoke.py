"""Run two syncs against a synthetic Plain workspace and check the local warehouse."""

import json
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import queries
from connector import connector
from plain_api import Client


def sync_workspace(project: Path, *, deleted: bool) -> None:
    stamp = {"iso8601": "2026-01-01T00:00:00Z"}
    account = {
        "id": "a1",
        "externalId": "example",
        "name": "Example",
        "primaryDomain": None,
        "tier": None,
        "createdAt": stamp,
        "updatedAt": stamp,
    }
    user = {
        "id": "u1",
        "email": "member@example.invalid",
        "isDeleted": deleted,
        "createdAt": stamp,
        "updatedAt": stamp,
    }

    def execute(query, variables=None, **kwargs):
        if query == queries.MY_WORKSPACE:
            return {"myWorkspace": {"id": "workspace_example"}}
        if query == queries.ACCOUNTS:
            filters = variables["filters"]
            assert filters["isDeleted"] is False
            rows = [] if deleted or "updatedAt" in filters else [account]
            field = "accounts"
        else:
            field, rows = {
                queries.USERS: ("users", [user]),
                queries.DELETED_ACCOUNTS: (
                    "accounts",
                    [{"id": "a1"}] if deleted else [],
                ),
                queries.CUSTOMERS: ("customers", []),
                queries.THREADS: ("threads", []),
                queries.DELETED_CUSTOMERS: ("deletedCustomers", []),
                queries.DELETED_THREADS: ("deletedThreads", []),
                queries.WORKFLOW_EXECUTIONS: ("workflowExecutionsForWorkspace", []),
            }[query]
        return {
            field: {
                "edges": [{"node": row} for row in rows],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            }
        }

    state_file = project / "files" / "state.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    with patch.object(Client, "execute", side_effect=execute):
        connector.debug(
            project_path=str(project),
            configuration={"api_key": "plainApiKey_synthetic"},
            state=state,
        )

    assert json.loads(state_file.read_text())["workspace_id"] == "workspace_example"
    with duckdb.connect(str(project / "files" / "warehouse.db"), read_only=True) as db:
        assert db.sql(
            "select id, _fivetran_deleted from tester.accounts"
        ).fetchall() == [("a1", deleted)]
        assert db.sql("select id, _fivetran_deleted from tester.users").fetchall() == [
            ("u1", deleted)
        ]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        project = Path(directory)
        for source in [*ROOT.glob("*.py"), ROOT / "pyproject.toml"]:
            shutil.copy(source, project)
        sync_workspace(project, deleted=False)
        sync_workspace(project, deleted=True)
