#!/bin/zsh
cd -- "${0:A:h}" || exit 1
if [[ ! -x .venv/bin/python ]]; then
  print -u2 "找不到运行环境。请从完整的「锅边搭子」文件夹双击这个文件。"
  exit 1
fi

exec .venv/bin/python - <<'PY'
import fcntl
import http.client
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

host = "127.0.0.1"
route = "guobian-dazi"
state_file = Path(".venv") / "web-server.port"


def page_ready(port):
    connection = http.client.HTTPConnection(host, port, timeout=0.5)
    try:
        connection.request("GET", f"/{route}/_stcore/health")
        response = connection.getresponse()
        return response.status == 200 and response.read(16).strip() == b"ok"
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


with state_file.open("a+") as state:
    # 这个文件锁随网页服务退出自动释放。重复双击时打开同一份服务。
    for attempt in range(100):
        try:
            fcntl.flock(state, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            state.seek(0)
            value = state.read().strip()
            if value.isdecimal() and 0 < int(value) < 65536 and page_ready(int(value)):
                url = f"http://{host}:{value}/{route}/"
                print(f"锅边搭子已经在运行，正在打开网页。\n{url}", flush=True)
                sys.exit(subprocess.call(["/usr/bin/open", url]))
            time.sleep(0.2)
    else:
        sys.exit("网页暂时没有响应。请在原来的启动窗口按 Control + C，再双击打开。")

    with socket.socket() as probe:
        try:
            probe.bind((host, 8510))
        except OSError:
            probe.bind((host, 0))
        port = probe.getsockname()[1]
    state.seek(0)
    state.truncate()
    state.write(str(port))
    state.flush()
    os.set_inheritable(state.fileno(), True)
    print(f"锅边搭子正在打开。使用时请保留本窗口，结束时按 Control + C。\n"
          f"http://{host}:{port}/{route}/", flush=True)
    os.execv(sys.executable, [
        sys.executable, "-m", "streamlit", "run", "app.py",
        f"--server.address={host}", f"--server.port={port}", f"--server.baseUrlPath={route}",
        "--server.headless=false", f"--browser.serverAddress={host}", f"--browser.serverPort={port}",
    ])
PY
