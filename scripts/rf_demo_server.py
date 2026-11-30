"""서버를 원하는 설정 파일로 띄운다. 팀 서버(app.py)는 uvicorn --factory로 띄우면 config/rafi.yaml만 읽는다.

  python scripts/rf_demo_server.py --config config/demo/server_2stalls.yaml --host 127.0.0.1 --port 18765
"""

import argparse

import uvicorn

from rafi.server.app import create_app


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True, help="서버 설정 (rafi.yaml 형식)")
    ap.add_argument("--db", default="data/rafi.db")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    uvicorn.run(create_app(args.config, args.db), host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
