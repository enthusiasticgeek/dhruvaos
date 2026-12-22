# Your own commands and protocols

There are four ways to make the board do something from another machine,
from least to most work:

| Way | Effort | Security | Good for |
|---|---|---|---|
| Run shell commands over SSH | none | key + password, encrypted | scripts, automation, most uses |
| Add your own shell command | small (vāṇī) | same as SSH | new verbs for your device |
| Your own TCP protocol | medium (vāṇī) | none unless you add it | talking to existing software |
| Your own Bluetooth LE service | medium (vāṇī) | LE Secure Connections | phone apps |

Pick the first that fits. Most projects never need more than the first two.

## 1. Run shell commands over SSH

Every shell command can be run from a PC script, one per SSH call:

```text
pc$ ssh root@192.168.1.214 "gpio 17 write 1"
pc$ ssh root@192.168.1.214 "bulk ls"
```

(Set up keys first: [SSH and SCP](../intermediate/02_ssh_scp.md). Root
needs its key *and* its password; a user without a password logs in with
the key only, so give automation its own user and only the capabilities it
needs.)

From Python on the PC:

```python
import subprocess

def board(cmd):
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "robot@192.168.1.214", cmd],
                       capture_output=True, text=True, timeout=60)
    return r.stdout

print(board("uptime"))
if "1" in board("gpio 4 read"):
    board("audio tone 880 300")
```

Things to know:

- The answer is the command's console text. Parse that; the SSH exit status
  is always 0.
- Each call is a full SSH login: about 1.5 s on the Pi 1 B over WiFi. For many
  commands in a row, keep one interactive session open instead (for example
  with Python's `pexpect`, or `ssh -tt` fed from a pipe).
- Files go with scp: `scp -O data.csv robot@board:/bulk/data.csv`.

## 2. Add your own shell command

A new verb (`relay on`, `sample now`, `report`) is a few lines of vāṇī in
the shell, and then it works on the console *and* over SSH, with the same
logins and capabilities. See [Adding a shell command](04_add_command.md).

## 3. Your own TCP protocol

When the other side is existing software that cannot use SSH, the board can
answer your own protocol on a TCP port. The kernel includes a working
template, `protodemo` (`kernel/app/protodemo.vani`, about 120 lines, test
builds only), and a QEMU test that exercises it
(`test/qemu_protodemo_test.py`).

Try it:

```text
$ protodemo 7000
protodemo: listening on port 7000 (PING, UPTIME, ECHO <text>, QUIT)
```

```text
pc$ nc 192.168.1.214 7000
PING
PONG
UPTIME
UPTIME 72
ECHO hello board
ECHO hello board
QUIT
BYE
```

```text
protodemo: client connected
protodemo: client gone after 4 command(s)
```

(Pi 1 B over WiFi: each answer came back in 3-5 ms.)

### How it is built

The kernel's **stream API** (in `kernel/net/tlsd.vani`; the SSH daemon is
built on the same calls) gives you one TCP connection as a byte stream:

| Call | Does |
|---|---|
| `stream_accept(my_mac, port, timeout_us)` | wait for a client; 0 = connected |
| `stream_wait(my_mac, n, timeout_us)` | wait until n bytes are buffered; 1 = yes, 0 = timeout or closed |
| `stream_avail()` / `stream_byte(i)` | bytes buffered / peek at byte i |
| `stream_take(dst, off, n)` | consume n bytes into `dst[off..]` |
| `stream_send(my_mac, src, off, n)` | send bytes (returns when they are out; resends lost ones) |
| `stream_close(my_mac)` | send what is left, then close |
| `stream_closed()` | the client went away |

The heart of `protodemo` is a read-a-line, answer-a-line loop:

```vani
let _ = netif_fg_session_set(1 as u32);              // own the network session
if stream_accept(my_mac, port, 60000000 as u32) != 0 { /* no client */ }
while going {
  let len: i64 = pd_read_line(my_mac);               // stream_wait + stream_take until '\n'
  if len < 0 { going = false; } else {
    if pd_is(len, "PING") { o = pd_put(0, "PONG"); }
    // ... one branch per command ...
    let _ = pd_send(my_mac, o);                       // stream_send the reply + '\n'
  }
}
let _ = stream_close(my_mac);
let _ = netif_fg_session_set(0 as u32);
```

Copy the file, rename the functions, change the commands, and add a shell
command that calls it (step 2).

### Designing the protocol

- **Framing first.** Decide how the receiver knows where a message ends:
  one message per line (text, like `protodemo`), or a length prefix
  (binary: 2 or 4 bytes of length, then the bytes). Never rely on TCP
  packet boundaries -- a message can arrive split or merged.
- **Check every length before you use it.** A length field from the
  network is hostile input: refuse anything larger than your buffer
  (`protodemo` cuts lines at 127 bytes). The kernel's buffers are fixed in
  size and an overrun corrupts whatever sits next to them.
- **Time out every wait.** `stream_wait` takes a timeout; a silent client
  must not hold the board forever.
- **Version it.** Start with a `HELLO 1` exchange so a later firmware can
  speak version 2 without breaking old clients.
- **Answer every request,** including errors (`ERR ...`), so a client can
  never wait forever for a reply.

### Limits to plan around

- **One connection at a time.** The stream API has one session slot, the
  same one SSH uses: while your protocol runs, SSH sessions wait.
- **No security by itself.** Plain TCP has no login and no encryption;
  anyone on the network can connect. For anything that matters, use SSH
  (way 1 or 2), or put your protocol inside TLS: the TLS 1.3 server
  (`tlsd`, mutual authentication with certificates) offers the same shape
  of calls -- `tlsd_accept`, `tlsd_app_read`, `tlsd_app_write`,
  `tlsd_close` -- and `tlsd serve` is a working echo example
  (`test/qemu_tlsd_interop.py` shows a Python client).
- **UDP** is there too (`socket_udp_send` / `socket_udp_recv` in
  `kernel/net/core.vani`) for small datagrams such as sensor broadcasts.

## 4. Your own Bluetooth LE service

A phone app talks to the board through a GATT service: characteristics you
read, write or subscribe to. The WiFi-setup service
(`kernel/bt/host/bth_wifiprov.vani`) is a complete template: it registers a
128-bit service with `gdb_add_service128`, its characteristics with
`gdb_add_char128` (write-only on an encrypted link), reacts to writes in a
hook, and publishes a status characteristic with notifications. Generic
apps such as nRF Connect can talk to it before you write your own app.

## Protocols on wires

For protocols on the GPIO header (a sensor's one-wire line, LED strips, a
custom serial line), use the bit-bang engine: [GPIO and bit-banged
protocols](../intermediate/04_gpio.md).

Next: [FAQ](../faq.md).
