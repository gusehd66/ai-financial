from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

from src.config import Settings, load_settings
from src.kis_auth import DEFAULT_TOKEN_CACHE_PATH, KisAuthClient
from src.logger import setup_logger
from src.market_data import MarketDataClient
from src.realtime_quotes import KisRealtimeQuoteClient, QuoteStore, RealtimeQuote
from src.trading_cycle import DryRunTradingCycle


AUTO_INTERVAL_SECONDS = 300
DEFAULT_TRADE_LOG_PATH = Path("logs/trades.jsonl")
ETF_DISPLAY_NAMES = {
    "069500": "KODEX 200",
    "360750": "TIGER 미국S&P500",
    "379810": "KODEX 미국나스닥100",
    "148070": "KOSEF 국고채",
}


class MarketDataFactory(Protocol):
    def __call__(self) -> MarketDataClient:
        ...


@dataclass
class DashboardState:
    settings: Settings
    token_cache_path: Path = DEFAULT_TOKEN_CACHE_PATH
    trade_log_path: Path = DEFAULT_TRADE_LOG_PATH
    auto_running: bool = False
    auto_status: str = "stopped"
    last_run_at: str | None = None
    next_run_at: str | None = None
    last_error: str | None = None
    auto_task: asyncio.Task | None = None
    trading_cycle_factory: Callable[[], DryRunTradingCycle] | None = None
    market_data_factory: MarketDataFactory | None = None
    quote_store: QuoteStore = field(default_factory=QuoteStore)
    realtime_client: KisRealtimeQuoteClient | None = None
    realtime_task: asyncio.Task | None = None
    realtime_connected: bool = False
    realtime_last_error: str | None = None
    realtime_last_message_at: str | None = None

    def run_auto_iteration(self) -> list[Any]:
        try:
            results = self._cycle().run_once(now=datetime.now())
        except Exception as exc:
            self.auto_running = False
            self.auto_status = "stopped_with_error"
            self.last_error = str(exc)
            self.next_run_at = None
            raise
        self.last_run_at = datetime.now().isoformat()
        self.next_run_at = (datetime.now() + timedelta(seconds=AUTO_INTERVAL_SECONDS)).isoformat()
        self.last_error = None
        return results

    def _cycle(self) -> DryRunTradingCycle:
        if self.trading_cycle_factory is not None:
            return self.trading_cycle_factory()
        logger = setup_logger(self.settings)
        auth_client = KisAuthClient(self.settings, logger=logger, token_cache_path=self.token_cache_path)
        market_data_client = MarketDataClient(self.settings, auth_client)
        return DryRunTradingCycle(
            self.settings,
            auth_client=auth_client,
            market_data_client=market_data_client,
            trade_log_path=self.trade_log_path,
        )

    def market_data(self) -> MarketDataClient:
        if self.market_data_factory is not None:
            return self.market_data_factory()
        auth_client = KisAuthClient(self.settings, token_cache_path=self.token_cache_path)
        return MarketDataClient(self.settings, auth_client)


def create_app(
    *,
    state: DashboardState | None = None,
    trading_cycle_factory: Callable[[], DryRunTradingCycle] | None = None,
    market_data_factory: MarketDataFactory | None = None,
    today: Callable[[], datetime] | None = None,
) -> FastAPI:
    dashboard_state = state or DashboardState(settings=load_settings())
    if trading_cycle_factory is not None:
        dashboard_state.trading_cycle_factory = trading_cycle_factory
    if market_data_factory is not None:
        dashboard_state.market_data_factory = market_data_factory
    now_provider = today or datetime.now

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if dashboard_state.settings.realtime_quotes_enabled:
            logger = setup_logger(dashboard_state.settings)
            auth_client = KisAuthClient(dashboard_state.settings, logger=logger, token_cache_path=dashboard_state.token_cache_path)
            dashboard_state.realtime_client = KisRealtimeQuoteClient(
                dashboard_state.settings,
                auth_client,
                dashboard_state.quote_store,
                logger=logger,
            )
            dashboard_state.realtime_task = asyncio.create_task(_run_realtime_quotes(dashboard_state))
        try:
            yield
        finally:
            if dashboard_state.realtime_client is not None:
                await dashboard_state.realtime_client.stop()
            if dashboard_state.realtime_task is not None:
                dashboard_state.realtime_task.cancel()
                dashboard_state.realtime_task = None

    app = FastAPI(title="AI Financial Dashboard", lifespan=lifespan)
    app.state.dashboard = dashboard_state

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return DASHBOARD_HTML

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        settings = dashboard_state.settings
        realtime_client = dashboard_state.realtime_client
        realtime_connected = realtime_client.connected if realtime_client is not None else dashboard_state.realtime_connected
        realtime_last_error = realtime_client.last_error if realtime_client is not None else dashboard_state.realtime_last_error
        realtime_last_message_at = (
            realtime_client.last_message_at if realtime_client is not None else dashboard_state.realtime_last_message_at
        )
        return {
            "dry_run": settings.dry_run,
            "base_url_type": _base_url_type(settings.base_url),
            "token_cache_exists": dashboard_state.token_cache_path.exists(),
            "auto_running": dashboard_state.auto_running,
            "auto_status": dashboard_state.auto_status,
            "last_run_at": dashboard_state.last_run_at,
            "next_run_at": dashboard_state.next_run_at,
            "last_error": dashboard_state.last_error,
            "target_etfs": list(settings.target_etfs),
            "realtime_quotes_enabled": settings.realtime_quotes_enabled,
            "realtime_connected": realtime_connected,
            "realtime_last_error": realtime_last_error,
            "realtime_last_message_at": realtime_last_message_at,
        }

    @app.get("/api/balance")
    def balance() -> dict[str, Any]:
        auth_client = KisAuthClient(dashboard_state.settings, token_cache_path=dashboard_state.token_cache_path)
        account = auth_client.get_balance()
        positions = []
        for position in account.positions:
            position_data = asdict(position)
            position_data["name"] = _display_name(position.symbol)
            positions.append(position_data)
        return {
            "cash": account.cash,
            "total_evaluation_amount": account.total_evaluation_amount,
            "positions_count": len(account.positions),
            "positions": positions,
        }

    @app.get("/api/trades")
    def trades(limit: int = 50) -> dict[str, Any]:
        safe_limit = max(1, min(limit, 200))
        return {"records": read_trade_records(dashboard_state.trade_log_path, limit=safe_limit)}

    @app.get("/api/watchlist")
    def watchlist() -> dict[str, Any]:
        items = []
        for symbol in dashboard_state.settings.target_etfs:
            quote = dashboard_state.quote_store.get(symbol)
            if quote is not None:
                items.append({**quote, "name": _display_name(symbol), "status": "realtime"})
                continue
            items.append(
                {
                    "symbol": symbol,
                    "name": _display_name(symbol),
                    "price": None,
                    "change": None,
                    "volume": None,
                    "received_at": None,
                    "source": "kis_ws",
                    "status": "waiting",
                    "message": "실시간 수신 대기중",
                }
            )
        return {"items": items}

    @app.get("/api/realtime/quotes")
    def realtime_quotes() -> dict[str, Any]:
        return {"quotes": dashboard_state.quote_store.snapshot()}

    @app.websocket("/ws/quotes")
    async def quotes_ws(websocket: WebSocket) -> None:
        await websocket.accept()
        queue = dashboard_state.quote_store.subscribe()
        try:
            await websocket.send_json({"type": "snapshot", "quotes": dashboard_state.quote_store.snapshot()})
            while True:
                quote = await queue.get()
                await websocket.send_json({"type": "quote", "quote": _realtime_quote_to_dict(quote)})
        except WebSocketDisconnect:
            return
        finally:
            dashboard_state.quote_store.unsubscribe(queue)

    @app.get("/api/watchlist/{symbol}/ohlcv")
    def watchlist_ohlcv(symbol: str, days: int = 40) -> dict[str, Any]:
        if symbol not in dashboard_state.settings.target_etfs:
            raise HTTPException(status_code=404, detail="symbol is not in target ETF watchlist")
        safe_days = max(20, min(days, 120))
        end_date = _last_weekday(now_provider().date())
        start_date = end_date - timedelta(days=safe_days)
        bars = dashboard_state.market_data().get_daily_ohlcv(symbol, start_date, end_date)
        return {"symbol": symbol, "bars": [_bar_to_dict(bar) for bar in bars]}

    @app.post("/api/dry-run/run-once")
    def dry_run_once() -> dict[str, Any]:
        _ensure_dry_run(dashboard_state.settings)
        try:
            results = dashboard_state._cycle().run_once(now=datetime.now())
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"DRY_RUN cycle failed: {exc}") from exc
        dashboard_state.last_run_at = datetime.now().isoformat()
        dashboard_state.last_error = None
        return {"orders": [_order_result_to_dict(result) for result in results]}

    @app.post("/api/dry-run/auto/start")
    async def auto_start() -> dict[str, Any]:
        _ensure_dry_run(dashboard_state.settings)
        _ensure_realtime_quotes_ready(dashboard_state)
        if dashboard_state.auto_running:
            return {"auto_running": True, "message": "already running"}
        dashboard_state.auto_running = True
        dashboard_state.auto_status = "running"
        dashboard_state.last_error = None
        dashboard_state.next_run_at = datetime.now().isoformat()
        dashboard_state.auto_task = asyncio.create_task(_auto_loop(dashboard_state))
        return {"auto_running": True, "message": "started"}

    @app.post("/api/dry-run/auto/stop")
    async def auto_stop() -> dict[str, Any]:
        dashboard_state.auto_running = False
        dashboard_state.auto_status = "stopped"
        dashboard_state.next_run_at = None
        dashboard_state.last_error = None
        if dashboard_state.auto_task is not None:
            dashboard_state.auto_task.cancel()
            dashboard_state.auto_task = None
        return {"auto_running": False, "message": "stopped"}

    return app


async def _auto_loop(state: DashboardState) -> None:
    while state.auto_running:
        try:
            state.run_auto_iteration()
        except Exception:
            return
        await asyncio.sleep(AUTO_INTERVAL_SECONDS)


async def _run_realtime_quotes(state: DashboardState) -> None:
    client = state.realtime_client
    if client is None:
        return
    try:
        await client.start()
    except asyncio.CancelledError:
        raise
    finally:
        state.realtime_connected = client.connected
        state.realtime_last_error = client.last_error
        state.realtime_last_message_at = client.last_message_at


def read_trade_records(log_path: str | Path, *, limit: int = 50) -> list[dict[str, Any]]:
    path = Path(log_path)
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            records.append(_safe_trade_record(payload))
    records.sort(key=lambda record: str(record.get("submitted_at", "")), reverse=True)
    return records[:limit]


def _safe_trade_record(record: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "symbol",
        "side",
        "status",
        "requested_quantity",
        "filled_quantity",
        "price",
        "dry_run",
        "reasons",
        "submitted_at",
    }
    return {key: value for key, value in record.items() if key in allowed}


def _order_result_to_dict(result: Any) -> dict[str, Any]:
    data = asdict(result)
    status = data.get("status")
    if hasattr(status, "value"):
        data["status"] = status.value
    submitted_at = data.get("submitted_at")
    if isinstance(submitted_at, datetime):
        data["submitted_at"] = submitted_at.isoformat()
    return data


def _ensure_dry_run(settings: Settings) -> None:
    if not settings.dry_run:
        raise HTTPException(status_code=403, detail="DRY_RUN must be true for dashboard order simulation controls")


def _ensure_realtime_quotes_ready(state: DashboardState) -> None:
    if not state.settings.realtime_quotes_enabled:
        return
    realtime_client = state.realtime_client
    connected = realtime_client.connected if realtime_client is not None else state.realtime_connected
    if not connected:
        raise HTTPException(status_code=503, detail="realtime quotes are not connected")


def _base_url_type(base_url: str) -> str:
    return "virtual" if "openapivts" in base_url.lower() else "real"


def _display_name(symbol: str) -> str:
    return ETF_DISPLAY_NAMES.get(symbol, symbol)


def _last_weekday(value: date) -> date:
    while value.weekday() >= 5:
        value -= timedelta(days=1)
    return value


def _bar_to_dict(bar: Any) -> dict[str, Any]:
    data = asdict(bar)
    trade_date = data.get("trade_date")
    if isinstance(trade_date, date):
        data["trade_date"] = trade_date.isoformat()
    return data


def _realtime_quote_to_dict(quote: RealtimeQuote) -> dict[str, Any]:
    data = asdict(quote)
    data["received_at"] = quote.received_at.isoformat()
    return data


DASHBOARD_HTML = """<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>AI Financial Dashboard</title>
  <style>
    :root {
      --bg: #070b10;
      --panel: #111821;
      --panel-2: #0d141c;
      --line: #1f2a36;
      --text: #e6edf3;
      --muted: #8b98a8;
      --green: #33c06b;
      --red: #ef4444;
      --blue: #2782ff;
      --gray: #2a333f;
      --warn: #f59e0b;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: Arial, "Malgun Gothic", sans-serif;
      letter-spacing: 0;
    }
    main {
      width: min(1180px, calc(100vw - 28px));
      margin: 0 auto;
      padding: 14px 0 28px;
    }
    .app-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 14px;
      padding-bottom: 10px;
      border-bottom: 1px solid var(--line);
    }
    .app-title {
      margin: 0;
      color: #58a6ff;
      font-size: 28px;
      font-weight: 900;
      line-height: 1.2;
    }
    .header-controls {
      display: flex;
      align-items: center;
      gap: 14px;
      flex-wrap: wrap;
      justify-content: flex-end;
    }
    .auto-refresh {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      color: var(--muted);
      font-size: 15px;
      font-weight: 800;
      white-space: nowrap;
    }
    .refresh-button {
      min-width: 96px;
      color: #8ab4ff;
      border-color: rgba(39, 130, 255, 0.65);
      background: rgba(39, 130, 255, 0.08);
    }
    .tabs {
      display: flex;
      gap: 8px;
      margin: 0 0 18px;
      border-bottom: 1px solid var(--line);
    }
    .tab {
      min-width: 108px;
      border-radius: 7px 7px 0 0;
      border-bottom: 0;
      color: var(--muted);
      background: #111821;
    }
    .tab.active {
      color: var(--text);
      background: #182231;
    }
    .top-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 18px;
      margin-bottom: 18px;
    }
    .panel {
      background: linear-gradient(180deg, var(--panel), var(--panel-2));
      border: 1px solid var(--line);
      border-radius: 8px;
      box-shadow: 0 18px 38px rgba(0, 0, 0, 0.28);
      padding: 20px;
    }
    .panel h2 {
      margin: 0 0 16px;
      padding-bottom: 12px;
      border-bottom: 1px solid var(--line);
      font-size: 23px;
      line-height: 1.2;
    }
    .label {
      margin-top: 12px;
      color: var(--muted);
      font-size: 15px;
      font-weight: 700;
    }
    .value {
      margin-top: 3px;
      font-size: 20px;
      font-weight: 800;
    }
    .account-main {
      font-size: 31px;
      font-weight: 900;
      margin: 3px 0 10px;
    }
    .pill {
      display: inline-flex;
      align-items: center;
      min-height: 28px;
      padding: 4px 12px;
      border-radius: 999px;
      font-size: 15px;
      font-weight: 900;
      border: 1px solid transparent;
    }
    .pill.live { background: var(--red); color: white; }
    .pill.stop { background: #5b6572; color: white; }
    .pill.safe { background: rgba(51, 192, 107, 0.13); color: var(--green); border-color: rgba(51, 192, 107, 0.5); }
    .pill.warn { background: rgba(245, 158, 11, 0.14); color: var(--warn); border-color: rgba(245, 158, 11, 0.5); }
    .pill.info { background: rgba(39, 130, 255, 0.14); color: #8ab4ff; border-color: rgba(39, 130, 255, 0.55); }
    .actions {
      display: flex;
      gap: 18px;
      flex-wrap: wrap;
      margin-top: 22px;
    }
    button {
      min-width: 118px;
      border-radius: 7px;
      border: 1px solid var(--line);
      background: #202a36;
      color: var(--text);
      padding: 12px 16px;
      font-size: 16px;
      font-weight: 900;
      cursor: pointer;
    }
    button.green { color: var(--green); border-color: rgba(51, 192, 107, 0.55); background: rgba(51, 192, 107, 0.09); }
    button.red { color: var(--red); border-color: rgba(239, 68, 68, 0.65); background: rgba(239, 68, 68, 0.08); }
    button.blue { background: var(--blue); border-color: var(--blue); color: white; }
    button:disabled { opacity: 0.45; cursor: not-allowed; }
    .wide { margin-bottom: 18px; }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 16px;
    }
    th, td {
      text-align: left;
      padding: 13px 12px;
      border-bottom: 1px solid var(--line);
      vertical-align: top;
    }
    th { color: var(--muted); font-weight: 900; }
    .sub { display: block; margin-top: 3px; color: var(--muted); font-size: 13px; }
    .negative { color: #fca5a5; }
    .positive { color: #86efac; }
    .layout {
      display: grid;
      grid-template-columns: 1fr;
      gap: 18px;
    }
    tr.clickable { cursor: pointer; }
    tr.clickable:hover { background: rgba(255, 255, 255, 0.04); }
    tr.clickable.selected { background: rgba(39, 130, 255, 0.12); }
    .chart-panel h2 { margin-bottom: 10px; }
    .chart-header {
      display: flex;
      flex-wrap: wrap;
      align-items: flex-end;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 12px;
    }
    .chart-price-block { min-width: 200px; }
    .chart-current-price {
      font-size: 30px;
      font-weight: 900;
      line-height: 1.1;
    }
    .chart-change {
      margin-top: 4px;
      font-size: 16px;
      font-weight: 800;
    }
    .chart-toolbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
      margin-bottom: 10px;
    }
    .chart-toolbar label {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      color: var(--muted);
      font-size: 13px;
      font-weight: 700;
    }
    .chart-toolbar select {
      border: 1px solid var(--line);
      border-radius: 6px;
      background: #0d141c;
      color: var(--text);
      padding: 6px 10px;
      font-size: 13px;
      font-weight: 700;
    }
    .chart-toggle {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 6px 10px;
      border-radius: 6px;
      border: 1px solid var(--line);
      background: #0d141c;
      color: var(--muted);
      font-size: 13px;
      font-weight: 700;
      cursor: pointer;
      user-select: none;
    }
    .chart-toggle input { accent-color: var(--blue); }
    .chart-toggle.active { color: var(--text); border-color: rgba(39, 130, 255, 0.55); }
    .chart-legend {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
      gap: 8px 14px;
      margin-bottom: 10px;
      padding: 10px 12px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #0a1118;
      font-size: 13px;
    }
    .chart-legend .legend-item { color: var(--muted); }
    .chart-legend .legend-item strong { color: var(--text); font-weight: 800; }
    .chart-legend .legend-ma5 strong { color: #f59e0b; }
    .chart-legend .legend-ma20 strong { color: #a78bfa; }
    .chart-legend .legend-rsi strong { color: #38bdf8; }
    .chart-strategy {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 10px;
    }
    .chart-strategy .pill { font-size: 12px; min-height: 24px; padding: 2px 10px; }
    .chart-mount {
      border: 1px solid var(--line);
      border-radius: 8px;
      overflow: hidden;
      background: #0a1118;
    }
    #stock-chart { height: 360px; }
    #rsi-chart { height: 120px; margin-top: 8px; }
    .chart-hint {
      margin-top: 8px;
      color: var(--muted);
      font-size: 12px;
    }
    .error { color: #fca5a5; white-space: pre-wrap; min-height: 22px; }
    @media (max-width: 860px) {
      .top-grid, .layout { grid-template-columns: 1fr; }
      .app-header { align-items: flex-start; flex-direction: column; }
      .header-controls { justify-content: flex-start; }
      main { width: calc(100vw - 20px); padding-top: 10px; }
    }
  </style>
  <script src="https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"></script>
</head>
<body>
  <main>
    <header class="app-header">
      <h1 class="app-title">AI Financial Bot</h1>
      <div class="header-controls">
        <label class="auto-refresh">
          <input type="checkbox" id="auto-refresh" checked onchange="toggleAutoRefresh()">
          자동 새로고침 (30초)
        </label>
        <button class="refresh-button" onclick="refreshAll()">새로고침</button>
      </div>
    </header>
    <nav class="tabs" aria-label="dashboard sections">
      <button class="tab active" type="button">대시보드</button>
      <button class="tab" type="button" onclick="document.getElementById('watchlist-panel').scrollIntoView({behavior: 'smooth'});">관심종목</button>
      <button class="tab" type="button" onclick="document.getElementById('trade-log-panel').scrollIntoView({behavior: 'smooth'});">로그</button>
    </nav>
    <section class="top-grid">
      <div class="panel">
        <h2>봇 상태</h2>
        <div class="label">모드</div>
        <div><span class="pill live" id="account-mode">LIVE</span> <span class="pill safe" id="dry-run-pill">DRY 안전장치</span></div>
        <div class="label">매매 상태</div>
        <div><span class="pill stop" id="trade-state">중단</span></div>
        <div class="label">실시간 시세</div>
        <div><span class="pill warn" id="realtime-state">연결중</span></div>
        <div class="label">한국시간</div>
        <div class="value" id="kr-time">-</div>
        <div class="label">미국 동부시간</div>
        <div class="value" id="us-time">-</div>
        <div class="actions">
          <button class="green" id="resume-trading" onclick="startAuto()">DRY 자동점검 시작</button>
          <button class="red" onclick="stopAuto()">매매 중단</button>
          <button onclick="runOnce()">DRY 점검</button>
          <button class="blue" disabled>LIVE 주문 비활성</button>
        </div>
      </div>
      <div class="panel">
        <h2>계좌</h2>
        <div class="label">주문가능금액</div>
        <div class="account-main" id="cash">-</div>
        <div class="label">총 평가금액</div>
        <div class="value" id="equity">-</div>
        <div class="label">보유종목</div>
        <div class="value" id="positions-count">-</div>
        <div class="label">토큰 / 연결</div>
        <div class="value"><span id="token-state">-</span> / <span id="base-url-type">-</span></div>
      </div>
    </section>

    <section class="panel wide">
      <h2>보유종목 <span id="holdings-title-count">(0개)</span></h2>
      <table>
        <thead><tr><th>종목</th><th>수량</th><th>매수가</th><th>현재가</th><th>평가금</th><th>손익</th><th>수익률</th></tr></thead>
        <tbody id="positions"></tbody>
      </table>
    </section>

    <section class="layout">
      <div class="panel" id="watchlist-panel">
        <h2>관심종목</h2>
        <table>
          <thead><tr><th>종목</th><th>현재가</th><th>전일대비</th><th>거래량</th></tr></thead>
          <tbody id="watchlist"></tbody>
        </table>
      </div>
    </section>

    <section class="panel wide chart-panel">
      <div class="chart-header">
        <div>
          <h2 style="margin:0;padding:0;border:0;">차트 <span class="sub" id="chart-symbol">종목을 선택하세요</span></h2>
          <div class="chart-price-block">
            <div id="chart-current-price" class="chart-current-price">-</div>
            <div id="chart-change" class="chart-change">-</div>
          </div>
        </div>
        <div class="chart-toolbar">
          <label>기간
            <select id="chart-days" onchange="onChartDaysChange()">
              <option value="40">40일</option>
              <option value="60" selected>60일</option>
              <option value="90">90일</option>
              <option value="120">120일</option>
            </select>
          </label>
          <label class="chart-toggle active"><input type="checkbox" id="toggle-volume" checked onchange="onChartOptionChange()"> 거래량</label>
          <label class="chart-toggle active"><input type="checkbox" id="toggle-ma" checked onchange="onChartOptionChange()"> MA5/20</label>
          <label class="chart-toggle active"><input type="checkbox" id="toggle-rsi" checked onchange="onChartOptionChange()"> RSI</label>
          <button type="button" class="refresh-button" onclick="reloadChart()">차트 새로고침</button>
        </div>
      </div>
      <div class="chart-strategy" id="chart-strategy"></div>
      <div class="chart-legend" id="chart-legend">
        <div class="legend-item">날짜: <strong id="legend-date">-</strong></div>
        <div class="legend-item">시가: <strong id="legend-open">-</strong></div>
        <div class="legend-item">고가: <strong id="legend-high">-</strong></div>
        <div class="legend-item">저가: <strong id="legend-low">-</strong></div>
        <div class="legend-item">종가: <strong id="legend-close">-</strong></div>
        <div class="legend-item">거래량: <strong id="legend-volume">-</strong></div>
        <div class="legend-item legend-ma5">MA5: <strong id="legend-ma5">-</strong></div>
        <div class="legend-item legend-ma20">MA20: <strong id="legend-ma20">-</strong></div>
        <div class="legend-item legend-rsi">RSI(14): <strong id="legend-rsi">-</strong></div>
      </div>
      <div id="stock-chart" class="chart-mount"></div>
      <div id="rsi-chart" class="chart-mount"></div>
      <p class="chart-hint">마우스를 올리면 해당 일자의 OHLC·지표 값이 표시됩니다. MA5&gt;MA20·RSI 40~65는 봇 진입 조건과 동일합니다.</p>
    </section>

    <section class="panel wide" id="trade-log-panel">
      <h2>거래내역</h2>
      <table>
        <thead><tr><th>시간</th><th>종목</th><th>구분</th><th>상태</th><th>수량</th><th>가격</th><th>사유</th></tr></thead>
        <tbody id="trades"></tbody>
      </table>
      <p class="error" id="error"></p>
    </section>
  </main>
  <script>
    const won = new Intl.NumberFormat('ko-KR');
    let selectedSymbol = null;
    let watchlistBySymbol = {};
    let watchlistItems = [];
    let lastBalance = null;
    let refreshTimer = null;
    let quoteSocket = null;
    let chartBars = [];
    let chartDerived = { ma5: [], ma20: [], rsi: [] };
    let stockChart = null;
    let rsiChart = null;
    let candleSeries = null;
    let volumeSeries = null;
    let ma5Series = null;
    let ma20Series = null;
    let rsiSeries = null;
    let rsiUpperSeries = null;
    let rsiLowerSeries = null;
    let chartResizeObserver = null;
    async function api(path, options = {}) {
      const response = await fetch(path, options);
      if (!response.ok) {
        const body = await response.json().catch(() => ({ detail: response.statusText }));
        throw new Error(body.detail || response.statusText);
      }
      return response.json();
    }
    function setError(message) { document.getElementById('error').textContent = message || ''; }
    function money(value) { return value === null || value === undefined ? '-' : won.format(value); }
    function rate(value) { return value === null || value === undefined ? '-' : `${value.toFixed(2)}%`; }
    function cls(value) { return value > 0 ? 'positive' : value < 0 ? 'negative' : ''; }
    function td(text, className = '') { return `<td class="${className}">${text ?? '-'}</td>`; }
    function symbolLabel(item) {
      const name = item.name || item.symbol;
      return `${name}<span class="sub">${item.symbol}</span>`;
    }
    function waitingText(item) {
      return item.status === 'waiting' ? '<span class="sub">실시간 수신 대기중</span>' : '';
    }
    function updateClocks() {
      const now = new Date();
      document.getElementById('kr-time').textContent = new Intl.DateTimeFormat('ko-KR', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Seoul' }).format(now);
      document.getElementById('us-time').textContent = new Intl.DateTimeFormat('ko-KR', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'America/New_York' }).format(now);
    }
    async function refreshStatus() {
      const status = await api('/api/status');
      document.getElementById('account-mode').textContent = status.base_url_type === 'real' ? 'LIVE' : 'VIRTUAL';
      document.getElementById('dry-run-pill').textContent = status.dry_run ? 'DRY 안전장치 ON' : 'DRY 안전장치 OFF';
      document.getElementById('dry-run-pill').className = status.dry_run ? 'pill safe' : 'pill warn';
      document.getElementById('trade-state').textContent = status.auto_running ? 'DRY 점검중' : '중단';
      document.getElementById('resume-trading').disabled = !status.dry_run || status.auto_running;
      const realtime = document.getElementById('realtime-state');
      if (!status.realtime_quotes_enabled) {
        realtime.textContent = '중단';
        realtime.className = 'pill stop';
      } else if (status.realtime_connected) {
        realtime.textContent = '실시간 연결됨';
        realtime.className = 'pill safe';
      } else if (status.realtime_last_error) {
        realtime.textContent = '오류';
        realtime.className = 'pill warn';
        setError(status.realtime_last_error);
      } else {
        realtime.textContent = '연결중';
        realtime.className = 'pill info';
      }
      document.getElementById('token-state').textContent = status.token_cache_exists ? '캐시 있음' : '캐시 없음';
      document.getElementById('base-url-type').textContent = status.base_url_type;
      if (status.last_error) setError(status.last_error);
    }
    async function refreshBalance() {
      const balance = await api('/api/balance');
      lastBalance = balance;
      renderPositions(balance);
    }
    function renderPositions(balance) {
      document.getElementById('cash').textContent = `${money(balance.cash)}원`;
      document.getElementById('equity').textContent = `${money(balance.total_evaluation_amount)}원`;
      document.getElementById('positions-count').textContent = `${balance.positions_count}개`;
      document.getElementById('holdings-title-count').textContent = `(${balance.positions_count}개)`;
      const rows = balance.positions.map(position => {
        const quote = watchlistBySymbol[position.symbol];
        const current = quote && quote.price ? quote.price : null;
        const value = current ? current * position.quantity : null;
        const pnl = current ? (current - position.average_price) * position.quantity : null;
        const pnlRate = current ? ((current - position.average_price) / Math.max(position.average_price, 1)) * 100 : null;
        return `<tr>${td(symbolLabel(position))}${td(position.quantity)}${td(money(position.average_price))}${td(money(current))}${td(money(value))}${td(money(pnl), cls(pnl))}${td(rate(pnlRate), cls(pnlRate))}</tr>`;
      });
      document.getElementById('positions').innerHTML = rows.length ? rows.join('') : '<tr><td colspan="7">보유종목이 없습니다.</td></tr>';
    }
    async function refreshWatchlist() {
      const data = await api('/api/watchlist');
      watchlistItems = data.items;
      renderWatchlist();
      if (!selectedSymbol && data.items.length) loadChart(data.items[0].symbol);
    }
    function renderWatchlist() {
      watchlistBySymbol = Object.fromEntries(watchlistItems.map(item => [item.symbol, item]));
      document.getElementById('watchlist').innerHTML = watchlistItems.length
        ? watchlistItems.map(item => {
          const selected = item.symbol === selectedSymbol ? ' selected' : '';
          return `<tr class="clickable${selected}" onclick="loadChart('${item.symbol}')">${td(symbolLabel(item) + waitingText(item))}${td(money(item.price))}${td(money(item.change), cls(item.change))}${td(money(item.volume))}</tr>`;
        }).join('')
        : '<tr><td colspan="4">관심종목이 없습니다.</td></tr>';
    }
    function applyRealtimeQuote(quote) {
      const existing = watchlistBySymbol[quote.symbol] || { symbol: quote.symbol, name: quote.symbol };
      const item = { ...existing, ...quote, status: 'realtime' };
      watchlistBySymbol[quote.symbol] = item;
      watchlistItems = watchlistItems.some(row => row.symbol === quote.symbol)
        ? watchlistItems.map(row => row.symbol === quote.symbol ? item : row)
        : [...watchlistItems, item];
      renderWatchlist();
      if (lastBalance) renderPositions(lastBalance);
      if (selectedSymbol === quote.symbol) {
        updateChartHeader(item);
      }
    }
    function connectQuoteSocket() {
      if (quoteSocket) quoteSocket.close();
      const protocol = window.location.protocol === 'https:' ? 'wss' : 'ws';
      quoteSocket = new WebSocket(`${protocol}://${window.location.host}/ws/quotes`);
      quoteSocket.onmessage = event => {
        const payload = JSON.parse(event.data);
        if (payload.type === 'snapshot') {
          payload.quotes.forEach(applyRealtimeQuote);
        }
        if (payload.type === 'quote') {
          applyRealtimeQuote(payload.quote);
        }
      };
      quoteSocket.onclose = () => setTimeout(connectQuoteSocket, 3000);
    }
    function chartDays() {
      return Number(document.getElementById('chart-days').value || 60);
    }
    function chartOption(id) {
      return document.getElementById(id).checked;
    }
    function syncToggleStyles() {
      ['toggle-volume', 'toggle-ma', 'toggle-rsi'].forEach(id => {
        const label = document.getElementById(id).closest('.chart-toggle');
        label.classList.toggle('active', document.getElementById(id).checked);
      });
    }
    function sortBars(bars) {
      return [...bars].sort((a, b) => String(a.trade_date).localeCompare(String(b.trade_date)));
    }
    function sma(values, period) {
      const out = [];
      for (let i = 0; i < values.length; i += 1) {
        if (i + 1 < period) {
          out.push(null);
          continue;
        }
        const slice = values.slice(i + 1 - period, i + 1);
        out.push(slice.reduce((sum, value) => sum + value, 0) / period);
      }
      return out;
    }
    function rsi(values, period = 14) {
      const out = Array(values.length).fill(null);
      if (values.length <= period) return out;
      let gain = 0;
      let loss = 0;
      for (let i = 1; i <= period; i += 1) {
        const delta = values[i] - values[i - 1];
        if (delta >= 0) gain += delta; else loss -= delta;
      }
      let avgGain = gain / period;
      let avgLoss = loss / period;
      out[period] = avgLoss === 0 ? 100 : 100 - (100 / (1 + avgGain / avgLoss));
      for (let i = period + 1; i < values.length; i += 1) {
        const delta = values[i] - values[i - 1];
        const up = delta > 0 ? delta : 0;
        const down = delta < 0 ? -delta : 0;
        avgGain = ((avgGain * (period - 1)) + up) / period;
        avgLoss = ((avgLoss * (period - 1)) + down) / period;
        out[i] = avgLoss === 0 ? 100 : 100 - (100 / (1 + avgGain / avgLoss));
      }
      return out;
    }
    function buildDerived(bars) {
      const closes = bars.map(bar => bar.close);
      const ma5 = sma(closes, 5);
      const ma20 = sma(closes, 20);
      const rsiValues = rsi(closes, 14);
      return {
        ma5: bars.map((bar, index) => ma5[index] == null ? null : { time: bar.trade_date, value: ma5[index] }),
        ma20: bars.map((bar, index) => ma20[index] == null ? null : { time: bar.trade_date, value: ma20[index] }),
        rsi: bars.map((bar, index) => rsiValues[index] == null ? null : { time: bar.trade_date, value: rsiValues[index] }),
        latestMa5: ma5.at(-1),
        latestMa20: ma20.at(-1),
        latestRsi: rsiValues.at(-1),
      };
    }
    function chartThemeOptions(height) {
      return {
        height,
        layout: { background: { color: '#0a1118' }, textColor: '#8b98a8' },
        grid: { vertLines: { color: '#1a2430' }, horzLines: { color: '#1a2430' } },
        rightPriceScale: { borderColor: '#1f2a36' },
        timeScale: { borderColor: '#1f2a36', timeVisible: true, secondsVisible: false },
        crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
      };
    }
    function ensureCharts() {
      if (stockChart) return;
      const stockEl = document.getElementById('stock-chart');
      const rsiEl = document.getElementById('rsi-chart');
      stockChart = LightweightCharts.createChart(stockEl, chartThemeOptions(360));
      rsiChart = LightweightCharts.createChart(rsiEl, {
        ...chartThemeOptions(120),
        rightPriceScale: { borderColor: '#1f2a36', scaleMargins: { top: 0.1, bottom: 0.1 } },
      });
      candleSeries = stockChart.addCandlestickSeries({
        upColor: '#ef4444',
        downColor: '#2782ff',
        borderUpColor: '#ef4444',
        borderDownColor: '#2782ff',
        wickUpColor: '#ef4444',
        wickDownColor: '#2782ff',
      });
      volumeSeries = stockChart.addHistogramSeries({
        priceFormat: { type: 'volume' },
        priceScaleId: 'volume',
      });
      stockChart.priceScale('volume').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
      ma5Series = stockChart.addLineSeries({ color: '#f59e0b', lineWidth: 2, title: 'MA5' });
      ma20Series = stockChart.addLineSeries({ color: '#a78bfa', lineWidth: 2, title: 'MA20' });
      rsiSeries = rsiChart.addLineSeries({ color: '#38bdf8', lineWidth: 2, title: 'RSI' });
      rsiUpperSeries = rsiChart.addLineSeries({ color: 'rgba(51, 192, 107, 0.45)', lineWidth: 1, lineStyle: 2 });
      rsiLowerSeries = rsiChart.addLineSeries({ color: 'rgba(51, 192, 107, 0.45)', lineWidth: 1, lineStyle: 2 });
      stockChart.subscribeCrosshairMove(param => updateLegend(param));
      rsiChart.subscribeCrosshairMove(param => updateLegend(param));
      stockChart.timeScale().subscribeVisibleLogicalRangeChange(range => {
        if (range) rsiChart.timeScale().setVisibleLogicalRange(range);
      });
      chartResizeObserver = new ResizeObserver(() => {
        stockChart.applyOptions({ width: stockEl.clientWidth });
        rsiChart.applyOptions({ width: rsiEl.clientWidth });
      });
      chartResizeObserver.observe(stockEl);
      chartResizeObserver.observe(rsiEl);
    }
    function updateChartHeader(item) {
      const label = item && item.name ? `${item.name} (${item.symbol})` : (item ? item.symbol : '-');
      document.getElementById('chart-symbol').textContent = label;
      const priceEl = document.getElementById('chart-current-price');
      const changeEl = document.getElementById('chart-change');
      if (!item || item.price == null) {
        priceEl.textContent = '-';
        changeEl.textContent = '-';
        changeEl.className = 'chart-change';
        return;
      }
      priceEl.textContent = `${money(item.price)}원`;
      const change = item.change ?? 0;
      const rateText = item.price ? ((change / Math.max(item.price - change, 1)) * 100).toFixed(2) : '0.00';
      changeEl.textContent = `${change > 0 ? '+' : ''}${money(change)} (${rateText}%)`;
      changeEl.className = `chart-change ${cls(change)}`;
    }
    function renderStrategyBadges() {
      const root = document.getElementById('chart-strategy');
      if (!chartBars.length || chartDerived.latestMa5 == null || chartDerived.latestMa20 == null || chartDerived.latestRsi == null) {
        root.innerHTML = '';
        return;
      }
      const maOk = chartDerived.latestMa5 > chartDerived.latestMa20;
      const rsiOk = chartDerived.latestRsi >= 40 && chartDerived.latestRsi <= 65;
      root.innerHTML = [
        `<span class="pill ${maOk ? 'safe' : 'stop'}">MA5 ${maOk ? '&gt;' : '&le;'} MA20</span>`,
        `<span class="pill ${rsiOk ? 'safe' : 'warn'}">RSI ${chartDerived.latestRsi.toFixed(1)} ${rsiOk ? '(40~65)' : '(범위 밖)'}</span>`,
        `<span class="pill info">익절 +2.5% / 손절 -1.5%</span>`,
      ].join('');
    }
    function setLegendValue(id, value) {
      document.getElementById(id).textContent = value ?? '-';
    }
    function updateLegend(param) {
      if (!chartBars.length) return;
      const time = param && param.time ? param.time : chartBars.at(-1).trade_date;
      const index = chartBars.findIndex(bar => bar.trade_date === time);
      const bar = index >= 0 ? chartBars[index] : chartBars.at(-1);
      const ma5 = chartDerived.ma5[index];
      const ma20 = chartDerived.ma20[index];
      const rsiPoint = chartDerived.rsi[index];
      setLegendValue('legend-date', bar.trade_date);
      setLegendValue('legend-open', money(bar.open));
      setLegendValue('legend-high', money(bar.high));
      setLegendValue('legend-low', money(bar.low));
      setLegendValue('legend-close', money(bar.close));
      setLegendValue('legend-volume', money(bar.volume));
      setLegendValue('legend-ma5', ma5 ? money(Math.round(ma5.value)) : '-');
      setLegendValue('legend-ma20', ma20 ? money(Math.round(ma20.value)) : '-');
      setLegendValue('legend-rsi', rsiPoint ? rsiPoint.value.toFixed(1) : '-');
    }
    function drawChart(bars) {
      ensureCharts();
      chartBars = sortBars(bars);
      chartDerived = buildDerived(chartBars);
      if (!chartBars.length) return;
      const candles = chartBars.map(bar => ({
        time: bar.trade_date,
        open: bar.open,
        high: bar.high,
        low: bar.low,
        close: bar.close,
      }));
      const volumes = chartBars.map(bar => ({
        time: bar.trade_date,
        value: bar.volume,
        color: bar.close >= bar.open ? 'rgba(239, 68, 68, 0.45)' : 'rgba(39, 130, 255, 0.45)',
      }));
      candleSeries.setData(candles);
      volumeSeries.setData(chartOption('toggle-volume') ? volumes : []);
      ma5Series.setData(chartOption('toggle-ma') ? chartDerived.ma5.filter(Boolean) : []);
      ma20Series.setData(chartOption('toggle-ma') ? chartDerived.ma20.filter(Boolean) : []);
      const rsiData = chartDerived.rsi.filter(Boolean);
      const rsiGuide = chartBars.map(bar => ({ time: bar.trade_date, value: 65 }));
      const rsiGuideLow = chartBars.map(bar => ({ time: bar.trade_date, value: 40 }));
      rsiSeries.setData(chartOption('toggle-rsi') ? rsiData : []);
      rsiUpperSeries.setData(chartOption('toggle-rsi') ? rsiGuide : []);
      rsiLowerSeries.setData(chartOption('toggle-rsi') ? rsiGuideLow : []);
      document.getElementById('rsi-chart').style.display = chartOption('toggle-rsi') ? 'block' : 'none';
      stockChart.timeScale().fitContent();
      rsiChart.timeScale().fitContent();
      updateLegend(null);
      renderStrategyBadges();
      syncToggleStyles();
    }
    async function loadChart(symbol) {
      selectedSymbol = symbol;
      const item = watchlistBySymbol[symbol] || { symbol };
      updateChartHeader(item);
      renderWatchlist();
      try {
        const data = await api(`/api/watchlist/${symbol}/ohlcv?days=${chartDays()}`);
        drawChart(data.bars);
      } catch (error) {
        setError(error.message);
      }
    }
    function reloadChart() {
      if (selectedSymbol) loadChart(selectedSymbol);
    }
    function onChartDaysChange() {
      reloadChart();
    }
    function onChartOptionChange() {
      syncToggleStyles();
      if (chartBars.length) drawChart(chartBars);
    }
    async function refreshTrades() {
      const trades = await api('/api/trades');
      document.getElementById('trades').innerHTML = trades.records.length
        ? trades.records.map(t => `<tr>${td(t.submitted_at)}${td(t.symbol)}${td(t.side)}${td(t.status)}${td(t.filled_quantity ?? t.requested_quantity)}${td(money(t.price))}${td((t.reasons || []).join(', '))}</tr>`).join('')
        : '<tr><td colspan="7">거래내역이 없습니다.</td></tr>';
    }
    async function runOnce() { try { await api('/api/dry-run/run-once', { method: 'POST' }); await refreshAll(); } catch (error) { setError(error.message); } }
    async function startAuto() { try { await api('/api/dry-run/auto/start', { method: 'POST' }); await refreshStatus(); } catch (error) { setError(error.message); } }
    async function stopAuto() { try { await api('/api/dry-run/auto/stop', { method: 'POST' }); await refreshStatus(); } catch (error) { setError(error.message); } }
    async function refreshAll() {
      setError('');
      updateClocks();
      try {
        await refreshStatus();
        await refreshWatchlist();
        await refreshBalance();
        await refreshTrades();
      } catch (error) {
        setError(error.message);
      }
    }
    function setAutoRefresh(enabled) {
      if (refreshTimer) {
        clearInterval(refreshTimer);
        refreshTimer = null;
      }
      if (enabled) {
        refreshTimer = setInterval(refreshAll, 30000);
      }
    }
    function toggleAutoRefresh() {
      setAutoRefresh(document.getElementById('auto-refresh').checked);
    }
    updateClocks();
    ensureCharts();
    refreshAll();
    connectQuoteSocket();
    setAutoRefresh(true);
    setInterval(updateClocks, 30000);
  </script>
</body>
</html>"""


app = create_app()
