# Updating the kernel (A/B slots)

DhruvaOS keeps **two kernel slots**, A and B, on the card. The running
kernel lives in one; an update is always written to the other, checked,
and only then made active. If the new kernel fails to boot three times,
stage0 goes back to the previous slot by itself. An update can therefore
never leave you without a working kernel, and the board can always be
updated again over UART or the network.

```text
$ kernelslot status
```

shows the active slot, each slot's version and whether its signature is
valid.

## One-time setup: signing keys

The board only accepts kernels signed with your key.

```sh
pc$ python3 test/kernel_sign.py keygen        # prints a `kernelsig setkey <hex>` line
```

Type the printed line into the board's shell. Optionally add a
post-quantum second signature (`kernel_sign.py slh-keygen`, then
`kernelsig setslh <hex>`).

For network updates the board also needs its TLS identity (the board's
private key never leaves it):

```sh
$ tlsd keygen                                   # on the board: prints its public key
pc$ python3 test/tls_pki.py init                # once: your CA and client key
pc$ python3 test/tls_pki.py board <board-pubkey-hex>   # prints the certbegin/certchunk/certend lines
pc$ python3 test/tls_pki.py client-pubkey       # hex for `tlsd client <hex>` on the board
```

## Update over the network (WiFi)

On the board:

```text
$ kernelupload net
```

On the PC:

```sh
pc$ python3 test/kernel_upload_net.py 192.168.1.239 build/dhruva_real_hw.img --activate
```

The connection is TLS 1.3 with a hybrid post-quantum key exchange
(X25519 + ML-KEM-768) and mutual authentication. If the WiFi drops halfway
the upload resumes where it stopped. When the board answers
`OK slot=b activated`:

```text
$ reboot
```

`test/realhw_deploy_net.py <image>` does all of this in one go.

## Update with no serial console (a board in the field)

All you need is the network: start the upload from an SSH session.

```sh
pc$ ssh root@192.168.1.239 kernelupload net reboot
sshd: kernelupload net: this session ends now; the board waits up to 5 min for the uploader, then reboots into the new kernel once it is verified ...
pc$ python3 test/kernel_upload_net.py 192.168.1.239 build/dhruva_real_hw.img --activate
```

The upload needs the network the session runs on, so the session ends and
the board waits for the uploader. Only root (with `CAP_UPDATE`) may do this.
With `reboot` the board restarts into the new kernel as soon as its signature
and checksum are verified and the slot is activated; without it, log in again
and type `reboot` yourself.

`test/realhw_deploy_ssh.py <image>` does all of this and then waits for the
new kernel to confirm.

What keeps the board reachable:

- **A failed upload changes nothing.** The new kernel goes into the inactive
  slot; the running one is not touched until everything checks out.
- **The upload's time window grows with its progress.** It opens at 2 minutes
  and every KiB received adds 2 seconds (a 512 B/s floor, up to 5 minutes
  banked; 2 hours per upload at most). A slow but steady upload over a weak
  link carries on; one that trickles is stopped -- and stays resumable.
  `kernelupload netwindow <start_s> <floor_B_per_s>` changes this for a
  known-slow link (until the next boot).
- **The new kernel boots on trial.** It must reach the network -- a DHCP
  lease and an answer from the router -- within the trial window (10 minutes;
  `kernelslot trialwindow <seconds>` shortens it, 100 to 600, kept across reboots). If it
  does not, the board makes the previous slot active again and reboots into
  it by itself. A kernel that crashes is caught by stage0 (three failed boots
  and it falls back). `kernelslot status` shows the trial:

```text
$ kernelslot status
active_slot=B preferred_slot=B
...
boot: trial, network reached -- confirms at 90 s
```

Ordinary boots (not the first one of a new kernel) keep the plain 90-second
rule, so a network outage never flips the board between kernels.

The trial is written to the network log (`netlog`): when it started, when
the network was reached -- and whether that was the internet or only the
local network (a board on a local network without internet passes its
trial) -- and the outcome.

## Let the board pull the update

For many boards, put the update on an HTTPS server once and let each board
fetch it: a signed SUIT manifest says which image, for which board, and
that it is newer. See [Pulling kernel updates over HTTPS](15_update_pull.md).

## Update over the serial line

When the network is not available:

```sh
pc$ python3 test/kernel_upload.py /dev/ttyUSB0 build/dhruva_real_hw.img
```

then `kernelslot activate <a|b>` and `reboot` on the board. The serial line
runs at 115200 baud, so a 2.7 MB kernel takes several minutes, but it needs
nothing but the cable.

## Downgrades

Each kernel carries a security version. Once a kernel has booted
successfully for 90 seconds, the board refuses older security versions —
so an attacker cannot install an old kernel with a known hole. To go back
on purpose: `kernelslot allowdowngrade`, then upload.

Next: [SSH and SCP](02_ssh_scp.md).
