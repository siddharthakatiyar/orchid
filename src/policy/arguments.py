"""Argument-level rules for commands a standing policy allows by prefix.

A policy entry such as ``git diff`` or ``python3 -m pytest`` is an argv *prefix*, so everything after it used to be
unchecked: ``git diff --output=<path>`` writes anywhere, ``python3 -m pytest -p <plugin>`` imports code by name, and
``cat ~/.ssh/id_rsa`` reads host secrets. ``argument_violations`` parses the whole argv of the commands Orchid's policies
commonly allow and reports each risky construct with the index of the token that starts it; ``policy.model.evaluate``
refuses a command when a violation lies *beyond* the policy entry it matched. A risky option the owner wrote into the
entry itself (``git diff --output``) is the owner's explicit choice and is not refused.

Per command:

* ``git``: an **allowlist**. Global options before the subcommand must be in ``_GIT_GLOBAL_OK``; ``status``, ``diff``,
  ``log``, ``show``, ``add``, ``commit`` and ``rev-parse`` accept only the options listed for them, spelled exactly
  (git accepts unambiguous abbreviations such as ``--outp`` for parse-options commands; an abbreviation is simply not
  on the list). Positional arguments (revisions, pathspecs) must not name a path outside the worktree: ``git diff
  /etc/hosts f`` silently diffs outside the repository (implicit ``--no-index``). Other subcommands keep prefix
  behaviour plus a best-effort denylist of options known to run programs or write files.
* ``pytest`` (``pytest``, ``py.test``, ``python[3[.N]] -m pytest``, ``uv run ... pytest``): a **denylist**, because
  installed plugins add options an allowlist cannot know. Refused: ``-p <name>`` (``-p no:<name>`` only disables a
  plugin and stays allowed), ``-c``/``--config-file``/``--inifile``, ``-o``/``--override-ini``, ``--rootdir``,
  ``--confcutdir``, ``--pyargs``, ``--pdbcls``, any ``@argsfile`` argument (option values too), a ``-W`` category naming a module (``mod.Warning``
  imports ``mod``), and file-writing options (``--basetemp``, ``--junitxml``, ``--log-file``, ...) whose path is outside
  the worktree. Long names are matched by prefix as well (``--confc``), and short clusters are expanded (``-qpfoo``).
  Positional test paths (``tests/x.py::name``) must be inside the worktree.
* file readers (``ls``, ``cat``, ``head``, ``tail``, ``wc``, ``stat``, ``file``, ``nl``, ``du``, ``tree``, ``grep``,
  ``egrep``, ``fgrep``, ``rg``, ``find``): every path-like argument and option value must resolve inside the worktree;
  value-taking options are modelled per tool (grep/rg clusters, find's leading options) so a value never hides a path.
  Refused: ``rg --pre``/``--hostname-bin``, ``find -exec``/``-ok``/``-delete``/``-fprint``/``-fls``, options that read
  the file list from a file (``--files0-from``, ``file -f``, ``tree --fromfile``), recursion through symbolic links
  (``grep -R``, ``rg -L``, ``find -L``/``-follow``, ``du -L``, ``tree -l``, ``ls -L``) and ``tree -o``/``-R``.

Anything else (an owner-written entry such as ``make test`` or ``ruff check``) is matched by prefix only, as before.

A path is outside when it starts with ``~``, is absolute (unless it resolves inside a known worktree), or escapes with
``..``. With a worktree, relative paths are resolved against it, symlinks included; without one (verification test
commands), the check is lexical only.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

OPTION_NOT_ALLOWED = "command_option_not_allowed"
PATH_OUTSIDE_WORKTREE = "command_path_outside_worktree"


@dataclass(frozen=True)
class Violation:
    index: int  # the argv index of the token that starts the risky construct
    reason: str


# --- paths ------------------------------------------------------------------------------------


def path_outside(text: str, worktree: Path | None) -> bool:
    """Does ``text``, read as a path relative to the worktree, name something outside it?"""

    if text in ("", "-"):
        return False  # "-" is stdin/stdout
    if text.startswith("~"):
        return True
    if text.startswith("/"):
        if worktree is None:
            return True
        candidate = Path(text)
    else:
        normal = os.path.normpath(text)
        if normal == ".." or normal.startswith("../"):
            return True
        if worktree is None:
            return False
        candidate = worktree / text
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return True  # a symlink loop or unreadable component: not provably inside
    return resolved != worktree and worktree not in resolved.parents


def _cluster_outside(token: str, worktree: Path | None) -> bool:
    """A short-option cluster may carry an attached path anywhere after its first letter (``-if/etc/x``)."""

    return any(path_outside(token[k:], worktree) for k in range(2, len(token)) if token[k] in "/~.")


# --- a spec-driven parser (git subcommands) ---------------------------------------------------

NONE, REQUIRED, OPTIONAL = "none", "required", "optional"  # OPTIONAL: value only as ``--name=value`` / attached


@dataclass(frozen=True)
class OptionSpec:
    long: Mapping[str, str]  # name (without --) -> NONE | REQUIRED | OPTIONAL
    flags: str = ""  # short letters without a value
    short_required: str = ""  # value attached or the next token
    short_optional: str = ""  # value attached only
    numeric: bool = False  # ``-5`` (log's max-count)
    text_values: frozenset[str] = frozenset()  # options whose separate value is free text, never a path
    path_values: frozenset[str] = frozenset()  # options whose value (any form) must be inside the worktree
    positional_paths: bool = True


def _spec_violations(argv: Sequence[str], start: int, spec: OptionSpec, worktree: Path | None) -> list[Violation]:
    found: list[Violation] = []
    j, n, options_done = start, len(argv), False

    def value(index: int, name: str, text: str, separate: bool) -> None:
        if name in spec.path_values:
            if path_outside(text, worktree):
                found.append(Violation(index, PATH_OUTSIDE_WORKTREE))
        elif separate and name not in spec.text_values and path_outside(text, worktree):
            # a separate value git might instead read as a pathspec: judged like one
            found.append(Violation(index, PATH_OUTSIDE_WORKTREE))

    while j < n:
        token = argv[j]
        if options_done or token == "-" or not token.startswith("-"):
            if spec.positional_paths and path_outside(token, worktree):
                found.append(Violation(j, PATH_OUTSIDE_WORKTREE))
        elif token in ("--", "--end-of-options"):
            options_done = True
        elif token.startswith("--"):
            name, eq, attached = token[2:].partition("=")
            arity = spec.long.get(name)
            if arity is None or (eq and arity == NONE):
                found.append(Violation(j, OPTION_NOT_ALLOWED))
            elif eq:
                value(j, name, attached, False)
            elif arity == REQUIRED and j + 1 < n:
                value(j, name, argv[j + 1], True)
                j += 1
        elif spec.numeric and token[1:].isdigit():
            pass
        else:
            k = 1
            while k < len(token):
                letter = token[k]
                if letter in spec.flags:
                    k += 1
                    continue
                if letter in spec.short_required:
                    if k + 1 < len(token):
                        value(j, letter, token[k + 1:], False)
                    elif j + 1 < n:
                        value(j, letter, argv[j + 1], True)
                        j += 1
                elif letter in spec.short_optional:
                    value(j, letter, token[k + 1:], False)
                else:
                    found.append(Violation(j, OPTION_NOT_ALLOWED))
                break
        j += 1
    return found


def _names(arity: str, text: str) -> dict[str, str]:
    return {name: arity for name in text.split()}


# Options shared by diff, log and show. Deliberately absent: --output, --output-indicator-*, --ext-diff, --textconv
# (both only enable helpers named in host git config, never needed to read a change; --no-ext-diff and --no-textconv stay),
# --no-index (diffs arbitrary files), -O<orderfile> (reads a file).
_DIFF_LONG = {
    **_names(NONE, """
        patch no-patch raw patch-with-raw patch-with-stat compact-summary numstat shortstat cumulative summary name-only
        name-status no-color no-color-moved no-color-moved-ws no-renames find-copies-harder irreversible-delete pickaxe-all
        pickaxe-regex no-relative text ignore-cr-at-eol ignore-space-at-eol ignore-space-change ignore-all-space
        ignore-blank-lines function-context exit-code quiet no-ext-diff no-textconv no-prefix default-prefix
        ita-invisible-in-index ita-visible-in-index full-index binary no-abbrev minimal patience histogram indent-heuristic
        no-indent-heuristic check rename-empty no-rename-empty
    """),
    **_names(OPTIONAL, """
        stat dirstat dirstat-by-file submodule color color-moved color-moved-ws color-words word-diff find-renames
        find-copies break-rewrites relative ignore-submodules abbrev
    """),
    **_names(REQUIRED, """
        unified stat-width stat-name-width stat-graph-width stat-count diff-filter word-diff-regex src-prefix dst-prefix
        line-prefix anchored diff-algorithm inter-hunk-context ignore-matching-lines rotate-to skip-to
    """),
}
_DIFF_FLAGS = "pusRabwWzDc"
_DIFF_SHORT_REQUIRED = "SGI"
_DIFF_SHORT_OPTIONAL = "UMCBlX"
_DIFF_TEXT = frozenset({"S", "G", "I", "word-diff-regex", "ignore-matching-lines", "src-prefix", "dst-prefix",
                        "line-prefix", "anchored", "diff-filter"})

# Log options for log and show. Deliberately absent: --show-signature (runs gpg), --stdin, --alternate-refs.
_LOG_LONG = {
    **_DIFF_LONG,
    **_names(NONE, """
        oneline abbrev-commit no-abbrev-commit no-decorate graph reverse relative-date parents children left-right
        cherry-pick cherry-mark cherry boundary topo-order date-order author-date-order source follow do-walk merges
        no-merges first-parent exclude-first-parent-only not all all-match invert-grep regexp-ignore-case extended-regexp
        fixed-strings perl-regexp basic-regexp use-mailmap mailmap no-mailmap no-notes standard-notes no-standard-notes
        log-size full-diff simplify-merges full-history dense sparse simplify-by-decoration show-pulls walk-reflogs cc dd
        remerge-diff no-diff-merges clear-decorations single-worktree reflog combined-all-paths no-expand-tabs
        show-notes-by-default
    """),
    **_names(OPTIONAL, """
        pretty decorate branches tags remotes ancestry-path no-walk notes show-notes expand-tabs show-linear-break
    """),
    **_names(REQUIRED, """
        max-count skip since after until before since-as-filter author committer grep grep-reflog min-parents max-parents
        format date encoding exclude decorate-refs decorate-refs-exclude diff-merges glob
    """),
}
_LOG_SPEC = OptionSpec(
    _LOG_LONG,
    flags=_DIFF_FLAGS + "iEFPgmtr",
    short_required=_DIFF_SHORT_REQUIRED + "nL",
    short_optional=_DIFF_SHORT_OPTIONAL,
    numeric=True,
    text_values=_DIFF_TEXT | {"L", "author", "committer", "grep", "grep-reflog", "format", "date", "since", "after",
                              "until", "before", "since-as-filter", "exclude", "decorate-refs", "decorate-refs-exclude",
                              "glob", "encoding"},
)

_GIT_SPECS: dict[str, OptionSpec] = {
    "status": OptionSpec(
        {**_names(NONE, "short branch long verbose null no-column ahead-behind no-ahead-behind renames no-renames "
                        "show-stash no-show-stash"),
         **_names(OPTIONAL, "porcelain untracked-files ignored column find-renames ignore-submodules")},
        flags="sbvz", short_optional="uM",
    ),
    "diff": OptionSpec(
        {**_DIFF_LONG, **_names(NONE, "cached staged merge-base base ours theirs")},
        flags=_DIFF_FLAGS + "0123", short_required=_DIFF_SHORT_REQUIRED, short_optional=_DIFF_SHORT_OPTIONAL,
        text_values=_DIFF_TEXT,
    ),
    "log": _LOG_SPEC,
    "show": _LOG_SPEC,
    # Absent: -p/-i/-e (interactive, editor), --pathspec-from-file (reads a file).
    "add": OptionSpec(
        {**_names(NONE, "all no-all update dry-run verbose force intent-to-add ignore-removal no-ignore-removal "
                        "renormalize refresh ignore-errors ignore-missing sparse no-warn-embedded-repo"),
         **_names(REQUIRED, "chmod")},
        flags="AunvfN",
    ),
    # Absent: --template/-t (reads a template file), -e/--edit and -c/--reedit-message (editor), -p/--patch and
    # --interactive, -S/--gpg-sign (runs gpg), --pathspec-from-file. -F/--file must name a file inside the worktree.
    # --no-verify/-n only skips hooks, which can only remove execution, so it stays.
    "commit": OptionSpec(
        {**_names(NONE, "all quiet verbose dry-run short branch porcelain long null signoff no-signoff no-verify verify "
                        "allow-empty allow-empty-message no-edit amend no-post-rewrite include only reset-author status "
                        "no-status no-gpg-sign"),
         **_names(REQUIRED, "message author date trailer cleanup reuse-message fixup squash file"),
         **_names(OPTIONAL, "untracked-files")},
        flags="aqvnsizo", short_required="mCF", short_optional="u",
        text_values=frozenset({"m", "message", "author", "date", "trailer", "cleanup", "C", "reuse-message", "fixup",
                               "squash"}),
        path_values=frozenset({"F", "file"}),
    ),
    # rev-parse matches its options exactly (no abbreviations); --git-dir here is a query, not the global option.
    # Absent: --resolve-git-dir (probes an arbitrary path), --parseopt, --sq-quote.
    "rev-parse": OptionSpec(
        {**_names(NONE, "verify quiet show-toplevel show-prefix show-cdup git-dir absolute-git-dir git-common-dir "
                        "is-inside-work-tree is-inside-git-dir is-bare-repository is-shallow-repository symbolic "
                        "symbolic-full-name all sq revs-only no-revs flags no-flags not local-env-vars "
                        "show-superproject-working-tree shared-index-path"),
         **_names(OPTIONAL, "abbrev-ref short branches tags remotes show-object-format disambiguate"),
         **_names(REQUIRED, "since after until before default path-format glob exclude git-path")},
        flags="q",
        text_values=frozenset({"since", "after", "until", "before", "glob", "exclude", "git-path", "default"}),
    ),
}

# Global options (before the subcommand) that change nothing but output or locking. Everything else is refused,
# notably -c, --config-env, --exec-path, --git-dir, --work-tree, --namespace, -C, --super-prefix, --attr-source and -p
# (runs the configured pager).
_GIT_GLOBAL_OK = frozenset({"--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs", "--no-advice",
                            "--no-replace-objects"})
_GIT_GLOBAL_VALUED = frozenset({"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env",
                                "--attr-source"})

# Best effort for subcommands without a spec: long options (and their abbreviations) that run a program, write a file
# or point git elsewhere, and per-subcommand short forms of the same.
_GIT_GENERIC_DENY = ("upload-pack", "receive-pack", "exec", "extcmd", "template", "git-dir", "work-tree",
                     "separate-git-dir", "output", "output-directory", "open-files-in-pager", "ext-diff", "textconv",
                     "config", "no-index", "remote", "tool")
_GIT_GENERIC_SHORT_DENY = {"format-patch": "o", "grep": "O", "clone": "cu", "rebase": "x", "difftool": "xt",
                           "mergetool": "t", "archive": "o", "config": "fe"}


def _git_violations(argv: Sequence[str], worktree: Path | None) -> list[Violation]:
    found: list[Violation] = []
    i, n = 1, len(argv)
    while i < n and argv[i].startswith("-"):
        token = argv[i]
        if token not in _GIT_GLOBAL_OK:
            found.append(Violation(i, OPTION_NOT_ALLOWED))
            if token in _GIT_GLOBAL_VALUED:
                i += 1  # skip its value so the subcommand is still found
        i += 1
    if i >= n:
        return found
    subcommand = argv[i]
    spec = _GIT_SPECS.get(subcommand)
    if spec is not None:
        return found + _spec_violations(argv, i + 1, spec, worktree)
    shorts = _GIT_GENERIC_SHORT_DENY.get(subcommand, "")
    for j in range(i + 1, n):
        token = argv[j]
        if token in ("--", "--end-of-options"):
            break
        if token.startswith("--"):
            name = token[2:].partition("=")[0]
            if name and any(denied.startswith(name) for denied in _GIT_GENERIC_DENY):
                found.append(Violation(j, OPTION_NOT_ALLOWED))
        elif token.startswith("-") and any(letter in shorts for letter in token[1:]):
            found.append(Violation(j, OPTION_NOT_ALLOWED))
    return found


# --- pytest -----------------------------------------------------------------------------------

_PYTEST_DENY = ("config-file", "inifile", "override-ini", "rootdir", "confcutdir", "pyargs", "pdbcls")
_PYTEST_PATH_REQUIRED = ("basetemp", "junitxml", "junit-xml", "log-file", "resultlog", "report-log")
_PYTEST_PATH_OPTIONAL = ("debug",)
_PYTEST_EXACT_OK = frozenset({"co", "pdb"})  # pytest's own --co (--collect-only) and --pdb, not --confcutdir/--pdbcls
_PYTEST_VALUED_SHORT = "kmrW"  # built-in short options whose value follows (attached or next token)
_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")


def _warning_imports(spec: str) -> bool:
    """A ``-W action:message:category:module:lineno`` whose category names a module (``pkg.Warn``) imports it."""

    parts = spec.split(":")
    return len(parts) > 2 and "." in parts[2]


def _long_hits(name: str, names: Sequence[str]) -> str | None:
    if name in _PYTEST_EXACT_OK or not name:
        return None
    return next((full for full in names if full == name or full.startswith(name)), None)


def _pytest_violations(argv: Sequence[str], start: int, worktree: Path | None) -> list[Violation]:
    # argparse expands every whole argument that starts with "@" into the lines of that file before parsing, whatever
    # its position: an option value (-k @args), a test path, or a token after "--". "--opt=@file" is refused as well.
    found = [Violation(j, OPTION_NOT_ALLOWED) for j in range(start, len(argv))
             if argv[j].startswith("@") or (argv[j].startswith("-") and "=@" in argv[j])]
    j, n, options_done = start, len(argv), False
    while j < n:
        token = argv[j]
        if token.startswith("@"):
            pass  # refused above
        elif options_done or token == "-" or not token.startswith("-"):
            if path_outside(token.split("::", 1)[0], worktree):
                found.append(Violation(j, PATH_OUTSIDE_WORKTREE))
        elif token == "--":
            options_done = True
        elif token.startswith("--"):
            name, eq, attached = token[2:].partition("=")
            if _long_hits(name, _PYTEST_DENY):
                found.append(Violation(j, OPTION_NOT_ALLOWED))
            elif _long_hits(name, _PYTEST_PATH_OPTIONAL):
                if eq and path_outside(attached, worktree):
                    found.append(Violation(j, PATH_OUTSIDE_WORKTREE))
            elif _long_hits(name, _PYTEST_PATH_REQUIRED) or name == "pythonwarnings":
                origin = j
                if not eq and j + 1 < n:
                    j += 1
                    attached = argv[j]
                if name == "pythonwarnings":
                    if _warning_imports(attached):
                        found.append(Violation(origin, OPTION_NOT_ALLOWED))
                elif path_outside(attached, worktree):
                    found.append(Violation(origin, PATH_OUTSIDE_WORKTREE))
        else:
            # A short cluster: -q, -qx, -pNAME, -qp NAME, -kEXPR ... Unknown letters (plugin flags) are read as flags,
            # so a risky letter after them is still found.
            k, origin = 1, j
            while k < len(token):
                letter = token[k]
                if letter in "co":
                    found.append(Violation(origin, OPTION_NOT_ALLOWED))
                    break
                if letter == "p" or letter in _PYTEST_VALUED_SHORT:
                    text = token[k + 1:]
                    if not text and j + 1 < n:
                        j += 1
                        text = argv[j]
                    if letter == "p" and not text.startswith("no:"):
                        found.append(Violation(origin, OPTION_NOT_ALLOWED))  # -p no:NAME only disables a plugin
                    elif letter == "W" and _warning_imports(text):
                        found.append(Violation(origin, OPTION_NOT_ALLOWED))
                    break
                k += 1
        j += 1
    return found


def _pytest_start(argv: Sequence[str]) -> int | None:
    """Where pytest's own arguments start, or None when this is not a pytest invocation we recognise."""

    def at(i: int) -> int | None:
        if i < len(argv) and os.path.basename(argv[i]) in ("pytest", "py.test"):
            return i + 1
        if i + 2 < len(argv) and _PYTHON.fullmatch(os.path.basename(argv[i])) and tuple(argv[i + 1:i + 3]) == ("-m", "pytest"):
            return i + 3
        return None

    found = at(0)
    if found is None and len(argv) > 1 and os.path.basename(argv[0]) == "uv" and argv[1] == "run":
        found = next((s for s in (at(i) for i in range(2, len(argv))) if s is not None), None)
    return found


# --- file readers -----------------------------------------------------------------------------

_READERS = frozenset({"ls", "cat", "head", "tail", "wc", "stat", "file", "nl", "du", "tree"})


@dataclass(frozen=True)
class _ToolRules:
    """How one file reader's options are spelled. A value-taking short letter takes the rest of its cluster, or the next
    token when it is last (``-A3``, ``-A 3``, ``-drecurse``). Long options take a separate value only when listed in
    ``long_values`` by exact name: guessing that an option takes a value when it does not would hide the next token
    (a path) as that value, so an unknown option is read as a flag and its value, if any, is checked like a path."""

    short_values: str = ""
    long_values: frozenset[str] = frozenset()
    refused_short: str = ""  # letters refused wherever they appear before a value-taking letter
    refused_long: Mapping[str, int] = field(default_factory=dict)  # name -> shortest abbreviation getopt would accept
    unchecked: frozenset[str] = frozenset()  # option values that are patterns, globs or text, never read as paths
    pattern_options: frozenset[str] = frozenset()  # options that supply the pattern: no positional pattern then
    pattern_slot: bool = False  # the first positional is the pattern unless a pattern option is given
    precise: bool = False  # option grammar modelled fully; otherwise short clusters are also scanned for attached paths


def _rules(short_values: str = "", long_values: str = "", refused_short: str = "", refused_long: Mapping[str, int] | None = None,
           unchecked: str = "", pattern_options: str = "", **kwargs: bool) -> _ToolRules:
    return _ToolRules(short_values, frozenset(long_values.split()), refused_short, dict(refused_long or {}),
                      frozenset(unchecked.split()), frozenset(pattern_options.split()), **kwargs)


# grep: the value-taking options GNU and BSD grep share (-A -B -C -D -d -e -f -m). --context takes a separate value in GNU
# grep but only ``--context=N`` in BSD grep, so it is read as a flag. -R (GNU) and -S (BSD) make recursion follow
# symbolic links out of the worktree; -r stays allowed.
_GREP_RULES = _rules(
    short_values="ABCDdefm",
    long_values="after-context before-context devices directories regexp file max-count exclude exclude-dir "
                "exclude-from include include-dir binary-files group-separator",
    refused_short="RS",
    refused_long={"dereference-recursive": 3},
    unchecked="e regexp include exclude exclude-dir include-dir binary-files group-separator devices directories",
    pattern_options="e f regexp file",
    pattern_slot=True, precise=True,
)
# ripgrep (exact long names, no abbreviations). -L/--follow follows symbolic links; --pre and --hostname-bin run programs.
_RG_RULES = _rules(
    short_values="ABCdEefgjMmrtT",
    long_values="regexp file encoding max-count threads glob iglob max-depth maxdepth type type-not after-context "
                "before-context context max-columns replace pre pre-glob dfa-size-limit engine regex-size-limit "
                "ignore-file max-filesize type-add type-clear color colors context-separator field-context-separator "
                "field-match-separator hostname-bin hyperlink-format path-separator sort sortr generate",
    refused_short="L",
    refused_long={"follow": 6, "pre": 3, "hostname-bin": 12},
    unchecked="e regexp g glob iglob pre-glob r replace t type T type-not type-add type-clear colors context-separator "
              "field-context-separator field-match-separator path-separator hyperlink-format engine sort sortr color "
              "encoding E generate",
    pattern_options="e f regexp file files type-list",
    pattern_slot=True, precise=True,
)
_READER_RULES: dict[str, _ToolRules] = {
    # -L with -R lists directories through symbolic links out of the worktree.
    "ls": _rules(short_values="ITw", refused_short="L", refused_long={"dereference": 11}),
    # --files0-from reads the list of files to open from a file (or stdin), so those names are never seen here.
    "wc": _rules(refused_long={"files0-from": 1}),
    "du": _rules(short_values="BdItX", refused_short="L", refused_long={"files0-from": 1, "dereference": 11}),
    "file": _rules(short_values="eFfmP", refused_short="f", refused_long={"files-from": 1}),
    # -l follows symbolic links; -o/--output writes a file; -R re-runs tree through a shell per directory;
    # --fromfile reads the listing from files.
    "tree": _rules(short_values="LPIoHT", refused_short="loR", refused_long={"fromfile": 8, "output": 8}),
}
_GENERIC_RULES = _ToolRules()


def _long_refused(name: str, refused: Mapping[str, int]) -> bool:
    return any(name == full or (len(name) >= shortest and full.startswith(name)) for full, shortest in refused.items())


def _reader_violations(argv: Sequence[str], worktree: Path | None, rules: _ToolRules) -> list[Violation]:
    """Every path-like argument and option value of a reading command must be inside the worktree. For grep and rg the
    first positional is the pattern unless a pattern option (-e, -f, rg --files, ...) is given anywhere: both tools
    permute arguments, so a later option still changes how an earlier positional is read."""

    found: list[Violation] = []
    positionals: list[int] = []
    explicit_pattern = False
    j, n, options_done = 1, len(argv), False

    def value(origin: int, option: str, text: str) -> None:
        if option not in rules.unchecked and path_outside(text, worktree):
            found.append(Violation(origin, PATH_OUTSIDE_WORKTREE))

    while j < n:
        token = argv[j]
        if options_done or token == "-" or not token.startswith("-"):
            positionals.append(j)
        elif token == "--":
            options_done = True
        elif token.startswith("--"):
            option, eq, attached = token[2:].partition("=")
            if _long_refused(option, rules.refused_long):
                found.append(Violation(j, OPTION_NOT_ALLOWED))
            if option in rules.pattern_options or (rules is _GREP_RULES and option and (
                    "regexp".startswith(option) or "file".startswith(option))):
                explicit_pattern = True  # getopt also accepts --reg / --fil abbreviations
            if eq:
                value(j, option, attached)
            elif option in rules.long_values and j + 1 < n:
                j += 1
                value(j - 1, option, argv[j])
        else:
            origin = j
            for k in range(1, len(token)):
                letter = token[k]
                if letter in rules.refused_short:
                    found.append(Violation(origin, OPTION_NOT_ALLOWED))
                if letter in rules.pattern_options:
                    explicit_pattern = True
                if letter in rules.short_values:
                    if not rules.precise and _cluster_outside(token, worktree):
                        found.append(Violation(origin, PATH_OUTSIDE_WORKTREE))
                    elif k + 1 < len(token):
                        value(origin, letter, token[k + 1:])
                    elif j + 1 < n:
                        j += 1
                        value(origin, letter, argv[j])
                    break
            else:
                if _cluster_outside(token, worktree):
                    found.append(Violation(origin, PATH_OUTSIDE_WORKTREE))
        j += 1
    if rules.pattern_slot and not explicit_pattern:
        positionals = positionals[1:]
    found.extend(Violation(p, PATH_OUTSIDE_WORKTREE) for p in positionals if path_outside(argv[p], worktree))
    return sorted(found, key=lambda v: v.index)


# find. Leading options before the starting points: GNU -H -P, -D <debug>, -O<level>; BSD -E -H -P -X -d -s -x (a getopt
# cluster) and -f <path>, which names one more starting point. -L and -follow follow symbolic links out of the worktree.
_FIND_DENY = frozenset({"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls",
                        "-follow", "-files0-from"})
_FIND_LEADING = re.compile(r"-[EHLPXdsx]*(?:f.*)?")
_FIND_REFERENCE = re.compile(r"-(?:[ac]?newer|newer[aBcm][aBcmt]?|samefile)")  # the next token names a file


def _find_violations(argv: Sequence[str], worktree: Path | None) -> list[Violation]:
    found: list[Violation] = []
    j, n = 1, len(argv)
    while j < n:  # leading options
        token = argv[j]
        if token == "--":
            j += 1
            break
        if token == "-D":
            j += 2
        elif re.fullmatch(r"-O\d*", token):
            j += 1
        elif len(token) > 1 and token not in _FIND_DENY and _FIND_LEADING.fullmatch(token):
            origin = j
            for k in range(1, len(token)):
                if token[k] == "L":
                    found.append(Violation(origin, OPTION_NOT_ALLOWED))
                elif token[k] == "f":
                    text = token[k + 1:]
                    if not text and j + 1 < n:
                        j += 1
                        text = argv[j]
                    if path_outside(text, worktree):
                        found.append(Violation(origin, PATH_OUTSIDE_WORKTREE))
                    break
            j += 1
        else:
            break
    # BSD find reads `)` and `,` as starting points (nonexistent paths), not as the start of the expression: keep checking past them.
    while j < n and not ((argv[j].startswith("-") and argv[j] != "-") or argv[j] in ("(", "!")):
        if path_outside(argv[j], worktree):  # a starting point
            found.append(Violation(j, PATH_OUTSIDE_WORKTREE))
        j += 1
    for j in range(j, n):  # the expression
        token = argv[j]
        if token in _FIND_DENY:
            found.append(Violation(j, OPTION_NOT_ALLOWED))
        elif _FIND_REFERENCE.fullmatch(argv[j - 1]) and path_outside(token, worktree):
            found.append(Violation(j, PATH_OUTSIDE_WORKTREE))
    return found


# --- entry point ------------------------------------------------------------------------------


def argument_violations(argv: Sequence[str], worktree: Path | None = None) -> list[Violation]:
    """Risky constructs in ``argv`` for the commands with built-in rules; ``[]`` for any other command.

    ``worktree`` must already be resolved (``Path.resolve()``); relative arguments are read against it."""

    if not argv:
        return []
    name = os.path.basename(argv[0])
    if name == "git":
        return _git_violations(argv, worktree)
    start = _pytest_start(argv)
    if start is not None:
        return _pytest_violations(argv, start, worktree)
    if name in _READERS:
        return _reader_violations(argv, worktree, _READER_RULES.get(name, _GENERIC_RULES))
    if name in ("grep", "egrep", "fgrep"):
        return _reader_violations(argv, worktree, _GREP_RULES)
    if name == "rg":
        return _reader_violations(argv, worktree, _RG_RULES)
    if name == "find":
        return _find_violations(argv, worktree)
    return []


__all__ = ["OPTION_NOT_ALLOWED", "PATH_OUTSIDE_WORKTREE", "Violation", "argument_violations", "path_outside"]
