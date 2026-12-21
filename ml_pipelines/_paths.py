"""Shared project paths for all TicketGuard notebooks.

Finds the project root (the folder containing Dataset/ and ml_pipelines/)
by walking up from the current directory, then exposes the standard folders.
Import in any notebook:

    import sys; sys.path.insert(0, '.')
    from _paths import DATA_DIR, PROC_DIR, ART_DIR
"""

from pathlib import Path

_candidates = [p for p in [Path.cwd(), *Path.cwd().parents]
               if (p / 'Dataset').is_dir() and (p / 'ml_pipelines').is_dir()]

if not _candidates:
    raise SystemExit(
        'Cannot find the TicketGuard-AI project folder (expected Dataset/ '
        'and ml_pipelines/ inside it). Run the notebook from inside the '
        'project directory.'
    )

ROOT     = _candidates[0]
DATA_DIR = ROOT / 'Dataset'
PROC_DIR = ROOT / 'ml_pipelines' / 'processed'
ART_DIR  = ROOT / 'ml_pipelines' / 'artifacts'

PROC_DIR.mkdir(parents=True, exist_ok=True)
ART_DIR.mkdir(parents=True, exist_ok=True)
