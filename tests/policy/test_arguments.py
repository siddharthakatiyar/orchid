"""Argument-level checks after a policy prefix match: an allowed command cannot become another one by its options."""

from __future__ import annotations

import shlex

import pytest

from policy import ActionRequest, evaluate, parse_policy
from policy.arguments import (
    OPTION_NOT_ALLOWED,
    PATH_OUTSIDE_WORKTREE,
    argument_violations,
)
from policy.store import PolicyStore
from providers.t3_approvals import ApprovalVerdict, PolicyApprovalGate, build_query
from state.store import StateStore

ALLOWED = ["git status", "git diff", "git log", "git show", "git add", "git commit", "git rev-parse", "ls", "cat",
           "head", "grep", "rg", "find", "wc", "du", "file", "tree", "python3 -m pytest"]
TESTS = ["pytest -q", "uv run --frozen python -m pytest"]


def policy(**overrides):
    document = {"allowed_commands": ALLOWED, "test_commands": TESTS, "max_runtime_seconds": 60}
    document.update(overrides)
    return parse_policy(document)


def decide(command: str, *, worktree=None, kind="command", **overrides):
    return evaluate(policy(**overrides), ActionRequest(kind, command=tuple(shlex.split(command)),
                                                       worktree=str(worktree) if worktree else None))


ACCEPTED = [
    "git status", "git status --short --branch", "git status -sb", "git status --porcelain=v2 -uno",
    "git diff", "git diff base cand", "git diff --stat base cand", "git diff --cached -- src/app.py",
    "git diff -U5 --name-only base..cand", "git diff --no-ext-diff --no-textconv base cand",
    "git log base..cand", "git log --oneline -5", "git log -n 3 --format=%H base..cand", "git log --grep fix --author x",
    "git log -S needle -p -- src", "git log -L 1,5:src/app.py", "git log --pretty=format:%s --stat=80",
    "git show --stat cand", "git show cand:path", "git show cand:src/app.py", "git show -s --format=%B HEAD~1",
    "git add -A", "git add src/app.py", "git add --all", "git add -u -- tests",
    'git commit -m "msg"', "git commit -am 'msg with ../ and /slash'", "git commit -m msg --trailer 'Co-Authored-By: x'",
    "git commit --no-verify -m msg", "git commit -F msg.txt", "git commit --file=msg.txt", "git commit -F -",
    "git rev-parse HEAD", "git rev-parse --abbrev-ref HEAD", "git rev-parse --show-toplevel", "git rev-parse --git-dir",
    "git rev-parse --short=8 HEAD",
    "python3 -m pytest", "python3 -m pytest -q", "python3 -m pytest -q tests/test_x.py -k name",
    "python3 -m pytest -q tests/test_x.py::test_one -x", "python3 -m pytest -rfE -p no:cacheprovider",
    "python3 -m pytest --pdb", "python3 -m pytest --co", "python3 -m pytest --import-mode=importlib",
    "python3 -m pytest --basetemp=.tmp/pytest", "python3 -m pytest --junitxml out/junit.xml",
    "python3 -m pytest -W error::DeprecationWarning", "python3 -m pytest -n 4", "python3 -m pytest -m 'not slow'",
    "pytest -q tests", "uv run --frozen python -m pytest -q",
    "ls", "ls src", "ls -la src", "cat src/app.py", "head -n 5 src/app.py", "grep -rn needle src", "grep needle",
    "grep -e /pattern/ src", "rg -n needle src", "find src -name '*.py'",
    # option values are told apart from paths per tool
    "grep -rn pat src", "grep -r pat", "grep -A3 pat file", "grep -A 3 pat src", "grep -C 3 pat src", "grep -drecurse pat",
    "grep -e'a/b' src", "grep -e /usr src", "grep --include='*.py' -rn pat .", "grep -ie pat src",
    "rg -n pat", "rg -tpy pat", "rg -t py pat src", "rg -C3 pat src", "rg -g '/vendor/**' pat", "rg --glob=/x pat",
    "rg -g '!../x' pat src", "rg -r /repl pat src", "rg --pre-glob '*.pdf' pat", "rg --files src",
    "find . -name '*.py'", "find src -type f", "find -s . -name x", "find -H src -type f", "find -E . -regex '.*py'",
    "find -f src -name x", "find . -newermt 2024-01-01", "find . -newer src",
    "du -sh .", "du -d 1 src", "wc -l src/app.py", "file src/app.py", "file -b src/app.py", "tree -L 2", "tree src",
    "ls -lR src",
]


@pytest.mark.parametrize("command", ACCEPTED)
def test_normal_worker_commands_are_still_accepted(command, tmp_path) -> None:
    assert decide(command).allowed, command
    assert decide(command, worktree=tmp_path).allowed, command


REFUSED_OPTIONS = [
    # git global options that change config, execution or the repository
    "git -c core.pager=sh status", "git -ccore.pager=sh status", "git --config-env=core.pager=X status",
    "git --exec-path=/tmp status", "git --git-dir=/tmp/x status", "git --git-dir /tmp/x status", "git --work-tree=/ status",
    "git --namespace=x status", "git -C /tmp status", "git -C .. status", "git --super-prefix=x status",
    "git --attr-source=HEAD status", "git -p status", "git --paginate status",
    # options that write files or run programs, in every spelling
    "git diff --output x", "git diff --output=x", "git diff --outp=x", "git diff --output-indicator-new=x",
    "git log --output=x", "git log --outp x", "git show --output=x cand", "git show --ext-diff", "git diff --ext-diff",
    "git show --textconv cand:f", "git log --textconv", "git diff --no-index a b", "git diff -Oorder", "git log --show-signature",
    "git commit --template t -m x", "git commit --templ=t", "git commit -t t", "git commit --fil=msg", "git commit --edit",
    "git commit -e -m x", "git commit -S -m x", "git commit --gpg-sign -m x", "git commit -p", "git commit -c HEAD",
    "git commit --pathspec-from-file=x", "git add -p", "git add --interactive", "git add -e", "git add --pathspec-from-file=x",
    "git add --dry-r .", "git status --shor", "git rev-parse --resolve-git-dir /tmp", "git log --max-c=1",
    # git subcommands without a spec still lose their well-known exec/write options
    "git format-patch -o /tmp HEAD~1", "git format-patch --output-directory=/tmp", "git fetch --upload-pack=sh",
    "git push --receive-pack=sh", "git push --exec=sh", "git grep -Ovim needle", "git grep --open-files-in-pager needle",
    "git clone --template=/tmp x", "git clone -u sh x", "git rebase -x sh HEAD~1", "git rebase --exec sh HEAD~1",
    "git archive -o /tmp/x HEAD", "git archive --remote=x HEAD",
    # pytest: plugin loading, other config, other roots, argument files, module-importing warnings
    "python3 -m pytest -p evil", "python3 -m pytest -pevil", "python3 -m pytest -qpevil", "python3 -m pytest -po",
    "python3 -m pytest -qp evil", "python3 -m pytest -c other.ini", "python3 -m pytest -qc other.ini",
    "python3 -m pytest --config-file=x.ini", "python3 -m pytest --config-file x.ini", "python3 -m pytest --inifile=x",
    "python3 -m pytest -o addopts=-pevil", "python3 -m pytest -xo addopts=", "python3 -m pytest --override-ini=x=y",
    "python3 -m pytest --rootdir=/", "python3 -m pytest --rootdir /", "python3 -m pytest --confcutdir=/",
    "python3 -m pytest --confc=/", "python3 -m pytest --pyargs pkg", "python3 -m pytest --pya pkg",
    "python3 -m pytest --pdbcls=mod:Cls", "python3 -m pytest @args.txt", "python3 -m pytest -W error::pkg.Warn",
    "python3 -m pytest -Werror::pkg.Warn", "python3 -m pytest --pythonwarnings=error::pkg.Warn",
    "uv run --frozen python -m pytest -p evil", "pytest -q -p evil",
    # file readers' own exec/write options
    "rg --pre sh needle", "rg --pre=sh needle", "find . -exec cat {} +", "find src -delete", "find . -fprint /tmp/x",
    "rg --hostname-bin=sh needle",
    # pytest: argparse expands any whole argument starting with "@", option values included
    "python3 -m pytest -q -k @args2.txt test_a.py", "python3 -m pytest -m @x", "python3 -m pytest -W @x",
    "python3 -m pytest -r @x", "python3 -m pytest --junitxml @x", "python3 -m pytest --junitxml=@x",
    "python3 -m pytest -- @x",
    # options that read the list of files to open from a file
    "wc --files0-from=list", "wc --files0-from list", "wc --files0=list", "du --files0-from=list", "file -f list",
    "file -bf list", "file --files-from list", "file --fi=list", "file --f list", "file --f=list", "tree --fromfile list",
    # recursion that follows symbolic links out of the worktree
    "grep -R pat .", "grep -rR pat .", "grep --dereference-recursive pat .", "grep --deref pat .", "grep -S -r pat .",
    "rg -L pat", "rg -nL pat", "rg --follow pat", "find -L .", "find -HL .", "find . -follow", "find -follow .",
    "du -L .", "du -sL .", "du --dereference .", "tree -l", "ls -RL", "ls --dereference -R",
    # tree writing files or re-running itself through a shell
    "tree -o out", "tree -oout", "tree -no out", "tree --output out", "tree -R",
]


@pytest.mark.parametrize("command", REFUSED_OPTIONS)
def test_risky_options_are_refused(command, tmp_path) -> None:
    policy_overrides = {"allowed_commands": ALLOWED + ["git"]}  # "git" alone so global options and any subcommand match
    for worktree in (None, tmp_path):
        decision = decide(command, worktree=worktree, **policy_overrides)
        assert not decision.allowed and decision.reasons == (OPTION_NOT_ALLOWED,), (command, decision)


REFUSED_PATHS = [
    "cat /etc/passwd", "cat ~/.ssh/id_rsa", "cat ~", "cat ../secret", "cat src/../../secret", "ls ..", "ls -la /",
    "head -n 5 /etc/passwd", "head -f/etc/passwd", "head -nf../x", "grep -r needle /etc", "grep needle ~/.netrc",
    "grep -f /etc/patterns src", "grep --file=/etc/patterns src", "grep -e x /etc", "rg needle /", "rg --files ~",
    "find / -name id_rsa", "find .. -name x", "find . -newer /etc/passwd",
    "git diff /etc/hosts f", "git diff -- ../outside", "git log -- ~/x", "git commit -F /etc/passwd",
    "git commit --file=../msg", "git commit -F~/msg", "git add /etc/passwd", "git show -S x /etc",
    "python3 -m pytest /tmp/tests", "python3 -m pytest ../other/tests", "python3 -m pytest ../x.py::test",
    "python3 -m pytest --basetemp=/tmp/x", "python3 -m pytest --basetemp /tmp/x", "python3 -m pytest --junitxml=/tmp/j.xml",
    "python3 -m pytest --log-file ~/log", "python3 -m pytest --debug=/tmp/d.log", "python3 -m pytest -- /etc",
    # a value-taking grep/rg option no longer passes for -e and swallows the path after it
    "grep root -drecurse /etc/passwd", "grep -drecurse root /etc/passwd", "grep root -mone /etc/passwd",
    "grep root -Dskip /etc/passwd", "grep --context 3 /etc/passwd", "grep --reg root /etc/passwd",
    "grep pat src -e x /etc", "rg root -tmake /etc/passwd", "rg -tmake root /etc/passwd",
    "rg root -Tmake /etc", "rg -f /etc/patterns src", "rg --ignore-file /etc/ign pat", "grep --exclude-from=/etc/x pat",
    # find: starting points after leading options (BSD -E -X -d -s -x, -f <path>; GNU -O<level>, -D <opts>)
    "find -s /etc -maxdepth 0", "find -E /etc", "find -X /etc", "find -d /etc", "find -x /etc", "find -sx /etc",
    "find -f /etc", "find -f/etc", "find -sf /etc .", "find -O3 /etc", "find -D tree /etc",
    "find -H -s /etc", "find -- /etc", "find . /etc -name x", "find . -samefile /etc/passwd",
    "find . -newermm /etc/passwd",
    # BSD find reads `)` and `,` as (nonexistent) starting points and keeps going
    "find ) /etc", "find , /etc", "find . ) /etc -name hosts",
]


@pytest.mark.parametrize("command", REFUSED_PATHS)
def test_paths_outside_the_worktree_are_refused(command, tmp_path) -> None:
    for worktree in (None, tmp_path):
        decision = decide(command, worktree=worktree)
        assert not decision.allowed and decision.reasons == (PATH_OUTSIDE_WORKTREE,), (command, decision)


def test_a_known_worktree_allows_absolute_paths_inside_it_and_refuses_symlink_escapes(tmp_path) -> None:
    worktree = tmp_path / "wt"
    (worktree / "src").mkdir(parents=True)
    (worktree / "src" / "app.py").write_text("x")
    (tmp_path / "secret").write_text("s")
    (worktree / "link").symlink_to(tmp_path / "secret")
    inside = f"cat {worktree / 'src' / 'app.py'}"
    assert decide(inside, worktree=worktree).allowed
    assert not decide(inside).allowed  # no worktree known: an absolute path cannot be shown to be inside
    assert decide("cat link").allowed  # lexically fine without a worktree ...
    assert decide("cat link", worktree=worktree).reasons == (PATH_OUTSIDE_WORKTREE,)  # ... but it points outside


def test_python_options_before_dash_m_never_reach_the_pytest_prefix() -> None:
    for command in ("python3 -I -m pytest -q", "python3 -c 'import os' -m pytest", "python3 -mpytest -q",
                    "python3 -m pytest_evil", "python3 -X importtime -m pytest"):
        assert decide(command).reasons == ("command_not_allowed",), command


def test_an_option_the_owner_wrote_in_the_entry_still_matches_as_written() -> None:
    overrides = {"allowed_commands": ["git diff --output", "python3 -m pytest -p myplugin", "cat /etc/hostname",
                                      "git -c color.ui=never status"]}
    assert decide("git diff --output report.txt base cand", **overrides).allowed
    assert decide("python3 -m pytest -p myplugin -q", **overrides).allowed
    assert decide("cat /etc/hostname", **overrides).allowed
    assert decide("git -c color.ui=never status --short", **overrides).allowed
    # ... but nothing beyond what the owner wrote
    assert decide("python3 -m pytest -p myplugin -p evil", **overrides).reasons == (OPTION_NOT_ALLOWED,)
    assert decide("python3 -m pytest -p other", **overrides).reasons == ("command_not_allowed",)
    assert decide("cat /etc/hostname /etc/shadow", **overrides).reasons == (PATH_OUTSIDE_WORKTREE,)
    assert decide("git -c color.ui=never status --output=x", **overrides).reasons == (OPTION_NOT_ALLOWED,)
    # the longest matching entry wins when a shorter one is refused
    both = {"allowed_commands": ["git diff", "git diff --output"]}
    assert decide("git diff --output x", **both).allowed


def test_test_commands_get_the_same_argument_checks() -> None:
    assert decide("pytest -q tests", kind="test_command").allowed
    assert decide("pytest -q -p evil", kind="test_command").reasons == (OPTION_NOT_ALLOWED,)
    assert decide("pytest -q /etc", kind="test_command").reasons == (PATH_OUTSIDE_WORKTREE,)
    assert decide("ls", kind="test_command").reasons == ("test_command_not_allowed",)


def test_unknown_commands_keep_prefix_behaviour() -> None:
    assert argument_violations(("make", "test", "--file=/etc/x")) == []
    assert decide("make test -f /tmp/Makefile", allowed_commands=["make test"]).allowed


def test_violations_name_the_token_that_starts_them() -> None:
    assert [(v.index, v.reason) for v in argument_violations(("git", "diff", "base", "--output", "x"))] == [
        (3, OPTION_NOT_ALLOWED)]
    assert [v.index for v in argument_violations(("python3", "-m", "pytest", "-q", "--basetemp", "/x"))] == [4]


def test_the_t3_approval_gate_judges_options_against_its_worktree(tmp_path) -> None:
    worktree = tmp_path / "wt"
    (worktree / "src").mkdir(parents=True)
    store = StateStore(tmp_path / "policy.db")
    PolicyStore(store).set("proj", {"allowed_engines": ["t3_engine"], "allowed_providers": ["t3-claude"],
                                    "allowed_commands": ["git diff", "cat"], "test_commands": ["python3 -m pytest"],
                                    "max_runtime_seconds": 60}, actor="owner", reason="test")
    gate = PolicyApprovalGate(store, "proj", engine_alias="t3_engine", provider_alias="t3-claude", worktree=worktree)
    ask = lambda command: gate.decide(build_query({"id": "r", "kind": "command"}, None, ("command", command)))
    assert ask("git diff base cand") == ApprovalVerdict(True, "standing_policy")
    assert ask(f"cat {worktree}/src/app.py").accept
    assert ask("/bin/bash -lc 'python3 -m pytest -q'").accept
    assert ask("git diff --output=/tmp/x") == ApprovalVerdict(False, OPTION_NOT_ALLOWED)
    assert ask("/bin/bash -lc 'git diff --output /tmp/x'") == ApprovalVerdict(False, OPTION_NOT_ALLOWED)
    assert ask("/bin/bash -lc 'python3 -m pytest -p evil'") == ApprovalVerdict(False, OPTION_NOT_ALLOWED)
    assert ask("/bin/bash -lc 'cat /etc/passwd'") == ApprovalVerdict(False, PATH_OUTSIDE_WORKTREE)
    assert ask(f"cat {tmp_path}/policy.db") == ApprovalVerdict(False, PATH_OUTSIDE_WORKTREE)
