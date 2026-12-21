"""
TicketGuard — rule-based ticket priority classifier.

Why rules and not ML: the only labelled priority data available
(routing_calibration_tickets.csv) assigns Priority_Level independently of
text content (synthetic data), so a trained classifier would learn noise.
A transparent keyword + SLA-pressure rule set is explainable, testable,
and matches TicketGuard's advisory-only philosophy.

Usage:
    from priority_rules import predict_priority
    predict_priority("my payment was charged twice and I need a refund")
    -> {'priority': 'High', 'reason': 'billing/problem keywords', 'bumped': False}
"""

import re

# Ordered worst -> best. First matching tier wins.
_RULES = [
    ('Critical', [
        r'\b(outage|system down|site down|server down|production down)\b',
        r'\b(data loss|data breach|security breach|hacked|ransomware)\b',
        r'\b(legal|lawyer|sue|gdpr|privacy violation)\b',
        r'\b(cannot|can\'t|unable to)\s+(login|log in|access|sign in)\b.*\b(urgent|immediately|asap|critical)\b',
        r'\bcharged twice|double charged|unauthorized charge|fraudulent charge\b',
    ]),
    ('High', [
        r'\b(urgent|asap|immediately|critical|emergency|right now)\b',
        r'\b(not working|broken|fails?|failed|failure|crash(es|ing)?|error|bug)\b',
        r'\b(cannot|can\'t|unable to|won\'t)\b',
        r'\b(overdue|past due|suspended|locked out|locked)\b',
        r'\b(refund|chargeback|cancel.*subscription|billing dispute)\b',
        r'\b(down|offline|unavailable|timeout|timed out)\b',
    ]),
    ('Low', [
        r'\b(thank|thanks|great|awesome|love|appreciate|compliment|feedback|suggestion|feature request)\b',
        r'\b(when will|any update|status)\b',
    ]),
    ('Medium', [
        r'\b(how (do|can|to)|please|request|update|change|upgrade|setup|set up|install|configure)\b',
        r'\b(slow|delay(ed|s)?|intermittent|sometimes|occasionally)\b',
    ]),
]

_COMPILED = [(lvl, [re.compile(p, re.IGNORECASE) for p in pats])
             for lvl, pats in _RULES]

BUMP = {'Low': 'Medium', 'Medium': 'High', 'High': 'Critical', 'Critical': 'Critical'}


def _level_for(text: str) -> tuple[str, str]:
    for lvl, patterns in _COMPILED:
        for p in patterns:
            if p.search(text):
                return lvl, p.pattern
    return 'Medium', 'no keyword match (default)'


def predict_priority(text: str, hours_open: float = 0.0,
                     sla_hours: float = 24.0) -> dict:
    """Return {'priority', 'reason', 'bumped'} for a ticket text.

    hours_open : how long the ticket has waited (0 for brand-new).
    sla_hours  : department SLA target; waiting past it bumps priority one level.
    """
    text = str(text)
    level, reason = _level_for(text)
    bumped = False
    if hours_open > sla_hours:
        new = BUMP[level]
        bumped = new != level
        level = new
        reason += f'; SLA breach ({hours_open:.0f}h > {sla_hours:.0f}h) -> bumped'
    return {'priority': level, 'reason': reason, 'bumped': bumped}


if __name__ == '__main__':
    demos = [
        'The whole site is down, production outage, customers cannot access anything',
        'I was charged twice for my subscription and need a refund urgently',
        'My login keeps failing with an error, cannot access my account',
        'How do I set up two-factor authentication on my account?',
        'The dashboard is a bit slow sometimes but mostly works fine',
        'Thanks for the great support last week!',
        'Please upgrade my plan to Enterprise',
    ]
    for t in demos:
        r = predict_priority(t)
        print(f"{r['priority']:>8} | {t[:60]:<62} | {r['reason'][:60]}")
    print()
    print('SLA bump demo:', predict_priority('How do I export my data?',
                                             hours_open=30, sla_hours=24))
