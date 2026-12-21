"""Fraud keyword rule for the Fraud & Security queue (advisory only)."""
import re

RULES = [
    ('unauthorized-charge', r'\b(unauthori[sz]ed|fraudulent|charged twice|double charged|unknown charge)\b'),
    ('account-verification', r'\b(verify your account|confirm your identity|account will be suspended|limited access)\b'),
    ('otp-share', r'\b(share|send|give).{0,30}\b(otp|one.time password|verification code)\b'),
    ('crypto-payment', r'\b(bitcoin|btc|crypto|usdt|wire transfer|gift card)\b'),
    ('urgent-security', r'\b(security alert|suspicious (login|activity)|password reset link|reset your password now)\b'),
    ('refund-abuse', r'\b(refund fraud|chargeback abuse|claim refund|money back guarantee scam)\b'),
]
_COMPILED = [(name, re.compile(pat, re.IGNORECASE)) for name, pat in RULES]


def flag_fraud(text: str) -> dict:
    t = str(text or '')
    for name, pat in _COMPILED:
        if pat.search(t):
            return {'flag': True, 'matched_rule': name}
    return {'flag': False, 'matched_rule': None}
