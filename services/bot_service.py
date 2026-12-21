"""Bot screening service — loads bot_screener.joblib and computes features from DB."""
from pathlib import Path
from datetime import datetime, timedelta
import json
import joblib
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = ROOT / 'ml_pipelines' / 'artifacts' / 'bot_screening' / 'bot_screener.joblib'
FLAG_THRESHOLD = None      # set from bundle at load
REVIEW_THRESHOLD = 0.60    # high-precision point for the daily review budget
_BUNDLE = None


def _load():
    global _BUNDLE, FLAG_THRESHOLD
    if _BUNDLE is None:
        _BUNDLE = joblib.load(MODEL_PATH)
        FLAG_THRESHOLD = float(_BUNDLE.get('threshold', 0.5))
    return _BUNDLE


def _parse_ts(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).replace(tzinfo=None)
    except Exception:
        try:
            return datetime.strptime(str(value), '%Y-%m-%d %H:%M:%S')
        except Exception:
            return None


def _word_jaccard(a: str, b: str) -> float:
    wa, wb = set(str(a).lower().split()), set(str(b).lower().split())
    return len(wa & wb) / len(wa | wb) if wa and wb else 0.0


def compute_features(conn, custid: int, extra: dict | None = None) -> dict:
    """Compute the 6 bot features for a customer from tickets table.

    extra: optional {'text': str, 'created_at': datetime|str} representing the
    ticket being submitted right now (used for live preview before INSERT).
    """
    bundle = _load()
    now = datetime.now()
    rows = conn.execute(
        "SELECT subject, description, created_at FROM tickets "
        "WHERE custid=? ORDER BY created_at DESC LIMIT 50", (custid,)
    ).fetchall()

    texts, times = [], []
    for r in rows:
        texts.append(f"{r['subject'] or ''} {r['description'] or ''}".strip())
        ts = _parse_ts(r['created_at'])
        if ts:
            times.append(ts)
    if extra:
        texts.insert(0, str(extra.get('text') or '').strip())
        ets = _parse_ts(extra.get('created_at')) or now
        times.insert(0, ets)

    times = sorted(times)
    day_ago = now - timedelta(hours=24)
    recent_24h = [t for t in times if t >= day_ago]
    rate_24h = float(len(recent_24h))

    # max submissions in any rolling 1-hour window over the last 24h
    rate_1h = 0.0
    if recent_24h:
        for t in recent_24h:
            rate_1h = max(rate_1h, float(sum(1 for u in recent_24h if t <= u < t + timedelta(hours=1))))
        rate_1h = max(rate_1h, 1.0)
    elif times:
        rate_1h = 1.0

    if len(times) >= 2:
        diffs = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
        min_gap = float(max(0.0, min(diffs)))
    else:
        min_gap = 86400.0

    night_share = float(sum(1 for t in recent_24h if t.hour >= 22 or t.hour < 6) / len(recent_24h)) if recent_24h else 0.0

    cust = conn.execute("SELECT created_at FROM customers WHERE id=?", (custid,)).fetchone()
    created = _parse_ts(cust['created_at']) if cust else None
    account_age = max(0.0, (now - created).total_seconds() / 86400.0) if created else 30.0

    recent_texts = [t for t in texts if t][:10]
    if len(recent_texts) >= 2:
        text_reuse = max(_word_jaccard(recent_texts[i], recent_texts[j])
                         for i in range(len(recent_texts))
                         for j in range(i + 1, len(recent_texts)))
    else:
        text_reuse = 0.0

    return {name: float(val) for name, val in {
        'rate_1h': rate_1h,
        'rate_24h': rate_24h,
        'min_gap_seconds': min_gap,
        'night_share': night_share,
        'account_age_days': account_age,
        'text_reuse': text_reuse,
    }.items()}


def score_customer(conn, custid: int, extra: dict | None = None) -> dict:
    bundle = _load()
    feats = compute_features(conn, custid, extra=extra)
    x = np.array([[feats.get(f, 0.0) for f in bundle['feature_names']]])
    score = float(bundle['model'].predict_proba(bundle['scaler'].transform(x))[0, 1])
    return {
        'score': round(score, 4),
        'features': feats,
        'flag_threshold': FLAG_THRESHOLD,
        'review_threshold': REVIEW_THRESHOLD,
        'review': score >= REVIEW_THRESHOLD,
        'flag': score >= FLAG_THRESHOLD,
        'model_version': bundle.get('model_version'),
        'synthetic_only': bool(bundle.get('config', {}).get('synthetic_only')),
    }


def store_score(conn, ticket_id: int, result: dict, review_status: str = 'none'):
    cur = conn.execute(
        "INSERT INTO bot_scores(ticket_id, features_json, score, threshold_used, review_status, created_at) "
        "VALUES(?,?,?,?,?,datetime('now'))",
        (ticket_id, json.dumps(result['features']), result['score'], REVIEW_THRESHOLD, review_status),
    )
    return cur.lastrowid
