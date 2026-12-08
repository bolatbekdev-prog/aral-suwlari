"""The Mini App must be fully translated in every language the bot offers."""

import ast
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from bot import miniapp_url
from config import DEFAULT_LANGUAGE, MINI_APP_LANGUAGES, normalize_language

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "miniapp" / "static"
LEADING_EMOJI = re.compile(r"^[💧🫙]+\s*")
KARAKALPAK = re.compile(r"[\u0400-\u04FF]")


def page_strings():
    """Every user-visible string the Mini App renders: tr("...") keys in app.js."""
    source = (STATIC / "app.js").read_text(encoding="utf-8")
    pattern = re.compile(r"""tr\(\s*(["'])((?:\\.|(?!\1).)*?)\1\s*\)""")
    return {match.group(2) for match in pattern.finditer(source)}


def api_strings():
    """Every message the Railway API can return, read from the source AST."""
    tree = ast.parse((ROOT / "miniapp" / "server.py").read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "APIError" and len(node.args) > 1
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)):
            found.add(node.args[1].value)
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (isinstance(key, ast.Constant) and key.value == "error"
                        and isinstance(value, ast.Constant) and isinstance(value.value, str)):
                    found.add(value.value)
    return found


def data_strings():
    """Labels the API sends with /api/me (delivery windows and bottle choices)."""
    from routing import WATER_OPTIONS, WINDOWS
    return set(WINDOWS.values()) | set(WATER_OPTIONS)


def translations():
    """Keys of the Russian dictionary in i18n.js (client and server strings)."""
    source = (STATIC / "i18n.js").read_text(encoding="utf-8")
    return {match.group(1) for match in
            re.finditer(r'"((?:[^"\\]|\\.)*)"\s*:\s*"', source)}


class I18nCoverageTests(unittest.TestCase):
    def test_every_visible_string_has_a_russian_translation(self):
        russian = translations()
        missing = []
        for raw in page_strings() | api_strings() | data_strings():
            text = LEADING_EMOJI.sub("", raw)
            if not text or not KARAKALPAK.search(text) or text in russian:
                continue
            # Messages built as "<field>: <text>" are translated by their suffix.
            field = re.fullmatch(r"[A-Za-z_]{1,40}:\s*(.+)", text)
            if field and field.group(1) in russian:
                continue
            missing.append(raw)
        self.assertEqual(missing, [], "Untranslated Mini App strings for Russian")

    def test_every_supported_language_has_a_label(self):
        source = (STATIC / "i18n.js").read_text(encoding="utf-8")
        labels = dict(re.findall(r'"(kaa-Cyrl|ru)"\s*:\s*"([^"]+)"', source))
        for code in MINI_APP_LANGUAGES:
            self.assertIn(code, labels)
            self.assertTrue(labels[code].strip())


class LanguageNormalizationTests(unittest.TestCase):
    def test_supported_tags_normalize(self):
        self.assertEqual(normalize_language("ru"), "ru")
        self.assertEqual(normalize_language("ru-RU"), "ru")
        self.assertEqual(normalize_language("KAA"), "kaa-Cyrl")
        self.assertEqual(normalize_language(" kaa-Cyrl "), "kaa-Cyrl")
        self.assertEqual(normalize_language("kaa_Latn"), "kaa-Cyrl")

    def test_unknown_tags_fall_back_to_the_default(self):
        for value in ("", "uz", "en-US", None, 5, "  "):
            self.assertIsNone(normalize_language(value))
        self.assertEqual(DEFAULT_LANGUAGE, "kaa-Cyrl")
        self.assertEqual(set(MINI_APP_LANGUAGES), {"kaa-Cyrl", "ru"})

    def test_miniapp_url_carries_the_language(self):
        with mock.patch.dict(os.environ, {"MINI_APP_URL": "https://example.test/app"}):
            self.assertEqual(miniapp_url("ru"), "https://example.test/app?lang=ru")
            self.assertEqual(miniapp_url("kaa-Cyrl"), "https://example.test/app?lang=kaa-Cyrl")
            self.assertEqual(miniapp_url(), "https://example.test/app")

    def test_miniapp_url_keeps_existing_query_and_rejects_unsafe_values(self):
        with mock.patch.dict(os.environ, {"MINI_APP_URL": "https://example.test/app?season=winter"}):
            self.assertEqual(miniapp_url("ru"),
                             "https://example.test/app?season=winter&lang=ru")
        for raw in ("http://example.test/app", "https://user:pw@example.test/app", "", "not a url"):
            with self.subTest(raw=raw), mock.patch.dict(os.environ, {"MINI_APP_URL": raw}):
                self.assertIsNone(miniapp_url("ru"))

    def test_miniapp_url_is_absent_when_not_configured(self):
        environment = {key: value for key, value in os.environ.items() if key != "MINI_APP_URL"}
        with mock.patch.dict(os.environ, environment, clear=True):
            self.assertIsNone(miniapp_url("ru"))


if __name__ == "__main__":
    unittest.main()
