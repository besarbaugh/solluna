from pathlib import Path
from solluna.contracts import APPROVED_LEASES, ProjectState
from solluna.storage import atomic_write_json, read_state
def test_state_roundtrip(tmp_path):
    p=tmp_path/'state.json'; atomic_write_json(p,ProjectState(project_id='x').to_dict()); assert read_state(p,'x').project_id=='x'
def test_lease_policy(): assert APPROVED_LEASES==(30,60,90,180,240)
