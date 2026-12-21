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

Next: [very large files: the bulk store](03b_bulk.md).
