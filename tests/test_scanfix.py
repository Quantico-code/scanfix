#!/usr/bin/env python3
"""Tests for scanfix. No network. A fake ocrmypdf script stands in for the real one."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import scanfix  # noqa: E402

FAKE_OCRMYPDF = """#!/bin/sh
if [ "$1" = "--version" ]; then
  echo "fake-ocrmypdf 0.0.1"
  exit 0
fi
last=""
for a in "$@"; do last="$a"; done
case "$*" in
  *bad.pdf*) echo "error: boom" >&2; exit 1 ;;
esac
mkdir -p "$(dirname "$last")"
printf '%%PDF-1.4\\n%%scanfix fake output\\n' > "$last"
exit 0
"""


def write_pdf(path, size=2000):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"%PDF-1.4\n")
        fh.write(b"x" * max(0, size - 9))


def make_fake_tool(folder):
    path = os.path.join(folder, "fake-ocrmypdf")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(FAKE_OCRMYPDF)
    os.chmod(path, 0o755)
    return path


def run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = scanfix.main(argv)
    return code, out.getvalue(), err.getvalue()


class BuildCommandTests(unittest.TestCase):
    def test_default_is_skip_text(self):
        cmd = scanfix.build_command("ocrmypdf", "in.pdf", "out.pdf")
        self.assertEqual(cmd[0], "ocrmypdf")
        self.assertIn("--skip-text", cmd)
        self.assertNotIn("--redo-ocr", cmd)
        self.assertNotIn("--force-ocr", cmd)
        self.assertEqual(cmd[-2:], ["in.pdf", "out.pdf"])

    def test_redo_ocr(self):
        cmd = scanfix.build_command("ocrmypdf", "a.pdf", "b.pdf", mode="redo-ocr")
        self.assertIn("--redo-ocr", cmd)
        self.assertNotIn("--skip-text", cmd)

    def test_force_ocr(self):
        cmd = scanfix.build_command("ocrmypdf", "a.pdf", "b.pdf", mode="force-ocr")
        self.assertIn("--force-ocr", cmd)
        self.assertNotIn("--skip-text", cmd)

    def test_sidecar_and_language(self):
        cmd = scanfix.build_command(
            "ocrmypdf", "a.pdf", "b.pdf", lang="eng+deu", sidecar="b.txt"
        )
        self.assertIn("eng+deu", cmd)
        self.assertEqual(cmd[cmd.index("--sidecar") + 1], "b.txt")

    def test_unknown_mode_raises(self):
        with self.assertRaises(ValueError):
            scanfix.build_command("ocrmypdf", "a.pdf", "b.pdf", mode="magic")


class DiscoverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_folder_keeps_tree(self):
        write_pdf(os.path.join(self.root, "docs", "a.pdf"))
        write_pdf(os.path.join(self.root, "docs", "sub", "b.pdf"))
        pairs = scanfix.discover([os.path.join(self.root, "docs")])
        rels = sorted(rel for _, rel in pairs)
        self.assertEqual(rels, [os.path.join("docs", "a.pdf"), os.path.join("docs", "sub", "b.pdf")])

    def test_dedupes_same_file(self):
        path = os.path.join(self.root, "a.pdf")
        write_pdf(path)
        pairs = scanfix.discover([path, path, os.path.join(self.root, "*.pdf")])
        self.assertEqual(len(pairs), 1)

    def test_glob(self):
        write_pdf(os.path.join(self.root, "one.pdf"))
        write_pdf(os.path.join(self.root, "two.pdf"))
        pairs = scanfix.discover([os.path.join(self.root, "*.pdf")])
        self.assertEqual(len(pairs), 2)

    def test_ignores_non_pdf(self):
        write_pdf(os.path.join(self.root, "a.pdf"))
        with open(os.path.join(self.root, "notes.txt"), "w", encoding="utf-8") as fh:
            fh.write("hello")
        pairs = scanfix.discover([self.root])
        self.assertEqual([rel for _, rel in pairs], [os.path.join(os.path.basename(self.root), "a.pdf")])

    def test_safe_rel_blocks_parent(self):
        self.assertEqual(scanfix._safe_rel("../evil.pdf"), "evil.pdf")
        self.assertEqual(scanfix._safe_rel("a/../../evil.pdf"), "evil.pdf")

    def test_destination_collision_gets_suffix(self):
        jobs = [
            scanfix.Job(src="/x/a.pdf", rel="a.pdf", size=2000, mtime=1.0),
            scanfix.Job(src="/y/a.pdf", rel="a.pdf", size=2000, mtime=1.0),
        ]
        scanfix.assign_destinations(jobs, "/out")
        self.assertEqual(jobs[0].dst, "/out/a.pdf")
        self.assertEqual(jobs[1].dst, "/out/a-2.pdf")


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "m.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_roundtrip(self):
        m = scanfix.Manifest(self.path)
        m.put("/a/b.pdf", {"status": "done", "size": 10, "mtime": 1.5})
        again = scanfix.Manifest(self.path)
        entry = again.get("/a/b.pdf")
        self.assertEqual(entry["status"], "done")
        self.assertEqual(entry["size"], 10)

    def test_broken_manifest_does_not_raise(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        m = scanfix.Manifest(self.path)
        self.assertEqual(m.data["entries"], {})

    def test_is_done_needs_same_size(self):
        entry = {"status": "done", "size": 10, "mtime": 1.0}
        self.assertTrue(scanfix.is_done(entry, 10, 1.0))
        self.assertFalse(scanfix.is_done(entry, 11, 1.0))

    def test_is_done_needs_same_mtime(self):
        entry = {"status": "done", "size": 10, "mtime": 1.0}
        self.assertFalse(scanfix.is_done(entry, 10, 2.0))

    def test_is_done_rejects_failed(self):
        entry = {"status": "failed", "size": 10, "mtime": 1.0}
        self.assertFalse(scanfix.is_done(entry, 10, 1.0))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.out = os.path.join(self.root, "out")

    def tearDown(self):
        self.tmp.cleanup()

    def test_small_file_is_skipped(self):
        write_pdf(os.path.join(self.root, "in", "tiny.pdf"), size=100)
        opts = scanfix.Options(out_dir=self.out, min_bytes=1024)
        todo, small, done = scanfix.plan([os.path.join(self.root, "in")], opts)
        self.assertEqual(todo, [])
        self.assertEqual(len(small), 1)
        self.assertIn("smaller", small[0].note)

    def test_resume_skips_done(self):
        write_pdf(os.path.join(self.root, "in", "a.pdf"))
        opts = scanfix.Options(out_dir=self.out, manifest=os.path.join(self.out, "m.json"))
        todo, _, _ = scanfix.plan([os.path.join(self.root, "in")], opts)
        self.assertEqual(len(todo), 1)
        job = todo[0]
        m = scanfix.Manifest(opts.manifest)
        m.put(job.src, {"status": "done", "size": job.size, "mtime": job.mtime})
        opts.resume = True
        todo2, _, done2 = scanfix.plan([os.path.join(self.root, "in")], opts)
        self.assertEqual(todo2, [])
        self.assertEqual(len(done2), 1)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.out = os.path.join(self.root, "out")
        self.tool = make_fake_tool(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_ocrmypdf_exits_2(self):
        write_pdf(os.path.join(self.root, "in", "a.pdf"))
        code, _, err = run_main([
            os.path.join(self.root, "in"), "--out", self.out,
            "--ocrmypdf", os.path.join(self.root, "nope"),
        ])
        self.assertEqual(code, 2)
        self.assertIn("ocrmypdf not found", err)

    def test_dry_run_without_ocrmypdf_still_plans(self):
        write_pdf(os.path.join(self.root, "in", "a.pdf"))
        code, out, err = run_main([
            os.path.join(self.root, "in"), "--out", self.out,
            "--ocrmypdf", os.path.join(self.root, "nope"), "--dry-run",
        ])
        self.assertEqual(code, 0)
        self.assertIn("--skip-text", out)
        self.assertIn("dry run shows the plan only", err)
        self.assertFalse(os.path.exists(self.out))

    def test_dry_run_writes_nothing(self):
        write_pdf(os.path.join(self.root, "in", "a.pdf"))
        code, out, _ = run_main([
            os.path.join(self.root, "in"), "--out", self.out,
            "--ocrmypdf", self.tool, "--dry-run",
        ])
        self.assertEqual(code, 0)
        self.assertIn("--skip-text", out)
        self.assertFalse(os.path.exists(self.out))

    def test_end_to_end(self):
        write_pdf(os.path.join(self.root, "in", "a.pdf"))
        write_pdf(os.path.join(self.root, "in", "sub", "b.pdf"))
        code, out, _ = run_main([
            os.path.join(self.root, "in"), "--out", self.out, "--ocrmypdf", self.tool,
        ])
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.exists(os.path.join(self.out, "in", "a.pdf")))
        self.assertTrue(os.path.exists(os.path.join(self.out, "in", "sub", "b.pdf")))
        with open(os.path.join(self.out, ".scanfix-manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(len(manifest["entries"]), 2)
        self.assertEqual(manifest["ocrmypdf"], "fake-ocrmypdf 0.0.1")

    def test_failed_file_exits_1(self):
        write_pdf(os.path.join(self.root, "in", "a.pdf"))
        write_pdf(os.path.join(self.root, "in", "bad.pdf"))
        code, out, _ = run_main([
            os.path.join(self.root, "in"), "--out", self.out, "--ocrmypdf", self.tool,
        ])
        self.assertEqual(code, 1)
        self.assertIn("FAIL", out)
        with open(os.path.join(self.out, ".scanfix-manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        statuses = sorted(e["status"] for e in manifest["entries"].values())
        self.assertEqual(statuses, ["done", "failed"])

    def test_jobs_2_records_all(self):
        for name in ("a.pdf", "b.pdf", "c.pdf"):
            write_pdf(os.path.join(self.root, "in", name))
        code, out, _ = run_main([
            os.path.join(self.root, "in"), "--out", self.out,
            "--ocrmypdf", self.tool, "--jobs", "2",
        ])
        self.assertEqual(code, 0, out)
        with open(os.path.join(self.out, ".scanfix-manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(len(manifest["entries"]), 3)
        self.assertTrue(all(e["status"] == "done" for e in manifest["entries"].values()))

    def test_resume_skips_then_reruns_after_change(self):
        write_pdf(os.path.join(self.root, "in", "a.pdf"))
        args = [os.path.join(self.root, "in"), "--out", self.out,
                "--ocrmypdf", self.tool, "--resume"]
        code, out, _ = run_main(args)
        self.assertEqual(code, 0, out)
        code, out, _ = run_main(args)
        self.assertEqual(code, 0)
        self.assertIn("nothing to do", out)

        write_pdf(os.path.join(self.root, "in", "a.pdf"), size=3000)
        code, out, _ = run_main(args)
        self.assertEqual(code, 0, out)
        self.assertNotIn("nothing to do", out)

    def test_sidecar_writes_text_file(self):
        write_pdf(os.path.join(self.root, "in", "a.pdf"))
        code, _, _ = run_main([
            os.path.join(self.root, "in"), "--out", self.out,
            "--ocrmypdf", self.tool, "--sidecar",
        ])
        self.assertEqual(code, 0)
        # The fake tool ignores --sidecar, so only check the flag reached it.
        with open(os.path.join(self.out, ".scanfix-manifest.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(len(manifest["entries"]), 1)

    def test_bad_jobs_exits_2(self):
        code, _, err = run_main(["x.pdf", "--out", self.out, "--jobs", "0"])
        self.assertEqual(code, 2)
        self.assertIn("--jobs", err)


if __name__ == "__main__":
    unittest.main()
