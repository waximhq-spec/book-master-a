"""Start Book Master AI:  python run.py  [--port 8000] [--no-browser]"""

import argparse
import threading
import webbrowser

import uvicorn


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    url = f"http://{a.host}:{a.port}"
    print(f"Book Master AI running at {url}  (Ctrl+C to stop)")
    if not a.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run("bookmaster.app:app", host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
