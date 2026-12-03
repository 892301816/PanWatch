"""Serve the locally built PanWatch web app for desktop and phone acceptance testing."""
import argparse
import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lan", action="store_true", help="allow phones on the local network")
    parser.add_argument("--port", type=int, default=5183)
    args = parser.parse_args()
    dist = ROOT / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        parser.error("请先在 frontend 目录运行 corepack pnpm build")
    from src.bootstrap.application import app
    from src.platform.persistence.database import init_db
    from src.web.spa import register_spa

    init_db()
    from apscheduler.schedulers.background import BackgroundScheduler
    from src.modules.screener import auction, desk_rounds
    scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    auction.register_auction_jobs(scheduler)
    auction.register_candidate_jobs(scheduler)
    auction.register_watch_jobs(scheduler)
    desk_rounds.register(scheduler)
    from src.platform.scheduling.trading_calendar import refresh_blocking
    scheduler.add_job(refresh_blocking, id="candidate_calendar_warmup", misfire_grace_time=60)
    scheduler.add_job(refresh_blocking, "cron", hour=8, id="candidate_calendar_refresh")
    app.router.on_startup.append(scheduler.start)
    app.router.on_shutdown.append(lambda: scheduler.shutdown(wait=False))
    register_spa(app, str(dist))
    uvicorn.run(app, host="0.0.0.0" if args.lan else "127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()

