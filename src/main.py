from __future__ import annotations

import argparse
from datetime import datetime

from src.config import load_settings
from src.kis_auth import KisAuthClient
from src.logger import setup_logger
from src.market_data import MarketDataClient
from src.trading_cycle import DryRunTradingCycle


def main() -> int:
    parser = argparse.ArgumentParser(description="Safety-first ETF data and KIS connectivity checks.")
    parser.add_argument("--check-auth", action="store_true", help="Issue a KIS access token and exit.")
    parser.add_argument("--balance", action="store_true", help="Query account balance. No orders are placed.")
    parser.add_argument("--price", metavar="SYMBOL", help="Query current domestic ETF/stock price.")
    parser.add_argument("--ohlcv", metavar="SYMBOL", help="Query daily OHLCV for a domestic ETF/stock.")
    parser.add_argument("--start", help="OHLCV start date in YYYYMMDD format.")
    parser.add_argument("--end", help="OHLCV end date in YYYYMMDD format.")
    parser.add_argument(
        "--dry-run-cycle",
        action="store_true",
        help="Run one safety-checked dry-run trading cycle. No real orders are placed.",
    )
    args = parser.parse_args()

    settings = load_settings()
    logger = setup_logger(settings)
    logger.info(
        "startup",
        extra={"event": {"dry_run": settings.dry_run, "target_etfs": settings.target_etfs}},
    )

    auth_client = KisAuthClient(settings, logger=logger)
    market_data_client = MarketDataClient(settings, auth_client)

    if args.check_auth:
        auth_client.issue_access_token()
        logger.info("auth_check_complete", extra={"event": {"dry_run": settings.dry_run}})

    if args.balance:
        balance = auth_client.get_balance()
        logger.info(
            "balance_check_complete",
            extra={
                "event": {
                    "cash": balance.cash,
                    "total_evaluation_amount": balance.total_evaluation_amount,
                    "positions": len(balance.positions),
                }
            },
        )

    if args.price:
        quote = market_data_client.get_price(args.price)
        logger.info("price_check_complete", extra={"event": quote.__dict__})

    if args.ohlcv:
        if not args.start or not args.end:
            parser.error("--ohlcv requires --start and --end in YYYYMMDD format")
        bars = market_data_client.get_daily_ohlcv(
            args.ohlcv,
            datetime.strptime(args.start, "%Y%m%d").date(),
            datetime.strptime(args.end, "%Y%m%d").date(),
        )
        logger.info(
            "ohlcv_check_complete",
            extra={"event": {"symbol": args.ohlcv, "bars": len(bars)}},
        )

    if args.dry_run_cycle:
        cycle = DryRunTradingCycle(settings, auth_client=auth_client, market_data_client=market_data_client)
        results = cycle.run_once(now=datetime.now())
        logger.info(
            "dry_run_cycle_complete",
            extra={"event": {"orders": len(results), "dry_run": settings.dry_run}},
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
