"""
Zerodha 2026 MIS (5x Intraday Equity) Statutory Friction Engine.
Matches Contract_And_Tests.gs verbatim:
- Brokerage: min(20, 0.03%) per order leg (3-order partial splits = 3 distinct order legs, max 60)
- STT: 0.025% on Sell leg only
- NSE Txn Charge: 0.00307% on turnover (verified 2026 rate)
- SEBI: 0.0001% on turnover
- Stamp Duty: 0.003% on Buy leg only
- GST: 18% on (Brokerage + NSE Txn + SEBI)
- Slippage: 0.06% RT (0.03% per side on turnover) when include_slippage=True
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class MisFrictionResult:
    buy_turnover: float
    sell_turnover: float
    brokerage: float
    stt: float
    txn_charges: float
    sebi_charges: float
    stamp_duty: float
    gst: float
    statutory: float
    slippage: float
    total: float


class ZerodhaMisFriction:
    BROKERAGE_PCT = 0.0003
    MAX_BRK_PER_LEG = 20.0
    STT_SELL_PCT = 0.00025
    NSE_TXN_PCT = 0.0000307
    SEBI_PCT = 0.0000010
    STAMP_BUY_PCT = 0.00003
    GST_PCT = 0.18
    SLIPPAGE_TURNOVER_PCT = 0.0003  # 0.03% of (buy + sell) == 0.06% of 1-side RT notional

    @classmethod
    def calculate(
        cls,
        direction: str,
        qty: int,
        entry_price: float,
        exit_price: float,
        include_slippage: bool = True,
        exit_legs: int = 1,
    ) -> MisFrictionResult:
        q = abs(int(qty))
        if q <= 0 or entry_price <= 0 or exit_price <= 0:
            raise ValueError(f"Invalid trade params: qty={qty}, entry={entry_price}, exit={exit_price}")

        d = direction.upper()
        buy_val = (entry_price if d == "LONG" else exit_price) * q
        sell_val = (exit_price if d == "LONG" else entry_price) * q
        turnover = buy_val + sell_val

        # Exact order-leg brokerage: 1 entry leg + `exit_legs` exit leg(s)
        entry_val = entry_price * q
        exit_val = exit_price * q
        brok_entry = min(cls.MAX_BRK_PER_LEG, entry_val * cls.BROKERAGE_PCT)
        if exit_legs <= 1:
            brok_exit = min(cls.MAX_BRK_PER_LEG, exit_val * cls.BROKERAGE_PCT)
        else:
            leg_val = exit_val / exit_legs
            brok_exit = exit_legs * min(cls.MAX_BRK_PER_LEG, leg_val * cls.BROKERAGE_PCT)
        brokerage = round(brok_entry + brok_exit, 2)

        stt = round(sell_val * cls.STT_SELL_PCT, 2)
        txn = round(turnover * cls.NSE_TXN_PCT, 2)
        sebi = round(turnover * cls.SEBI_PCT, 2)
        stamp = round(buy_val * cls.STAMP_BUY_PCT, 2)
        gst = round((brokerage + txn + sebi) * cls.GST_PCT, 2)
        statutory = round(brokerage + stt + txn + sebi + stamp + gst, 2)
        slippage = round(turnover * cls.SLIPPAGE_TURNOVER_PCT, 2) if include_slippage else 0.0
        total = round(statutory + slippage, 2)

        return MisFrictionResult(
            buy_turnover=round(buy_val, 2),
            sell_turnover=round(sell_val, 2),
            brokerage=brokerage,
            stt=stt,
            txn_charges=txn,
            sebi_charges=sebi,
            stamp_duty=stamp,
            gst=gst,
            statutory=statutory,
            slippage=slippage,
            total=total,
        )
