"""The Orchid planner (docs/PLANNER.md): an objective decomposed into a DAG of small tasks.

``model`` validates a plan and turns its nodes into task submissions; ``store`` keeps plans durably (migration 0009);
``generate`` runs the read-only ``plan`` role through the provider gateway; ``executor`` is the loop's reconcile step
that releases a task only when every dependency is DONE, blocks the dependents of a failed task and rolls the plan up.
"""
