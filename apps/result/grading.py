from decimal import Decimal
from typing import Optional, Tuple

# Display / reporting grade scale is now 0–100
MAX_SCORE = Decimal("100")

# Existing mark entry in your current models/forms is still usually 0–50.
# We normalize such scores to 0–100 before grading/reporting.
LEGACY_INPUT_MAX_SCORE = Decimal("50")

# Policy: lower points = better
POINTS = {
    "A": Decimal("1"),
    "B": Decimal("2"),
    "C": Decimal("3"),
    "D": Decimal("4"),
    "E": Decimal("5"),
    "F": Decimal("6"),
}

DEFAULT_BANDS = [
    ("A", Decimal("81"), Decimal("100"),   "Excellent"),
    ("B", Decimal("65"), Decimal("80.99"), "Very Good"),
    ("C", Decimal("56"), Decimal("64.99"), "Good"),
    ("D", Decimal("41"), Decimal("55.99"), "Satisfactory"),
    ("E", Decimal("31"), Decimal("40.99"), "Weak"),
    ("F", Decimal("0"),  Decimal("30.99"), "Fail"),
]


def q2(value) -> Decimal:
    try:
        return Decimal(value).quantize(Decimal("0.01"))
    except Exception:
        return Decimal("0.00")


def clamp_0_100(value) -> Decimal:
    v = Decimal(value or 0)
    if v < 0:
        v = Decimal("0")
    if v > MAX_SCORE:
        v = MAX_SCORE
    return q2(v)


def normalize_score(score: Decimal, input_max: Optional[Decimal] = None) -> Decimal:
    """
    Normalize a score to 0–100.

    Examples:
        normalize_score(40, 50)   -> 80.00
        normalize_score(80, 100)  -> 80.00
        normalize_score(18, 20)   -> 90.00
    """
    if score is None:
        return Decimal("0.00")

    s = Decimal(score)

    if input_max is None:
        return clamp_0_100(s)

    m = Decimal(input_max)
    if m <= 0:
        return clamp_0_100(s)

    normalized = (s / m) * MAX_SCORE
    return clamp_0_100(normalized)


def grade_for_score(
    score: Decimal,
    scale=None,
    input_max: Optional[Decimal] = None,
) -> Tuple[str, Decimal, str]:
    """
    Return (letter, points, remark) for a numeric score.

    - If `input_max` is given, score is first normalized to 0–100.
    - If a GradeScale instance is provided, use its bands first.
    - Otherwise fall back to DEFAULT_BANDS.
    """
    s = normalize_score(score, input_max=input_max)

    if scale:
        try:
            bands = list(scale.bands.all().order_by("-min_score", "letter"))

            for b in bands:
                covers = getattr(b, "covers", None)
                if callable(covers) and covers(s):
                    return (
                        b.letter.upper(),
                        Decimal(getattr(b, "points", 0) or 0),
                        b.remark or "",
                    )

            for b in bands:
                if Decimal(b.min_score) <= s <= Decimal(b.max_score):
                    return (
                        b.letter.upper(),
                        Decimal(getattr(b, "points", 0) or 0),
                        b.remark or "",
                    )
        except Exception:
            pass

    for letter, lo, hi, remark in DEFAULT_BANDS:
        if lo <= s <= hi:
            return letter, POINTS[letter], remark

    return "F", POINTS["F"], "Fail"