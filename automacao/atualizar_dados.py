from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.ai_engine import send_webhook_alert
from backend.market_data import sync_all_market_data
from backend.storage import ensure_directory, load_config, read_json_file
from backend.valuation import compute_default_stock_valuations, export_ranking_csv

DATA_DIR = ensure_directory(ROOT_DIR / "data")
LOG_PATH = DATA_DIR / "automacao.log"


def write_auto_log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line)
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


async def main() -> None:
    write_auto_log("Iniciando atualização automática das ações B3 (Python)...")
    payload = await sync_all_market_data(ROOT_DIR)
    write_auto_log(f"Sincronizadas {payload['count']} ações (Selic BCB: {payload['selic']}%).")

    csv_path = DATA_DIR / "ranking_valuation.csv"
    export_ranking_csv(csv_path, payload["stocks"], selic=float(payload["selic"]))
    write_auto_log(f"CSV exportado em: {csv_path}")

    user_state = read_json_file(DATA_DIR / "user_state.json") or {}
    cfg = load_config(ROOT_DIR)

    watch_list = list(dict.fromkeys([*(user_state.get("favorites") or []), *(user_state.get("portfolio") or [])]))
    if watch_list:
        by_tk = {s["ticker"]: s for s in payload["stocks"]}
        alerts: list[str] = []
        for tk in watch_list:
            st = by_tk.get(tk)
            if not st:
                continue
            v = compute_default_stock_valuations(st)
            price = float(st["price"])
            below: list[str] = []
            if v.get("bazinPrice") and price < v["bazinPrice"]:
                below.append(f"Bazin R$ {v['bazinPrice']}")
            if v.get("grahamPrice") and price < v["grahamPrice"]:
                below.append(f"Graham R$ {v['grahamPrice']}")
            if v.get("dcfPrice") and price < v["dcfPrice"]:
                below.append(f"DCF R$ {v['dcfPrice']}")
            if len(below) >= 2:
                alerts.append(f"- **{tk}** a R$ {price} abaixo de: {', '.join(below)}")

        if alerts:
            stamp = datetime.now().strftime("%d/%m/%Y %H:%M")
            summary = f"ValuationIA B3 - Oportunidades em Favoritas/Carteira ({stamp}):\n" + "\n".join(alerts)
            write_auto_log(f"Oportunidades detectadas ({len(alerts)}): " + " | ".join(alerts))
            webhook_url = str(cfg.get("webhookUrl") or "").strip()
            if webhook_url:
                res = await send_webhook_alert(webhook_url, summary)
                write_auto_log(f"Webhook enviado: {res.get('sent')}")
        else:
            write_auto_log("Nenhuma ação monitorada com convergência dupla abaixo do preço-teto.")

    write_auto_log("Automação finalizada com sucesso.")


if __name__ == "__main__":
    asyncio.run(main())
