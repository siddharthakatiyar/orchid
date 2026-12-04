"""repo_url tasks refresh the mirror right before the implementation worktree is created."""

from __future__ import annotations

from supervisor.demo import create_demo_fixture


def test_mirror_refresh_runs_before_each_implementation_dispatch(tmp_path) -> None:
    fixture = create_demo_fixture(tmp_path)
    supervisor = fixture.supervisor()
    order: list[str] = []
    create = supervisor.worktrees.create_execution_worktree

    def recording_create(**kwargs):
        order.append("worktree")
        return create(**kwargs)

    supervisor.worktrees.create_execution_worktree = recording_create
    supervisor._mirror_refresh = lambda: order.append("refresh")  # what Orchid wires for repo_url tasks
    assert supervisor.run(fixture.ticket).state == "DONE"
    assert order[:2] == ["refresh", "worktree"]


def test_no_mirror_refresh_is_wired_for_local_repo_path_tasks(tmp_path) -> None:
    fixture = create_demo_fixture(tmp_path)
    assert fixture.supervisor()._mirror_refresh is None
