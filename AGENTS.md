# AI Financial Auto Trading Project

This project is a low-risk ETF swing trading system using Korea Investment KIS OpenAPI.

The system prioritizes safety and stability over profitability.

# Core Principles

- Safety first
- Low risk
- ETF 중심
- Small position sizing
- Strict risk management
- DRY_RUN enabled by default

# Initial Capital

2,000,000 KRW

# Trading Strategy

Low-volatility ETF swing trading.

Target ETFs:

- KODEX 200
- TIGER 미국S&P500
- KODEX 미국나스닥100
- KOSEF 국고채

# Entry Conditions

- 5MA > 20MA
- RSI between 40 and 65
- No excessive gap-up
- Volume increase

# Exit Rules

Take profit:

- +2.5%

Stop loss:

- -1.5%

# Position Rules

- Max 5% per position
- Max 3 positions
- Max total exposure 30%

# Daily Risk Rules

- Stop trading if daily loss exceeds 2%
- Stop trading after 3 consecutive losses

# Time Restrictions

- No buy orders before 09:05
- No buy orders after 15:10
- Initial version may liquidate before market close

# Strictly Forbidden

- Martingale
- Averaging down
- Leveraged ETF
- Inverse ETF
- Margin trading
- Duplicate buy orders

# Technical Rules

- All orders must pass risk_manager.py
- Never bypass risk_manager.py
- DRY_RUN=true by default
- Every order must be logged
- Every API failure must halt trading
- Verify balance before ordering
- Verify existing positions before buying

# Development Style

- Use Python 3.12
- Modular architecture
- Type-safe code when possible
- Clear logging
- Defensive programming
- Fail-safe design
