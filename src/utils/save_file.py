"""Whole-file saves that ride out a reader or scanner.

Windows refuses to replace a file while another process has it open. A progress
file is read by the workbench while the run rewrites it, so this is routine.
"""

import json
import time


def patiently(step):
    for delay in (.02, .05, .1, .3, 1, 2, None):
        try:
            return step()
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def save_json(path, value):
    temp = path.with_suffix(path.suffix + ".new")
    text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    patiently(lambda: temp.write_text(text, encoding="utf8"))
    patiently(lambda: temp.replace(path))
