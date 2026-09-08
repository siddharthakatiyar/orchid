"""Explicit non-model host probe; fresh generated roots only, no real auth."""
from pathlib import Path
import argparse
import json
import os
import platform
import subprocess
import sys
import time
from execution.process.managed import ManagedJob, ManagedJobError, digest, write_record


def main(root, modes=None):
    root.mkdir(mode=0o700)
    results = {}
    control = subprocess.Popen(['/usr/bin/sleep', '120'])
    try:
        for mode in (modes or ('normal', 'background', 'setsid', 'doublefork', 'closed', 'untraced', 'timeout', 'cancel', 'controller-loss', 'launcher-loss')):
            scratch = root / (mode + '-scratch'); scratch.mkdir(mode=0o700)
            script = "import os,time,signal,json\nfrom pathlib import Path\nr=Path(" + repr(str(scratch)) + ")\n"
            script += "def mark(n):\n (r/n).write_text(json.dumps({'pid':os.getpid(),'cgroup':Path('/proc/self/cgroup').read_text(),'time':time.monotonic_ns()}))\nmark('leader')\n"
            if mode == 'normal':
                script += "assert dict(os.environ)=={'PATH':'/usr/bin:/bin','PROBE':'explicit','LC_ALL':'C'}\nassert all(int(n)<3 or not Path('/proc/self/fd',n).exists() for n in os.listdir('/proc/self/fd'))\ntime.sleep(.15)\n"
            else:
                if mode == 'untraced':
                    assert platform.machine() == 'x86_64'
                    script += "import ctypes\nlibc=ctypes.CDLL(None,use_errno=True)\npid=libc.syscall(56,0x00800000|signal.SIGCHLD,0,0,0,0)\nassert pid>=0\n"
                else:
                    script += 'pid=os.fork()\n'
                script += 'if pid==0:\n'
                if mode in ('setsid','doublefork','untraced','timeout','cancel','controller-loss','launcher-loss'):
                    script += ' os.setsid()\n'
                if mode == 'doublefork':
                    script += " mark('intermediate')\n if os.fork(): os._exit(0)\n"
                if mode == 'closed':
                    script += ' os.close(1);os.close(2)\n'
                delay = 12 if mode in ('timeout','cancel','controller-loss','launcher-loss') else .7
                script += f" mark('child')\n time.sleep({delay})\n mark('sentinel')\n os._exit(0)\nwhile not (r/'child').exists(): time.sleep(.01)\n"
            if mode == 'launcher-loss':
                script += 'os.kill(os.getpid(),signal.SIGKILL)\n'
            args = dict(operation_id=mode, environment={'PATH':'/usr/bin:/bin','PROBE':'explicit','LC_ALL':'C'},
                        cwd=str(scratch), runtime_seconds=6 if mode in ('timeout','controller-loss','launcher-loss') else 8)
            if mode == 'controller-loss':
                code = ('from execution.process.managed import ManagedJob\nimport os,time\n'
                        + f"ManagedJob({str(root/mode)!r}).start({['/usr/bin/python3','-I','-S','-c',script]!r}, **{args!r})\n"
                        + f"\nlimit=time.monotonic()+3\nwhile not __import__('pathlib').Path({str(scratch/'child')!r}).exists():\n assert time.monotonic()<limit\n time.sleep(.01)\nos._exit(0)\n")
                proc = subprocess.run([sys.executable,'-c',code],env={**os.environ,'PYTHONPATH':'src'},timeout=15)
                assert proc.returncode==0
                time.sleep(6.4)  # Manager deadline runs while the original controller is absent.
                receipt = ManagedJob.recover(root/mode, intent_sha256=digest(json.loads((root/mode/'intent.json').read_text())), identity_sha256=digest(json.loads((root/mode/'identity.json').read_text())))
                initial = json.loads((root/mode/'identity.json').read_text())
                observations = {'controller_exit':0}
            else:
                job = ManagedJob(root/mode).start(['/usr/bin/python3','-I','-S','-c',script], **args)
                initial = job.identity
                deadline=time.monotonic()+3
                while not (scratch/('leader' if mode=='normal' else 'child')).exists():
                    assert time.monotonic()<deadline
                    time.sleep(.01)
                observations = {}
                if mode != 'normal':
                    time.sleep(.12)
                    observed,populated=job.observe()
                    observations={'after_leader_exit':observed,'populated':populated}
                    if mode != 'launcher-loss': assert populated==1 and observed['SubState']=='running'
                    assert not (root/mode/'completion.json').exists()
                receipt = job.cancel() if mode=='cancel' else job.wait()
            for name in ('leader','intermediate','child'):
                if (scratch/name).exists():
                    assert json.loads((scratch/name).read_text())['cgroup']=='0::'+initial['cgroup']+'\n'
            before=(scratch/'sentinel').read_bytes() if (scratch/'sentinel').exists() else None
            if mode in ('timeout','cancel','controller-loss','launcher-loss'): assert before is None
            assert control.poll() is None
            if mode=='launcher-loss':
                assert receipt['outcome'] in ('failed','timed_out') and receipt['terminal']['ExecMainStatus']=='9'
            else: assert receipt['outcome']==({'timeout':'timed_out','cancel':'cancelled','controller-loss':'uncertain'}.get(mode,'succeeded'))
            results[mode]={'receipt_sha256':digest(receipt),'outcome':receipt['outcome'],**observations}
            write_record(root/(mode+'-observations.json'),results[mode])
            print(mode, receipt['outcome'],flush=True)
        time.sleep(12.1)
        for mode in set(results) & {'timeout','cancel','controller-loss','launcher-loss'}:
            assert not (root/(mode+'-scratch')/'sentinel').exists()
        write_record(root/'results.json',results)
    finally:
        control.terminate(); control.wait(timeout=2)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('root',type=Path)
    parser.add_argument('--cases',nargs='+',choices=('normal','background','setsid','doublefork','closed','untraced','timeout','cancel','controller-loss','launcher-loss'))
    args=parser.parse_args();main(args.root,args.cases)
