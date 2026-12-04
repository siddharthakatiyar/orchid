# Host-pinned paths and removed evidence dumps

## Host-account paths

Runtime code and tools derive the host account's home from the passwd database
(`pwd.getpwuid(os.getuid()).pw_dir`, deliberately not `$HOME`, which sandboxes rewrite). A guard test
(`tests/test_host_paths.py`) fails on any new hard-coded `/home/<name>` path in `src/`, `tools/` or `config/`.

Ten files are the documented exception and still carry the original host path literal:

- `src/providers/codex_launch.py`, `src/providers/codex_status_wrapper.py`, `tools/probe_codex_descriptor_candidate.py`
  are hashed into `launch_implementation_sha256`, which the installed-helper qualification stores and compares;
  the path itself is part of `launch_policy_sha256` and of the permission-profile hashes.
- `src/providers/opencode_review.py`, `src/providers/opencode_review_runtime.py`,
  `src/providers/opencode_review_transport.py`, `tools/run_independent_review.py` are hashed into the OpenCode runtime identity.
- `docs/phase2a3d_codex_containment_qualification.json`, `docs/phase2d3_2_installed_helper_qualification.json`,
  `docs/phase2d4_2_installed_helper_qualification.json` store the matching `codex_binary_path`
  (tools such as `tools/run_restricted_candidate.py` read the executable path from them).

Changing any of these bytes makes the current qualification inapplicable (the selection fails closed). Convert them to
runtime-derived paths as part of the next host re-qualification and then empty `HOST_PINNED` in the guard test.

## Removed evidence dumps

Raw host evidence files `docs/phase*_evidence.json` (and the historical per-phase qualification records no code loads) are not
part of this repository: they contained thousands of host-local paths and per-file digests. The reports under `docs/` that
mention them describe their content; the files that code or tests load were kept.
