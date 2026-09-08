"""Generated editor with actual managed lifetime evidence and existing capture gate."""
import argparse
from pathlib import Path
from execution.candidate_demo import prepare_candidate_fixture
from execution.process.managed import ManagedJob, digest, write_record
from supervisor.demo import UPDATED_IMPLEMENTATION, UPDATED_TEST


def main(root):
    inputs,source=prepare_candidate_fixture(root,operation_id='managed-capture')
    script=("from pathlib import Path\n"+f"Path('greeting.py').write_text({UPDATED_IMPLEMENTATION!r})\n"+
            f"Path('test_greeting.py').write_text({UPDATED_TEST!r})\n")
    def bind(intent,path):
        inputs.persist(source.operation_id,'managed-job-intent',{'root':str(path),'intent_sha256':digest(intent)})
    job=ManagedJob(inputs.authority/'managed-job').start(['/usr/bin/python3','-I','-c',script],
        operation_id=source.operation_id,environment={'PATH':'/usr/bin:/bin'},cwd=source.directory,
        snapshot_id=source.sha256,source_manifest_sha256=source.sha256,on_intent=bind)
    receipt=job.wait()
    inputs.persist(source.operation_id,'managed-job-completion',{'receipt_sha256':digest(receipt)})
    capture=inputs.capture(source,job.process_result(),claimed_changes=('greeting.py','test_greeting.py'))
    admission=inputs.admit(source,capture)
    assert admission.accepted
    write_record(inputs.authority/'managed-capture-proof.json',{'receipt_sha256':digest(receipt),
        'capture_sha256':capture.sha256,'admission_sha256':admission.sha256,'accepted':True,
        'mode':'generated editor, actual managed lifetime; no model or native sandbox in this case'})
    print('managed capture/admission passed')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root',type=Path);main(p.parse_args().root)
