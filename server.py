from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from backend.storage import write_server_log

ROOT_DIR = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(description="ValuationIA • B3 — Servidor FastAPI")
    parser.add_argument("--port", type=int, default=8787, help="Porta HTTP local (padrão: 8787)")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Host de bind (padrão: 127.0.0.1)")
    args = parser.parse_args()

    url = f"http://localhost:{args.port}/"
    write_server_log(ROOT_DIR, f"Servidor Python (FastAPI) iniciado em {url}")
    print(f"ValuationIA (Python/FastAPI) rodando em {url} (Pressione Ctrl+C para encerrar)")
    uvicorn.run("backend.app:app", host=args.host, port=args.port, log_level="warning", server_header=False)


if __name__ == "__main__":
    main()
