#!/usr/bin/env python3
"""Tests of images.py's naming rule.

    python3 -m unittest discover -s scripts -p 'test_*.py'
"""

import importlib.util
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("images", HERE / "images.py")
images = importlib.util.module_from_spec(spec)
spec.loader.exec_module(images)


class Profiles:
    """A throwaway mkosi.profiles/ directory."""

    def __init__(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name)

    def flavor(self, flavor: str, **files: str) -> None:
        (self.path / flavor).mkdir()
        for name, text in files.items():
            (self.path / flavor / name).write_text(text)

    def cleanup(self) -> None:
        self._dir.cleanup()


class NameTest(unittest.TestCase):
    def setUp(self) -> None:
        self.profiles = Profiles()
        self.addCleanup(self.profiles.cleanup)

    def name(self, *args: str) -> str:
        return images.name(*args, profiles=self.profiles.path)

    def test_base(self) -> None:
        self.assertEqual(self.name(), "origin-linux-13-minimal")

    def test_derived_from_the_flavor(self) -> None:
        self.profiles.flavor("example")
        self.assertEqual(self.name("example"), "example")

    def test_derived_from_flavor_and_version(self) -> None:
        self.profiles.flavor("kubernetes", versions="1.35\n")
        self.assertEqual(self.name("kubernetes", "1.35"), "kubernetes-1-35")

    def test_set_in_image(self) -> None:
        self.profiles.flavor("standard", image="# a comment\norigin-linux-13\n")
        self.assertEqual(self.name("standard"), "origin-linux-13")

    def test_set_name_takes_no_version(self) -> None:
        self.profiles.flavor("standard", image="origin-linux-13\n")
        with self.assertRaises(SystemExit):
            self.name("standard", "1")

    def test_image_and_versions_refused(self) -> None:
        self.profiles.flavor("both", image="both\n", versions="1\n")
        with self.assertRaises(SystemExit):
            self.name("both", "1")

    def test_image_with_one_name_only(self) -> None:
        self.profiles.flavor("two", image="a\nb\n")
        with self.assertRaises(SystemExit):
            self.name("two")

    def test_invalid_name_refused(self) -> None:
        self.profiles.flavor("bad", image="Origin Linux\n")
        with self.assertRaises(SystemExit):
            self.name("bad")

    def test_version_needs_a_flavor(self) -> None:
        with self.assertRaises(SystemExit):
            self.name("", "1")


class ImagesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.profiles = Profiles()
        self.addCleanup(self.profiles.cleanup)

    def test_list(self) -> None:
        self.profiles.flavor("kubernetes", versions="# minors\n1.35\n1.36\n")
        self.profiles.flavor("standard", image="origin-linux-13\n")
        self.assertEqual(
            images.images(self.profiles.path),
            [
                {"image": "origin-linux-13-minimal", "flavor": "", "version": ""},
                {"image": "kubernetes-1-35", "flavor": "kubernetes", "version": "1.35"},
                {"image": "kubernetes-1-36", "flavor": "kubernetes", "version": "1.36"},
                {"image": "origin-linux-13", "flavor": "standard", "version": ""},
            ],
        )

    def test_duplicate_names_refused(self) -> None:
        self.profiles.flavor("other", image="origin-linux-13-minimal\n")
        with self.assertRaises(SystemExit):
            images.images(self.profiles.path)

    def test_resolve_tag(self) -> None:
        self.profiles.flavor("standard", image="origin-linux-13\n")
        resolve = lambda tag: images.resolve_tag(tag, self.profiles.path)  # noqa: E731
        self.assertEqual(
            resolve("origin-linux-13-minimal-20261217"),
            {"image": "origin-linux-13-minimal", "flavor": "", "version": "", "date": "20261217"},
        )
        self.assertEqual(
            resolve("origin-linux-13-20261217.1"),
            {"image": "origin-linux-13", "flavor": "standard", "version": "", "date": "20261217.1"},
        )
        with self.assertRaises(SystemExit):
            resolve("origin-linux-12-20261217")


class RepositoryTest(unittest.TestCase):
    """The images this repository builds today."""

    def test_list(self) -> None:
        names = [entry["image"] for entry in images.images()]
        self.assertEqual(names[0], "origin-linux-13-minimal")
        self.assertIn("origin-linux-13", names)
        self.assertEqual(images.name("standard"), "origin-linux-13")


if __name__ == "__main__":
    unittest.main()
