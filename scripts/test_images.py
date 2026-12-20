#!/usr/bin/env python3
"""Tests of images.py: the bases, the flavors on them, and the naming rule.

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

MINIMAL = "origin-linux-13-minimal"
CONTAINER = "origin-linux-13-container"


class Repo:
    """A throwaway bases/ and mkosi.profiles/."""

    def __init__(self, *bases: str) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.bases = Path(self._dir.name) / "bases"
        self.profiles = Path(self._dir.name) / "mkosi.profiles"
        self.profiles.mkdir()
        for base in bases or (MINIMAL,):
            (self.bases / base).mkdir(parents=True)

    def flavor(self, flavor: str, base: str | None = MINIMAL, **files: str) -> None:
        (self.profiles / flavor).mkdir()
        if base is not None:
            files["base"] = f"# the base\n{base}\n"
        for name, text in files.items():
            (self.profiles / flavor / name).write_text(text)

    def name(self, *args: str) -> str:
        return images.name(*args, profiles=self.profiles)

    def images(self) -> list[dict[str, str]]:
        return images.images(self.profiles, self.bases)

    def resolve(self, image: str) -> dict[str, str]:
        return images.resolve(image, self.profiles, self.bases)

    def resolve_tag(self, tag: str) -> dict[str, str]:
        return images.resolve_tag(tag, self.profiles, self.bases)

    def cleanup(self) -> None:
        self._dir.cleanup()


class NameTest(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Repo()
        self.addCleanup(self.repo.cleanup)

    def test_derived_from_the_flavor(self) -> None:
        self.repo.flavor("example")
        self.assertEqual(self.repo.name("example"), "example")

    def test_derived_from_flavor_and_version(self) -> None:
        self.repo.flavor("kubernetes", versions="1.35\n")
        self.assertEqual(self.repo.name("kubernetes", "1.35"), "kubernetes-1-35")

    def test_set_in_image(self) -> None:
        self.repo.flavor("standard", image="# a comment\norigin-linux-13\n")
        self.assertEqual(self.repo.name("standard"), "origin-linux-13")

    def test_set_name_takes_no_version(self) -> None:
        self.repo.flavor("standard", image="origin-linux-13\n")
        with self.assertRaises(SystemExit):
            self.repo.name("standard", "1")

    def test_image_and_versions_refused(self) -> None:
        self.repo.flavor("both", image="both\n", versions="1\n")
        with self.assertRaises(SystemExit):
            self.repo.name("both", "1")

    def test_image_with_one_name_only(self) -> None:
        self.repo.flavor("two", image="a\nb\n")
        with self.assertRaises(SystemExit):
            self.repo.name("two")

    def test_invalid_name_refused(self) -> None:
        self.repo.flavor("bad", image="Origin Linux\n")
        with self.assertRaises(SystemExit):
            self.repo.name("bad")

    def test_needs_a_flavor(self) -> None:
        with self.assertRaises(SystemExit):
            self.repo.name("")
        with self.assertRaises(SystemExit):
            self.repo.name("missing")


class ImagesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Repo(MINIMAL, CONTAINER)
        self.addCleanup(self.repo.cleanup)

    def test_list(self) -> None:
        self.repo.flavor("kubernetes", versions="# minors\n1.35\n1.36\n")
        self.repo.flavor("standard", image="origin-linux-13\n")
        self.repo.flavor("tools", base=CONTAINER)
        self.assertEqual(
            self.repo.images(),
            [
                {"image": CONTAINER, "base": CONTAINER, "flavor": "", "version": ""},
                {"image": MINIMAL, "base": MINIMAL, "flavor": "", "version": ""},
                {"image": "kubernetes-1-35", "base": MINIMAL, "flavor": "kubernetes", "version": "1.35"},
                {"image": "kubernetes-1-36", "base": MINIMAL, "flavor": "kubernetes", "version": "1.36"},
                {"image": "origin-linux-13", "base": MINIMAL, "flavor": "standard", "version": ""},
                {"image": "tools", "base": CONTAINER, "flavor": "tools", "version": ""},
            ],
        )

    def test_a_flavor_names_its_base(self) -> None:
        self.repo.flavor("nobase", base=None)
        with self.assertRaises(SystemExit):
            self.repo.images()

    def test_the_base_must_exist(self) -> None:
        self.repo.flavor("other", base="origin-linux-12")
        with self.assertRaises(SystemExit):
            self.repo.images()

    def test_one_base_per_flavor(self) -> None:
        self.repo.flavor("two", base=f"{MINIMAL}\n{CONTAINER}")
        with self.assertRaises(SystemExit):
            self.repo.images()

    def test_no_base_refused(self) -> None:
        for base in (MINIMAL, CONTAINER):
            (self.repo.bases / base).rmdir()
        with self.assertRaises(SystemExit):
            self.repo.images()

    def test_invalid_base_name_refused(self) -> None:
        (self.repo.bases / "Origin Linux").mkdir()
        with self.assertRaises(SystemExit):
            self.repo.images()

    def test_duplicate_names_refused(self) -> None:
        self.repo.flavor("other", image=f"{CONTAINER}\n")
        with self.assertRaises(SystemExit):
            self.repo.images()

    def test_resolve(self) -> None:
        self.repo.flavor("kubernetes", versions="1.35\n")
        self.repo.flavor("tools", base=CONTAINER)
        self.assertEqual(
            self.repo.resolve(CONTAINER),
            {"image": CONTAINER, "base": CONTAINER, "flavor": "", "version": ""},
        )
        self.assertEqual(
            self.repo.resolve("kubernetes-1-35"),
            {"image": "kubernetes-1-35", "base": MINIMAL, "flavor": "kubernetes", "version": "1.35"},
        )
        self.assertEqual(self.repo.resolve("tools")["base"], CONTAINER)
        with self.assertRaises(SystemExit):
            self.repo.resolve("kubernetes-1-34")

    def test_resolve_tag(self) -> None:
        self.repo.flavor("standard", image="origin-linux-13\n")
        self.assertEqual(
            self.repo.resolve_tag(f"{MINIMAL}-20261217"),
            {"image": MINIMAL, "base": MINIMAL, "flavor": "", "version": "", "date": "20261217"},
        )
        self.assertEqual(
            self.repo.resolve_tag(f"{CONTAINER}-20261217"),
            {"image": CONTAINER, "base": CONTAINER, "flavor": "", "version": "", "date": "20261217"},
        )
        self.assertEqual(
            self.repo.resolve_tag("origin-linux-13-20261217.1"),
            {"image": "origin-linux-13", "base": MINIMAL, "flavor": "standard", "version": "", "date": "20261217.1"},
        )
        with self.assertRaises(SystemExit):
            self.repo.resolve_tag("origin-linux-12-20261217")
        with self.assertRaises(SystemExit):
            self.repo.resolve_tag("origin-linux-13")


class RepositoryTest(unittest.TestCase):
    """The images this repository builds today."""

    def test_list(self) -> None:
        listed = images.images()
        self.assertIn({"image": MINIMAL, "base": MINIMAL, "flavor": "", "version": ""}, listed)
        self.assertIn({"image": CONTAINER, "base": CONTAINER, "flavor": "", "version": ""}, listed)
        self.assertIn({"image": "origin-linux-13", "base": MINIMAL, "flavor": "standard", "version": ""}, listed)
        self.assertEqual(images.name("standard"), "origin-linux-13")
        for entry in listed:
            self.assertEqual(images.resolve(entry["image"]), entry)
            self.assertEqual(images.resolve_tag(entry["image"] + "-20261217"), {**entry, "date": "20261217"})


if __name__ == "__main__":
    unittest.main()
