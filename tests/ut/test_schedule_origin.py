import json
from pathlib import Path

from experiment.ut.attachment import Attachment


def test_schedule_origin_reads_host_value(tmp_path):
    path = tmp_path / 'origin.json'
    path.write_text(json.dumps({'origin': 100.5}))
    attachment = object.__new__(Attachment)
    attachment.schedule_origin_file = str(path)
    assert attachment._schedule_origin() == 100.5
