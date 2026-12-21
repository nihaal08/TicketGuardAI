"""Category prediction service — wraps category_predictor.joblib."""
from pathlib import Path
import re
import joblib
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = ROOT / 'ml_pipelines' / 'artifacts' / 'category_prediction' / 'category_predictor.joblib'
_BUNDLE = None


def _load():
    global _BUNDLE
    if _BUNDLE is None:
        _BUNDLE = joblib.load(MODEL_PATH)
    return _BUNDLE


def clean_text(s: str) -> str:
    return re.sub(r'\s+', ' ', str(s or '')).strip().lower()


def predict_category(text: str) -> dict:
    bundle = _load()
    x = bundle['vectorizer'].transform([clean_text(text)])
    topic = str(bundle['model'].predict(x)[0])
    model = bundle['model']
    if hasattr(model, 'decision_function'):
        s = np.asarray(model.decision_function(x), dtype=float)
        if s.ndim == 1:
            s = s.reshape(1, -1)
        e = np.exp(s - s.max(axis=1, keepdims=True))
        conf = float((e / e.sum(axis=1, keepdims=True)).max())
    else:
        conf = float(np.max(model.predict_proba(x)))
    return {
        'topic': topic,
        'department': bundle['topic_to_dept'].get(topic, 'General Inquiry'),
        'confidence': round(conf, 3),
        'model_version': bundle.get('model_version'),
    }
