"""Bench engines that run the mock supervisor with scope amendments switched on (tests/bench/test_bench.py)."""

from bench.engines import SPRAWL_PATH, run_mock
from policy.scope_amendment import ScopeAmendmentPolicy


def approves_sprawl(job):
    """The policy auto-approves the mock's out-of-contract edit, so it is integrated under a recorded amendment."""

    return run_mock(job, scope_amendment_policy=ScopeAmendmentPolicy(auto_approve=(SPRAWL_PATH,)))


def denies_sprawl(job):
    """Switched on, but the file is on the policy's never list: denied, so nothing is integrated."""

    return run_mock(job, scope_amendment_policy=ScopeAmendmentPolicy(never=(SPRAWL_PATH,)))


def approves_literal_bracket_file(job):
    """The out-of-contract edit is the literal file ``docs/notes[1].md`` (glob metacharacters in the name)."""

    return run_mock(job, scope_amendment_policy=ScopeAmendmentPolicy(auto_approve=("@docs",)))
