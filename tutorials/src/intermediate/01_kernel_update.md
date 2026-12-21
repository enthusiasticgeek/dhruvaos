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
