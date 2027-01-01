from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal("0.00")


def cents(value: float | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
