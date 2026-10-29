"""Exact reviewed native dependency; observation never grants workload readiness.

The maintenance enum is accepted only by fixed non-generation qualification.
Normal operations still require their applicable, current qualification record.
Historical launch bindings are data, not alternate executable selections.
"""
from __future__ import annotations

from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess


class ReviewedQualificationCandidate(Enum):
    BUBBLEWRAP_012 = 'orchid-bubblewrap-0.12.0'
    PATCHED_CODEX = 'orchid-codex-0.153.4-owned-masks'


REVIEWED_CANDIDATE = ReviewedQualificationCandidate.BUBBLEWRAP_012
REVIEWED_OFFLINE_CANDIDATE = ReviewedQualificationCandidate.PATCHED_CODEX
REVIEWED_CODEX = Path('/home/siddharthakatiyar/.orchid-codex-descriptor-20260922/staged/bin/codex')
REVIEWED_CODEX_SHA256 = 'b814c9212755d7d644de29191d3df44645ae92865cbf7740ca5c91fd7835f0a1'
REVIEWED_BUILD_MANIFEST = REVIEWED_CODEX.parents[2] / 'lock-reconciliation/staged-build-manifest.json'
REVIEWED_BUILD_SHA256 = 'ce5f5e2189bb75d3cf7bca92d75893e326a85c397f6605c9c907fbfe1559818f'
CODEX_PARENT_PATH = '/opt/orchid/bubblewrap/0.12.0/bin:/usr/bin:/bin'
APPROVED_BWRAP = '/opt/orchid/bubblewrap/0.12.0/bin/bwrap'
APPROVED_BWRAP_SHA256 = '4d53f83968b8af3e6385dd9f734d136496d9e7907a9a45a5a8897450b5cca9c0'
APPROVED_BWRAP_VERSION = 'bubblewrap 0.12.0'
APPROVED_POLICY = '/etc/apparmor.d/orchid-bwrap-012'
APPROVED_POLICY_SHA256 = 'c88b1d59760d55e168e88c41b55537dded7a546f5a9795b2e6a60597140519a4'
REVIEWED_CODE_MODE_HOST = REVIEWED_CODEX.with_name('codex-code-mode-host')
REVIEWED_CODE_MODE_HOST_SHA256 = '4811033bfe264a66c641bb813a8bd472e408070819418046692349d6ef330283'
REVIEWED_HOST_BUILD = Path('/home/siddharthakatiyar/.orchid-d33-20261027/host-build.json')
REVIEWED_HOST_BUILD_SHA256 = 'd3424c2da96a3871aeb277fd295d9d5b3380834a82357b035e38365246a04c72'
CURRENT_OFFLINE_QUALIFICATION = Path(__file__).resolve().parents[2] / 'docs/phase2d3_3_installed_helper_qualification.json'
HISTORICAL_LAUNCH_FIELDS = frozenset({'parent_path', 'bwrap_path', 'bwrap_version', 'bwrap_sha256'})
CURRENT_LAUNCH_FIELDS = HISTORICAL_LAUNCH_FIELDS | {'bwrap_policy_path', 'bwrap_policy_sha256', 'launch_policy_sha256', 'launch_implementation_sha256'}


def require_ordinary_controller():
    if os.getuid() != 1000 or os.geteuid() != 1000 or os.getgid() != 1000 or os.getegid() != 1000:
        raise ValueError('native controller requires ordinary Orchid UID/GID 1000')


def launch_policy_sha256():
    return hashlib.sha256(json.dumps({'version': 'orchid-native-selection/v2',
        'offline_native': str(REVIEWED_CODEX), 'offline_native_sha256': REVIEWED_CODEX_SHA256,
        'build_manifest_sha256': REVIEWED_BUILD_SHA256,
        'code_mode_host': str(REVIEWED_CODE_MODE_HOST), 'code_mode_host_sha256': REVIEWED_CODE_MODE_HOST_SHA256,
        'host_build_manifest_sha256': REVIEWED_HOST_BUILD_SHA256, 'temp_mapping': 'prepared-concrete-v1',
        'candidate': REVIEWED_CANDIDATE.value, 'path': APPROVED_BWRAP,
        'sha256': APPROVED_BWRAP_SHA256, 'policy': APPROVED_POLICY,
        'policy_sha256': APPROVED_POLICY_SHA256, 'parent_path': CODEX_PARENT_PATH,
        'host_uid': 1000, 'host_gid': 1000, 'fallback': False,
        'normal_authority': 'applicable_current_qualification'}, sort_keys=True).encode()).hexdigest()


def launch_implementation_sha256():
    from .codex_qualification import managed_proposal_code_binding
    root = Path(__file__).parents[2]
    binding = managed_proposal_code_binding()
    names = ('src/providers/codex_status_wrapper.py', 'tools/probe_codex_descriptor_candidate.py',
             'tools/probe_invocation_tmpdir.py', 'tools/probe_candidate_scaffolds.py',
             'tools/probe_native_filesystem.py', 'tools/probe_native_retirement.py',
             'tools/probe_managed_transport.py', 'tools/probe_managed_jobs.py')
    binding.update({name: hashlib.sha256((root/name).read_bytes()).hexdigest() for name in names})
    return hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()


def _trusted_directory(path):
    for p in (path, *path.parents):
        info = p.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
                or info.st_mode & 0o6022):
            raise ValueError('unsafe executable search path')


def _exact_file(path, expected, size, mode):
    path = Path(path)
    _trusted_directory(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
                or stat.S_IMODE(info.st_mode) != mode or info.st_size != size or info.st_nlink != 1):
            raise ValueError('unsafe native dependency identity')
        if 'security.capability' in os.listxattr(fd):
            raise ValueError('native dependency file capabilities are unreviewed')
        with os.fdopen(os.dup(fd), 'rb') as stream:
            data = stream.read(size + 1)
        after = os.fstat(fd)
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns', 'st_mode', 'st_uid', 'st_gid')
        if (any(getattr(info,k) != getattr(after,k) for k in fields)
                or (path.lstat().st_dev, path.lstat().st_ino) != (info.st_dev, info.st_ino)
                or hashlib.sha256(data).hexdigest() != expected):
            raise ValueError('native dependency identity changed')
        return hashlib.sha256(data).hexdigest()
    finally:
        os.close(fd)


def observe_parent_launch(parent_path: str = CODEX_PARENT_PATH, *,
                          candidate: ReviewedQualificationCandidate | None = None) -> dict[str, str]:
    """Observe the exact reviewed selection, not qualification or model permission."""
    require_ordinary_controller()
    if candidate is not None and candidate not in (REVIEWED_CANDIDATE, REVIEWED_OFFLINE_CANDIDATE):
        raise ValueError('unreviewed qualification candidate')
    if parent_path != CODEX_PARENT_PATH:
        raise ValueError('unreviewed Codex parent PATH')
    for location in parent_path.split(':'):
        original = Path(location)
        # Ubuntu's root-owned /bin -> usr/bin is the only reviewed search alias.
        if original.is_symlink():
            if str(original) != '/bin' or original.lstat().st_uid != 0 or original.resolve(strict=True) != Path('/usr/bin'):
                raise ValueError('untrusted search path link')
            original = Path('/usr/bin')
        _trusted_directory(original)
    digest = _exact_file(APPROVED_BWRAP, APPROVED_BWRAP_SHA256, 97568, 0o755)
    policy_digest = _exact_file(APPROVED_POLICY, APPROVED_POLICY_SHA256, 3223, 0o644)
    if shutil.which('bwrap', path=parent_path) != APPROVED_BWRAP:
        raise ValueError('approved Bubblewrap unavailable; fallback prohibited')
    completed = subprocess.run([APPROVED_BWRAP, '--version'], env={'PATH': parent_path},
                               capture_output=True, text=True, timeout=5, check=True)
    if completed.stdout.strip() != APPROVED_BWRAP_VERSION:
        raise ValueError('Bubblewrap version changed')
    return {'parent_path': parent_path, 'bwrap_path': APPROVED_BWRAP,
            'bwrap_sha256': digest, 'bwrap_version': completed.stdout.strip(),
            'bwrap_policy_path': APPROVED_POLICY, 'bwrap_policy_sha256': policy_digest,
            'launch_policy_sha256': launch_policy_sha256(),
            'launch_implementation_sha256': launch_implementation_sha256()}


def reviewed_offline_identity(candidate=REVIEWED_OFFLINE_CANDIDATE):
    """Eligibility for fixed local probes only; never a qualification grant."""
    require_ordinary_controller()
    if candidate is not REVIEWED_OFFLINE_CANDIDATE:
        raise ValueError('unreviewed offline native candidate')
    for path, expected in ((REVIEWED_CODEX, REVIEWED_CODEX_SHA256),
                           (REVIEWED_BUILD_MANIFEST, REVIEWED_BUILD_SHA256),
                           (REVIEWED_CODE_MODE_HOST, REVIEWED_CODE_MODE_HOST_SHA256),
                           (REVIEWED_HOST_BUILD, REVIEWED_HOST_BUILD_SHA256)):
        for ancestor in path.parents:
            info = ancestor.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, 1000)
                    or info.st_gid not in (0, 1000) or info.st_mode & 0o022):
                raise ValueError('unsafe reviewed native path')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != 1000 or before.st_gid != 1000
                    or before.st_nlink != 1 or before.st_mode & 0o6022
                    or 'security.capability' in os.listxattr(fd)):
                raise ValueError('unsafe reviewed native file')
            if path == REVIEWED_CODEX and (stat.S_IMODE(before.st_mode) != 0o700 or before.st_size != 1254630232):
                raise ValueError('reviewed native executable metadata changed')
            if path == REVIEWED_CODE_MODE_HOST and (stat.S_IMODE(before.st_mode) != 0o700 or before.st_size != 172154496):
                raise ValueError('reviewed Code Mode host metadata changed')
            with os.fdopen(os.dup(fd), 'rb') as stream:
                actual = hashlib.file_digest(stream, 'sha256').hexdigest()
            after, current = os.fstat(fd), path.lstat()
            fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns', 'st_mode', 'st_uid', 'st_gid')
            if actual != expected or any(getattr(before, k) != getattr(other, k)
                                         for other in (after, current) for k in fields):
                raise ValueError('reviewed native identity changed')
        finally:
            os.close(fd)
    manifest = json.loads(REVIEWED_BUILD_MANIFEST.read_text())
    if manifest['executable'] != {'path': str(REVIEWED_CODEX), 'sha256': REVIEWED_CODEX_SHA256}:
        raise ValueError('reviewed native build binding changed')
    return REVIEWED_CODEX, REVIEWED_CODEX_SHA256


def qualified_offline_native(qualification_path=CURRENT_OFFLINE_QUALIFICATION):
    """Select the reviewed executable only with applicable offline evidence."""
    from .codex_qualification import CodexContainmentQualification, current_qualification_facts, evaluate_qualification
    from .codex_permissions import permission_policy_sha256
    from execution.candidate import read_trusted_file
    binary, native_hash = reviewed_offline_identity()
    evidence = CodexContainmentQualification.from_mapping(json.loads(read_trusted_file(qualification_path, 65536)))
    if evidence.operation_scope != 'offline_contained_checks':
        raise ValueError('offline qualification scope required')
    hashes = {name: permission_policy_sha256(lifecycle_role=role, trusted_runtime_paths=(binary,), prepared_temp=True)
              for name, role in (('orchid_read_only_v1', 'review'), ('orchid_workspace_only_v1', 'implement'))}
    facts = current_qualification_facts(adapter_alias='codex_cli_v1', codex_version='codex-cli 0.153.4',
        codex_binary_path=binary, codex_launcher_path=binary, permission_profile_hashes=hashes)
    ready, reason = evaluate_qualification(evidence, facts, lifecycle_role='review', billing_mode='subscription',
        permission_profile='orchid_read_only_v1', operation_scope='offline_contained_checks')
    if not ready:
        raise ValueError(reason)
    return binary, native_hash
