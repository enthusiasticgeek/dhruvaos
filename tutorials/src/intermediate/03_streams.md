# Large files: streams

An ordinary DharaFS file holds up to 20 KB and is written in one piece. A
**stream** holds more: the data is cut into 4 KB segment files, and a small
manifest names the segments. The manifest is written last, so it is the
commit point:

- a crash in the middle of writing leaves the **previous** version intact;
- the old segments are removed only after the new manifest is in place;
- memory use is one 4 KB buffer, whatever the size.

SCP uploads use streams. From the shell you can try them with a test
pattern:

```text
$ stream write /big.bin 100000 5
stream: wrote 100000 bytes (committed; close took 1 steps)
ok
$ stream read /big.bin 5
stream: 100000 of 100000 bytes, sum A637CD70, pattern ok
$ stream rm /big.bin
```

The `5` is the seed of the test pattern; `read` with the same seed checks
every byte.

## How large?

The format allows 16 MB, but the filesystem region is about 3.3 MB in
total, and **replacing** a stream needs room for both versions until the
new one commits. Plan on streams of up to about 1.5 MB. Media files of
tens of MB or more go in the bulk store.

## When the card fills up

A stream that does not fit fails, and its segments are removed again.
Each delete needs one block of its own (for the record that the file is
gone), and only 16 blocks are kept back for that, so on a full card the
first segments go at once and the rest after the next compaction. Until
then `stream` adds a line

```text
  cleanup pending (finished in the background once compaction makes room): /fill
```

and there is nothing more to do: the maintenance task finishes the cleanup
a few segments at a time. Afterwards (QEMU, a 6 MB stream written to the
3.4 MB file system and refused):

```text
$ stream
  streams: segments written 760, read 7, deleted 923, commits 2, deletes refused 1
``` An upload with `scp` that does not fit says so:

```text
$ scp -O big.bin root@board:/big.bin
scp: write failed: no space left on the board (DharaFS full? large files go under /bulk/)
```

`stream rm <path>` on a path with no manifest removes every leftover
segment of that path, whatever its number. That also clears what kernels
before 2026-12-25 could leave behind: they deleted an aborted stream from
segment 0 upward and stopped at the first refused delete, so the rest
(`name~A011`, `name~A012`, ...) stayed on the card where nothing found it.
On the real board one failed 2 MB upload left 372 of them and the file
system at 100%.

Next: [very large files: the bulk store](03b_bulk.md).
