# CoppyCat

A GTK4 desktop app for Arch/Linux that copies files off external drives safely,
verifies every byte arrived, sorts the results into a sane folder tree, and
drives the standard recovery tools when a drive is failing.

## Why

Pulling data off a dying USB drive currently means remembering the right
`ddrescue` invocation, then `photorec`, then hand-sorting ten thousand
`f0123456.jpg` files. CoppyCat wraps that workflow without hiding it.

## The four stages

| Stage | What it does |
| --- | --- |
| **Copy** | Streaming copy with resume, so an interrupted transfer picks up where it stopped. |
| **Verify** | BLAKE2b hash of source and destination; a copy is not "done" until they match. |
| **Organize** | Plans a `YYYY/YYYY-MM/` tree from EXIF capture date or mtime, groups by media type, flags duplicates. Always previewed before anything moves. |
| **Recover** | Wraps `ddrescue` (image a failing disk) and `photorec` (carve files from the image). Reports which tools are missing instead of failing halfway. |

## Requirements

Core engine: Python 3.11+, standard library only.

GUI: `gtk4`, `python-gobject`.

Recovery stage (optional, detected at runtime):

```sh
sudo pacman -S ddrescue testdisk
```

## Running

```sh
python -m coppycat          # GUI
python -m coppycat --help   # CLI
```

## Design rules

- **Never destructive by default.** Organize moves files only after you approve
  a previewed plan; the recovery stage reads from the source device and writes
  everywhere else.
- **Verification is not optional.** An unverified copy off a suspect drive is
  not a backup.
- **Degrade, don't crash.** Missing `ddrescue`, unreadable sectors and permission
  errors are reported as results, not exceptions.

## Status

Early. All four stages exist end-to-end; each is being deepened in turn.

## License

MIT
