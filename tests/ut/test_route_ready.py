import json
from pathlib import Path

from experiment.ut.attachment import Attachment


def test_wait_route_ready_reads_new_route_event(tmp_path):
    execution = tmp_path / 'execution.jsonl'
    execution.write_text(json.dumps({
        'kind': 'route', 'generation': 1,
        'adoptions': [{'nodes': ['sat-a'], 'scheduled': '2015-01-01T00:00:00Z'}],
    }) + '\n')
    attachment = object.__new__(Attachment)
    attachment.config = {'execution_file': str(execution)}
    attachment._ready_offset = 0
    attachment.record = lambda *args, **kwargs: None
    assert attachment._wait_route_ready('sat-a', timeout=0.2) is True
