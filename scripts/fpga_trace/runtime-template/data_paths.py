"""Resolve recorded dataset paths after relocation, without filesystem aliases."""
import json
from pathlib import Path

ROOT = next(parent for parent in Path(__file__).resolve().parents if (parent / 'AGENTS.md').is_file())
RECORDS = ROOT / 'build/capture-records-legacy'


def resolve_data_path(value):
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    try:
        relative = path.relative_to(ROOT)
    except ValueError:
        return path.resolve()
    manifest = ROOT / 'build/data-relocation-20261104/manifest.json'
    if relative.parts[:2] == ('experiments', 'data'):
        for move in json.loads(manifest.read_text())['moves']:
            try:
                suffix = relative.relative_to(move['old'])
            except ValueError:
                continue
            return (ROOT / move['new'] / suffix).resolve()
        archived = RECORDS / relative.relative_to('experiments/data')
        if archived.exists():
            return archived.resolve()
    return path.resolve()
