# Task: TR-DOS disk images (`.trd`) as folders in TCLinux

Read `PLUGIN.md` first — it is the contract. This document describes the **format** and the
**task**. Everything you need is here and in `PLUGIN.md` + the reference plugin `plugins/archives/`.

## 0. Goal and rules

Make `.trd` files (floppy disk images of the ZX Spectrum with the Beta Disk / TR-DOS interface)
open in TCLinux like folders: Enter on `game.trd` shows the files of the disk, F3 views a file,
F5 copies files out to the other panel.

Rules of the task:

1. Write a plugin, **do not change the program**. Allowed files:
   - `plugins/trdos/plugin.json`
   - `plugins/trdos/__init__.py` — only `register(api)`
   - `plugins/trdos/trdos.py` — the format reader, **no Qt imports**
   - `tests/test_trdos.py`
   Do not edit `arcfs.py`, `plugin_api.py`, `plugins.py`, `tclinux.py` or any other existing file.
   If something looks impossible with the API, stop and write the reason into
   `plugins/trdos/NOTES.md` instead of editing the core.
2. Use `api.archive([".trd"], TrdReader, "TR-DOS")` (API 2). Look at `plugins/archives/readers.py`:
   `TarReader` / `ZipReader` are the pattern to follow.
3. Read-only. The image is never modified.
4. Safety (names, links, sizes, permissions) is done by the program — do not re-implement it, but
   do follow section 5 for names.
5. Tests must pass: `python3 tests/test_trdos.py` prints `trdos ok`. Also run all other tests:
   `for t in tests/test_*.py; do python3 $t || echo FAIL $t; done`.

## 1. What a .trd file is

A `.trd` file is a raw, headerless dump of a TR-DOS floppy disk: a sequence of 256-byte sectors.
There is **no magic number** at offset 0.

- Sector size: **256 bytes**.
- 16 sectors per **logical track** → 4096 bytes per logical track.
- Logical track number = `physical_track * 2 + side` for double-sided disks
  (= physical track for single-sided). You never need physical geometry: just use
  **linear offsets**:

```
offset(track, sector) = track * 4096 + sector * 256      # track = logical track, sector = 0..15
```

- A full 80-track double-sided image is 80 × 2 × 16 × 256 = **655 360 bytes**. Images are often
  **shorter**: trailing tracks that hold no data may be cut off. Never assume the full size.
- All numbers are **little-endian**.

## 2. Track 0 layout

| Sectors of track 0 | Offset in file | Content |
|---|---|---|
| 0–7 | `0x000`–`0x7FF` | **catalog**: up to 128 entries × 16 bytes |
| 8 | `0x800`–`0x8FF` | **disk info sector** |
| 9–15 | `0x900`–`0xFFF` | unused by the file system |

File data starts at track 1 sector 0 (offset `0x1000`) on a normally formatted disk.

## 3. Catalog entry (16 bytes)

Entry *i* is at offset `i * 16`, `i = 0..127`.

| Offset | Size | Field |
|---|---|---|
| 0 | 8 | file name, padded with spaces (0x20) |
| 8 | 1 | file type, one character (see below) |
| 9 | 2 | parameter 1 (u16 LE) — meaning depends on the type |
| 11 | 2 | parameter 2 (u16 LE) — meaning depends on the type |
| 13 | 1 | length of the file **in sectors** |
| 14 | 1 | first sector of the data (0–15) |
| 15 | 1 | first logical track of the data |

Special values of byte 0 (first byte of the name):

- `0x00` — **end of catalog**: stop reading entries here (the entries after it are garbage).
- `0x01` — **deleted file**: skip it, do not show it.

The file data is **contiguous**: it starts at `offset(track, sector)` from bytes 15 and 14 and
occupies `length_in_sectors * 256` bytes (the last sector is usually only partly used).

### File types (byte 8) and the exact length in bytes

| Type | Meaning | Parameter 1 (bytes 9–10) | Parameter 2 (bytes 11–12) | **Exact data length** |
|---|---|---|---|---|
| `B` (0x42) | BASIC program | length of program **+ variables** | length of program only | **parameter 1** |
| `C` (0x43) | code / bytes | load (start) address | length in bytes | **parameter 2** |
| `D` (0x44) | data array | (reserved) | length in bytes | **parameter 2** |
| `#` (0x23) | sequential / print file | byte 9: extent number, byte 10: reserved | length in bytes | **parameter 2** |
| anything else | unknown | (unknown) | length in bytes | **parameter 2** |

BASIC files: right after the `parameter 1` bytes of the program TR-DOS may store an autostart
marker `0x80 0xAA` followed by the autostart line number (u16 LE). These 4 bytes are **not** part
of the program: expose exactly `parameter 1` bytes. (Optional: mention the autostart line in the
disk label/notes — not required.)

Sanity rule for every file: the exact length must not exceed `length_in_sectors * 256`. If it
does (corrupted catalog), use `length_in_sectors * 256` instead.

## 4. Disk info sector (track 0, sector 8 = file offset 0x800)

Offsets are relative to 0x800.

| Offset | Size | Field |
|---|---|---|
| `0x00` | 1 | always `0x00` |
| `0xE1` | 1 | first free sector |
| `0xE2` | 1 | first free logical track |
| `0xE3` | 1 | disk type: `0x16` 80 tracks DS, `0x17` 40 tracks DS, `0x18` 80 tracks SS, `0x19` 40 tracks SS |
| `0xE4` | 1 | number of files (implementations disagree whether deleted ones are counted — **do not rely on it**, scan the catalog) |
| `0xE5` | 2 | number of free sectors (u16 LE) |
| `0xE7` | 1 | TR-DOS id: always **`0x10`** |
| `0xEA` | 9 | password / filler (usually spaces) |
| `0xF4` | 1 | number of deleted files |
| `0xF5` | 8 | disk label, space-padded |

**Detection** (there is no magic number, so validate instead):

- file size is ≥ `0x900` (catalog + info sector) and ≤ 2 MiB;
- byte at `0x8E7` is `0x10`.

If the checks fail, raise `ValueError("это не образ диска TR-DOS (.trd)")` from the reader's
constructor — the program shows it to the user. Do **not** reject a file because the disk type
byte is unusual or the size is not a multiple of 4096.

## 5. How the disk must look in the panel

The root of the archive lists the files of the disk — no subfolders.

**Name** of each entry = `<name>.<type>`, built like this:

1. Take bytes 0–7, strip trailing spaces.
2. Decode the ZX Spectrum character set: bytes `0x20`–`0x7E` are ASCII except `0x60` → `£`;
   `0x7F` → `©`; any other byte (`< 0x20` or `≥ 0x80`) → `_`.
3. Replace `/` and `\` with `_` (a name must not create folders).
4. Empty result → `_`.
5. Type character: byte 8 decoded the same way (not printable → `_`).
   Result: `"boot.B"`, `"game.C"`, `"data.D"`.
6. **Duplicates are normal on TR-DOS** (the same name and type may appear twice). Keep the first
   as is, name the next ones `name~2.B`, `name~3.B`, … in catalog order. Never drop a file.

**Size** — the exact data length from the table in section 3.
**mtime** — TR-DOS stores no dates: use the modification time of the `.trd` file itself.
**mode** — `0o644`.
**kind** — `"file"` for every non-deleted entry. If the first sector is `> 15`, or the data does
not lie entirely inside the image file (truncated image), yield it as `kind="other"` — the program
hides it and reports how many were hidden.

## 6. Reader requirements (from PLUGIN.md, repeated because they matter)

- `TrdReader(path)`: validate (section 4), keep the path. Do not keep the file open.
- `entries()`: open the file, read the catalog once, `yield ArchiveEntry(...)` for each entry,
  with `key=(offset_of_data, exact_length)`.
- `open(entry)`: **open the file again on every call** (`open(path, "rb")`), `seek()` to the data
  offset, return that file object. The program stops reading at `size` by itself. Two threads may
  call `open()` at the same time.
- `close()`: nothing to release — may be empty.
- No Qt imports in `trdos.py`.

## 7. Tests (`tests/test_trdos.py`)

There are no `.trd` files in the repository — **build images in the test** with a small helper:

```python
def make_trd(files, size_tracks=4, label=b"TESTDISK"):
    """files: list of (name8: bytes, type: bytes(1), p1, p2, data: bytes) -> bytes of an image"""
```

It must write the catalog entries, the info sector (`0x10` at `0x8E7`, type `0x16`, label), and
the data contiguously from track 1 sector 0, computing sector/track for each file.

Test at least:

1. A `C` file (`p2` = length) and a `B` file (`p1` = length, followed by `80 AA 0A 00` autostart):
   names `game.C`, `boot.B`; sizes exact; content read back equals the original bytes; the 4
   autostart bytes are **not** in `boot.B`.
2. A deleted entry (byte 0 = `0x01`) is not listed; entries after a `0x00` terminator are not
   listed even if they look valid.
3. Two entries with the same name and type → `x.C` and `x~2.C`, both readable.
4. Name with `/`, a `0x60` byte and a byte `0x90` → `/`→`_`, `£`, `_`.
5. A file whose data runs past the end of a truncated image → `kind="other"`.
6. Not a TRD (random bytes, or `0x8E7 != 0x10`) → `ValueError` from the constructor.
7. Through the program's core: wrap the reader in `arcfs.ArchiveFS(reader, vfs.LOCAL, path, "TR-DOS")`,
   call `.build_index()`, check `listdir("/")` and `open_read("/game.C").read()`.
8. Two threads reading two different files at the same time get correct data.

End the test with `print("trdos ok")`.

## 8. Done when

- [ ] `plugins/trdos/` has `plugin.json` (`"api": 2`), `__init__.py`, `trdos.py`; nothing else changed
- [ ] `python3 tests/test_trdos.py` → `trdos ok`; all other tests still pass
- [ ] In TCLinux: Enter on a `.trd` file shows `name.T` entries; F3 shows a file; F5 copies it out;
      `[..]` returns to the folder with the cursor on the image
- [ ] User-visible texts (errors) are in Russian

## 9. Optional, only after everything above: `.scl`

SCL is a compact TR-DOS container (same files, no empty space). Layout:

| Offset | Size | Content |
|---|---|---|
| 0 | 8 | signature `SINCLAIR` (ASCII) |
| 8 | 1 | number of files N |
| 9 | N × 14 | headers: the first 14 bytes of a catalog entry (name 8, type 1, p1 2, p2 2, length in sectors 1) — **no** sector/track |
| 9 + N×14 | … | data of the files one after another, each `length_in_sectors * 256` bytes, in header order |
| end − 4 | 4 | checksum (u32 LE): sum of all previous bytes of the file |

Same naming and length rules as TRD. Register with `api.archive([".scl"], SclReader, "SCL")` in the
same plugin. Validate the signature and that the file is long enough for all data; a wrong checksum
is not fatal (many SCL files in the wild have it wrong) — still open the file.
