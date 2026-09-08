"""Read-only bounded prerequisites; never tries alternative manager channels."""
import argparse
import os
from pathlib import Path
import subprocess
from execution.process.managed import UserManager, ManagedJobError, write_record


def diagnose():
    result={'uid':os.getuid(),'cgroup_v2':Path('/sys/fs/cgroup/cgroup.controllers').is_file()}
    for path in ('/usr/lib/systemd/systemd','/usr/bin/systemd-run','/usr/bin/systemctl'):
        try:
            output=subprocess.run([path,'--version'],capture_output=True,text=True,timeout=5,check=True)
            result[path]={'version':output.stdout.splitlines()[0]}
        except (OSError,subprocess.SubprocessError): result[path]={'available':False}
    try:
        result['manager']=UserManager().show()
        result['manager_accessible']=True
    except ManagedJobError as error:
        result.update(manager_accessible=False,reason=str(error),
            deployment_requirement='An accessible existing user systemd manager for this controller session; owner must provision outside this diagnostic. No alternate channel attempted.')
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('output',type=Path)
    path=p.parse_args().output
    data=diagnose();write_record(path,data)
    print('manager_accessible:',data['manager_accessible'])
