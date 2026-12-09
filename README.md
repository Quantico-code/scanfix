# scanfix

Batch OCR for scanned PDFs. Point it at a folder, get searchable PDFs back.
Stop it any time and run it again.

`scanfix` is a small wrapper around [ocrmypdf](https://ocrmypdf.readthedocs.io/).
It does the boring parts that ocrmypdf leaves to you: walking a folder,
mirroring the tree, skipping broken files, writing a manifest after every file,
and resuming after a crash.

## Contents

- [The problem](#the-problem)
- [Requirements](#requirements)
- [Install](#install)
- [Quick start](#quick-start)
- [The three OCR modes](#the-three-ocr-modes)
- [Examples](#examples)
- [Resume](#resume)
- [Options](#options)
- [How it works](#how-it-works)
- [Limits](#limits)
- [Troubleshooting](#troubleshooting)
- [Tests](#tests)
- [Project layout](#project-layout)
- [Licence](#licence)
- [Credits](#credits)

## The problem

A scanner writes an image into a PDF. The file looks right and cannot be
searched, copied, or read by a screen reader. `ocrmypdf` fixes one file well.
A folder of 800 files is a different job: the loop, the output tree, the
failures, and the restart after a crash.

This tool is that loop. It runs `ocrmypdf` once per file, keeps a manifest, and
lets you stop and continue.

## Requirements

- Python 3.9 or newer. No Python packages to install.
- [ocrmypdf](https://github.com/ocrmypdf/OCRmyPDF) on your PATH.
- [Tesseract](https://github.com/tesseract-ocr/tesseract) with the language data
  you need.

## Install

**1. Install the OCR tools, then the script:**

```sh
brew install ocrmypdf tesseract          # macOS
sudo apt install ocrmypdf tesseract-ocr  # Debian and Ubuntu

curl -fsSLO https://raw.githubusercontent.com/Quantico-code/scanfix/main/scanfix.py
chmod +x scanfix.py
```

**2. Clone the repo:**

```sh
git clone https://github.com/Quantico-code/scanfix
cd scanfix
python3 scanfix.py ~/scans --out ~/ocr --dry-run
```

**3. Install as a command:**

```sh
pipx install git+https://github.com/Quantico-code/scanfix
scanfix ~/scans --out ~/ocr
```

## Quick start

```sh
./scanfix.py ~/scans --out ~/ocr --dry-run
./scanfix.py ~/scans --out ~/ocr --jobs 4
```

`--dry-run` prints the plan and the exact `ocrmypdf` command for each file. It
writes nothing.

## The three OCR modes

- `--skip-text` (default): OCR only pages that have no text. Leaves pages that
  already have text alone.
- `--redo-ocr`: replace an existing text layer and keep the page image. Use
  this when the old text layer is bad.
- `--force-ocr`: rasterise every page and OCR it again. Use this when the PDF
  is a photo of a page.

Pass exactly one. The default is safe for mixed folders.

## Examples

**A folder, four files at a time:**

```sh
./scanfix.py ~/scans --out ~/ocr --jobs 4
```

**A glob:**

```sh
./scanfix.py "~/scans/2026/*.pdf" --out ~/ocr
```

**Two languages:**

```sh
./scanfix.py ~/scans --out ~/ocr --lang eng+deu
```

**A bad text layer:**

```sh
./scanfix.py ~/scans --out ~/ocr --redo-ocr
```

**Photos of pages:**

```sh
./scanfix.py ~/scans --out ~/ocr --force-ocr
```

**Also write the plain text:**

```sh
./scanfix.py ~/scans --out ~/ocr --sidecar
```

**Smaller files:**

```sh
./scanfix.py ~/scans --out ~/ocr --optimize 3
```

### Example

A dry run on a two-file test folder. The `ocrmypdf` path here was a stub,
because the build machine had no ocrmypdf installed:

```
plan: 2 to OCR, 0 skipped
out:  /tmp/sfdemo/ocr
mode: skip-text   lang: eng   jobs: 1
note: ocrmypdf not found. The dry run shows the plan only.
note: tesseract is not on PATH.

/tmp/sfdemo/scans/invoice-01.pdf -> /tmp/sfdemo/ocr/scans/invoice-01.pdf
  /tmp/sfdemo/bin/ocrmypdf --output-type pdf --optimize 1 --language eng --skip-text /tmp/sfdemo/scans/invoice-01.pdf /tmp/sfdemo/ocr/scans/invoice-01.pdf

/tmp/sfdemo/scans/2024/contract.pdf -> /tmp/sfdemo/ocr/scans/2024/contract.pdf
  /tmp/sfdemo/bin/ocrmypdf --output-type pdf --optimize 1 --language eng --skip-text /tmp/sfdemo/scans/2024/contract.pdf /tmp/sfdemo/ocr/scans/2024/contract.pdf
```

A real run prints one line per file:

```
[1/2] ok 3.4s  scans/invoice-01.pdf
[2/2] ok 5.1s  scans/2024/contract.pdf

done: 2  failed: 0  skipped: 0  in 8.6s
```

## Resume

Start a big job, press Ctrl-C, run the same command again with `--resume`:

```sh
./scanfix.py ~/scans --out ~/ocr --resume
```

Files already done with the same size and mtime are skipped. A file that
changed is done again. `--force` ignores the manifest completely.

The manifest is `.scanfix-manifest.json` in the output folder. It is written
after every file, so a `kill -9` loses nothing.

## Options

| Flag | Default | Meaning |
|---|---|---|
| `INPUT ...` | required | PDF files, folders (recursive) or globs |
| `--out DIR` | required | output folder; the input tree is mirrored inside it |
| `--lang LANG` | `eng` | Tesseract language code, e.g. `eng+deu` |
| `--jobs N` | `1` | files to OCR at the same time |
| `--dry-run` | off | print the plan and the exact commands |
| `--resume` | off | skip files already done with the same size and mtime |
| `--force` | off | ignore the manifest and OCR everything again |
| `--sidecar` | off | also write the plain text next to each PDF |
| `--min-bytes N` | `1024` | skip PDFs smaller than this |
| `--manifest PATH` | `OUT/.scanfix-manifest.json` | manifest path |
| `--ocrmypdf PATH` | found on PATH | path to the ocrmypdf program |
| `--optimize N` | `1` | ocrmypdf `--optimize` level |
| `--quiet` | off | only errors and the summary |
| `--skip-text` | on | OCR only pages with no text |
| `--redo-ocr` | off | replace an existing text layer |
| `--force-ocr` | off | rasterise every page and OCR it again |

Exit codes: `0` success, `1` at least one file failed, `2` bad usage or a
missing tool.

## How it works

1. `discover()` turns the inputs into `(source, relative path)` pairs and
   removes duplicates by real path.
2. `assign_destinations()` maps each pair into `--out`, adding `-2`, `-3` when
   two inputs share a name.
3. `plan()` drops small files and, with `--resume`, files the manifest marks as
   done.
4. `build_command()` returns the exact ocrmypdf argument list. It is a pure
   function, so the tests check it directly.
5. `run_one()` runs the command, records the result in the manifest, and prints
   one line.
6. The manifest is written to a temp file and then renamed, so a crash cannot
   leave half a JSON file.

The tool never writes into the input folder. The output tree mirrors the input
tree.

## Limits

- It does not detect whether a PDF needs OCR. It trusts `--skip-text` and
  ocrmypdf.
- It does not repair broken PDFs. A file that ocrmypdf rejects is marked failed
  and the run continues.
- It does not merge the sidecar text into a database. That is your job.
- OCR quality depends on the scan. A 150 dpi photo of a page gives poor text.
- It does not download language data. Install the Tesseract language pack
  first.

## Troubleshooting

**`ocrmypdf not found`** — install it, or pass `--ocrmypdf /path/to/ocrmypdf`.
The tool exits with code 2.

**`tesseract: language not found`** — install the language pack, for example
`brew install tesseract-lang` or `sudo apt install tesseract-ocr-deu`.

**A file is skipped.** It is under `--min-bytes` (usually a broken download), or
the manifest marks it done. Use `--force` to run it again.

**The output is the same as the input.** The page already had a text layer and
the mode was `--skip-text`. Use `--redo-ocr` or `--force-ocr`.

**The run is slow.** OCR is CPU work. `--jobs 4` uses four cores. `--optimize 0`
is faster and writes bigger files.

**A file fails and the run continues.** That is by design. The summary counts
it, and the exit code is 1.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

27 tests. They use a fake `ocrmypdf` shell script, so they pass with no OCR
tools installed and no network.

## Project layout

```
scanfix/
  scanfix.py              the whole tool
  tests/test_scanfix.py
  README.md
  LICENSE
  pyproject.toml
```

## Licence

The No-Selling Licence v1.0. Copyright (c) 2026 Quanti. Founded by Lucas Owen.
Free to use, not free to sell. See `LICENSE`.
Commercial use needs a written licence and the credit terms in section 4.

## Credits

- [ocrmypdf](https://github.com/ocrmypdf/OCRmyPDF), MPL-2.0. Does the actual
  OCR work.
- [Tesseract](https://github.com/tesseract-ocr/tesseract), Apache-2.0. The OCR
  engine and the language data.

`scanfix` does not bundle either one. It also does not download language data.
Install both first. This repo contains no code from either project. It calls
them as separate programs.
