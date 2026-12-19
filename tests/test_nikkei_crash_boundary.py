from pathlib import Path
import subprocess
import sys

from src.nikkei_local_state import IssueStore


def test_process_exit_after_sending_never_reclaims_delivery(tmp_path):
    source = str(Path(__file__).resolve().parents[1])
    code = f'''import sys,os
sys.path.insert(0,{source!r})
from src.nikkei_local_state import IssueStore
s=IssueStore({str(tmp_path)!r})
s.claim('evening','20990101','crashed-worker')
s.update('evening','20990101','crashed-worker',delivery='sending')
os._exit(23)
'''
    child = subprocess.run([sys.executable, '-I', '-c', code], check=False)
    assert child.returncode == 23
    assert IssueStore(tmp_path).claim('evening', '20990101', 'restart')['status'] == 'held'
