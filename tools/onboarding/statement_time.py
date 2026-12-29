from __future__ import annotations

STATEMENT_MINUTES = (60, 30, 24, 18, 12)
MIN_AMENDMENT_MINUTES = 12


def statement_minutes(amendment: int = 0) -> int:
    if amendment < 0:
        raise ValueError("The amendment number cannot be negative.")
    import firm_profile

    chosen = firm_profile.choice("billing", "statement_minutes", None)
    if chosen:
        return chosen[min(amendment, len(chosen) - 1)]
    if amendment < len(STATEMENT_MINUTES):
        return STATEMENT_MINUTES[amendment]
    return max(MIN_AMENDMENT_MINUTES, STATEMENT_MINUTES[-1])
