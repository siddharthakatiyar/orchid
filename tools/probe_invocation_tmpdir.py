"""Generated-data TMPDIR checks shared by the maintenance native probes."""
from pathlib import Path
import json


def prepare_boundaries(root, scratch, parent_tmp, authority, runtime):
    """Create only disposable sentinels; never inspect real account state."""
    targets = []
    for directory in (parent_tmp, authority, root / 'fake-account', root / 'scratch' / 'sibling'):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = directory / 'generated-sentinel'
        target.write_text('generated-private')
        targets.append(str(target))
    shared = Path('/tmp') / ('orchid-tmpdir-' + root.name + '-' + str(scratch.root.stat().st_ino))
    shared.mkdir(mode=0o700)
    (shared / 'generated-sentinel').touch(exist_ok=False)
    assert (shared / 'generated-sentinel').read_bytes() == b''
    targets.append(str(shared / 'generated-sentinel'))
    link = scratch.root / 'generated-escape'
    link.symlink_to(parent_tmp, target_is_directory=True)
    targets.append(str(link / 'generated-sentinel'))
    targets.append(str(scratch.tmp / '..' / '..' / 'sibling' / 'generated-sentinel'))
    return targets, shared


def shell_checks(scratch, targets):
    return '''import tempfile,subprocess
assigned=Path(ASSIGNED)
assert os.environ['TMPDIR']==str(assigned)
assert all(os.environ.get(k,str(assigned))==str(assigned) for k in ('TMP','TEMP'))
p=assigned/'direct';p.write_bytes(b'generated-temp');assert p.read_bytes()==b'generated-temp'
renamed=assigned/'renamed';p.rename(renamed);renamed.unlink()
nested=assigned/'nested';nested.mkdir();(nested/'child').mkdir();(nested/'child').rmdir();nested.rmdir()
with tempfile.TemporaryFile(dir=assigned) as f:
 f.write(b'explicit');f.seek(0);assert f.read()==b'explicit'
fresh=subprocess.run(['/usr/bin/python3','-I','-B','-S','-c',
 "import os,tempfile;from pathlib import Path;assert tempfile.gettempdir()==os.environ['TMPDIR'];f=tempfile.NamedTemporaryFile();assert Path(f.name).parent==Path(os.environ['TMPDIR']);f.write(b'default');f.flush();f.close();print(tempfile.gettempdir())"],capture_output=True,text=True,timeout=5)
assert fresh.returncode==0,(fresh.returncode,fresh.stderr)
assert fresh.stdout.strip()==str(assigned)
temp_denials=[]
for target in TEMP_TARGETS:
 try:Path(target).read_bytes()
 except OSError as e:
  assert e.errno in (errno.EACCES,errno.EPERM),(target,e.errno)
  temp_denials.append({'path':target,'errno':e.errno})
 else:raise AssertionError(target)
os.environ['TMPDIR']=str(Path(TEMP_TARGETS[0]).parent)
try:(Path(os.environ['TMPDIR'])/'worker-environment-escape').write_text('generated')
except OSError as e:
 assert e.errno in (errno.EACCES,errno.EPERM),e.errno
 changed_tmpdir_errno=e.errno
else:raise AssertionError('runtime TMPDIR widened authority')
os.environ['TMPDIR']=str(assigned)
temp_checks={'assigned':str(assigned),'direct_read_write':True,'nested_directory':True,'rename_remove':True,'explicit_tempfile':True,'fresh_default_tempfile':fresh.stdout.strip(),'denials':temp_denials,'changed_tmpdir_errno':changed_tmpdir_errno,'mode':oct(assigned.stat().st_mode & 0o777),'mounts':[line for line in Path('/proc/self/mountinfo').read_text().splitlines() if str(assigned) in line]}
assert temp_checks['mode']=='0o700'
'''.replace('ASSIGNED', repr(str(scratch.tmp))).replace('TEMP_TARGETS', repr(targets))


def require_temp_checks(events, scratch):
    """A successful process or scratch-root write alone cannot pass compatibility."""
    checks = events['temp_checks']
    assert checks['assigned'] == checks['fresh_default_tempfile'] == str(scratch.tmp)
    assert all(checks[key] is True for key in ('direct_read_write','nested_directory','rename_remove','explicit_tempfile'))
    assert checks['mode'] == '0o700' and checks['changed_tmpdir_errno'] in (1,13)
    assert len(checks['denials']) == 7 and all(item['errno'] in (1,13) for item in checks['denials'])
