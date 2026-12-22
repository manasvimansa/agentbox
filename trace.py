"""The record of one run, written to trace.json."""
import json
import os
import time
from pathlib import Path


class Trace:
    def __init__(self, start):
        self.start = start          # time.monotonic() at the start of the run
        self.steps = []
        self.info = {}              # extra fields for the top of the file
        self.warnings = []

    def add(self, step_type, **fields):
        self.steps.append({"step": len(self.steps) + 1, "type": step_type, **fields,
                           "seconds": self.seconds()})

    def seconds(self):
        return round(time.monotonic() - self.start, 3)

    def save(self, path, status):
        """Write to a temporary file first and then rename it, so that nobody
        ever sees half a trace."""
        path = Path(path)
        data = {"status": status, "steps": self.steps, **self.info,
                "duration_seconds": self.seconds(), "warnings": self.warnings}
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            with open(temporary, "x", encoding="utf-8") as f:
                f.write(to_json(data))
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def to_json(data):
    """Normal JSON with one field or step per line: easy to read, and much
    faster than json.dumps(indent=2) when there are many steps."""
    def line(value):
        return json.dumps(value, allow_nan=False)

    fields = []
    for name, value in data.items():
        if name == "steps" and value:
            steps = ",\n".join("    " + line(step) for step in value)
            fields.append(f'  "steps": [\n{steps}\n  ]')
        else:
            fields.append(f"  {line(name)}: {line(value)}")
    return "{\n" + ",\n".join(fields) + "\n}\n"
