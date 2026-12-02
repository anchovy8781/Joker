"""Everything a player holds besides cash and shares, valued now (for total equity and rankings):
금융상품 units, open futures, options and swaps."""

from sqlalchemy.orm import Session


def extra_value(db: Session, user_ids: list[int]) -> dict[int, int]:
    from app.services import futures, lending, options, products, swaps

    out: dict[int, int] = {}
    if not user_ids:
        return out
    for part in (products.holdings_value(db, user_ids), futures.open_value(db, user_ids),
                 options.open_value(db, user_ids), swaps.open_value(db, user_ids),
                 lending.open_value(db, user_ids)):
        for uid, v in part.items():
            out[uid] = out.get(uid, 0) + v
    return out
