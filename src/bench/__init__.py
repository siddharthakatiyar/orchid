"""``orchid bench``: the PR replay benchmark (docs/BENCH.md).

Each merged human PR is rebuilt as a task (base = the PR's parent, task text from the PR title and body, diff withheld,
the PR's own tests as the hidden check), run through Orchid in ``local_ff`` mode and scored.
"""

RESULTS_SCHEMA = "orchid.bench.results/v1"
TASKS_SCHEMA = "orchid.bench.tasks/v1"
REPORT_SCHEMA = "orchid.bench.report/v1"
