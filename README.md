# scanfix

Batch OCR for scanned PDFs. Point it at a folder, get searchable PDFs back. Stop it any time and run it again.

`scanfix` is a small wrapper around [ocrmypdf](https://ocrmypdf.readthedocs.io/). It does the boring parts that ocrmypdf leaves to you: walking a folder, mirroring the tree, skipping broken files, writing a manifest after every file, and resuming after a crash.

## Quick start

```sh
brew install ocrmypdf tesseract          # macOS. Linux: apt install ocrmypdf tesseract-ocr
curl -fsSLO https://raw.githubusercontent.com/Quantico-code/scanfix/main/scanfix.py
chmod +x scanfix.py
./scanfix.py ~/scans --out ~/ocr --dry-run
./scanfix.py ~/scans --out ~/ocr --jobs 4
```

No Python packages to install. Python 3.9 or newer.

## What it does

- Takes files, folders (recursive) or globs. Only `.pdf` files are read.
- Mirrors the input tree under `--out`. Never writes into the input folder.
- Skips files under 1 KB by default, because they are usually broken downloads.
- Runs `ocrmypdf` once per file and prints one line per file.
- Writes `.scanfix-manifest.json` after **every** file, so a `kill -9` loses nothing.
- `--resume` skips files already done with the same size and modification time.
- `--jobs N` runs N files at the same time.
- `--sidecar` also writes the plain text next to each PDF.
- Exits 1 if any file failed, 2 on bad usage or a missing tool.

## Example

A dry run on a two-file test folder. The `ocrmypdf` path here was a stub, because the build machine had no ocrmypdf installed:

```
plan: 2 to OCR, 0 skipped
out:  /tmp/sfdemo/ocr
mode: skip-text   lang: eng   jobs: 1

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

## The three OCR modes

- `--skip-text` (default): OCR only pages that have no text. Leaves pages that already have text alone.
- `--redo-ocr`: replace an existing text layer and keep the page image. Use this when the old text layer is bad.
- `--force-ocr`: rasterise every page and OCR it again. Use this when the PDF is a photo of a page.

Pass exactly one. The default is safe for mixed folders.

## Resume

Start a big job, press Ctrl-C, run the same command again with `--resume`:

```sh
./scanfix.py ~/scans --out ~/ocr --resume
```

Files already done with the same size and mtime are skipped. A file that changed is done again. `--force` ignores the manifest completely.

## Built on

- [ocrmypdf](https://github.com/ocrmypdf/OCRmyPDF), MPL-2.0. Does the actual OCR work.
- [Tesseract](https://github.com/tesseract-ocr/tesseract), Apache-2.0. The OCR engine and the language data.

`scanfix` does not bundle either one. It also does not download language data. Install both first.

## How it works

1. `discover()` turns the inputs into `(source, relative path)` pairs and removes duplicates by real path.
2. `assign_destinations()` maps each pair into `--out`, adding `-2`, `-3` when two inputs share a name.
3. `plan()` drops small files and, with `--resume`, files the manifest marks as done.
4. `build_command()` returns the exact ocrmypdf argument list. It is a pure function, so the tests check it directly.
5. `run_one()` runs the command, records the result in the manifest, and prints one line.
6. The manifest is written to a temp file and then renamed, so a crash cannot leave half a JSON file.

## Limits

- It does not detect whether a PDF needs OCR. It trusts `--skip-text` and ocrmypdf.
- It does not repair broken PDFs. A file that ocrmypdf rejects is marked failed and the run continues.
- It does not merge the sidecar text into a database. That is your job.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

The tests use a fake `ocrmypdf` shell script, so they pass with no OCR tools installed and no network.

## Licence

The No-Selling Licence v1.0. Copyright (c) 2026 Quanti. Free to use, not
free to sell. See `LICENSE`.
Commercial use needs a written licence and the credit terms in section 4.

ocrmypdf is MPL-2.0 and Tesseract is Apache-2.0. This repo contains no code from either project. It calls them as separate programs.
