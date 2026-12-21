"""
TicketGuard — fraud/phishing keyword rule.

Advisory second opinion for the spam flagger: the TF-IDF model can give a
phishing ticket a borderline score (~0.55), while fraud texts almost always
contain urgency/verification keywords. flag_ticket() combines both signals:

    model spam score >= threshold  OR  fraud keyword hit  ->  flag for review

This mirrors real deployments (ML score + rules ensemble) and matches the
guide's fraud_rule concept. It never blocks — it only raises a review flag.
"""

import re

FRAUD_PATTERNS = [
    r'\b(verify|confirm|validate|update)\s+(your\s+)?(account|identity|password|payment|billing)\b',
    r'\b(account|profile|subscription)\s+(will be|is going to be|has been)\s+(suspend|terminat|deactivat|lock|restrict)\w*\b',
    r'\b(urgent|immediate|final notice|last warning|act now|time.?sensitive)\b.*\b(account|payment|verify|confirm|claim|prize|refund)\b',
    r'\b(claim|won|winner|prize|lottery|jackpot|inheritance|beneficiar)\w*\b',
    r'\b(bitcoin|crypto(currency)?|wallet address|seed phrase|private key|usdt|usdc)\b',
    r'\b(otp|one.?time password|verification code|security code)\b.*\b(send|share|provide|enter|tell)\b',
    r'\b(send|share|provide|enter|tell|give)\b.*\b(otp|one.?time password|verification code|security code|pin)\b',
    r'\b(kyc|know your customer|identity verification|document verification)\b',
    r'\b(unusual|suspicious|unauthori[sz]ed)\s+(activity|login|sign.?in|transaction|charge|purchase)\b',
    r'\b(click|tap|visit|open)\s+(the\s+)?(link|url)\b.*\b(verify|confirm|secure|account|update)\b',
    r'\b(http[s]?://|www\.)\S+\.(tk|ml|ga|cf|gq|xyz|top|click|link)\b',
    r'\b(ir[sz]\s*\d{2,3}|\+?\d[\d\s\-()]{7,}\d)\b.*\b(call|sms|text|whatsapp|contact)\b',
]

_COMPILED = [re.compile(p, re.IGNORECASE) for p in FRAUD_PATTERNS]


def fraud_keyword_hit(text: str):
    """Return (hit: bool, matched_pattern: str|None) for fraud/phishing signals."""
    t = str(text)
    for p in _COMPILED:
        if p.search(t):
            return True, p.pattern
    return False, None


def flag_ticket(text: str, spam_score: float, threshold: float) -> dict:
    """Ensemble verdict: model score OR fraud keywords -> review flag.

    spam_score : output of the spam model's predict_proba (0..1)
    threshold  : model decision threshold
    """
    hit, pattern = fraud_keyword_hit(text)
    model_flag = spam_score >= threshold
    return {
        'flag_for_review': bool(model_flag or hit),
        'spam_score'     : round(float(spam_score), 4),
        'model_flag'     : bool(model_flag),
        'fraud_keyword'  : bool(hit),
        'matched_rule'   : pattern,
        'reason'         : ('model+keywords' if model_flag and hit
                           else 'keywords' if hit
                           else 'model' if model_flag
                           else 'clean'),
    }


if __name__ == '__main__':
    demos = [
        'URGENT: your bank account has been compromised, verify your identity immediately',
        'Dear customer your account will be suspended, confirm your password now',
        'Claim your prize! You won a lottery, send bitcoin to this wallet',
        'Please share the OTP they sent to your phone to complete verification',
        'How do I reset my password for the customer portal?',
        'My invoice shows a duplicate charge, please refund it',
        'The VPN keeps disconnecting during meetings, can you help?',
    ]
    for t in demos:
        hit, pat = fraud_keyword_hit(t)
        print(f"{'HIT ' if hit else 'ok  '} | {t[:70]}")
