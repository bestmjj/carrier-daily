"""子进程执行：实时透传输出到控制台与日志文件，支持超时。"""

from __future__ import annotations

import subprocess
import threading
import time
from typing import Callable


def run_streaming(
    cmd: list[str],
    *,
    env: dict[str, str],
    cwd,
    timeout: int,
    log_file=None,
    on_line: Callable[[str], None] | None = None,
) -> tuple[int, list[str], float, bool]:
    """运行子进程并实时把输出打到控制台与日志文件。

    on_line 不为空时，每行输出改由它处理（编排器用它同步写入按天日志文件）；
    否则直接 print 到控制台。返回 (rc, lines, 秒数, 是否超时)。
    """
    start = time.time()
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
    except OSError as exc:
        msg = f"启动失败: {exc}"
        if on_line is not None:
            on_line(msg)
        else:
            print(msg, flush=True)
        return -1, [msg], 0.0, False

    lines: list[str] = []

    def _pump() -> None:
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.rstrip("\r\n")
                lines.append(line)
                if on_line is not None:
                    try:
                        on_line(line)
                    except Exception:
                        pass
                else:
                    print(line, flush=True)
                if log_file is not None:
                    try:
                        log_file.write(line + "\n")
                        log_file.flush()
                    except Exception:
                        pass
        except Exception:
            pass

    pump = threading.Thread(target=_pump, daemon=True)
    pump.start()
    timed_out = False
    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        try:
            rc = proc.wait(timeout=15)
        except Exception:
            rc = -9
    except KeyboardInterrupt:
        proc.kill()
        raise
    pump.join(timeout=10)
    return rc, lines, time.time() - start, timed_out
