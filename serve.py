"""Launch the web UI on http://127.0.0.1:8000.

Usage:
    python serve.py             # default port 8000
    python serve.py --port 8080
    python serve.py --reload    # auto-restart on code changes (dev mode)
"""

import argparse
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description="Invoice processing web UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true",
                        help="Auto-restart on code changes (dev mode)")
    args = parser.parse_args()

    import uvicorn
    print(f"Starting Invoice Processing web UI at http://{args.host}:{args.port}")
    print("Ctrl+C to stop.")
    uvicorn.run("web.app:app", host=args.host, port=args.port, reload=args.reload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
