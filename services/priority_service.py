"""Rule-based priority service — wraps ml_pipelines/priority_rules.py."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'ml_pipelines') not in sys.path:
    sys.path.insert(0, str(ROOT / 'ml_pipelines'))

from priority_rules import predict_priority  # noqa: E402


def predict(text: str, hours_open: float = 0.0, sla_hours: float = 24.0) -> dict:
    return predict_priority(text, hours_open=hours_open, sla_hours=sla_hours)
