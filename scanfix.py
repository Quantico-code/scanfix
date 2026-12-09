#!/usr/bin/env python3
"""scanfix - batch OCR for scanned PDFs.

A thin, careful wrapper around ocrmypdf. It walks a folder, builds one command
per file, writes a manifest after every file, and can resume after a stop.

Standard library only. ocrmypdf and Tesseract must be installed separately.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import glob as globmod
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

VERSION = "0.1.0"
MANIFEST_NAME = ".scanfix-manifest.json"
OCR_MODES = ("skip-text", "redo-ocr", "force-ocr")

_print_lock = threading.Lock()


def say(text: str) -> None:
    with _print_lock:
        print(text, flush=True)


def warn(text: str) -> None:
    with _print_lock:
        print(text, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# Command building
# --------------------------------------------------------------------------

def build_command(
    ocrmypdf: str,
    src: str,
    dst: str,
    lang: str = "eng",
    mode: str = "skip-text",
    sidecar: Optional[str] = None,
    optimize: int = 1,
) -> List[str]:
    """Return the ocrmypdf argument list for one file.

    Exactly one OCR mode flag is added. The input and output paths are always
    the last two arguments, which is what ocrmypdf expects.
    """
    if mode not in OCR_MODES:
        raise ValueError("unknown OCR mode: %s" % mode)
    cmd = [
        ocrmypdf,
        "--output-type", "pdf",
        "--optimize", str(optimize),
        "--language", lang,
    ]
    cmd.append("--" + mode)
    if sidecar:
        cmd.extend(["--sidecar", sidecar])
    cmd.extend([src, dst])
    return cmd


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

def _safe_rel(rel: str) -> str:
    """Keep a relative path inside the output folder."""
    rel = rel.replace("\\", "/")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return os.path.basename(rel)
    return os.path.join(*parts)


def discover(inputs: List[str]) -> List[Tuple[str, str]]:
    """Return (source path, relative output path) pairs.

    A folder input keeps its own name in the relative path, so
    `docs/a/b.pdf` becomes `out/docs/a/b.pdf`. A single file keeps only its
    file name. Globs are expanded. Duplicates are removed by real path.
    """
    found: List[Tuple[str, str]] = []
    for raw in inputs:
        path = os.path.expanduser(raw)
        if os.path.isdir(path):
            base = os.path.dirname(os.path.abspath(path))
            for root, dirs, files in os.walk(path):
                dirs.sort()
                for name in sorted(files):
                    if not name.lower().endswith(".pdf"):
                        continue
                    full = os.path.join(root, name)
                    rel = os.path.relpath(os.path.abspath(full), base)
                    found.append((full, _safe_rel(rel)))
        elif os.path.isfile(path):
            if path.lower().endswith(".pdf"):
                found.append((path, _safe_rel(os.path.basename(path))))
        else:
            for match in sorted(globmod.glob(path, recursive=True)):
                if os.path.isfile(match) and match.lower().endswith(".pdf"):
                    found.append((match, _safe_rel(os.path.basename(match))))

    seen = set()
    unique: List[Tuple[str, str]] = []
    for src, rel in found:
        key = os.path.realpath(src)
        if key in seen:
            continue
        seen.add(key)
        unique.append((src, rel))
    return unique


def assign_destinations(jobs: List["Job"], out_dir: str) -> None:
    """Set job.dst, adding -2, -3 when two inputs map to the same name."""
    used: Dict[str, int] = {}
    for job in jobs:
        dst = os.path.join(out_dir, job.rel)
        if dst in used:
            root, ext = os.path.splitext(dst)
            n = used[dst] + 1
            candidate = "%s-%d%s" % (root, n, ext)
            while candidate in used:
                n += 1
                candidate = "%s-%d%s" % (root, n, ext)
            used[dst] = n
            used[candidate] = 1
            dst = candidate
        else:
            used[dst] = 1
        job.dst = dst


# --------------------------------------------------------------------------
# Manifest
# --------------------------------------------------------------------------

class Manifest:
    """A JSON file written after every finished file, safe for threads."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.data: Dict[str, Any] = {"version": 1, "ocrmypdf": None, "entries": {}}
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict) and isinstance(loaded.get("entries"), dict):
                    self.data = loaded
                    self.data.setdefault("version", 1)
                    self.data.setdefault("ocrmypdf", None)
            except (OSError, ValueError):
                # A broken manifest must not stop the run. Start a new one.
                pass

    def get(self, src: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            entry = self.data["entries"].get(os.path.realpath(src))
            return dict(entry) if isinstance(entry, dict) else None

    def put(self, src: str, entry: Dict[str, Any]) -> None:
        with self.lock:
            self.data["entries"][os.path.realpath(src)] = entry
            self._save_locked()

    def set_version(self, version: Optional[str]) -> None:
        with self.lock:
            self.data["ocrmypdf"] = version
            self._save_locked()

    def _save_locked(self) -> None:
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=1, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, self.path)


def is_done(entry: Optional[Dict[str, Any]], size: int, mtime: float) -> bool:
    """True when a previous run finished this exact file."""
    if not entry:
        return False
    if entry.get("status") != "done":
        return False
    if entry.get("size") != size:
        return False
    try:
        return abs(float(entry.get("mtime", -1)) - mtime) < 1e-6
    except (TypeError, ValueError):
        return False


# --------------------------------------------------------------------------
# Jobs
# --------------------------------------------------------------------------

@dataclass
class Job:
    src: str
    rel: str
    size: int
    mtime: float
    dst: str = ""
    status: str = "pending"
    code: int = 0
    seconds: float = 0.0
    error: str = ""
    note: str = ""


@dataclass
class Options:
    out_dir: str
    lang: str = "eng"
    mode: str = "skip-text"
    jobs: int = 1
    dry_run: bool = False
    resume: bool = False
    force: bool = False
    sidecar: bool = False
    min_bytes: int = 1024
    manifest: str = ""
    ocrmypdf: str = "ocrmypdf"
    quiet: bool = False
    optimize: int = 1


def plan(inputs: List[str], opts: Options) -> Tuple[List[Job], List[Job], List[Job]]:
    """Split the inputs into to-do, skipped-small and skipped-done jobs."""
    pairs = discover(inputs)
    jobs: List[Job] = []
    small: List[Job] = []
    for src, rel in pairs:
        try:
            st = os.stat(src)
        except OSError as exc:
            job = Job(src=src, rel=rel, size=0, mtime=0.0, status="failed",
                      code=1, error=str(exc))
            small.append(job)
            continue
        job = Job(src=src, rel=rel, size=st.st_size, mtime=st.st_mtime)
        if st.st_size < opts.min_bytes:
            job.status = "skipped"
            job.note = "smaller than %d bytes" % opts.min_bytes
            small.append(job)
        else:
            jobs.append(job)

    assign_destinations(jobs, opts.out_dir)

    if opts.manifest:
        manifest = Manifest(opts.manifest)
        todo: List[Job] = []
        done: List[Job] = []
        for job in jobs:
            entry = manifest.get(job.src)
            if opts.resume and not opts.force and is_done(entry, job.size, job.mtime):
                job.status = "skipped"
                job.note = "already done"
                done.append(job)
            else:
                todo.append(job)
        return todo, small, done
    return jobs, small, []


# --------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------

def _tail(text: str, lines: int = 3) -> str:
    rows = [r for r in (text or "").strip().splitlines() if r.strip()]
    return "\n".join(rows[-lines:])


def run_one(job: Job, opts: Options, manifest: Optional[Manifest],
            index: int, total: int) -> Job:
    cmd = build_command(
        opts.ocrmypdf, job.src, job.dst,
        lang=opts.lang, mode=opts.mode,
        sidecar=(os.path.splitext(job.dst)[0] + ".txt") if opts.sidecar else None,
        optimize=opts.optimize,
    )
    os.makedirs(os.path.dirname(job.dst) or ".", exist_ok=True)
    start = time.time()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
        job.code = proc.returncode
        job.error = _tail(proc.stderr)
    except OSError as exc:
        job.code = 1
        job.error = str(exc)
    job.seconds = time.time() - start

    if job.code == 0 and os.path.exists(job.dst):
        job.status = "done"
    else:
        job.status = "failed"
        if job.code == 0:
            job.code = 1
            job.error = "ocrmypdf returned 0 but wrote no output"

    if manifest is not None:
        manifest.put(job.src, {
            "source": job.src,
            "size": job.size,
            "mtime": job.mtime,
            "output": job.dst,
            "status": job.status,
            "code": job.code,
            "seconds": round(job.seconds, 2),
            "error": job.error,
        })

    if not opts.quiet:
        if job.status == "done":
            say("[%d/%d] ok %.1fs  %s" % (index, total, job.seconds, job.rel))
        else:
            say("[%d/%d] FAIL %.1fs  %s" % (index, total, job.seconds, job.rel))
            if job.error:
                for line in job.error.splitlines():
                    say("        " + line)
    return job


def find_tool(name: str) -> Optional[str]:
    if os.path.sep in name:
        return name if os.path.exists(name) else None
    return shutil.which(name)


def tool_version(path: str) -> Optional[str]:
    try:
        proc = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (proc.stdout or proc.stderr or "").strip().splitlines()
    return text[0].strip() if text else None


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scanfix",
        description="Batch OCR for scanned PDFs. Wraps ocrmypdf, writes a manifest, resumes safely.",
    )
    parser.add_argument("inputs", nargs="+", metavar="INPUT",
                        help="PDF files, folders (recursive) or globs")
    parser.add_argument("--out", required=True, metavar="DIR",
                        help="output folder; the input tree is mirrored inside it")
    parser.add_argument("--lang", default="eng",
                        help="Tesseract language code, e.g. eng or eng+deu (default: eng)")
    parser.add_argument("--jobs", type=int, default=1,
                        help="files to OCR at the same time (default: 1)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan and the exact commands, write nothing")
    parser.add_argument("--resume", action="store_true",
                        help="skip files already done with the same size and mtime")
    parser.add_argument("--force", action="store_true",
                        help="ignore the manifest and OCR everything again")
    parser.add_argument("--sidecar", action="store_true",
                        help="also write the plain text next to each PDF")
    parser.add_argument("--min-bytes", type=int, default=1024,
                        help="skip PDFs smaller than this (default: 1024)")
    parser.add_argument("--manifest", default="",
                        help="manifest path (default: OUT/.scanfix-manifest.json)")
    parser.add_argument("--ocrmypdf", default="ocrmypdf",
                        help="path to the ocrmypdf program (default: found on PATH)")
    parser.add_argument("--optimize", type=int, default=1, choices=[0, 1, 2, 3],
                        help="ocrmypdf --optimize level (default: 1)")
    parser.add_argument("--quiet", action="store_true", help="only print errors and the summary")
    parser.add_argument("--version", action="version", version="scanfix " + VERSION)

    group = parser.add_mutually_exclusive_group()
    group.add_argument("--skip-text", dest="mode", action="store_const", const="skip-text",
                       help="OCR only pages that have no text (default)")
    group.add_argument("--redo-ocr", dest="mode", action="store_const", const="redo-ocr",
                       help="replace an existing text layer, keep the image")
    group.add_argument("--force-ocr", dest="mode", action="store_const", const="force-ocr",
                       help="rasterise every page and OCR it again")
    parser.set_defaults(mode="skip-text")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.jobs < 1:
        warn("error: --jobs must be 1 or more")
        return 2
    if args.min_bytes < 0:
        warn("error: --min-bytes must be 0 or more")
        return 2

    ocrmypdf = find_tool(args.ocrmypdf)
    if not ocrmypdf:
        if not args.dry_run:
            warn("error: ocrmypdf not found.")
            warn("  Install: brew install ocrmypdf")
            warn("  Or:      pipx install ocrmypdf")
            warn("  Docs:    https://ocrmypdf.readthedocs.io/en/latest/installation.html")
            return 2
        warn("note: ocrmypdf not found. The dry run shows the plan only.")
        ocrmypdf = args.ocrmypdf or "ocrmypdf"
    if not shutil.which("tesseract"):
        warn("note: tesseract is not on PATH. ocrmypdf needs it to read text.")

    out_dir = os.path.abspath(os.path.expanduser(args.out))
    manifest_path = args.manifest or os.path.join(out_dir, MANIFEST_NAME)
    opts = Options(
        out_dir=out_dir,
        lang=args.lang,
        mode=args.mode,
        jobs=args.jobs,
        dry_run=args.dry_run,
        resume=args.resume,
        force=args.force,
        sidecar=args.sidecar,
        min_bytes=args.min_bytes,
        manifest=manifest_path,
        ocrmypdf=ocrmypdf,
        quiet=args.quiet,
        optimize=args.optimize,
    )

    if not os.path.isdir(out_dir) and not args.dry_run:
        os.makedirs(out_dir, exist_ok=True)

    todo, small, done = plan(args.inputs, opts)
    total = len(todo)
    bad_inputs = [job for job in small if job.status == "failed"]

    if small:
        for job in small:
            if job.status == "failed":
                warn("error: cannot read %s: %s" % (job.src, job.error))
            elif not args.quiet:
                say("skip  %s  (%s)" % (job.rel, job.note))
    if done and not args.quiet:
        for job in done:
            say("skip  %s  (already done)" % job.rel)

    if args.dry_run:
        say("plan: %d to OCR, %d skipped" % (total, len(small) + len(done)))
        say("out:  %s" % out_dir)
        say("mode: %s   lang: %s   jobs: %d" % (opts.mode, opts.lang, opts.jobs))
        for job in todo:
            cmd = build_command(
                opts.ocrmypdf, job.src, job.dst,
                lang=opts.lang, mode=opts.mode,
                sidecar=(os.path.splitext(job.dst)[0] + ".txt") if opts.sidecar else None,
                optimize=opts.optimize,
            )
            say("")
            say("%s -> %s" % (job.src, job.dst))
            say("  " + " ".join(_quote(part) for part in cmd))
        return 1 if bad_inputs else 0

    if total == 0:
        say("nothing to do")
        return 1 if bad_inputs else 0

    manifest = Manifest(manifest_path)
    manifest.set_version(tool_version(ocrmypdf))

    started = time.time()
    results: List[Job] = []
    if opts.jobs == 1:
        for i, job in enumerate(todo, 1):
            results.append(run_one(job, opts, manifest, i, total))
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=opts.jobs) as pool:
            futures = [
                pool.submit(run_one, job, opts, manifest, i, total)
                for i, job in enumerate(todo, 1)
            ]
            for future in concurrent.futures.as_completed(futures):
                results.append(future.result())

    failed = [job for job in results if job.status != "done"]
    elapsed = time.time() - started
    say("")
    say("done: %d  failed: %d  skipped: %d  in %.1fs"
        % (len(results) - len(failed), len(failed), len(small) + len(done), elapsed))
    if failed:
        say("failed files:")
        for job in failed:
            say("  %s" % job.src)
    if failed or bad_inputs:
        return 1
    return 0


def _quote(part: str) -> str:
    if not part or any(ch in part for ch in " \t\"'$"):
        return "'" + part.replace("'", "'\\''") + "'"
    return part


if __name__ == "__main__":
    raise SystemExit(main())
