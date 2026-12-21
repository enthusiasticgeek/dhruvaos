# SSH and SCP

The board runs an SSH server. Logins use **Ed25519 public keys** only, and
the key exchange is the post-quantum hybrid `mlkem768x25519-sha256`
(OpenSSH 9.9 or newer on the PC).

## Authorise your key

On the PC, print your public key:

```sh
pc$ cat ~/.ssh/id_ed25519.pub
ssh-ed25519 AAAAC3Nza... you@pc
```

On the board, add it for root (uid 0):

```text
$ sshkey add 0 ssh-ed25519 AAAAC3Nza...
$ sshd start
```

With a key stored, sshd starts by itself at every boot
(`CONFIG_SSHD_AUTOSTART`). `sshd fingerprint` prints the host key
fingerprint to compare with what your PC shows on first connect.

## Log in

```sh
pc$ ssh root@192.168.1.239
```

You get the same shell as on the serial console. `who` lists the session
as `ssh0`. One SSH session runs at a time.

## Copy files with SCP

The board speaks the classic SCP protocol, so use `scp -O`:

```sh
pc$ scp -O sensor.csv root@192.168.1.239:/data/sensor.csv     # upload
pc$ scp -O root@192.168.1.239:/data/sensor.csv copy.csv       # download
```

Uploads are stored in DharaFS as **streams**: up to 16 MB, written 4 KB at
a time, and replaced atomically when the last byte is in. Downloads read a
stream, or an ordinary file of up to 20 KB. Paths for uploads are limited
to 26 characters. A path under `/bulk/` goes to the
[bulk store](03b_bulk.md) instead, for files of any size up to the size of
its partition. Directories (`-r`) are not
supported, nor the SFTP protocol (`scp` without `-O`).

File permissions apply exactly as for the logged-in user.

Next: [large files](03_streams.md).
