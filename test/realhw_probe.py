#!/usr/bin/env python3
"""Sends one shell command to the already-booted real-HW board over
/dev/ttyUSB0 and prints whatever it replies -- the project's own
"active round-trip probe" convention (see this project's memory:
never trust a passive UART log-tail read alone, since it can return
stale cached content; a live command/response round trip is the only
reliable liveness check). Promoted from several one-off, differently-
named scratchpad scripts used ad hoc during real-HW sessions into one
stable, permanently-reviewable project script specifically so it can
be pre-approved by path (scratchpad scripts live under a session-
specific temp directory that changes every session, so no permission
rule could ever match them reliably).

Does NOT stop dhruva-uart-logger.service (or anything else) to get
exclusive access -- this project's own standing policy is to never
stop that logger. A plain, non-exclusive open alongside the logger
has worked fine for a short command/response round trip in practice;
if the logger's own reads ever visibly stole bytes meant for this
script, run it, see garbled or missing output, and decide from there
-- this script itself takes no action to avoid that.

Usage:
  python3 test/realhw_probe.py "ready" 3
  python3 test/realhw_probe.py "kernelslot status" 5
"""
import os
import re
import sys
import termios
import time

DEV = "/dev/ttyUSB0"


def open_serial(path, baud_const):
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
    iflag, oflag, cflag, lflag, ispeed, ospeed, cc = termios.tcgetattr(fd)
    cflag &= ~(termios.PARENB | termios.CSTOPB | termios.CSIZE)
    cflag |= termios.CS8 | termios.CLOCAL | termios.CREAD
    lflag = 0
    iflag = 0
    oflag = 0
    cc[termios.VMIN] = 0
    cc[termios.VTIME] = 1
    termios.tcsetattr(fd, termios.TCSANOW, [iflag, oflag, cflag, lflag, baud_const, baud_const, cc])
    termios.tcflush(fd, termios.TCIFLUSH)
    return fd


def send_verified(fd, data):
    for b in data:
        n = os.write(fd, bytes([b]))
        if n != 1:
            raise RuntimeError("short write")
        time.sleep(0.005)


def drain_quiet(fd, quiet_s, max_total_s):
    buf = b""
    last_data = time.time()
    start = time.time()
    while True:
        try:
            chunk = os.read(fd, 4096)
        except BlockingIOError:
            chunk = b""
        if chunk:
            buf += chunk
            last_data = time.time()
        now = time.time()
        if now - last_data > quiet_s:
            break
        if now - start > max_total_s:
            break
    return buf


# 2026-12-04: console login (CONFIG_CONSOLE_LOGIN). If the board answers
# "login required", log in as root with the password kept on this PC
# (~/.config/dhruva/console_root_pw, mode 0600 -- never in the repo) and send
# the command again. Detected from the always-on logger's file, not by
# reading the serial port (which would steal bytes from the logger).
UART_LOG = os.path.expanduser("~/dhruva_uart.log")
ROOT_PW = os.path.expanduser("~/.config/dhruva/console_root_pw")
LOGIN_WAIT_MAX = 120.0


def log_size():
    try:
        return os.path.getsize(UART_LOG)
    except OSError:
        return 0


def log_since(off):
    try:
        with open(UART_LOG, "rb") as f:
            f.seek(off)
            return f.read()
    except OSError:
        return b""


def wait_log(off, needles, sec):
    end = time.time() + sec
    while time.time() < end:
        got = log_since(off)
        for n in needles:
            if n in got:
                return n
        time.sleep(0.1)
    return None


def send_with_login(fd, cmd):
    off = log_size()
    send_verified(fd, (cmd + "\r").encode())
    if cmd.startswith("login ") or not os.path.exists(ROOT_PW):
        return
    if wait_log(off, [b"login required"], 1.5) is None:
        return
    pw = open(ROOT_PW).read().strip()
    # 2026-12-04: wrong password -> stop (retrying only lengthens the
    # board's escalating lockout); locked -> wait the time the board
    # reports ("try again in <n> s"), at most LOGIN_WAIT_MAX in total
    waited = 0.0
    while True:
        off = log_size()
        send_verified(fd, ("login root " + pw + "\r").encode())
        r = wait_log(off, [b"login ok", b"login incorrect", b"locked"], 20)
        time.sleep(0.3)
        if r == b"login ok":
            send_verified(fd, (cmd + "\r").encode())
            return
        if r == b"locked":
            m = re.search(rb"locked(?: for|, try again in) (\d+) s", log_since(off))
            wait = float(m.group(1)) + 1 if m else 10.0
            if waited + wait <= LOGIN_WAIT_MAX:
                sys.stderr.write(f"realhw_probe: root locked on the board, waiting {wait:.0f} s\n")
                time.sleep(wait)
                waited += wait
                continue
        sys.stderr.write("realhw_probe: console login failed (%s) -- command not sent\n"
                         % (r.decode() if r else "no answer"))
        return


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "kernelslot status"
    wait_s = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
    fd = open_serial(DEV, termios.B115200)
    send_with_login(fd, cmd)
    # wait 0 = send only: do NOT read at all. (Until 2026-11-30 this still
    # ran one os.read with VTIME=1, i.e. up to 100 ms, stealing the first
    # ~12-16 bytes of the reply from the always-on logger -- seen as
    # bytes missing mid-line in ~/dhruva_uart.log and misread once as a
    # board-side UART stall.)
    out = drain_quiet(fd, wait_s, wait_s + 5) if wait_s > 0 else b""
    os.close(fd)
    sys.stdout.write(out.decode("utf-8", "replace"))
