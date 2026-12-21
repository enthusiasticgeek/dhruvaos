# Files: write, read, rename, delete

DhruvaOS stores files in **DharaFS**, a log-structured filesystem on the SD
card. Every write is a new checksummed record, so pulling the power never
leaves a half-written file: after a reboot you get either the old version
or the new one.

## Paths

Paths look like Unix paths (`/notes/todo.txt`), up to 32 bytes. There are
no directory objects to create: `ls /notes` lists every path that starts
with `/notes`.

## Write, read, list

```text
$ write /notes/hello.txt Hello from DhruvaOS
ok
$ cat /notes/hello.txt
Hello from DhruvaOS
$ ls /notes
  hello.txt
```

`write` creates the file or replaces it completely.

## Rename and delete

```text
$ mv /notes/hello.txt /notes/greeting.txt
ok
$ ls /notes
  greeting.txt
$ rm /notes/greeting.txt
ok
```

`mv` is atomic: a power cut during it leaves either the old name or the
new one, never both or neither.

## Logs

`log` appends a line to a numbered log file under `/logs`; a new file
starts when one reaches about 3.5 KB:

```text
$ log demo first line
ok
$ log demo second line
ok
$ ls /logs
  kernlog-0001.log
  kernlog.hdr
  security-0001.log
  security.hdr
  profile-0001.log
  profile.hdr
  demo-0001.log
  demo.hdr
```

The kernel keeps its own logs the same way (`kernlog`, `security`).

## Integrity-checked files

`writev` also stores a SHA-256 of the content; `catv` checks it and prints
`INTEGRITY FAILURE` if the data changed behind your back:

```text
$ writev /config/motd Welcome
ok
$ catv /config/motd
Welcome
```

## How much space is there?

```text
$ fsstat
DharaFS: 31 of 7599 blocks used (0%), dead 17, free 7552 (+16 for deletes), 448 bytes per block
```

Each 512-byte block holds 448 bytes of data. *Dead* blocks hold old
versions; garbage collection reclaims them in the background.

## Limits you should know

- One file: **20 KB**. Bigger data goes in a *stream*
  ([Large files](../intermediate/03_streams.md)).
- The whole filesystem: about **3.3 MB** of data, whatever the card size.
  It is meant for configuration, logs, keys and small data. Media and
  other large files go in the
  [bulk store](../intermediate/03b_bulk.md).

Next: [users and permissions](04_users_permissions.md).
