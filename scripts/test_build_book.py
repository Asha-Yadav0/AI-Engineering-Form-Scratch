#!/usr/bin/env python3
"""Regression tests for the localized book transform contract."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent
BUILD_BOOK = ROOT / "scripts" / "build_book.py"
sys.path.insert(0, str(ROOT / "scripts"))
import build_book  # noqa: E402


TEST_VOLUME = {
    "number": 1,
    "slug": "foundations",
    "title": "Foundations",
    "subtitle": "From Scratch",
}


def run_transform_fixture(canonical: str, localized: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(BUILD_BOOK), "--test-transform-fixture"],
        cwd=ROOT,
        input=json.dumps({"canonical": canonical, "localized": localized}),
        capture_output=True,
        text=True,
        check=False,
    )


class LocalizedHeadingStructureTest(unittest.TestCase):
    def test_missing_h2_prevents_build(self) -> None:
        canonical = """# Lesson
## Introduction
Intro.
## Ship It
Artifact.
## Exercises
Practice.
"""
        localized = """# 课程
## 简介
介绍。
## 练习
练习。
"""

        result = run_transform_fixture(canonical, localized)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fixture.md", result.stderr)
        self.assertIn("expected 3 H2 headings, found 2", result.stderr)

    def test_extra_h2_prevents_build(self) -> None:
        canonical = """# Lesson
## Introduction
Intro.
## Ship It
Artifact.
## Exercises
Practice.
"""
        localized = """# 课程
## 简介
介绍。
## 额外章节
额外内容。
## 交付物
交付物。
## 练习
练习。
"""

        result = run_transform_fixture(canonical, localized)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fixture.md", result.stderr)
        self.assertIn("expected 3 H2 headings, found 4", result.stderr)


class BookMetadataLanguageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(prefix="build-book-metadata-")
        self.addCleanup(self.temp_dir.cleanup)
        self.build_dir = Path(self.temp_dir.name) / "build"
        self.dist_dir = Path(self.temp_dir.name) / "dist"
        self.build_dir.mkdir()

    def render_metadata(self, book_lang: str) -> str:
        with (
            mock.patch.object(build_book, "BUILD", self.build_dir),
            mock.patch.object(build_book, "DIST", self.dist_dir),
            mock.patch.object(build_book, "BOOK_LANG", book_lang),
            mock.patch.object(build_book, "git_date", return_value="2026-08-29"),
            mock.patch.object(build_book.subprocess, "run") as run_pandoc,
        ):
            build_book.render(TEST_VOLUME, self.build_dir / "volume.md", chapters=1)

        run_pandoc.assert_called_once()
        return (self.build_dir / "foundations-meta.yaml").read_text(encoding="utf-8")

    def test_metadata_defaults_to_english(self) -> None:
        with mock.patch.object(build_book, "BUILD", self.build_dir):
            metadata_path = build_book.metadata(TEST_VOLUME)

        self.assertIn("lang: en\n", metadata_path.read_text(encoding="utf-8"))

    def test_render_uses_selected_language_in_epub_metadata(self) -> None:
        for book_lang in ("en", "zh"):
            with self.subTest(book_lang=book_lang):
                metadata_text = self.render_metadata(book_lang)
                lang_lines = [
                    line for line in metadata_text.splitlines() if line.startswith("lang:")
                ]
                self.assertEqual(lang_lines, [f"lang: {book_lang}"])


class BookTranslationCoverageTest(unittest.TestCase):
    def test_translation_coverage_counts_none_partial_and_complete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            phase = "00-test"
            volume = {**TEST_VOLUME, "phases": [phase]}
            for lesson in ("01-first", "02-second"):
                canonical = root / "phases" / phase / lesson / "docs" / "en.md"
                canonical.parent.mkdir(parents=True, exist_ok=True)
                canonical.write_text(f"# {lesson}\n", encoding="utf-8")

            with mock.patch.object(build_book, "ROOT", root), mock.patch.object(
                build_book, "PHASES", root / "phases"
            ):
                self.assertEqual((0, 2), build_book.translation_coverage(volume, "zh"))
                for localized_count, lesson in enumerate(
                    ("01-first", "02-second"), start=1
                ):
                    translated = (
                        root
                        / "i18n"
                        / "zh"
                        / "phases"
                        / phase
                        / lesson
                        / "docs"
                        / "zh.md"
                    )
                    translated.parent.mkdir(parents=True, exist_ok=True)
                    translated.write_text(f"# {lesson} 中文\n", encoding="utf-8")
                    self.assertEqual(
                        (localized_count, 2),
                        build_book.translation_coverage(volume, "zh"),
                    )

    def test_english_build_does_not_require_translation_coverage(self) -> None:
        with mock.patch.object(build_book, "translation_coverage") as coverage:
            build_book.require_translation_coverage(TEST_VOLUME, "en")

        coverage.assert_not_called()

    def test_non_english_build_fails_when_no_lessons_are_localized(self) -> None:
        with mock.patch.object(
            build_book, "translation_coverage", return_value=(0, 12)
        ), self.assertRaisesRegex(
            SystemExit, "no zh lesson translations found"
        ):
            build_book.require_translation_coverage(TEST_VOLUME, "zh")

    def test_non_english_build_fails_on_partial_translation_coverage(self) -> None:
        with mock.patch.object(
            build_book, "translation_coverage", return_value=(9, 12)
        ), self.assertRaisesRegex(
            SystemExit, "incomplete zh translation coverage \(9/12\)"
        ):
            build_book.require_translation_coverage(TEST_VOLUME, "zh")

    def test_complete_translation_coverage_is_accepted(self) -> None:
        with mock.patch.object(
            build_book, "translation_coverage", return_value=(12, 12)
        ):
            build_book.require_translation_coverage(TEST_VOLUME, "zh")


if __name__ == "__main__":
    unittest.main()
