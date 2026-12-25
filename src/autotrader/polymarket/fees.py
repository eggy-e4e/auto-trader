from decimal import Decimal, ROUND_HALF_UP


def taker_fee(shares, price, rate="0.05", exponent=1):
    c = Decimal(str(shares))
    p = Decimal(str(price))
    r = Decimal(str(rate))
    raw = c * r * ((p * (Decimal(1) - p)) ** int(exponent))
    return float(raw.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP))


def maker_fee(shares, price, rate="0.05"):
    return 0.0
