# Users and permissions

DhruvaOS has Unix-style users and file permissions, plus **capabilities**
that decide which system commands a user may run. Root (uid 0) has all of
them.

## Add a user

```text
$ useradd alice 1000
ok
$ users
users: root=0 alice=1000
$ passwd 1000 correct-horse-9
ok
```

(Without a provisioned device key these print
`ok (RAM only -- not persisted: no device key)` — see
[The real board](02_real_board.md).)

## Become that user

```text
$ su alice
ok (`exit` returns to the previous user)
$ id
uid=1000 gid=1000 caps=0x00000000 task=5
$ write /notes/alice.txt mine
ok
$ exit
ok, uid 0
```

Alice has no capabilities (`caps=0x00000000`): she can work with her own
files but cannot reboot, change the network or update the kernel.

`userdel alice` removes the name again; `logout` ends a console session
(when console login is on, the next user must log in).

## File permissions

Files carry an owner, a group and a mode. `chmod` takes the mode in
**decimal**: 384 is 0600 (`rw-------`), 420 is 0644 (`rw-r--r--`).

```text
$ chmod /notes/greeting.txt 384
ok
```

## Attributes: immutable and append-only

```text
$ attr /notes/greeting.txt immutable on
ok
$ rm /notes/greeting.txt
error: blocked (immutable or append-only)
$ attr /notes/greeting.txt immutable off
ok
$ rm /notes/greeting.txt
ok
```

`append` allows adding to a file but not rewriting it — useful for logs.
Owners may set these attributes; only root clears them.

## Capabilities

| Capability | Lets a user |
|---|---|
| `CAP_SYS` | reboot, shut down, change scheduler and cache settings |
| `CAP_UPDATE` | install kernels and stage0 |
| `CAP_KEYS` | manage users, keys and the critical config |
| `CAP_NET_ADMIN` | configure WiFi, Bluetooth, the firewall and services |
| `CAP_FS_ADMIN` | `chown`, filesystem repair |
| `CAP_AUDIT` | read the security log, crash log, black box |
| `CAP_GPIO` | drive GPIO pins |
| `CAP_MIC` | listen through the microphone: level meter, recording, streaming (`1000 128`) |

Grant capabilities to a non-root user in `/config/capabilities`
(`<uid> <mask>` per line, e.g. `1000 64` for `CAP_GPIO`). The file is
trusted only if root owns it and nobody else can write it; it is read at
boot.

Next: [WiFi, network and time](05_wifi_network_time.md).
