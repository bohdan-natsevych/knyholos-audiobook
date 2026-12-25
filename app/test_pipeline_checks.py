"""Unit tests (no server, no models) for script validation, book structure,
review batching and evidence, persona inputs, chunk identity, render
bookkeeping and export blocking.

Run from app/: python -m unittest test_pipeline_checks
"""
import test_support  # noqa: F401  (first: points the data root at a temp folder)

import asyncio
import collections
import contextlib
import dataclasses
import errno
import functools
import hashlib
import http.server
import inspect
import io
import json
import logging
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import tracemalloc
import types
import unicodedata
import unittest
import zipfile
from unittest import mock

import httpx
import numpy as np
import openai
import soundfile as sf

import book_structure
import character_guide
import clip_check
import config_store
import audiocpp_design
import default_prompts
import drama3_tts
import failed_parts
import generate_personas
import generate_script
import jobs
import paths
import persona_prompts
import persona_stages
import project
import project_store
import ref_check
import render_request
import review_prompts
import review_script
import routing
import speaker_checks
import text_integrity
import tts
import utils
import voice_assets
from book_structure import HEADING, SCENE_BREAK, split_book, structure_entry
import script_check
from script_check import BookPassage, carry_field, entry_problems, locate_passage, text_problems


class FakeClient:
    """OpenAI-like client; reply(messages) returns (content, finish_reason)."""

    def __init__(self, reply):
        self.reply = reply
        self.calls = 0
        self.max_tokens = []    # of each request
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls += 1
        self.max_tokens.append(kw["max_tokens"])
        content, finish = self.reply(kw["messages"])
        choice = types.SimpleNamespace(message=types.SimpleNamespace(content=content), finish_reason=finish)
        return types.SimpleNamespace(choices=[choice], usage=None)


SAMPLING = {"max_tokens": 100, "temperature": 0, "top_p": 1, "top_k": 0, "min_p": 0,
            "presence_penalty": 0, "banned_tokens": []}


def _entries(*texts):
    return [{"speaker": "NARRATOR", "text": t, "instruct": "n"} for t in texts]


def _settings(language="Russian", **tts):
    """The effective configuration with these settings."""
    return config_store.AppConfig(language=language, tts=tts).model_dump()


def _files_in_use_once(*endings):
    """Each file whose name ends so cannot be renamed at the first try: a virus scanner looks at the new file."""
    replace, refused = os.replace, set()

    def first_refused(source, target):
        if str(source).endswith(endings) and source not in refused:
            refused.add(source)
            raise PermissionError(13, "Access is denied")
        replace(source, target)
    return mock.patch.object(os, "replace", first_refused)


def _custom_voices(*speakers):
    """voice_config.json with a CustomVoice voice for each of these speakers."""
    return {speaker: {"type": "custom", "voice": "Ryan"} for speaker in speakers}


def _write_tone(path, level=0, seconds=0.1):
    """A WAV with sound; each level makes other bytes."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sf.write(path, np.full(round(24000 * seconds), 1000 + level, dtype=np.int16), 24000)
    return path


def _tone_bytes(level=0):
    """The file of _write_tone."""
    with tempfile.TemporaryDirectory() as folder, open(_write_tone(os.path.join(folder, "t.wav"), level), "rb") as f:
        return f.read()


def _design_persona(root, voices, speaker, wav, text="Hello there.", check=None, save=None, language=None):
    """Give `speaker` a persona voice whose best take is `wav`; `save` stands in for the run's checkpoint."""
    with mock.patch.object(generate_personas, "_design_reference", lambda *a, **k: (wav, text, check)), \
            contextlib.redirect_stdout(io.StringIO()):
        return generate_personas._save_generated_preview(
            root, None, voices, speaker, "Calm.", text, {"takes": 1, "route": types.SimpleNamespace(language=language)},
            save=save or _voices_saver(root, voices))


def _voices_saver(root, voices):
    return lambda: utils.atomic_json_write(voices, os.path.join(root, "voice_config.json"))


def uid_at(pm, index):
    """The uid of the line at this position."""
    return pm.load_chunks()[index]["uid"]


def uids_at(pm, indices):
    """The uids of the lines at these positions."""
    chunks = pm.load_chunks()
    return [chunks[i]["uid"] for i in indices]


def change_lines(pm, fields):
    """Give the lines {uid: fields} these fields in chunks.json, as nothing in the app does."""
    with pm._chunks_lock:
        chunks = pm._read_chunks()
        for chunk in chunks:
            chunk.update(fields.get(chunk["uid"], {}))
        pm._write_lines(chunks)


def _guide_reply(*characters, told_by=None):
    """The reply of an LLM that reads the book for the character guide."""
    return json.dumps({"told_by": told_by, "characters": characters}, ensure_ascii=False)


def _source(messages):
    return messages[1]["content"].split("SOURCE TEXT:", 1)[1].strip()


@contextlib.contextmanager
def _broken_prompt_file(language, name):
    """The path of a prompt file without separators, in a copy of the shipped ones that the code uses."""
    with tempfile.TemporaryDirectory() as root:
        shutil.copytree(os.path.join(paths.REPO_DIR, "prompts"), os.path.join(root, "prompts"))
        path = os.path.join(root, "prompts", language, f"{name}.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("One prompt.")
        with mock.patch.object(paths, "REPO_DIR", root):
            yield path


def _fresh_data_dir(test) -> str:
    """Point the data root at a new temp folder for this test and return it."""
    tmp = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, tmp)
    patcher = mock.patch.dict(os.environ, {"ALEXANDRIA_DATA_DIR": tmp})
    patcher.start()
    test.addCleanup(patcher.stop)
    return tmp


class DataRootTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        env = mock.patch.dict(os.environ)  # restores the variables a test changes
        env.start()
        self.addCleanup(env.stop)

    def test_data_dir_comes_from_the_environment(self):
        os.environ["ALEXANDRIA_DATA_DIR"] = self.tmp
        self.assertEqual(paths.data_dir(), os.path.abspath(self.tmp))
        self.assertEqual(paths.data_path("chunks.json"), os.path.join(os.path.abspath(self.tmp), "chunks.json"))

    def test_default_data_dir_is_the_repository(self):
        os.environ.pop("ALEXANDRIA_DATA_DIR", None)
        os.environ.pop("ALEXANDRIA_CONFIG_PATH", None)
        self.assertEqual(paths.data_dir(), paths.REPO_DIR)
        self.assertEqual(paths.config_path(), os.path.join(paths.APP_DIR, "config.json"))

    def test_missing_data_dir_is_an_error(self):
        os.environ["ALEXANDRIA_DATA_DIR"] = os.path.join(self.tmp, "missing")
        with self.assertRaises(RuntimeError):
            paths.data_dir()

    def test_children_get_the_resolved_paths(self):
        os.environ.pop("ALEXANDRIA_DATA_DIR", None)
        os.environ.pop("ALEXANDRIA_CONFIG_PATH", None)
        env = paths.child_env()
        self.assertEqual(env["ALEXANDRIA_DATA_DIR"], paths.REPO_DIR)
        self.assertEqual(env["ALEXANDRIA_CONFIG_PATH"], os.path.join(paths.APP_DIR, "config.json"))
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")

    def test_script_cli_writes_only_into_the_data_dir(self):
        data, cwd = os.path.join(self.tmp, "project"), os.path.join(self.tmp, "cwd")
        os.makedirs(os.path.join(data, "uploads", "x"))
        os.makedirs(cwd)
        book = os.path.join(data, "uploads", "x", "book.txt")
        with open(book, "w", encoding="utf-8") as f:
            f.write("Глава 1\n\nОн шёл.\n\n***\n\nКонец.")
        run = subprocess.run(
            [sys.executable, "-u", os.path.join(paths.APP_DIR, "generate_script.py"), book, "--single-speaker"],
            cwd=cwd, capture_output=True, timeout=120,
            env={**paths.child_env(), "ALEXANDRIA_DATA_DIR": data,
                 "ALEXANDRIA_CONFIG_PATH": os.path.join(data, "config.json")})
        self.assertEqual(run.returncode, 0, run.stderr.decode("utf-8", "replace"))
        with open(os.path.join(data, "annotated_script.json"), encoding="utf-8") as f:
            self.assertIn("Он шёл.", [entry["text"] for entry in json.load(f)])
        self.assertEqual(os.listdir(cwd), [])
        self.assertEqual(sorted(os.listdir(data)),
                         [jobs.STAGE_RUN_FILE, "annotated_script.json", "script_sources.json", "state.json", "uploads"])

    def test_personas_read_lines_from_the_data_dir(self):
        os.environ["ALEXANDRIA_DATA_DIR"] = self.tmp
        seen = []
        with mock.patch.object(project, "load_speaker_lines", side_effect=lambda root: seen.append(root) or []), \
                mock.patch.object(sys, "argv", ["generate_personas.py"]), \
                contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit):
            generate_personas.main()
        self.assertEqual(seen, [os.path.abspath(self.tmp)])

    def test_stages_stop_on_damaged_settings_before_any_work(self):
        requests = []

        class Proxy(http.server.BaseHTTPRequestHandler):
            """Refuses and records every request, also those to the default LLM and TTS servers."""
            def do_POST(self):
                requests.append(self.path)
                self.send_error(400)

            do_GET = do_POST

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Proxy)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        proxy = f"http://127.0.0.1:{server.server_port}"
        book = os.path.join(self.tmp, "book.txt")
        files = {"book.txt": "– Пора, – сказал он.", "state.json": json.dumps({"input_file_path": book}),
                 "annotated_script.json": json.dumps([{"speaker": "A", "text": "– Пора.", "instruct": ""}])}
        script, single = ["generate_script.py", book], ["generate_script.py", book, "--single-speaker"]
        review, personas = ["review_script.py"], ["generate_personas.py"]
        invalid = '{"generation": {"chunk_size": "big"}}'
        deferred = '{"language": "French", "tts": {"mode": "external"}}'
        for command, name, content, error in (
                *((command, "config.json", *case) for command in (script, single, review, personas) for case in (
                    ("{broken", "config.json is unreadable"),
                    (invalid, "config.json is invalid: generation.chunk_size: .*Save Settings again"),
                    (deferred, "config.json is invalid: language: French is not available in this release; "
                               "tts.mode: external is not available in this release. Save Settings again"))),
                *((command, "voice_config.json", "{broken", "voice_config.json is unreadable")
                  for command in (review, personas)),
                *((command, "state.json", "{broken", "state.json is unreadable")
                  for command in (script, single, review, personas)),
                *((command, "state.json", *case) for command in (review, personas) for case in (
                    ('{"narration": "single"}', "state.json is unreadable"),
                    ('{"narration": {"mode": "single", "narrator": "A"}}',
                     "This book has one narrator: convert it to a multi-voice book first\\.")))):
            with self.subTest(command=command, name=name, content=content):
                before = {**files, "config.json": "{}", "voice_config.json": "{}", name: content}
                for name in os.listdir(self.tmp):
                    path = os.path.join(self.tmp, name)
                    shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
                for name, data in before.items():
                    with open(os.path.join(self.tmp, name), "w", encoding="utf-8") as f:
                        f.write(data)
                run = subprocess.run(
                    [sys.executable, "-B", "-u", os.path.join(paths.APP_DIR, command[0]), *command[1:]],
                    capture_output=True, timeout=120,
                    env={**paths.child_env(), "http_proxy": proxy, "HTTP_PROXY": proxy, "no_proxy": "", "NO_PROXY": "",
                         "ALEXANDRIA_DATA_DIR": self.tmp,
                         "ALEXANDRIA_CONFIG_PATH": os.path.join(self.tmp, "config.json")})
                output = run.stdout.decode("utf-8", "replace")
                self.assertEqual(run.returncode, 1, output)
                self.assertRegex(output, f"(?m)^Error: {error}")
                after = {}
                for name in set(os.listdir(self.tmp)) - {jobs.STAGE_RUN_FILE}:
                    with open(os.path.join(self.tmp, name), encoding="utf-8") as f:
                        after[name] = f.read()
                self.assertEqual(after, before)
        self.assertEqual(requests, [])


XHTML = "application/xhtml+xml"


def _epub(files, manifest, spine, opf="OEBPS/content.opf"):
    """An EPUB whose package is `opf`. files: {path in the zip: content}, manifest: [(id, href, media type)],
    spine: the ids in reading order, or [(id, more attributes)]."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("META-INF/container.xml",
                   '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   f'<rootfiles><rootfile full-path="{opf}"/></rootfiles></container>')
        items = "".join(f'<item id="{i}" href="{href}" media-type="{kind}"/>' for i, href, kind in manifest)
        itemrefs = "".join('<itemref idref="{}" {}/>'.format(*((i, "") if isinstance(i, str) else i)) for i in spine)
        z.writestr(opf, f'<package xmlns="http://www.idpf.org/2007/opf"><manifest>{items}</manifest>'
                        f'<spine>{itemrefs}</spine></package>')
        for path, content in files.items():
            z.writestr(path, content)
    return buffer.getvalue()


def _page(text):
    return f"<html><body><p>{text}</p></body></html>"


def _epub_bytes(body):
    return _epub({"a.html": _page(body)}, [("a", "a.html", XHTML)], ["a"], opf="c.opf")


class UploadTests(unittest.TestCase):
    def upload(self, name, content):
        import app as app_module
        return asyncio.run(app_module.upload_file(app_module.UploadFile(io.BytesIO(content), filename=name)))

    def stored_text(self, result):
        with open(result["path"], encoding="utf-8") as f:
            return f.read()

    def test_failed_text_write_leaves_no_temp_file(self):
        import app as app_module

        def open_on_full_disk(path, mode="r", *args, **kwargs):
            f = open(path, mode, *args, **kwargs)
            if mode == "w" and str(path).endswith(".txt"):
                write = f.write

                def fail_halfway(text):
                    write(text[:len(text) // 2])
                    raise OSError(errno.ENOSPC, "No space left on device")
                f.write = fail_halfway
            return f

        with mock.patch.object(app_module, "open", open_on_full_disk, create=True):
            with self.assertRaises(OSError):
                self.upload("book.epub", _epub_bytes("Some text."))
        self.assertEqual(os.listdir(os.path.join(app_module.UPLOADS_DIR, ".incoming")), [])

    def test_name_that_is_only_an_extension_is_still_converted(self):
        self.assertEqual(self.stored_text(self.upload(".epub", _epub_bytes("Some text."))), "Some text.")
        self.assertEqual(self.stored_text(self.upload(".TXT", b"Some &amp; text.")), "Some & text.")

    def test_epub_text_is_cleaned_like_a_txt(self):
        body = ("Вступ\u00adление.</p><h1>Гла\u00adва 1</h1><p>– Прощай, – ска\u00adзала Астарта и ушла\r\nнавсегда. – "
                "Помни\r\nменя!</p><p>[Картинка: _4.jpg]</p><p>Город &amp;lt;Ур&amp;gt; спал.")
        path = self.upload("book.epub", _epub_bytes(body))["path"]
        with mock.patch.object(generate_script, "_write_script_output") as written, \
                contextlib.redirect_stdout(io.StringIO()):
            generate_script.run_single_speaker(utils.read_book(path), "Narrator", "n", "Russian", 3000)
        entries = written.call_args.args[0]
        self.assertEqual([(e["text"], e.get("structure")) for e in entries],
                         [("Вступление.", None), ("Глава 1", HEADING),
                          ("– Прощай, – сказала Астарта и ушла навсегда. – Помни меня!\n\nГород <Ур> спал.", None)])

    def test_one_narrator_reads_no_line_breaks_or_indents(self):
        """Whatever the width of the file's lines: the same segments. The blocks of the book stay."""
        sentences = [f"Предложение номер {n} стоит\nв этой книге." for n in range(40)]
        plain = "Глава 1\n\nКоротко.\n\n" + " ".join(s.replace("\n", " ") for s in sentences) + "\n\n***\n\nКонец\n\nтут."
        indent = "\n" + " " * 30
        book = (f"Глава 1\n\n\tКоротко.\n\n{' ' * 30}" + indent.join(s.replace("\n", indent) for s in sentences)
                + "\n\n***\n\nКонец\n \nтут.")

        def script(text):
            with mock.patch.object(generate_script, "_write_script_output") as written, \
                    contextlib.redirect_stdout(io.StringIO()):
                generate_script.run_single_speaker(text, "Narrator", "n", "Russian", 100000)
            return written.call_args.args
        entries, _, _, sources, _ = script(book)
        self.assertEqual(entries, script(plain)[0])
        self.assertNotRegex("".join(e["text"].replace("\n\n", "") for e in entries), r"[\n\t]|  ")
        self.assertEqual(entries[-1]["text"], "Конец\n\nтут.")
        self.assertEqual(sources, [value for kind, value in generate_script.book_items(book, 100000, "Russian") if kind == "text"])
        self.assertEqual(text_integrity.book_discrepancies(book, entries, "Russian"), [])

    def test_a_line_break_in_an_epub_paragraph_is_no_blank_line(self):
        def text(body):
            return utils.read_book(self.upload("book.epub", _epub_bytes(body))["path"])
        for line_break in ("\n", "\r\n", "&#13;\n", "&#xD;\n", "&#13;\r\n", "&#13;&#10;", "<br/>", "<br/>\n",
                           "<br/>\r\n    ", "<br/>&#13;\n"):
            with self.subTest(line_break):
                self.assertEqual(text(f"Ветер.</p><p>– Прощай, – сказала Астарта и ушла{line_break}навсегда.</p>\n<p>Город."),
                                 "Ветер.\n– Прощай, – сказала Астарта и ушла\nнавсегда.\n\nГород.")
        for blank_line in ("<br/>\n<br/>\n", "<br/><br/>\n", "<br/>\n</p>\n<p>"):
            with self.subTest(blank_line):
                self.assertRegex(text(f"Ветер.</p><p>Город спал.{blank_line}Наступило утро."),
                                 r"спал\.\n\n+Наступило")


def _read_as_cp1252(text):
    """`text` as a program saves it that takes its UTF-8 for CP1252. The bytes CP1252 has no character
    for stay control characters."""
    return "".join(chr(byte) if byte in (0x81, 0x8d, 0x8f, 0x90, 0x9d) else bytes([byte]).decode("cp1252")
                   for byte in text.encode("utf-8"))


class MojibakeTests(unittest.TestCase):
    """utils.read_book. The punctuation is written in escapes, so that no editor can change it."""
    CLEAN = ("\u201cDon\u2019t go,\u201d said the miller \u2013 he was tired \u2014 and the \u2018guards\u2019 "
             "stayed\u2026")

    def read(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "book.txt")
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            return utils.read_book(path)

    def test_mojibake_repair_injects_nothing(self):
        damaged = _read_as_cp1252(self.CLEAN)
        self.assertIn("Don\u00e2\u20ac\u2122t", damaged)
        self.assertEqual(self.read(damaged), self.CLEAN)
        self.assertFalse(set("#'\"") & set(self.read(damaged)))
        # What some programs make of the last byte.
        self.assertEqual(self.read("Go,\u00e2\u20ac? he said."), "Go,\u201d he said.")
        self.assertEqual(self.read('He \u00e2\u20ac" she.'), "He \u2013 she.")

    def test_clean_text_and_cyrillic_are_unchanged(self):
        for text in (self.CLEAN, "\"Don't,\" he said - #1.", "Ch\u00e2teau? It cost \u20ac5, \u00e2 la carte.",
                     "\u2014 \u00abКуда?\u00bb \u2014 спросила она. \u201eТуда\u201c\u2026 \u2116 5"):
            with self.subTest(text):
                self.assertEqual(self.read(text), text)

    def test_repair_is_idempotent(self):
        repaired = self.read(_read_as_cp1252(self.CLEAN))
        self.assertEqual(self.read(repaired), repaired)


class SourceIdTests(unittest.TestCase):
    def test_source_id_is_the_content_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            ids = []
            for name, content in (("a.txt", b"same"), ("b.txt", b"same"), ("c.txt", b"different")):
                path = os.path.join(tmp, name)
                with open(path, "wb") as f:
                    f.write(content)
                ids.append(utils.source_id(path))
        self.assertEqual(ids[0], ids[1])
        self.assertNotEqual(ids[0], ids[2])
        self.assertRegex(ids[0], r"^[0-9a-f]{16}$")


class ScriptCheckTests(unittest.TestCase):
    SRC = "The first sentence is here. The second sentence is there."

    # CLAUDE CODE: Passages long enough that one changed word is under 5% of their words.
    RU_SRC = ("Он не знал, что ответить, и долго смотрел на тёмные волны за бортом, пока капитан терпеливо ждал "
              "рядом. На горизонте стояли сорок два корабля, и ни один из них не двигался. Матросы молча курили "
              "у мачты, а ветер понемногу стихал над холодной водой.")
    EN_SRC = ("He did not know what to answer, and for a long while he watched the dark waves beyond the rail "
              "while the captain waited patiently beside him. The sailors smoked in silence by the mast, and the "
              "wind slowly died away over the cold water.")

    def differences(self, source, *texts, language=None):
        """(op, source words, reply words) of each difference."""
        src = script_check.words(source)
        out = [w for t in texts for w in script_check.words(t)]
        return [(d["op"], " ".join(src[slice(*d["src"])]), " ".join(out[slice(*d["out"])]))
                for d in script_check.word_differences(src, out, language)]

    def test_grouped_numbers_and_ranges_are_not_reread(self):
        self.assertEqual(script_check.words("40,000 и 40\xa0500, но 5, 100 и 100–200"),
                         ["40 000", "и", "40 500", "но", "5", "100", "и", "100", "200"])
        for source, reply, language in (("40,500 солдат", "сорок пятьсот солдат", "Russian"),
                                        ("1,500 men", "one five hundred men", "English"),
                                        ("1,500 men", "one 500 men", "English"),
                                        ("100–200 солдат", "сто тысяч двести солдат", "Russian"),
                                        ("5–100 человек", "пять тысяч сто человек", "Russian"),
                                        ("5, 100", "пять тысяч сто", "Russian"),
                                        ("40,000 солдат", "40000 солдат", "Russian")):
            with self.subTest(source=source, reply=reply):
                self.assertTrue(self.differences(source, reply, language=language))
        for source, reply in (("40,500 солдат", "сорок тысяч пятьсот солдат"), ("100–200 солдат", "сто – двести солдат"),
                              ("5, 100", "пять, сто"), ("40,000 солдат", "40 000 солдат")):
            with self.subTest(source=source, reply=reply):
                self.assertEqual(self.differences(source, reply, language="Russian"), [])

    def test_digit_groups_equal_the_same_groups_as_separate_words(self):
        for one, other in (("40\n000", "40 000"), ("40\u2009000", "40 000"), ("40  000", "40 000"),
                           ("...40 000", "…40 000"), ("5, 100, 200", "5 100 200"), ("5–100", "5 100"),
                           ("5, 100 200", "5 100, 200")):
            for source, reply in ((one, other), (other, one)):
                with self.subTest(source=source, reply=reply):
                    self.assertEqual(self.differences(f"Их {source} тут.", f"Их {reply} тут.", language="Russian"), [])
        for source, reply in (("5 100", "5 200"), ("5 100", "100, 5"), ("5, 100, 200", "5 100"), ("40,000", "40 0 00")):
            with self.subTest(source=source, reply=reply):
                self.assertTrue(self.differences(source, reply, language="Russian"))

    def test_a_number_split_between_two_entries_is_no_difference(self):
        entries = _entries("Их 5", "100 тысяч.")
        self.assertEqual(script_check.text_problems("Их 5 100 тысяч.", entries, "Russian"), [])
        self.assertEqual(self.differences("Их 5\n100 тысяч.", "Их 5 100 тысяч.", language="Russian"), [])

    def test_a_long_run_of_numbers_is_compared(self):
        numbers = [str(n) for n in range(1001, 1201)]
        read = ref_check.spell_numbers(", ".join(numbers), "Russian")
        self.assertEqual(self.differences(", ".join(numbers), read, language="Russian"), [])

    def test_a_number_too_long_to_read_equals_only_itself(self):
        number = "1" * 400
        for language in ("Russian", "English"):
            with self.subTest(language=language):
                for long in ("1" * 36, number):
                    self.assertEqual(self.differences(f"Код {long}.", f"Код {long}.", language=language), [])
                    self.assertTrue(self.differences(f"Код {long}.", "Код один.", language=language))
        # Beyond int()'s digit limit.
        long = "1" * 4301
        for language in ("Russian", "English"):
            with self.subTest(language=language, digits=len(long)):
                self.assertEqual(ref_check.spell_numbers(long, language).strip(), long)
                self.assertTrue(self.differences(f"Код {long}.", "Код один.", language=language))

    def test_restored_entry_after_a_number_split_between_entries(self):
        source = [{"speaker": "A", "text": "Их было 5", "instruct": "a"},
                  {"speaker": "B", "text": "100 тысяч, не меньше, а может и больше.", "instruct": "b"},
                  {"speaker": "C", "text": "Да ну!", "instruct": "c"}]
        entries, restored = script_check.restore_missing_text(
            " ".join(e["text"] for e in source), source[:2], "Russian", source_entries=source)
        self.assertEqual(restored, ["Да ну!"])
        self.assertEqual(entries[-1], source[2])

    def test_lost_entry_is_restored_when_a_number_joins_it_to_its_neighbour(self):
        source = [{"speaker": "A", "text": "Их 5", "instruct": "a"}, {"speaker": "B", "text": "100 тысяч", "instruct": "b"}]
        joined = " ".join(e["text"] for e in source)
        for kept, lost in ((0, 1), (1, 0)):
            with self.subTest(lost=lost):
                entries, restored = script_check.restore_missing_text(joined, [source[kept]], "Russian",
                                                                     source_entries=source)
                self.assertEqual(restored, [source[lost]["text"]])
                self.assertEqual(entries, source)

    def test_a_word_lost_after_a_number_split_between_entries_is_restored(self):
        source = [{"speaker": "A", "text": "Всего 5", "instruct": "a"},
                  {"speaker": "B", "text": "100 тысяч", "instruct": "b"}]
        entries, restored = script_check.restore_missing_text(
            "Всего 5 100 тысяч", _entries("Всего 5 100"), "Russian", source_entries=source)
        self.assertEqual(restored, ["тысяч"])
        self.assertEqual(entries[-1], {"speaker": "B", "text": "тысяч", "instruct": "b"})

    def test_dropped_speech_is_not_restored(self):
        source = "Он вошёл в зал.\n\n– Где Ясарик?\n\nНикто не ответил."
        reply = _entries("Он вошёл в зал.", "Никто не ответил.")
        self.assertEqual(script_check.restore_missing_text(source, reply, "Russian"), (reply, []))
        self.assertEqual(script_check.text_problems(source, reply, "Russian"), ["missing words: 'Где Ясарик'"])

    def test_only_narration_outside_quotes_is_restored(self):
        cases = (
            ("speech later in a dialogue paragraph", "– Где Ясарик? – сразу спросил Вальдор. – Отвечай!",
             ("Где Ясарик?", "сразу спросил Вальдор.")),
            ("a sentence of a quoted speech", 'He turned. "Go now. Do not look back. Run," she said.',
             ('He turned. "Go now.', 'Run," she said.')),
            ("a sentence of a speech in guillemets", "Он встал. «Иди. Не оглядывайся. Беги», – велела она.",
             ("Он встал. «Иди.", "Беги», – велела она.")),
            ("an attribution and the next speech", "– Где Ясарик? – сразу спросил Вальдор.\n\n– Погиб.",
             ("Где Ясарик?",)),
            ("narration and a quoted title", "Он пришёл. Его звали «Аквила». Все ушли.",
             ("Он пришёл.", "Все ушли.")),
        )
        for name, source, texts in cases:
            with self.subTest(name):
                reply = _entries(*texts)
                self.assertEqual(script_check.restore_missing_text(source, reply, "Russian"), (reply, []))
                self.assertTrue(script_check.text_problems(source, reply, "Russian"))

    def test_dropped_narration_paragraphs_are_restored(self):
        source = "Ветер стих.\n\nНад крышами поднимался дым.\n\nГород &lt;Ур&gt; спал.\n\nНаступило утро."
        entries, restored = script_check.restore_missing_text(
            source, _entries("Ветер стих.", "Наступило утро."), "Russian")
        self.assertEqual(restored, ["Над крышами поднимался дым.", "Город <Ур> спал."])
        self.assertEqual(script_check.text_problems(source, entries, "Russian"), [])

    ATTRIBUTION = "– Где Ясарик? – сразу спросил Вальдор."

    def restored(self, source, dropped):
        """The texts restored for a reply that copies `source` without `dropped`."""
        reply = _entries(*[t for t in source.split(dropped) if script_check.words(t)])
        return script_check.restore_missing_text(source, reply, "Russian")[1]

    def assert_only_the_attribution_is_restored(self, paragraph, speech, separator="\n"):
        source = paragraph + separator + self.ATTRIBUTION
        self.assertIn(speech, source)
        self.assertEqual(self.restored(source, speech), [])
        self.assertEqual(self.restored(source, "сразу спросил Вальдор."), ["сразу спросил Вальдор."])

    def test_speech_in_hard_wrapped_lines_is_not_restored(self):
        paragraph = ('"I do not want it, and I do\nnot care to know it. Leave this house at once and\n'
                     'never come back."')
        self.assert_only_the_attribution_is_restored(paragraph, "Leave this house at once and\nnever come back.",
                                                     separator="\n\n")
        # A wrapped paragraph is its blank-line block: one entry, also for a restored one.
        source = "Ветер гнал по улицам\nпепел и обрывки\nзнамён.\n\nГород\nспал."
        self.assertEqual(self.restored(source, "Ветер гнал по улицам\nпепел и обрывки\nзнамён."),
                         ["Ветер гнал по улицам пепел и обрывки знамён."])
        # Without blank lines the paragraphs of a wrapped text are unknown.
        source = "Ветер гнал по улицам\nпепел и обрывки\nзнамён.\n" + self.ATTRIBUTION
        self.assertEqual(self.restored(source, "сразу спросил Вальдор."), [])

    def test_a_wrapped_block_with_several_paragraphs_is_trusted_nowhere(self):
        attribution = "– Стой, – сказал он и\nзамолчал."
        part = "\n\n".join([
            "Ветер гнал по улицам\nпепел и обрывки\nзнамён.",
            "– Где он?\n– Уходи прочь.\n– Нет, – ответил он и\nотвернулся.",
            "Стражи молча стояли у\nворот.\n    Никто не уйдёт отсюда.\nСолнце село.",
            attribution,
        ])
        for dropped in ("– Уходи прочь.", "Никто не уйдёт отсюда."):
            with self.subTest(dropped=dropped):
                self.assertEqual(self.restored(part, dropped), [])
        self.assertEqual(self.restored(part, "сказал он и\nзамолчал."), ["сказал он и замолчал."])
        # A zero-width character does not hide the dash that starts a line.
        hidden = part.replace("\n– Уходи", "\n\u200b– Уходи")
        self.assertEqual(self.restored(hidden, "Уходи прочь."), [])

    def test_speech_after_an_unknown_dash_is_not_restored(self):
        for dash in ("-", "\u2015 ", "\u2212 "):
            with self.subTest(dash=dash):
                self.assert_only_the_attribution_is_restored(f"Он вошёл.\n{dash}Где он?\nВсе молчали.",
                                                             f"{dash}Где он?")
        # Zero-width characters and a BOM do not hide a dash.
        for mark in ("\u200b", "\ufeff"):
            with self.subTest(mark=mark):
                self.assert_only_the_attribution_is_restored(f"Он вошёл.\n{mark}– Где он?\nВсе молчали.", "Где он?")
                self.assertEqual(self.restored(f"{mark}– Погиб, – сказал он тихо.", "сказал он тихо."),
                                 ["сказал он тихо."])

    def test_invisible_characters_do_not_change_the_marks(self):
        clean = ("Он вошёл в дом.\n– Где он? – спросил он тихо. – Уходи прочь.\n"
                 "Он подумал: «Никто не уйдёт». Солнце село.")
        for mark in ("\u00ad", "\u200b", "&shy;"):
            with self.subTest(mark=ascii(mark)):
                # Inside every longer word, before and after a dash and a quotation mark.
                source = re.sub(r"(\w\w)(?=\w\w)", rf"\1{mark}", clean)
                source = re.sub("[–«»]", rf"{mark}\g<0>{mark}", source)
                self.assertIn(f"во{mark}шёл", source)
                marks, values = script_check.book_marks(source, "Russian"), []
                chars = [i for i, char in enumerate(source) if not char.isspace()]
                self.assertEqual(len(marks), len(chars))
                hidden = {i for m in re.finditer(mark, source) for i in range(*m.span())}
                self.assertEqual([value for i, value in zip(chars, marks) if i not in hidden],
                                 script_check.book_marks(clean, "Russian"))
                dropped = source[source.index(f"сп{mark}ро"):source.index(f" {mark}–{mark} Ух")]
                self.assertEqual(self.restored(source, dropped), ["спросил он тихо."])
                self.assertEqual(self.restored(source, source[source.index("Ух"):source.index("\nОн по")]), [])

    REPAIR_SRC = ("– Где Ясарик? – сразу спросил Вальдор. – Отвечай!\n\n– Диоклетиан погиб у врат, его не спас даже "
                  "золотой щит, – тихо ответил Зефон.\n\nОни шли священным и одобренным путями, а над ними, ёжась от "
                  "холода, кружили 42 чёрные птицы. Город спал, и никто из стражей не слышал, как медленно открылись "
                  "ворота и как ветер гнал по пустым улицам пепел сожжённых знамён. К утру всё стихло.")
    REPAIR_ENTRIES = (("ВАЛЬДОР", "Где Ясарик?"), ("NARRATOR", "сразу спросил Вальдор."), ("ВАЛЬДОР", "Отвечай!"),
                      ("ЗЕФОН", "Диоклетиан погиб у врат, его не спас даже золотой щит,"),
                      ("NARRATOR", "тихо ответил Зефон."),
                      ("NARRATOR", REPAIR_SRC.split("\n\n")[2]))

    def repaired(self, *changes):
        """(reply, repair_changed_words of it): REPAIR_ENTRIES with each (old, new) text replaced."""
        reply = [{"speaker": speaker, "text": text, "instruct": "i"} for speaker, text in self.REPAIR_ENTRIES]
        for old, new in changes:
            [entry] = [e for e in reply if old in e["text"]]
            entry["text"] = entry["text"].replace(old, new, 1)
        before = json.dumps(reply)
        out = script_check.repair_changed_words(self.REPAIR_SRC, reply, "Russian")
        self.assertEqual(json.dumps(reply), before, "the reply itself is changed")
        return reply, out

    def test_changed_words_inside_an_entry_are_put_back(self):
        original = [{"speaker": speaker, "text": text, "instruct": "i"} for speaker, text in self.REPAIR_ENTRIES]
        for name, book, reply in (("a corrected misprint", "путями", "путям"), ("a number", "42", "43"),
                                  ("a negation", "не спас", "ни спас"), ("as the book writes it", "ёжась", "ежатся"),
                                  ("a name at an entry's start", "Диоклетиан", "Диоклетиана"),
                                  ("a name at an entry's end", "Зефон", "Зефрон"),
                                  ("the chunk's last word", "стихло", "затихло"),
                                  ("three words in a row", "из стражей не", "среди стражников ни")):
            with self.subTest(name):
                _, (entries, repairs) = self.repaired((book, reply))
                self.assertEqual(entries, original)
                self.assertEqual(sum(len(script_check.words(new)) for _, new in repairs),
                                 1 if name != "three words in a row" else 3)
        _, (entries, repairs) = self.repaired(("путями", "путям"), ("Диоклетиан", "Диоклетиана"))
        self.assertEqual((entries, repairs), (original, [("Диоклетиана", "Диоклетиан"), ("путям", "путями")]))

    def test_other_differences_are_not_repaired(self):
        for name, *changes in (
                ("one word for three", ("из стражей не", "ничего")),
                ("one word for two", ("Город спал", "Засыпал")),
                ("four words in a row", ("никто из стражей не", "все кроме стражников ни")),
                ("beside a dropped word", ("Город спал, и никто", "Город спит никто")),
                ("a dropped word", ("его не спас", "его спас")),
                ("an added word", ("Город спал", "Город уже спал")),
                ("across the border of two entries", ("щит,", "щиты,"), ("тихо ответил", "громко ответил")),
                ("a whole entry", ("Отвечай!", "Отвечайте!")),
                # The speech would get the narrator's word.
                ("a dropped attribution beside an added word", ("Где Ясарик?", "Где Ясарик теперь?"),
                 ("сразу спросил Вальдор.", "спросил Вальдор.")),
                # Four words of 65: more than 5%.
                ("too many words", ("путями", "путям"), ("спал", "уснул"), ("пепел", "пыль"), ("утру", "ночи"))):
            with self.subTest(name):
                reply, (entries, repairs) = self.repaired(*changes)
                self.assertEqual((entries, repairs), (reply, []))
                self.assertTrue(text_problems(self.REPAIR_SRC, entries, "Russian"))

    def test_narration_is_not_put_into_a_speech(self):
        # The reply dropped "сразу спросил Вальдор" and has three other words there, all in one speech.
        reply = [{"speaker": "ВАЛЬДОР", "text": "Где Ясарик? Говори мне быстро. Отвечай!", "instruct": "i"},
                 *({"speaker": speaker, "text": text, "instruct": "i"} for speaker, text in self.REPAIR_ENTRIES[3:])]
        self.assertEqual(script_check.repair_changed_words(self.REPAIR_SRC, reply, "Russian"), (reply, []))

    def test_words_that_are_not_surely_narration_are_put_back_one_at_a_time(self):
        # The marks prove nothing in the first paragraph, whose dashes have no spaces.
        speech, quotation = "Замолчи, сказал Вальдор. Игнатум на марше.", "Он крикнул «Стой» и ушёл."
        narration = self.REPAIR_SRC.split("\n\n")[2]
        source = "\n\n".join(["–Замолчи,– сказал Вальдор. –Игнатум на марше.", quotation, narration])
        for name, book, reply, put_back in (
                ("a dropped attribution and as many added words", "сказал Вальдор", "прошу тебя", False),
                ("two words", "Игнатум на", "Игнатиус в", False),
                ("one word", "Игнатум", "Игнатиус", True),
                ("a word of narration and one of a quotation", "крикнул «Стой", "кричал «Стоять", False),
                ("one word of a quotation", "Стой", "Стоять", True)):
            with self.subTest(name):
                entries = [{"speaker": speaker, "text": text.replace(book, reply), "instruct": "i"}
                           for speaker, text in (("ВАЛЬДОР", speech), ("NARRATOR", quotation), ("NARRATOR", narration))]
                fixed, repairs = script_check.repair_changed_words(source, entries, "Russian")
                self.assertEqual(repairs, [(reply, book)] if put_back else [])
                self.assertEqual(bool(text_problems(source, fixed, "Russian")), not put_back)

    def test_repaired_replies_have_the_words_of_the_source(self):
        rng = random.Random(4)

        def word(letters, capital=False):
            text = "".join(rng.choice(letters) for _ in range(rng.randint(2, 8)))
            return text.capitalize() if capital else text
        for case in range(150):
            texts = [[word("абвгдеёжз", n == 0) for n in range(rng.randint(3, 12))] for _ in range(rng.randint(5, 25))]
            total = sum(map(len, texts))
            texts[0][1] = "42"
            changed, left = [list(text) for text in texts], int(0.05 * total)
            for text in rng.sample(changed, min(len(changed), left)):
                size = min(rng.randint(1, 3), left, len(text) - 1)
                at = rng.randint(0, len(text) - size)
                # Letters that the source does not have, and no change on both sides of a border.
                if size and not (at == 0 and text is not changed[0]):
                    text[at:at + size] = [word("клмнопрст") for _ in range(size)]
                    left -= size

            def written(text):
                return " ".join(text[:2]) + ", – " + " ".join(text[2:]) + "."
            source = "\n\n".join(map(written, texts))
            entries, repairs = script_check.repair_changed_words(source, _entries(*map(written, changed)), "Russian")
            with self.subTest(case=case):
                self.assertEqual(entries, _entries(*map(written, texts)))
                self.assertEqual(sum(len(script_check.words(new)) for _, new in repairs), int(0.05 * total) - left)

    def test_speech_in_an_unknown_quotation_style_is_not_restored(self):
        cases = (
            ("single quotes", "He said, ‘Go now. Do not look back. Run.’", "Do not look back."),
            ("straight single quotes", "He said, 'Go now. Do not look back. Run.'", "Do not look back."),
            ("corner brackets", "He said. 「Go now. Do not look back. Run.」", "Do not look back."),
            ("backticks", "He said, `Go now. Do not look back. Run.`", "Do not look back."),
            ("acute accents", "He said, ´Go now. Do not look back. Run.´", "Do not look back."),
            ("Spanish dashes", "—¿Dónde está? —preguntó él—. Responde ahora.", "Responde ahora."),
        )
        for name, paragraph, speech in cases:
            with self.subTest(name):
                self.assert_only_the_attribution_is_restored(paragraph, speech)
        # Nothing closes the last mark of German guillemets, so the next paragraph is not trusted either.
        self.assert_only_the_attribution_is_restored("Er rief. »Geh. Schau nicht zurück. Lauf.«", "Schau nicht zurück.",
                                                     separator="\nAlles schwieg.\n")
        # Apostrophes and hyphens of words are no marks.
        self.assertEqual(self.restored("Из-за O’Нила и Jones' собак.\nГород спал.", "Город спал."), ["Город спал."])

    def test_speech_after_an_unbalanced_quote_is_not_restored(self):
        for paragraph in ('He was 6\'2" tall. "Go now," he said.', 'He was 6\'2" tall. "Go now," she was 6\'0" too.'):
            with self.subTest(paragraph=paragraph):
                self.assert_only_the_attribution_is_restored(paragraph, "Go now,")

    def assert_restored(self, source, restored, rejected):
        """Of `source` each text of `restored` is put back when a reply drops it, none of `rejected`."""
        for texts, expected in ((restored, True), (rejected, False)):
            for text in texts:
                with self.subTest(source=source, dropped=text):
                    self.assertEqual(self.restored(source, text), [text] if expected else [])

    def test_the_middle_of_a_quotation_over_several_paragraphs_is_not_restored(self):
        for opening, closing in ("«»", "„“", "„”", "“”"):
            for again in ("", opening):     # paragraphs may open the quotation again
                self.assert_restored(
                    f"Он прочёл письмо.\n\n{opening}Дорогой друг, я пишу тебе из крепости.\n\n"
                    f"Здесь холодно.\n\n{again}Мы ждём весны, корабль цел.\n\nПрощай{closing}.\n\n"
                    f"Он сложил лист.\n\nГород спал.",
                    ["Он прочёл письмо.", "Он сложил лист.", "Город спал."], ["Здесь холодно.", "Мы ждём весны,"])
        self.assert_restored("«Друг, я пишу тебе.\nКорабль «Аквила» ушёл.\nПрощай».\nОн сложил лист.",
                             ["Он сложил лист."], ["Корабль", "Прощай"])
        self.assert_restored("Он прочёл письмо.\n«Друг, вот слова „короля.\nИди на север.\nИ молчи“.\nПрощай навек.\n"
                             "Твой брат».\nОн сложил лист.",
                             ["Он прочёл письмо.", "Он сложил лист."], ["Иди на север.", "Прощай навек."])

    def test_text_after_a_quotation_that_nothing_closes(self):
        # The next paragraph without quotation marks can belong to it, the later ones are narration.
        self.assert_restored("Город спал.\n\n«Дорогой друг, я пишу тебе.\n\nЗдесь холодно.\n\nОн сложил лист.",
                             ["Город спал.", "Он сложил лист."], ["Здесь холодно."])
        self.assert_restored("Он сел к столу. «Друг, я пишу тебе.\n\nГород «Терра» спал.\n\nЗдесь холодно.\n\nОн ушёл.",
                             ["Он ушёл."], ["Он сел к столу.", "Здесь холодно."])
        self.assert_restored("«Друг, я пишу тебе.\nКорабль «Аквила» ушёл.\nЗдесь холодно.\nОн сложил лист.",
                             ["Он сложил лист."], ["Здесь холодно."])

    def test_a_paragraph_broken_in_the_middle_of_a_sentence_is_not_restored(self):
        whole = "\n".join(f"Наступил день номер {n}. Часовые сменились у ворот." for n in range(3, 43))
        source = f"{whole}\n– Я видел, как он\nушёл на север. Ищи его там.\nГород спал."
        self.assert_restored(source, ["Город спал."],
                             ["Ищи его там."])
        self.assert_restored(f"{whole}\nОн долго шёл и\nдумал о доме.\n\nгород спал.", ["город спал."], ["думал о доме."])

    def test_a_letter_that_lowers_to_two_characters(self):
        text = "Он видел İstanbul вчера."
        self.assertEqual(len(script_check.word_spans(text)), len(script_check.words(text)))
        self.assertEqual([text[a:b] for a, b in script_check.word_spans(text)], ["Он", "видел", "İstanbul", "вчера"])
        self.assertEqual(script_check.text_problems(text, _entries("Он видел İstanbul."), "Russian"),
                         ["missing words: 'вчера'"])

    def test_english_repeated_reordered_and_changed_number(self):
        first, second = "He did not know what to answer.", "The sailors smoked in silence by the mast."
        source = f"{first} {second} The captain counted 42 ships on the horizon before the night fell."
        read = source.replace("42", "forty-two")
        self.assertEqual(self.differences(source, read, language="English"), [])
        self.assertEqual(self.differences(source, source.replace("42", "forty-three"), language="English"),
                         [("changed", "42", "forty three")])
        repeated = self.differences(source, read.replace(second, f"{second} {second}"), language="English")
        self.assertEqual([op for op, _, _ in repeated], ["extra"])
        swapped = read.replace(first, "@").replace(second, first).replace("@", second)
        self.assertTrue(self.differences(source, swapped, language="English"))

    def test_the_same_reading_twice_far_apart(self):
        src = "– 40 минут до старта, капитан Вальдор! – 30. – Сорок минут до старта, капитан Вальдор!"
        reply = "Сорок минут до старта, капитан Вальдор! Тридцать. Сорок минут до старта, капитан Вальдор!"
        self.assertEqual(self.differences(src, reply, language="Russian"), [])

    def test_a_part_over_the_alignment_limit_reports_its_changes(self):
        source = "a b c d e f g h i j k l m n o p"
        with mock.patch.object(script_check, "_MAX_ALIGN_CELLS", 4):
            self.assertEqual(self.differences(source, "a x c d e f g h i j k l y n o p"),
                             [("changed", "b", "x"), ("changed", "m", "y")])
            self.assertEqual(self.differences("a b c d", "w x y z"), [("changed", "a b c d", "w x y z")])

    def test_an_equal_part_over_the_alignment_limit_is_no_difference(self):
        # "d d d d" stands between anchors: its own 4-word run is in each list many times.
        middle = "p q r s " + "d " * 10 + "t u v w"
        with mock.patch.object(script_check, "_MAX_ALIGN_CELLS", 4):
            self.assertEqual(self.differences(f"m {middle} n", f"k {middle} o"),
                             [("changed", "m", "k"), ("changed", "n", "o")])

    def test_a_moved_passage_is_reported(self):
        text = [f"w{i}" for i in range(1000)]
        moved = text[:100] + text[300:700] + text[100:300] + text[700:]
        differences = script_check.word_differences(text, moved, None)
        self.assertEqual([(d["op"], d["src"], d["out"]) for d in differences],
                         [("missing", [100, 300], [100, 100]), ("extra", [700, 700], [500, 700])])

    def test_one_missing_negation_is_a_difference(self):
        self.assertEqual(self.differences(self.RU_SRC, self.RU_SRC.replace("Он не знал", "Он знал")),
                         [("missing", "не", "")])
        self.assertEqual(self.differences(self.EN_SRC, self.EN_SRC.replace("did not", "did")),
                         [("missing", "not", "")])

    def test_changed_number_and_word_are_differences(self):
        self.assertEqual(self.differences(self.RU_SRC, self.RU_SRC.replace("сорок два", "сорок три")),
                         [("changed", "два", "три")])
        self.assertEqual(self.differences(self.EN_SRC, self.EN_SRC.replace("did not", "did now")),
                         [("changed", "not", "now")])

    def test_repeated_and_reordered_passages_are_differences(self):
        first, second = "На горизонте стояли сорок два корабля, и ни один из них не двигался.", \
            "Матросы молча курили у мачты, а ветер понемногу стихал над холодной водой."
        repeated = self.differences(self.RU_SRC, self.RU_SRC.replace(first, f"{first} {first}"))
        self.assertEqual([op for op, _, _ in repeated], ["extra"])
        swapped = self.RU_SRC.replace(first, "@").replace(second, first).replace("@", second)
        self.assertIn([op for op, _, _ in self.differences(self.RU_SRC, swapped)],
                      (["missing", "extra"], ["extra", "missing"], ["changed", "changed"]))

    def test_short_entries_count(self):
        src = "– Где Ясарик? – сразу спросил Вальдор."
        self.assertEqual(self.differences(src, "Где Ясарик?"), [("missing", "сразу спросил вальдор", "")])
        self.assertEqual(script_check.text_problems(src, _entries("Где Ясарик?"), "Russian"),
                         ["missing words: 'сразу спросил Вальдор'"])

    def test_word_boundaries_are_not_differences(self):
        self.assertEqual(self.differences("Он делился с людьмилекарствами.", "Он делился с людьми лекарствами."), [])
        self.assertEqual(self.differences("Он делился с людьми лекарствами.", "Он делился с людьмилекарствами."), [])
        self.assertEqual(self.differences("Главный посылWarhammer 40,000всегда ясен.",
                                          "Главный посыл Warhammer 40,000 всегда ясен."), [])

    def test_digits_read_as_words(self):
        src = "– 40! – крикнул он."
        self.assertEqual(self.differences(src, "Сорок! крикнул он.", language="Russian"), [])
        self.assertEqual(self.differences("Сорок! крикнул он.", src, language="Russian"), [])
        self.assertEqual(self.differences(src, "Сорока! крикнул он.", language="Russian"),
                         [("changed", "40", "сорока")])
        self.assertEqual(self.differences(src, "Сорок! крикнул он."), [("changed", "40", "сорок")])
        self.assertEqual(self.differences("It cost 40,000 credits.", "It cost forty thousand credits.",
                                          language="English"), [])
        self.assertEqual(self.differences("Их было 40,000 тогда.", "Их было сорок ноль ноль ноль тогда.",
                                          language="Russian"), [("changed", "40 000", "сорок ноль ноль ноль")])

    def test_a_change_beside_an_allowed_part_is_reported_alone(self):
        self.assertEqual(self.differences("Он с людьмилекарствами шёл домой.", "Он с людьми лекарствами пошёл домой.",
                                          language="Russian"), [("changed", "шел", "пошел")])
        self.assertEqual(self.differences("Он шёл людьмилекарствами.", "Он пошёл людьми лекарствами."),
                         [("changed", "шел", "пошел")])
        self.assertEqual(self.differences("Там было 40 боевых кораблей.", "Там было сорок кораблей.",
                                          language="Russian"), [("missing", "боевых", "")])
        self.assertEqual(self.differences("Там было 40 кораблей.", "Там было целых сорок кораблей.",
                                          language="Russian"), [("extra", "", "целых")])
        self.assertEqual(script_check.text_problems("Там было 40 боевых кораблей.",
                                                    _entries("Там было сорок кораблей."), "Russian"),
                         ["missing words: 'боевых'"])

    def test_a_number_and_its_reading_side_by_side(self):
        # The words of the reading equal the book's next words, which the alignment matches first.
        src = "– 40! Сорок? – переспросил он."
        self.assertEqual(self.differences(src, "Сорок! Сорок? переспросил он.", language="Russian"), [])
        self.assertEqual(self.differences("– 100 000! Сто тысяч? – переспросил он.",
                                          "Сто тысяч! Сто тысяч? переспросил он.", language="Russian"), [])

    def test_repetition_the_book_has(self):
        src = "– Дом! Дом! – Ему было много лет, и он помнил каждый из этих долгих лет службы на Марсе."
        rest = "Ему было много лет, и он помнил каждый из этих долгих лет службы на Марсе."
        self.assertEqual(script_check.text_problems(src, _entries("Дом!", "Дом!", rest), "Russian"), [])
        self.assertEqual(self.differences(src, "Дом!", rest), [("missing", "дом", "")])

    def test_numbers_keep_their_punctuation(self):
        for number, reply in (("1.5", "15"), ("1,5", "15"), ("10-12", "1012")):
            with self.subTest(number=number):
                differences = self.differences(f"Длина была {number} метра.", f"Длина была {reply} метра.",
                                               language="Russian")
                self.assertEqual(len(differences), 1, differences)

    def test_markup_and_punctuation_are_not_differences(self):
        self.assertEqual(script_check.text_problems(self.MARKUP_SRC, _entries(
            "«Дом», произнёс голос.", "«Дом», произнёс голос.",
            "Керия и Вароника Сюлат разговаривают на языке жестов."), "Russian"), [])
        self.assertEqual(script_check.text_problems('Он сказал "да" — и ушёл.',
                                                    _entries("Он сказал «да» – и ушел."), "Russian"), [])

    def test_problems_quote_the_book_and_are_bounded(self):
        src = "&lt;Дом,&gt;произнёс Голос. Конец."
        self.assertEqual(script_check.text_problems(src, _entries("Дом, сказал голос. Конец."), "Russian"),
                         ["changed words: 'произнёс' -> 'сказал'"])
        long = " ".join(["Слово"] * 50)
        self.assertEqual(script_check.text_problems("Начало.", _entries("Начало.", long), None),
                         [f"words not in the source: '{long[:80]}'"])
        src = " ".join(f"начало{i} лишнее конец{i} а б в г д" for i in range(15))
        self.assertEqual(len(script_check.text_problems(src, _entries(src.replace("лишнее ", "")), None)),
                         script_check.MAX_FEEDBACK_PROBLEMS)

    def test_faithful_split_is_accepted(self):
        self.assertEqual(text_problems(self.SRC, _entries("The first sentence is here.",
                                                          "The second sentence is there."), "English"), [])

    def test_lost_sentence_is_rejected(self):
        self.assertEqual(text_problems(self.SRC, _entries("The first sentence is here."), "English"),
                         ["missing words: 'The second sentence is there'"])

    def test_same_length_different_words_are_rejected(self):
        self.assertTrue(text_problems(self.SRC, _entries("Some other words stand here now. And more of them appear."),
                                      "English"))

    # Real lines of a RuLit .txt book: escaped angle brackets, a mistyped entity and an image marker.
    MARKUP_SRC = ("&lt;Дом,&gt;произнёс голос. &lt;Дом,&ggt;произнёс голос.\n"
                  "[Картинка: _4.jpg] \n Керия и Вароника Сюлат разговаривают на языке жестов.")

    def test_html_entities_and_image_markers_are_not_words(self):
        # The LLM writes the decoded text and leaves the marker out; that is a faithful reply.
        self.assertEqual(text_problems(self.MARKUP_SRC, _entries(
            "«Дом», произнёс голос.", "«Дом», произнёс голос.",
            "Керия и Вароника Сюлат разговаривают на языке жестов."), "Russian"), [])
        self.assertEqual(script_check.words("caf&eacute; &#1044;ом"), ["café", "дом"])
        spans = script_check.word_spans(self.MARKUP_SRC)
        self.assertEqual([self.MARKUP_SRC[a:b] for a, b in spans[:4]], ["Дом", "произнёс", "голос", "Дом"])
        self.assertEqual(len(spans), len(script_check.words(self.MARKUP_SRC)))
        self.assertEqual(self.MARKUP_SRC[spans[6][0]:spans[6][1]], "Керия")

    def test_invisible_characters_are_read_as_nothing(self):
        for mark in (*"\u00ad\u200b\u200c\u200d\u2060\ufeff", "&shy;", "&#8203;", "\u00ad&zwj;\u200b"):
            with self.subTest(mark=ascii(mark)):
                src = f"{mark}Он не{mark}ве{mark}роятно тих{mark}, 4{mark}2 &lt;До{mark}м&gt;"
                self.assertEqual(script_check.words(src), ["он", "невероятно", "тих", "42", "дом"])
                self.assertEqual([src[a:b] for a, b in script_check.word_spans(src)],
                                 ["Он", f"не{mark}ве{mark}роятно", "тих", f"4{mark}2", f"До{mark}м"])
                self.assertEqual(script_check.strip_markup(src), "Он невероятно тих, 42 <Дом>")
                self.assertEqual(text_problems(src, _entries("Он невероятно тих, 42 «Дом»"), "Russian"), [])
        # Also inside markup.
        src = "[Кар\u00adтин\u00adка: _1.jpg] Дом &a\u00admp; сад"
        self.assertEqual([src[a:b] for a, b in script_check.word_spans(src)], ["Дом", "сад"])

    def test_words_glued_across_scripts_or_digits_are_split(self):
        # Real line of a RuLit .txt book: italics were dropped with the spaces around them.
        src = "Главный посылWarhammer 40,000всегда заключался в том, что человечество уничтожало само себя."
        self.assertEqual(text_problems(src, _entries(
            "Главный посыл Warhammer 40,000 всегда заключался в том, что человечество уничтожало само себя."),
            "Russian"), [])
        self.assertEqual(script_check.words("посылWarhammer 40,000всегда"),
                         ["посыл", "warhammer", "40 000", "всегда"])
        self.assertEqual([src[a:b] for a, b in script_check.word_spans(src)][1:5],
                         ["посыл", "Warhammer", "40,000", "всегда"])

    def test_strip_markup_cleans_an_uploaded_text(self):
        self.assertEqual(script_check.strip_markup(self.MARKUP_SRC),
                         "<Дом,>произнёс голос. <Дом, произнёс голос.\n \n Керия и Вароника Сюлат разговаривают на языке жестов.")
        self.assertEqual(script_check.strip_markup("Plain text & more."), "Plain text & more.")

    def test_repeated_entry_is_rejected(self):
        self.assertTrue(text_problems(self.SRC, _entries("The first sentence is here.", "The first sentence is here.",
                                                         "The second sentence is there."), "English"))

    # Real passages of a RuLit .txt book. The script kept each speech in the narrator entry
    # and read it again as a short character entry.
    REPEAT_SRC = ("Он вспомнил, как Император провёл рукой в перчатке по развеваемым ветром волосам, убирая их "
                  "со Своего смуглого лица. Ветер теребил гребни на шлемах Громовых Воинов.\n"
                  "– Сагиттар, – произнёс Император голосом, который перекрыл гул брони. Сагиттар, чей шлем "
                  "украшал расправивший крылья орёл, повернулся к своему сеньору:\n"
                  "– Да, да, – Лэнд махнул рукой Кровавому Ангелу замолчать. – Шахты – опасные места, где часто "
                  "происходят утечки природного газа. Даже устойчивые сервиторы могут пострадать.")

    def test_speech_read_twice_as_a_short_entry_is_rejected(self):
        entries = [
            {"speaker": "NARRATOR", "text": "Он вспомнил, как Император провёл рукой в перчатке по развеваемым "
                                            "ветром волосам, убирая их со Своего смуглого лица. Ветер теребил "
                                            "гребни на шлемах Громовых Воинов. – Сагиттар, – произнёс Император "
                                            "голосом, который перекрыл гул брони."},
            {"speaker": "ИМПЕРАТОР", "text": "Сагиттар,"},
            {"speaker": "NARRATOR", "text": "Сагиттар, чей шлем украшал расправивший крылья орёл, повернулся "
                                            "к своему сеньору:"},
            {"speaker": "NARRATOR", "text": "Да, да, – Лэнд махнул рукой Кровавому Ангелу замолчать."},
            {"speaker": "ЛЭНД", "text": "Да, да,"},
            {"speaker": "ЛЭНД", "text": "Шахты – опасные места, где часто происходят утечки природного газа. "
                                        "Даже устойчивые сервиторы могут пострадать."}]
        self.assertEqual(text_problems(self.REPEAT_SRC, entries, "Russian"),
                         ["words read 3 times, in the source twice: 'Сагиттар' (NARRATOR: '…шлемах Громовых Воинов. – "
                          "Сагиттар, – произнёс Император голосом…'; ИМПЕРАТОР: 'Сагиттар,'; NARRATOR: 'Сагиттар, чей шлем "
                          "украшал…')",
                          "words read twice, in the source once: 'Да, да' (NARRATOR: 'Да, да, – Лэнд махнул рукой…'; "
                          "ЛЭНД: 'Да, да,')"])

    def test_words_read_twice_are_named_with_their_places(self):
        """What the LLM is told: not that the source lacks words it has once."""
        def problems(source, *lines):
            return text_problems(source, [{"speaker": s, "text": t} for s, t in lines], "Russian")
        source = "– Дверь закрыта! – Он ушёл. – Кто там? – спросила Вера. – Дверь закрыта!"
        lines = [("КЕЛ", "– Дверь закрыта!"), ("NARRATOR", "– Он ушёл."), ("ВЕРА", "– Кто там?"),
                 ("NARRATOR", "– спросила Вера."), ("КЕЛ", "– Дверь закрыта!")]
        self.assertEqual(problems(source, *lines), [])
        # The added words can be taken as those from the middle of one line to the middle of the next.
        self.assertEqual(problems("Он долго ждал у двери.", ("NARRATOR", "Он долго ждал"), ("NARRATOR", "у двери."),
                                  ("КЕЛ", "Он долго ждал у двери.")), [
            "words read twice, in the source once: 'Он долго ждал у двери' (NARRATOR: 'Он долго ждал…'; КЕЛ: 'Он долго ждал "
            "у двери.')"])
        self.assertEqual(problems("Он ушёл. Кто там?", ("NARRATOR", "Он ушёл."), ("КЕЛ", "Он ушёл."),
                                  ("NARRATOR", "Кто там?"), ("ВЕРА", "Кто там?")), [
            "words read twice, in the source once: 'Он ушёл' (NARRATOR: 'Он ушёл.'; КЕЛ: 'Он ушёл.'); words read twice, "
            "in the source once: 'Кто там' (NARRATOR: 'Кто там?'; ВЕРА: 'Кто там?')"])
        # Four times: only the place of the one too many.
        self.assertEqual(problems("Да, да. Он ждал. Да!", ("NARRATOR", "Да, да."), ("NARRATOR", "Он ждал."), ("КЕЛ", "Да!"),
                                  ("ВЕРА", "Да!")), [
            "words read 4 times, in the source 3 times: 'Да' (ВЕРА: 'Да!')"])
        # Moved words are not read twice, new ones are not in the source.
        self.assertEqual(problems(source, *lines[2:], *lines[:2]), [
            "missing words: 'Дверь закрыта! – Он ушёл'",
            "words in another place than in the source: 'Дверь закрыта'; words in another place than in the source: 'Он ушёл'"])
        self.assertEqual(problems(source, *lines, ("КЕЛ", "Ступай, – сказал он.")),
                         ["words not in the source: 'Ступай, – сказал он'"])

    def test_a_stress_mark_is_no_letter_and_no_space(self):
        source = "– Это не за́мок, а замо́к! – Он показал клю\u0301чи."
        self.assertEqual(script_check.words(source), ["это", "не", "замок", "а", "замок", "он", "показал", "ключи"])
        for reply in (source, source.replace("\u0301", "")):
            self.assertEqual(text_problems(source, _entries(reply), "Russian"), [])
        self.assertEqual(text_problems(source, _entries(source, "Он показал клю\u0301чи."), "Russian"), [
            "words read twice, in the source once: 'Он показал клю\u0301чи' (NARRATOR: '…за́мок, а замо́к! – Он показал "
            "клю\u0301чи.'; NARRATOR: 'Он показал клю\u0301чи.')"])
        # Composed with a grave accent, "е" and "и" are letters of their own.
        for text in ("Она все\u0300 помнит о пи\u0300ре.", "Она всѐ помнит о пѝре.", "ОНА ВСЀ ПОМНИТ О ПЍРЕ."):
            self.assertEqual(script_check.words(text), ["она", "все", "помнит", "о", "пире"])
        entries, restored = script_check.restore_missing_text("– Стой! – Он пока́зал мне замо́к. Он ждал.", _entries("Он ждал."),
                                                              "Russian", source_entries=_entries(
                                                                  "– Стой!", "– Он пока́зал мне замо́к.", "Он ждал."))
        self.assertEqual(restored, ["– Стой!", "– Он пока́зал мне замо́к."])

    def test_repetition_the_source_has_and_changed_short_entries_pass(self):
        src = ("– Дом! Дом! – Ему было много лет, и он помнил каждый из этих долгих лет службы на Марсе. "
               "– 40! – крикнул он.")
        self.assertEqual(text_problems(src, [
            {"speaker": "ЖРЕЦ", "text": "Дом!"}, {"speaker": "ЖРЕЦ", "text": "Дом!"},
            {"speaker": "NARRATOR", "text": "Ему было много лет, и он помнил каждый из этих долгих лет "
                                            "службы на Марсе."},
            {"speaker": "ЖРЕЦ", "text": "Сорок!"}, {"speaker": "NARRATOR", "text": "крикнул он."}], "Russian"), [])

    def test_locate_passage_finds_the_source_range(self):
        source = "Before text. The first sentence is here. After text."
        start, end, *_ = locate_passage(source, _entries("The first sentence is here."), language="Russian")
        self.assertEqual(source[start:end], "The first sentence is here")
        self.assertIsNone(locate_passage(source, _entries("Nothing like the source at all."), language="Russian"))

    def test_locate_passage_is_not_drawn_to_the_ends_of_the_source(self):
        source = "Он встал. Капитан долго ждал. Он снова сел и долго молчал. Матросы курили молча. Замолчал"
        start, end, *_ = locate_passage(source, _entries("Он снова сел", "и долго молчал."), language="Russian")
        self.assertEqual(source[start:end], "Он снова сел и долго молчал")
        source = "Матросы курили. Он снова сел и ждал. Капитан тоже ждал"
        start, end, *_ = locate_passage(source, _entries("Он снова сел и ждал."), language="Russian")
        self.assertEqual(source[start:end], "Он снова сел и ждал")

    def test_locate_passage_ends_at_words_written_differently(self):
        source = "Он ждал. – 40! – крикнул он и ушёл к людьмилекарствами. Потом пришёл."
        start, end, *_ = locate_passage(source, _entries("Сорок!", "крикнул он и ушёл к людьми лекарствами."),
                                        language="Russian")
        self.assertEqual(source[start:end], "40! – крикнул он и ушёл к людьмилекарствами")

    def test_locate_passage_does_not_reach_into_the_neighbours(self):
        source = "Он встал и вышел. Капитан долго и молча смотрел на тёмные волны. Матросы курили, и он ушёл."
        # The first and last word of the entry are not the book's, but stand in the text around it.
        entry = _entries("Он капитан долго и молча смотрел на тёмные волны и")
        start, end, *_ = locate_passage(source, entry, before=_entries("Он встал и вышел."),
                                        after=_entries("Матросы курили, и он ушёл."), language="Russian")
        self.assertEqual(source[start:end], "Капитан долго и молча смотрел на тёмные волны")

    def test_carry_field_follows_the_words(self):
        original = [dict(e, src=i) for i, e in enumerate(_entries("Alpha beta gamma.", "Delta epsilon."))]
        new = carry_field(original, _entries("Alpha beta", "gamma. Delta", "epsilon."), "src", "Russian")
        self.assertEqual([e["src"] for e in new], [0, 0, 1])

    def test_missing_field_is_reported(self):
        self.assertTrue(entry_problems([{"speaker": "NARRATOR", "instruct": "n"}]))
        self.assertEqual(entry_problems(_entries("x")), [])


def _lines(*pairs):
    return [{"speaker": speaker, "text": text} for speaker, text in pairs]


def _flags(lines, book, guide=None, aliases=None, language="Russian"):
    return [(f["index"], f["kind"])
            for f in speaker_checks.check_lines(lines, book, guide, aliases, language=language)]


class SpeakerCheckTests(unittest.TestCase):
    # Passages of a RuLit .txt book (paragraphs start with spaces, dialogue with "–").
    SAGITTAR = ("   – Сагиттар, – произнёс Император голосом, который перекрыл гул брони. Сагиттар, чей шлем "
                "украшал расправивший крылья орёл, повернулся к своему сеньору:\n   – Мой король?\n")
    GUIDE = [{"label": "ИМПЕРАТОР", "also_called": ["Император"], "gender": "male"},
             {"label": "САГИТТАР", "also_called": [], "gender": "male"},
             {"label": "ЛЭНД", "also_called": ["Лэнд", "Архан Лэнд"], "gender": "male"},
             {"label": "ЗЕФОН", "also_called": [], "gender": "male"},
             {"label": "ИЕРОНИМА", "also_called": ["жрица"], "gender": "female"},
             {"label": "СКОЙЯ", "also_called": [], "gender": "female"}]

    def test_correct_lines_are_not_flagged(self):
        lines = _lines(("ИМПЕРАТОР", "Сагиттар,"),
                       ("NARRATOR", "– произнёс Император голосом, который перекрыл гул брони. Сагиттар, чей "
                                    "шлем украшал расправивший крылья орёл, повернулся к своему сеньору:"),
                       ("САГИТТАР", "Мой король?"))
        self.assertEqual(_flags(lines, self.SAGITTAR, self.GUIDE), [])

    def test_narration_under_a_character_is_flagged(self):
        lines = _lines(("ИМПЕРАТОР", "Сагиттар,"),
                       ("NARRATOR", "– произнёс Император голосом, который перекрыл гул брони."),
                       ("ОРЁЛ", "Сагиттар, чей шлем украшал расправивший крылья орёл, повернулся к "
                                       "своему сеньору:"),
                       ("САГИТТАР", "Мой король?"))
        flags = speaker_checks.check_lines(lines, self.SAGITTAR, self.GUIDE, language="Russian")
        self.assertEqual([(f["index"], f["kind"], f["speaker"]) for f in flags],
                         [(2, "narration_as_character", "NARRATOR")])

    def test_mixed_line_gets_a_split_at_the_attribution(self):
        book = ("   – Когда-то жил писатель, – начал Он, – сочинитель детских рассказов, написавший историю "
                "о деревянной марионетке.\n")
        flags = speaker_checks.check_lines(_lines(("ИМПЕРАТОР", book.strip()[2:])), book, self.GUIDE, language="Russian")
        self.assertEqual([f["kind"] for f in flags], ["mixed_line"])
        self.assertEqual(flags[0]["parts"], [
            {"speaker": "ИМПЕРАТОР", "text": "Когда-то жил писатель,"},
            {"speaker": "NARRATOR", "text": "– начал Он,"},
            {"speaker": "ИМПЕРАТОР", "text": "– сочинитель детских рассказов, написавший историю о деревянной "
                                             "марионетке."}])

    def test_speech_inside_a_narrator_line_is_flagged_with_a_split(self):
        book = "   Она рассмеялась. Один из её придворных находился в камере поблизости. – Севик?\n"
        flags = speaker_checks.check_lines(_lines(("NARRATOR", book.strip())), book, self.GUIDE, language="Russian")
        self.assertEqual([f["kind"] for f in flags], ["speech_in_narration"])
        self.assertEqual(flags[0]["parts"], [
            {"speaker": "NARRATOR", "text": "Она рассмеялась. Один из её придворных находился в камере поблизости."},
            {"speaker": None, "text": "– Севик?"}])

    def test_quoted_names_in_narration_and_quoted_speech_of_a_character_pass(self):
        book = ("   Деврам Севик назвал своего рыцаря “Аквила из Пепла”.\n"
                "   «Пора», – раздался голос архимандрита.\n")
        lines = _lines(("NARRATOR", "Деврам Севик назвал своего рыцаря “Аквила из Пепла”."),
                       ("АРХИМАНДРИТ", "«Пора»"), ("NARRATOR", "– раздался голос архимандрита."))
        self.assertEqual(_flags(lines, book, self.GUIDE), [])

    def test_an_unnamed_label_is_no_speaker(self):
        """The lines that one narrator read: each has at most one hint, which gives no speech to the narrator."""
        for language, book in (
                ("Russian", "– Где ключ? – спросила Вера. – Я его не вижу.\n\nОна ждала.\n\n– Под ковром.\n\n"
                            "Он шепнул: «Тише».\n"),
                ("English", "“Where is the key?” asked Vera. “I miss it.”\n\nShe waited.\n\n“Under the rug.”\n\n"
                            "The sign said “Quiet”.\n")):
            speech, narration, answer, quotation = book.strip().split("\n\n")
            asked = "– спросила Вера." if language == "Russian" else "asked Vera."
            guide = [{"label": "ВЕРА" if language == "Russian" else "VERA", "also_called": [], "gender": "female"}]
            for label in ("Narrator", guide[0]["label"], "NARRATOR"):
                flags = speaker_checks.check_lines(
                    _lines(*((label, text) for text in (speech, narration, answer, quotation))), book, guide,
                    language=language, unnamed={label})
                with self.subTest(language, label=label):
                    self.assertEqual([(f["index"], f["kind"], f["speaker"], f["paragraph_speakers"]) for f in flags], [
                        (0, "speech_in_narration", None, []),
                        *([(1, "narration_as_character", "NARRATOR", [])] if label != "NARRATOR" else []),
                        (2, "speech_in_narration", None, [])])
                    self.assertEqual([(p["speaker"], p["text"]) for p in flags[0]["parts"]], [
                        (None, speech.split(asked)[0].strip()), ("NARRATOR", asked), (None, speech.split(asked)[1].strip())])
                    self.assertIsNone(flags[-1]["parts"])

    def test_unnamed_lines_beside_lines_with_speakers(self):
        """A book that is reviewed in part: ОЛЬГА, who read it, is no speaker, and the others are checked as ever."""
        book = "– Где ключ? – спросила Вера. – Я его не вижу.\n\n– Под ковром, – сказал он.\n\nОна ждала.\n"
        lines = _lines(("ВЕРА", "Где ключ?"), ("NARRATOR", "– спросила Вера."), ("ОЛЬГА", "– Я его не вижу."),
                       ("КЕЛ", "– Под ковром, – сказал он."), ("ОЛЬГА", "Она ждала."))
        guide = [{"label": "ВЕРА", "also_called": [], "gender": "female"}]

        def flags(**kwargs):
            return [(f["index"], f["kind"], f["paragraph_speakers"])
                    for f in speaker_checks.check_lines(lines, book, guide, language="Russian", **kwargs)]
        kel = [(3, "mixed_line", []), (3, "unknown_label", [])]
        self.assertEqual(flags(unnamed={"ОЛЬГА"}), [
            (2, "speech_in_narration", ["ВЕРА"]), kel[0], (4, "narration_as_character", []), kel[1]])
        self.assertEqual(flags(), [
            kel[0], (4, "narration_as_character", []), (2, "unknown_label", []), (4, "unknown_label", []), kel[1]])

    def test_attribution_that_names_another_character_is_flagged(self):
        book = "   – Да, да, – Лэнд махнул рукой Кровавому Ангелу замолчать.\n"
        lines = _lines(("ЗЕФОН", "Да, да,"), ("NARRATOR", "– Лэнд махнул рукой Кровавому Ангелу замолчать."))
        flags = speaker_checks.check_lines(lines, book, self.GUIDE, language="Russian")
        self.assertEqual([(f["index"], f["kind"], f["speaker"]) for f in flags], [(0, "attribution", "ЛЭНД")])
        # Another form of the guide name is the same character.
        self.assertEqual(_flags(_lines(("АРХАН ЛЭНД", "Да, да,"),
                                       ("NARRATOR", "– Лэнд махнул рукой Кровавому Ангелу замолчать.")),
                                book, self.GUIDE), [])
        # An alias that resolves to the named character is right.
        self.assertEqual(_flags(_lines(("АРХАН", "Да, да,"),
                                       ("NARRATOR", "– Лэнд махнул рукой Кровавому Ангелу замолчать.")),
                                book, self.GUIDE, {"АРХАН": "ЛЭНД"}), [])

    def test_telepathic_speech_between_plus_signs_is_speech(self):
        book = "   +Скоро, Ра. Оно приближается. +\n"
        self.assertEqual(_flags(_lines(("ИМПЕРАТОР", "Скоро, Ра. Оно приближается.")), book, self.GUIDE), [])

    def test_roles_and_names_that_are_not_the_speaker_are_no_attribution(self):
        guide = self.GUIDE + [{"label": "МАРЕЯ ЮЛ", "also_called": ["Марея"], "gender": "female"},
                              {"label": "ОТЕЦ СКОЙИ", "also_called": ["отец"], "gender": "male"},
                              {"label": "СЫН", "also_called": ["Кровавый Ангел"], "gender": "male"}]
        book = ("   – Беги, Скойя, – сказал отец, глядя ей в глаза.\n"
                "   – Сестра, – громче повторил он. Марея прижала палец к губам.\n"
                "   – Почему? – Когда Кровавый Ангел не ответил, Лэнд продолжил.\n")
        lines = _lines(("ПОЖИЛОЙ", "Беги, Скойя,"), ("NARRATOR", "– сказал отец, глядя ей в глаза."),
                       ("ПИЛОТ", "Сестра,"), ("NARRATOR", "– громче повторил он. Марея прижала палец к губам."),
                       ("ЛЭНД", "Почему?"), ("NARRATOR", "– Когда Кровавый Ангел не ответил, Лэнд продолжил."))
        self.assertEqual([f for f in speaker_checks.check_lines(lines, book, guide, language="Russian")
                          if f["kind"] == "attribution"], [])

    def test_gender_that_contradicts_the_guide_is_flagged(self):
        book = ("   – Дом, – произнёс он.\n"
                "   – Я установила точки когнитивного контроля, – сказала Иеронима.\n")
        lines = _lines(("ИЕРОНИМА", "Дом,"), ("NARRATOR", "– произнёс он."),
                       ("ИМПЕРАТОР", "Я установила точки когнитивного контроля,"), ("NARRATOR", "– сказала Иеронима."))
        self.assertEqual(_flags(lines, book, self.GUIDE), [(0, "gender"), (2, "attribution"), (2, "gender")])

    def test_quoted_thoughts_are_narration_and_do_not_shift_the_dialogue_after_them(self):
        book = ("   “Сомневаюсь,– подумал Лэнд. –Вы не видели операцию”.\n"
                "   “Восемь,– считал он. –Девять. Десять. Одиннадцать”. Затем появился Микориан.\n"
                "   “Гордыня… – Ра не смог избавиться от предательской мысли, что увидел амбиции своего "
                "повелителя. –Чистейшая и непревзойдённая гордыня”.\n"
                "   “Вы знаете,– подумал Зефон. –Вы знаете, что Кадай погиб”. – Ра занят в битве, – ответил "
                "кустодий. – Я представляю его здесь.\n")
        lines = _lines(("NARRATOR", "Сомневаюсь, подумал Лэнд. Вы не видели операцию."),
                       ("NARRATOR", "Восемь, считал он. Девять. Десять. Одиннадцать. Затем появился Микориан."),
                       ("NARRATOR", "Гордыня… – Ра не смог избавиться от предательской мысли, что увидел амбиции "
                                    "своего повелителя. –Чистейшая и непревзойдённая гордыня"),
                       ("NARRATOR", "Вы знаете, подумал Зефон. Вы знаете, что Кадай погиб."),
                       ("ЗЕФОН", "Ра занят в битве,"), ("NARRATOR", "– ответил кустодий."),
                       ("ЗЕФОН", "– Я представляю его здесь."))
        self.assertEqual(_flags(lines, book, self.GUIDE), [])

    def test_speech_under_narrator_names_the_other_speakers_of_its_paragraph(self):
        guide = self.GUIDE + [{"label": "ДИОКЛЕТИАН", "also_called": ["Диоклетиан"], "gender": "male"}]
        book = ("   –Боги,– сказал Диоклетиан. –Я изучал их предания. Это не просто статуи героев. "
                "Многие из них изображают ложных богов.\n   Зефон кивнул.\n")
        lines = _lines(("ДИОКЛЕТИАН", "Боги,"), ("NARRATOR", "– сказал Диоклетиан."),
                       ("ДИОКЛЕТИАН", "Я изучал их предания."), ("NARRATOR", "Это не просто статуи героев."),
                       ("ДИОКЛЕТИАН", "Многие из них изображают ложных богов."), ("NARRATOR", "Зефон кивнул."))
        flags = speaker_checks.check_lines(lines, book, guide, language="Russian")
        self.assertEqual([(f["index"], f["kind"], f["paragraph_speakers"]) for f in flags],
                         [(3, "speech_in_narration", ["ДИОКЛЕТИАН"])])

    def test_quoted_dialogue_with_a_said_attribution_stays_speech(self):
        book = "   «Привет, – сказал Зефон. – Как дела?»\n"
        lines = _lines(("ЗЕФОН", "Привет,"), ("NARRATOR", "– сказал Зефон."), ("NARRATOR", "– Как дела?"))
        self.assertEqual(_flags(lines, book, self.GUIDE), [(2, "speech_in_narration")])

    def test_code_word_inside_a_sentence_is_a_mention_not_speech(self):
        book = ("   Он повиновался призывам архимандрита&lt;Дом,&gt;&lt;Дом,&gt;со всем поведением насекомого.\n"
                "   Всё время&lt;Пора&gt;отзывалось в его чувствах.\n"
                "   &lt;Пора,&gt;взывала она.\n")
        lines = _lines(("NARRATOR", "Он повиновался призывам архимандрита<Дом><Дом>со всем поведением насекомого."),
                       ("NARRATOR", "Всё время<Пора>отзывалось в его чувствах."),
                       ("ИЕРОНИМА", "Пора,"), ("NARRATOR", "взывала она."))
        self.assertEqual(_flags(lines, book, self.GUIDE), [])

    def test_attribution_without_its_dash_ends_the_speech(self):
        guide = self.GUIDE + [{"label": "КЕЙН", "also_called": ["Кейн"], "gender": "male"}]
        book = "   – Да, ответил Кейн, чувствуя покалывание подозрения. – Это – всё что я требую. Пока что.\n"
        lines = _lines(("КЕЙН", "Да,"), ("NARRATOR", "ответил Кейн, чувствуя покалывание подозрения."),
                       ("КЕЙН", "– Это – всё что я требую. Пока что."))
        self.assertEqual(_flags(lines, book, guide), [])

    DASH_GUIDE = [{"label": "ВЕРА", "also_called": ["Вера"], "gender": "female"},
                  {"label": "ОЛЕГ", "also_called": ["Олег"], "gender": "male"}]
    # A paragraph and its lines, split as they should be. Its marks are certain, so every other label is flagged.
    DASHES = (
        # A dash inside speech, behind the narrator's words and in front of them.
        ("– Мосты разобраны, – сказал Олег, – да и лодок нет, – чем вас переправить? Ждите утра.",
         ("ОЛЕГ", "Мосты разобраны,"), ("NARRATOR", "– сказал Олег,"),
         ("ОЛЕГ", "– да и лодок нет, – чем вас переправить? Ждите утра.")),
        ("– Жаль, – так тихо было у реки, – вздохнула Вера.",
         ("ВЕРА", "Жаль, – так тихо было у реки,"), ("NARRATOR", "– вздохнула Вера.")),
        # The narrator's words need no verb of saying, and the speaker need not be named.
        ("– Лодка ушла. – Вера поставила фонарь на камень. – Он горел до утра.",
         ("ВЕРА", "Лодка ушла."), ("NARRATOR", "– Вера поставила фонарь на камень."), ("ВЕРА", "– Он горел до утра.")),
        ("– Где вёсла? – с досадой спросил перевозчик. – Опять унесли!",
         ("ПЕРЕВОЗЧИК", "Где вёсла?"), ("NARRATOR", "– с досадой спросил перевозчик."), ("ПЕРЕВОЗЧИК", "– Опять унесли!")),
        ("– Плывём! – был ответ.", ("ОЛЕГ", "Плывём!"), ("NARRATOR", "– был ответ.")),
        # Dashes of other forms.
        ("- Пора,- сказал Олег. - Лодка ждёт.", ("ОЛЕГ", "Пора,"), ("NARRATOR", "сказал Олег."), ("ОЛЕГ", "Лодка ждёт.")),
        ("-Пора! -- крикнул Олег.", ("ОЛЕГ", "Пора!"), ("NARRATOR", "крикнул Олег.")),
        ("― Пора, ― сказал Олег.", ("ОЛЕГ", "Пора,"), ("NARRATOR", "сказал Олег.")),
        # The narrator's words without a dash before them.
        ("– Отчаливай! кричали гребцы. – Живее!",
         ("ГРЕБЦЫ", "Отчаливай!"), ("NARRATOR", "кричали гребцы."), ("ГРЕБЦЫ", "– Живее!")),
        # Speech in a narration paragraph.
        ("Вера обернулась. – Кто здесь? – Она подняла фонарь.",
         ("NARRATOR", "Вера обернулась."), ("ВЕРА", "– Кто здесь?"), ("NARRATOR", "– Она подняла фонарь.")))
    # (what stands before a line, the line, what stands after it): its marks do not tell who reads it.
    DOUBTFUL_DASHES = (
        # The author's pause, and speech that a dash without a mark of its end goes on in.
        ("Дождь перестал. ", "– Олег стоял у ворот и ждал.", ""),
        ("– Отчаливай! кричали гребцы. ", "– Олег молчал и смотрел на воду.", ""),
        ("– Всё собрано. ", "– Хлеб в мешке, вода в бочке.", ""),
        # The narrator's words behind a comma, or what the speaker tells of somebody.
        ("– Пора, ", "сказал Олег.", ""), ("– Сторож проснулся, ", "окликнул Веру и зажёг фонарь.", ""),
        ("– Сосед заходил утром, ", "спрашивал он про лодку.", " Так и ушёл."),
        ("– Она долго искала, ", "спрашивала Олега,", " а потом бросила."),
        # A question is no attribution.
        ("– Вот так история, ", "– поверил он ей или нет?", ""), ("– Пропал! ", "крикнул он или нет?", ""),
        # Questions that narration reports.
        ("Олег спрашивал: ", "далеко ли ещё?", " – есть ли там вода? Она молчала."),
        ("Олег спрашивал: далеко ли ещё? – ", "есть ли там вода?", " Она молчала."),
        # Thoughts.
        ("", "– Она не придёт,", " – подумал Олег. – Фонарь погас."), ("", "– Она не придёт,", " – сказал он себе."),
        ("– Она не придёт, – подумал Олег. ", "– Фонарь погас.", ""),
        # A quotation, and a letter of several paragraphs.
        ("", '"Пора",', " - сказал Олег."), ("Олег читал: «Здравствуй. ", "Мы дошли до моря.", "\nЖдите нас»."),
        ("Олег читал: «Здравствуй.\n", "Мы дошли до моря.", "\nЖдите нас»."),
        # Marks that Russian dialogue does not use.
        ("", "‘Пора.", " Лодка ждёт’, сказал Олег."), ("", "‐ Пора,", " сказал Олег."))

    def test_right_labels_of_a_book_with_dashes_are_not_flagged(self):
        for book, *pairs in self.DASHES:
            with self.subTest(book=book):
                self.assertEqual([f for f in _flags(_lines(*pairs), book, self.DASH_GUIDE) if f[1] != "unknown_label"], [])

    def test_a_character_who_tells_what_somebody_did_is_not_flagged(self):
        for book in ("– Сторож проснулся, окликнул Веру и зажёг фонарь.", "– Повар обиделся, крикнул он что-то и ушёл.",
                     "– Дядя продал дом, написал Олегу письмо, а весной уехал. Больше мы его не видели.",
                     "– Вот так история, – поверил он ей или нет?"):
            with self.subTest(book=book):
                self.assertEqual(_flags(_lines(("ВЕРА", book)), book, self.DASH_GUIDE), [])
        # A thought stays one, which the narrator can read.
        thought = ["Он не спал.", "– Лодка ещё цела, думал он, шагая к реке.", "– Надо спешить!", "Почему бы и нет?"]
        self.assertEqual(_flags(_lines(*(("NARRATOR", line) for line in thought)), " ".join(thought), self.DASH_GUIDE), [])

    def test_dash_dialogue_still_flags(self):
        for book, *pairs in self.DASHES:
            for i, (speaker, text) in enumerate(pairs):
                wrong = "NARRATOR" if speaker != "NARRATOR" else "ВЕРА"
                lines = _lines(*pairs[:i], (wrong, text), *pairs[i + 1:])
                with self.subTest(book=book, line=text):
                    self.assertIn((i, "speech_in_narration" if wrong == "NARRATOR" else "narration_as_character"),
                                  _flags(lines, book, self.DASH_GUIDE))

    def test_dashes_that_do_not_tell_the_speaker_give_no_flag(self):
        for before, line, after in self.DOUBTFUL_DASHES:
            for speaker in ("NARRATOR", "ОЛЕГ"):
                with self.subTest(before=before, line=line, speaker=speaker):
                    lines = _lines(*[("NARRATOR", before)] * bool(before), (speaker, line))
                    flags = _flags(lines, before + line + after, self.DASH_GUIDE)
                    self.assertEqual([flag for flag in flags if flag[0] == len(lines) - 1], [])

    # Олег tells a story aloud, and its paragraphs have no dash.
    TOLD = ("Вечером все собрались у печи.", "– Ты ведь знал мельника? – спросила Вера.", "– Знал. Дело было так.",
            "Мельник держал лодку. Мой отец плавал с ним за солью.", "Весной лодка утонула, и мельник уехал к сестре.",
            "Олег подбросил дров и замолчал.", "– Жаль его, – сказала Вера.", "Она поставила фонарь на стол.")

    def flagged_as_narration(self, paragraphs, speaker, **kwargs):
        """The numbers of the `paragraphs` without a dash that are flagged as narration when `speaker` has them all."""
        lines = _lines(*(("NARRATOR" if p.startswith("–") else speaker, p) for p in paragraphs))
        return [i for i, kind in _flags(lines, "\n\n".join(paragraphs), self.DASH_GUIDE, **kwargs)
                if kind == "narration_as_character"]

    def test_a_story_told_over_paragraphs_without_a_dash_is_no_sure_narration(self):
        # Where the paragraph names Олег, it is not he who tells it.
        self.assertEqual(self.flagged_as_narration(self.TOLD, "ОЛЕГ"), [0, 5, 7])
        self.assertEqual(self.flagged_as_narration(self.TOLD, "РАССКАЗЧИК", aliases={"РАССКАЗЧИК": "ОЛЕГ"}), [0, 5, 7])
        self.assertEqual(self.flagged_as_narration(self.TOLD, "ВЕРА"), [0, 7])
        self.assertEqual(_flags(_lines(*(("NARRATOR", p) for p in self.TOLD if p[0] != "–")), "\n\n".join(self.TOLD)), [])

    def test_what_shows_that_a_story_goes_on(self):
        opening, asked, begun, *_ = self.TOLD
        plain, mine = "Мельник держал лодку и возил соль.", "Мой отец его знал."
        yours = "Вы таких лодок не видели."
        for paragraphs, flagged in (
                ((opening, asked, begun, plain), [0, 3]),
                ((opening, asked, begun, plain, mine), [0]),
                ((opening, asked, begun, plain, plain, mine), [0, 3, 4, 5]),
                ((opening, asked, "– Так слушайте:", plain, plain), [0]),
                ((opening, asked, "– Знал, – сказал Олег и начал так:", plain), [0, 3]),
                ((opening, asked, begun, mine, "Глава 2", plain), [0, 5]),
                ((opening, asked, begun, mine, "***", plain), [0, 5]),
                # The one who tells this book says "я" himself.
                (("Я жил тогда у моря.", asked, begun, mine, plain), [0, 3, 4]),
                (("Я жил тогда у моря.", asked, begun, yours, plain), [0]),
                # A teller can say his own name, and a word that is no name can be anybody.
                ((opening, asked, begun, "Нас было двое: я, Олег, и мельник.", plain), [0])):
            with self.subTest(paragraphs=paragraphs):
                found = self.flagged_as_narration(paragraphs, "ОЛЕГ")
                self.assertEqual([i for i in found if paragraphs[i] not in ("Глава 2", "***")], flagged)
        self.assertEqual(self.flagged_as_narration((opening, asked, begun, mine, "Старый мельник его боялся."), "МЕЛЬНИК"), [0])

    def test_a_story_does_not_go_back_as_narration(self):
        book = "\n\n".join(self.TOLD)
        paragraphs = [mark for mark in dict.fromkeys(script_check.book_marks(book, "Russian")) if mark is not None]
        self.assertEqual([book.split("\n")[n] for n in paragraphs],
                         [self.TOLD[0], self.TOLD[1], self.TOLD[6], self.TOLD[7]])
        self.assertIsNone(speaker_checks.undecided_note(book, "Russian"))

    def test_the_log_names_a_book_whose_marks_do_not_tell_the_speakers(self):
        dashes = "– Пора, – сказал Олег.\n\nДождь перестал.\n\n" * 4 + "Стемнело. – Олег стоял у ворот и ждал."
        quotes = "“It is time,” said Oleg.\n\nThe rain had stopped.\n\n" * 4 + "“The boat ‘waits."
        for book, language, share in (
                (dashes, "Russian", None), (quotes, "English", None), ("", "Russian", None),
                (dashes, "English", "4 of the book's 9 paragraphs (44%)"),
                (quotes.replace("“", "«").replace("”", "»"), "English", "5 of the book's 9 paragraphs (56%)"),
                (quotes.replace("“", "‘").replace("”", "’"), "Russian", "5 of the book's 9 paragraphs (56%)")):
            with self.subTest(book=book, language=language):
                note = speaker_checks.undecided_note(book, language)
                if share is None:
                    self.assertIsNone(note)
                else:
                    self.assertIn(share, note)
                    self.assertIn(f"Language setting ({language})", note)

    def test_the_label_of_a_teller_without_a_name_is_checked_like_a_name(self):
        for language, teller, book, lines in (
                ("English", "I", "“Where does this road go?” I asked.\n\n“Nowhere,” the old man said.",
                 (("OLD MAN", "Where does this road go?"), ("NARRATOR", "I asked."), ("I", "Nowhere,"),
                  ("NARRATOR", "the old man said."))),
                ("Russian", "Я", "– Куда ведёт эта дорога? – спросил я.\n\n– Никуда, – ответил старик. – Я там был.",
                 (("Я", "Куда ведёт эта дорога?"), ("NARRATOR", "спросил я."), ("СТАРИК", "Никуда,"),
                  ("NARRATOR", "ответил старик."), ("СТАРИК", "Я там был.")))):
            with self.subTest(language):
                guide = [{"label": teller, "also_called": [], "gender": "male"},
                         {"label": "OLD MAN" if language == "English" else "СТАРИК", "also_called": []}]
                self.assertEqual(_flags(_lines(*lines), book, guide, language=language),
                                 [(0, "attribution")] if language == "English" else [])

    def test_labels_the_book_never_uses_are_flagged_with_the_closest_guide_name(self):
        # "нравится" shares the first letters of НРАВОТ but is not a form of it; "нового" is a
        # form of "новый", "Скойе" of "Скойя".
        book = ("   Скойя кивнула. Ярик и Ярин молчали. Это нравится нового голосу Скойе. "
                "Новый голос раздался в воксе.\n")
        lines = _lines(("СКВОЯ", "Скойя кивнула."), ("НРАВОТ", "Ярик и Ярин молчали."),
                       ("НОВЫЙ ГОЛОС", "Новый голос раздался в воксе."))
        flags = [f for f in speaker_checks.check_lines(lines, book, self.GUIDE, language="Russian")
                 if f["kind"] == "unknown_label"]
        self.assertEqual([(f["index"], f["speaker"]) for f in flags], [(0, "СКОЙЯ"), (1, None)])
        self.assertTrue(speaker_checks._known_in_book("НОВОГО", sorted(script_check.words("новый"))))
        # Two real characters with similar names are both in the book.
        lines = _lines(("ЯРИК", "Ярик и Ярин молчали."), ("ЯРИН", "Ярик и Ярин молчали."))
        self.assertEqual([f for f in speaker_checks.check_lines(lines, book + book, self.GUIDE, language="Russian")
                          if f["kind"] == "unknown_label"], [])

    ENGLISH_GUIDE = [{"label": "ELENA", "also_called": ["Elena"], "gender": "female"},
                     {"label": "MARCUS", "also_called": ["Marcus"], "gender": "male"},
                     {"label": "O'NEIL", "also_called": ["Dr. O'Neil"], "gender": "male"}]
    # A paragraph and its lines, split as they should be.
    ENGLISH = (
        ('"We should leave," he said, pulling on his coat. "Now, before they notice."',
         ("MARCUS", "We should leave,"), ("NARRATOR", "he said, pulling on his coat."),
         ("MARCUS", "Now, before they notice.")),
        ("“I don’t know,” said Elena. “Isn’t it O’Neil’s?”",
         ("ELENA", "I don’t know,"), ("NARRATOR", "said Elena."), ("ELENA", "Isn’t it O’Neil’s?")),
        ("“I don’t know,” said Elena. “Isn’t it O’Neil’s?”",
         ("ELENA", "“I don’t know,”"), ("NARRATOR", "said Elena."), ("ELENA", "“Isn’t it O’Neil’s?”")),
        ("Marcus cleared his throat and said, “Good morning.”",
         ("NARRATOR", "Marcus cleared his throat and said,"), ("MARCUS", "Good morning.")),
        ("‘Don’t touch the dogs’ dinner,’ she told Marcus. ‘It’s Dr O’Neil’s “gift”, not ours.’",
         ("ELENA", "Don’t touch the dogs’ dinner,"), ("NARRATOR", "she told Marcus."),
         ("ELENA", "It’s Dr O’Neil’s “gift”, not ours.")),
        ("'Don't touch it,' said Marcus. 'It isn't yours.'",
         ("MARCUS", "Don't touch it,"), ("NARRATOR", "said Marcus."), ("MARCUS", "It isn't yours.")),
        ("‘Yes’, said Marcus, ‘I know’.",
         ("MARCUS", "Yes"), ("NARRATOR", "said Marcus,"), ("MARCUS", "I know")),
        ("“I told you”—he struck the table—“to leave.”",
         ("MARCUS", "I told you"), ("NARRATOR", "he struck the table"), ("MARCUS", "to leave.")),
        ("“It was raining—it always rains—when we came.\n\n“Nobody was at home.”",
         ("MARCUS", "It was raining—it always rains—when we came."), ("MARCUS", "Nobody was at home.")),
        ("‘Give 'em the dogs' dinner,’ said Elena. ‘He said, “Go!” and left.’",
         ("ELENA", "Give 'em the dogs' dinner,"), ("NARRATOR", "said Elena."), ("ELENA", "He said, “Go!” and left.")),
        ("‘He told me, “My story begins in the East.\n\n‘“It was hot,” he said.’",
         ("MARCUS", "He told me, “My story begins in the East."), ("MARCUS", "“It was hot,” he said.")),
        # A title, a thought, apostrophes, a name that is not the speaker's.
        ("They called the old house “The Folly,” and nobody went near it.",
         ("NARRATOR", "They called the old house “The Folly,” and nobody went near it.")),
        ("“The Folly,” as they called it, was empty.", ("NARRATOR", "“The Folly,” as they called it, was empty.")),
        ("“Yes, sir,” was the answer.", ("MARCUS", "Yes, sir,"), ("NARRATOR", "was the answer.")),
        ("“What a fool,” he thought, and he smiled.", ("NARRATOR", "“What a fool,” he thought, and he smiled.")),
        ("'Tis late, and the dogs' dinner is cold. Give 'em the rest of the '90s wine.",
         ("NARRATOR", "'Tis late, and the dogs' dinner is cold. Give 'em the rest of the '90s wine.")),
        ("“Stop!” Elena’s brother cried. “Wait!” He told Elena to stay. “Go,” he told Elena.",
         ("MARCUS", "Stop!"), ("NARRATOR", "Elena’s brother cried."), ("MARCUS", "Wait!"),
         ("NARRATOR", "He told Elena to stay."), ("MARCUS", "Go,"), ("NARRATOR", "he told Elena.")),
        # Lines of a fixed width: a paragraph is its blank-line block.
        ("“I do not want it, and I do\nnot care to know it. Leave this house at\nonce,” said Elena,\nand she shut the\n"
         "door.\n\nMarcus went out into the rain\nwithout a word.",
         ("ELENA", "I do not want it, and I do not care to know it. Leave this house at once,"),
         ("NARRATOR", "said Elena, and she shut the door. Marcus went out into the rain without a word.")))

    def test_right_labels_of_an_english_book_are_not_flagged(self):
        for book, *pairs in self.ENGLISH:
            with self.subTest(book=book):
                self.assertEqual(_flags(_lines(*pairs), book, self.ENGLISH_GUIDE, language="English"), [])

    def test_wrong_labels_of_an_english_book_are_flagged(self):
        for quotes in ("“”", '""', "‘’", "''"):
            book = "“We should leave,” said Marcus, and he took Elena’s coat. “Now.”".replace(
                "“", quotes[0]).replace("”", quotes[1])
            speech, narration, rest = "We should leave,", "said Marcus, and he took Elena’s coat.", "Now."
            whole = f"{speech} {narration} {rest}"
            for name, pairs, expected in (
                    ("the narrator speaks", [("NARRATOR", whole)], [(0, "speech_in_narration")]),
                    ("narration in the line", [("MARCUS", whole)], [(0, "mixed_line")]),
                    ("a character narrates", [("MARCUS", speech), ("MARCUS", narration), ("MARCUS", rest)],
                     [(1, "narration_as_character")]),
                    ("another speaker", [("ELENA", speech), ("NARRATOR", narration), ("MARCUS", rest)],
                     [(0, "attribution")])):
                with self.subTest(name, quotes=quotes):
                    self.assertEqual(_flags(_lines(*pairs), book, self.ENGLISH_GUIDE, language="English"), expected)
        flags = speaker_checks.check_lines(_lines(("MARCUS", book)), book, self.ENGLISH_GUIDE, language="English")
        self.assertEqual([(p["speaker"], p["text"]) for p in flags[0]["parts"]], [
            ("MARCUS", "'We should leave,'"), ("NARRATOR", narration), ("MARCUS", "'Now.'")])

    def test_the_attribution_of_an_english_line_ends_at_a_semicolon_or_colon(self):
        for mark in ";:":
            with self.subTest(mark):
                book = f"“Not at all,” said I{mark} she smiled."
                lines = _lines(("MARCUS", "Not at all,"), ("NARRATOR", f"said I{mark} she smiled."))
                self.assertEqual(_flags(lines, book, self.ENGLISH_GUIDE, language="English"), [])

    def test_quotes_that_cannot_be_paired_give_no_flag(self):
        for book in ('"We should leave, he said. " Now', 'He was 5\'10" tall and "strong.',
                     "“We „should” leave,“ he said.", "— We should leave, he said.", "«We should leave», he said.",
                     # A closing ' or ’ that can be an apostrophe, and a ‘ that can be one.
                     *BookMarkTests.LOR, "'I saw the boys' mother. She was 'ere,' he said.", "‘I saw the boys’ mother.",
                     "‘4th. Hudson came. Same old platform.", "‘Tis late.", "'Tis late.", "They called him 'Enry.",
                     "‘ Sit down, ’ said Elena.", "' Sit down, ' said Elena.", "He said‘Sit down’ to Elena.",
                     "“Yes,” said Elena. ‘ Sit down, ’ said Marcus.",
                     "‘He said, “Go,’ Elena told him. Marcus left."):
            for speaker in ("MARCUS", "NARRATOR"):
                with self.subTest(book=book, speaker=speaker):
                    self.assertEqual(_flags(_lines((speaker, book)), book, self.ENGLISH_GUIDE, language="English"), [])

    def test_inputs_come_from_the_project_files(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        self.assertEqual(speaker_checks.load_inputs(root, True), ("", [], {}))
        book = os.path.join(root, "book.txt")
        files = {"book.txt": self.SAGITTAR, "state.json": {"input_file_path": book},
                 "voice_config.json": {"СТРАЖ": {"type": "clone", "alias_of": "ВАЛЬДОР"},
                                       "ВАЛЬДОР": {"type": "clone"}}}
        for name, data in files.items():
            with open(os.path.join(root, name), "w", encoding="utf-8") as f:
                f.write(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))
        utils.atomic_json_write({"source_id": utils.source_id(book), "guide": self.GUIDE},
                                os.path.join(root, "character_guide.json"))
        self.assertEqual(speaker_checks.load_inputs(root, True), (self.SAGITTAR, self.GUIDE, {"СТРАЖ": "ВАЛЬДОР"}))
        self.assertEqual(speaker_checks.load_inputs(root, False), (self.SAGITTAR, [], {"СТРАЖ": "ВАЛЬДОР"}))


class BookStructureTests(unittest.TestCase):
    def test_scene_breaks_and_headings(self):
        book = "Chapter 1\n\nText one.\n\n* * *\n\nText two.\n\nIV\n\nPart of the crowd left."
        self.assertEqual(split_book(book, "English"), [(HEADING, "Chapter 1"), ("text", "Text one."), (SCENE_BREAK, None),
                                                       ("text", "Text two."), (HEADING, "IV"),
                                                       ("text", "Part of the crowd left.")])

    def test_dialogue_line_is_not_a_heading(self):
        self.assertEqual([k for k, _ in split_book("– Chapter one, he said", "English")], ["text"])

    def test_headings_follow_the_language(self):
        for heading, languages in (("Chapter 3", ["English", "Russian"]), ("Глава 3", ["Russian"]), ("XII.", ["English", "Russian"]),
                                   ("Epilogue", ["English", "Russian"]), ("Часть первая", ["Russian"])):
            for language in ("English", "Russian"):
                with self.subTest(heading, language=language):
                    self.assertEqual([k for k, _ in split_book(f"{heading}\n\nText.", language)],
                                     [HEADING, "text"] if language in languages else ["text"])

    def test_english_heading_forms(self):
        for heading in ("CHAPTER I.", "Chapter 12. The Mail.", "CHAPTER 105. Does the Whale Diminish?", "Part One",
                        "# Chapter 4."):
            with self.subTest(heading):
                self.assertEqual(split_book(f"{heading}\n\nText.", "English"),
                                 [(HEADING, heading.lstrip("# ")), ("text", "Text.")])
        # In lower case with nothing but a number.
        for heading in ("chapter one", "chapter 12", "part iv", "book twenty-one", "# act two"):
            with self.subTest(heading):
                self.assertEqual(split_book(f"Text.\n\n{heading}\n\nText.", "English"),
                                 [("text", "Text."), (HEADING, heading.lstrip("# ")), ("text", "Text.")])
        # The second line of a paragraph with fixed line lengths, and sentences.
        for line in ("part of his face, extending down past the cheekbones, a black vizard", "Chapter 3 was short.",
                     "Part of it was gone. 3. was left.", "chapter one was short", "chapter one.", "part of it",
                     "book one by one", "act mild"):
            with self.subTest(line):
                self.assertEqual(split_book(f"He covered\n{line}", "English"), [("text", f"He covered\n{line}")])

    def test_a_bare_numeral_in_an_english_paragraph_is_no_heading(self):
        for text in ("“Who was it?” Elena asked. She knew it as well as\nI.", "They were nine, and the year was\n12.",
                     "He lived at No.\n12."):
            with self.subTest(text):
                self.assertEqual(split_book(f"{text}\n\nMarcus nodded.", "English"),
                                 [("text", f"{text}\n\nMarcus nodded.")])
                self.assertIn(HEADING, [kind for kind, _ in split_book(f"{text}\n\nMarcus nodded.", "Russian")])
        # The last one is a book whose paragraphs have no blank lines between them.
        for before in ("", "Text.\n\n", "Part One\n", "Text\n***\n", "He left.\n", "“Go.”\n"):
            for numeral in ("I", "IV.", "12"):
                with self.subTest(before=before, numeral=numeral):
                    self.assertEqual(split_book(f"{before}{numeral}\nText.", "English")[-2:],
                                     [(HEADING, numeral), ("text", "Text.")])


class ScriptGenerationTests(unittest.TestCase):
    def setUp(self):
        self.progress_path = os.path.join(_fresh_data_dir(self), "script_progress.json")

    def test_cut_off_reply_is_never_accepted(self):
        client = FakeClient(lambda m: ('[{"speaker": "NARRATOR", "text": "One.", "instruct": "n"}, {"sp', "length"))
        with self.assertRaises(generate_script.ChunkRejected):
            generate_script.process_chunk(client, "m", "One. Two.", 1, 1, max_retries=1, language="English",
                                          **SAMPLING)
        self.assertEqual(client.calls, 2)

    def test_retry_gets_the_rejected_reply_and_its_problems(self):
        seen = []

        def reply(messages):
            seen.append(messages)
            texts = ["First sentence is here.", "Second sentence is gone."] if len(seen) == 1 else [
                "First sentence is here.", "Second sentence is there."]
            return json.dumps(_entries(*texts)), "stop"
        generate_script.process_chunk(FakeClient(reply), "m", "First sentence is here. Second sentence is there.",
                                      1, 1, max_retries=1, language="English", **SAMPLING)
        self.assertEqual(len(seen[0]), 2)
        self.assertEqual([m["role"] for m in seen[1]], ["system", "user", "assistant", "user"])
        self.assertIn("First sentence is here.", seen[1][2]["content"])
        self.assertIn("changed words: 'there' -> 'gone'", seen[1][3]["content"])

    def test_retry_after_an_api_error_sends_the_plain_prompt(self):
        sizes = []

        def reply(messages):
            sizes.append(len(messages))
            if len(messages) > 2:   # the rejected reply made the prompt too long for the server
                raise RuntimeError("the request exceeds the available context size")
            texts = ["First sentence is here.", "Second sentence is gone."] if len(sizes) == 1 else [
                "First sentence is here.", "Second sentence is there."]
            return json.dumps(_entries(*texts)), "stop"
        with contextlib.redirect_stdout(io.StringIO()):
            out = generate_script.process_chunk(FakeClient(reply), "m",
                                                "First sentence is here. Second sentence is there.", 1, 1,
                                                max_retries=2, language="English", **SAMPLING)
        self.assertEqual(sizes, [2, 4, 2])
        self.assertEqual(len(out), 2)

    def test_dropped_attribution_is_restored_as_narration(self):
        # Real losses in example1.txt: the attribution after a speech was dropped.
        narration = ("ответил он и отвернулся к окну, за которым догорал город. Никто не сказал больше ни слова. "
                     + "Ветер гнал по улицам пепел и обрывки знамён, а над крышами медленно поднимался дым. " * 4).strip()
        source = "– Где Ясарик? – сразу спросил Вальдор.\n\n– Погиб. Кадай погиб, – " + narration
        reply = [{"speaker": "ВАЛЬДОР", "text": "Где Ясарик?", "instruct": "Urgent."},
                 {"speaker": "ЗЕФОН", "text": "Погиб. Кадай погиб,", "instruct": "Grim."},
                 {"speaker": "NARRATOR", "text": narration, "instruct": "Somber narration."}]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            entries = generate_script.process_chunk(
                FakeClient(lambda messages: (json.dumps(reply, ensure_ascii=False), "stop")), "m", source, 1, 1,
                language="Russian", **SAMPLING)
        self.assertEqual(entries[1], {"speaker": "NARRATOR", "text": "сразу спросил Вальдор.",
                                      "instruct": "Somber narration."})
        self.assertEqual([e["speaker"] for e in entries], ["ВАЛЬДОР", "NARRATOR", "ЗЕФОН", "NARRATOR"])
        self.assertIn("Restored 1 passage", out.getvalue())
        # Words the reply moved are not added again.
        moved = [dict(reply[0], text="Где Ясарик? сразу спросил Вальдор."), reply[1], reply[2]]
        self.assertEqual(script_check.restore_missing_text(source, moved, "Russian"), (moved, []))

    MISPRINT = ("Они шли священным и одобренным путями, пока над крепостью не стих ветер. Стражи молча стояли у ворот "
                "и смотрели на пустую дорогу, а за их спинами догорал старый город.")

    def test_a_corrected_misprint_is_put_back_without_another_reply(self):
        items = [("text", self.MISPRINT), ("text", "Beta two goes here.")]

        def reply(messages):
            return json.dumps(_entries(_source(messages).replace("путями", "путям")), ensure_ascii=False), "stop"
        client = FakeClient(reply)
        entries, output = self.script_run(client, items)
        self.assertEqual((client.calls, [e["text"] for e in entries]), (2, [value for _, value in items]))
        self.assertIn("«путям» -> «путями»", output)
        stats = self.stats(output)
        self.assertEqual((stats["repaired_words"], stats["accepted_first_try"], stats["rejected_text"]), (1, 2, 0))

    def test_repaired_words_count_with_the_lines_that_have_them(self):
        items, dropped = [("text", self.MISPRINT + "\n\nBeta two goes here.")], ["two "]

        def reply(messages):
            text = _source(messages).replace("путями", "путям").replace("".join(dropped), "")
            return json.dumps(_entries(*text.split("\n\n")), ensure_ascii=False), "stop"
        entries, output = self.script_run(FakeClient(reply), items)
        self.assertEqual([e["text"] for e in entries], items[0][1].split("\n\n"))
        self.assertIn("«путям» -> «путями»", output)    # in the first half
        self.assertIn("    - missing words: 'two'", output)
        self.assertNotIn("changed words", output)
        self.assertEqual((self.stats(output)["repaired_words"], self.stats(output)["unscripted_chunks"]), (1, 1))
        dropped.clear()
        _, output = self.script_run(FakeClient(reply), items)
        self.assertEqual((self.stats(output)["repaired_words"], self.stats(output)["unscripted_chunks"]), (1, 0))

    def test_previous_source_text_is_in_the_prompt(self):
        prompts = []

        def reply(messages):
            prompts.append(messages[-1]["content"])
            return json.dumps(_entries(_source(messages))), "stop"
        generate_script.process_chunk(FakeClient(reply), "m", "Next part.", 2, 3,
                                      previous_source="Earlier dialogue line.", language="English", **SAMPLING)
        self.assertIn("SOURCE TEXT JUST BEFORE THIS PART", prompts[0])
        self.assertIn("Earlier dialogue line.", prompts[0].split("SOURCE TEXT:")[0])

    def test_prompts_of_all_chunks_start_with_the_same_guide(self):
        # The LLM server reuses the work on the start that a prompt shares with the previous one.
        guide = [{"label": "КЕННЕТ", "gender": "male", "also_called": ["Кеннет"], "about": "captain"}]
        prompts = [generate_script._build_user_prompt(default_prompts.load("Russian")[1], f"Text {n}.", n, 3,
                                                      _entries("Before."), guide) for n in (1, 2, 3)]
        self.assertIn("- КЕННЕТ (male); also called: Кеннет — captain", os.path.commonprefix(prompts))

    def test_chunks_have_the_text_as_the_book_prints_it(self):
        lines = [f"– Кто там, номер {n}? – спросил сторож.\u00a0 Никто не ответил." for n in range(40)]
        for gap in ("\n", "\n" + " " * 30, " \n\t"):
            with self.subTest(gap=gap):
                block = gap.join(lines)
                book = "Начало.\n\n" + block + "\n\nКонец."
                chunks = generate_script.split_into_chunks(book, 300)
                self.assertLessEqual(max(map(len, chunks)), 300)
                end = 0
                for chunk in chunks:
                    start = book.index(chunk, end)
                    self.assertEqual(book[end:start].strip(), "")
                    end = start + len(chunk)
                self.assertEqual(end, len(book))
                # Only the breaks between two chunks are in none of them.
                self.assertGreater(sum(chunk.count("\n") for chunk in chunks), len(lines) / 2)

    def test_chunks_of_a_book_with_blank_lines(self):
        book = "Один два.\n \n\n  Три\nчетыре.\n\nПять шесть семь. Восемь девять! Десять?\n\nКонец."
        self.assertEqual(generate_script.split_into_chunks(book, 32),
                         ["Один два.\n\nТри\nчетыре.", "Пять шесть семь. Восемь девять!", "Десять?\n\nКонец."])

    def test_rejected_chunk_is_retried_in_halves(self):
        chunk = "\n\n".join(f"Paragraph {i} has several words in it." for i in range(4))

        def reply(messages):
            paras = _source(messages).split("\n\n")
            if len(paras) > 2:  # the whole chunk: one word goes missing
                paras[1] = paras[1].replace("several ", "")
            return json.dumps(_entries(*paras)), "stop"
        client = FakeClient(reply)
        out = generate_script.generate_chunk_entries(client, "m", chunk, 1, 1, max_retries=0, language="English",
                                                     **SAMPLING)
        self.assertEqual(client.calls, 3)   # the whole chunk, then its halves
        self.assertEqual(" ".join(e["text"] for e in out).split(), chunk.split())

    def script_run(self, client, items, fingerprint="fingerprint"):
        """(entries, output) of script_items with its checkpoint in self.progress_path; entries
        is None when the run exits."""
        out, entries = io.StringIO(), None
        with mock.patch.object(generate_script, "SCRIPT_PROGRESS_PATH", self.progress_path), \
                contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
            entries = generate_script.script_items(
                client, "m", items, fingerprint, None, *default_prompts.load("Russian"), SAMPLING, "Russian")
        return entries, out.getvalue()

    def stats(self, output):
        lines = [line for line in output.splitlines() if line.startswith("Validation stats: ")]
        self.assertEqual(len(lines), 1, output)
        return json.loads(lines[0].split(": ", 1)[1])

    def test_word_dropped_inside_an_entry_is_rejected(self):
        chunk = "Он не знал, что ответить."
        replies = ["Он знал, что ответить.", chunk]
        client = FakeClient(lambda m: (json.dumps(_entries(replies.pop(0)), ensure_ascii=False), "stop"))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            entries = generate_script.generate_chunk_entries(client, "m", chunk, 1, 1, language="Russian", **SAMPLING)
        self.assertEqual(entries, _entries(chunk))
        self.assertEqual(out.getvalue().count("rejected (attempt"), 1)
        self.assertIn("    - missing words: 'не'", out.getvalue())

    def test_validation_stats_are_printed(self):
        replies = ["Alpha goes here.", "Alpha one goes here."]
        client = FakeClient(lambda m: (json.dumps(_entries(replies.pop(0))), "stop"))
        _, output = self.script_run(client, [("text", "Alpha one goes here.")])
        self.assertEqual(self.stats(output), {
            "replies": 2, "accepted_first_try": 0, "retries": 1, "rejected_text": 1, "rejected_format": 0,
            "cut_off": 0, "restored_runs": 0, "repaired_words": 0, "unscripted_chunks": 0})

    def test_validation_stats_go_on_after_a_resume(self):
        items = [("text", "Alpha one."), ("text", "Beta two.")]
        replies = [("no json", "stop"), ('[{"sp', "length"), (json.dumps(_entries("Alpha one.")), "stop")]

        def failing(messages):
            if not replies:
                raise RuntimeError("server is down")
            return replies.pop(0)
        entries, output = self.script_run(FakeClient(failing), items)
        self.assertIsNone(entries)
        first = self.stats(output)
        self.assertEqual((first["replies"], first["retries"], first["rejected_format"], first["cut_off"]),
                         (3, 4, 1, 1))
        self.assertLess(output.index("Validation stats"), output.index("Error: the LLM API failed"))

        _, output = self.script_run(FakeClient(lambda m: (json.dumps(_entries("Beta two.")), "stop")), items)
        self.assertEqual(self.stats(output), {**first, "replies": 4, "accepted_first_try": 1})

    def test_checkpoint_of_an_old_version_is_ignored(self):
        arguments = ("Alpha one.", 100, "m", "s", "u", SAMPLING, None, "Russian")
        self.assertNotEqual(generate_script._script_fingerprint(*arguments),
                            generate_script._script_fingerprint(*arguments[:-1], "English"))
        for name, of_old in (("no check", {"format": generate_script.SCRIPT_FORMAT_VERSION}),
                             ("chunks without line breaks", {"format": "script-v6", "check": script_check.CHECK_VERSION,
                                                             "language": "Russian"})):
            with self.subTest(name):
                old = hashlib.sha256(json.dumps({
                    **of_old, "chunk_size": 100, "model": "m", "system_prompt": "s",
                    "user_prompt": "u", "sampling": SAMPLING, "guide": [], "book": "Alpha one.",
                }, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
                with open(self.progress_path, "w", encoding="utf-8") as f:
                    json.dump({"fingerprint": old, "completed_items": 1, "entries": _entries("Stale entry.")}, f)
                client = FakeClient(lambda m: (json.dumps(_entries("Alpha one.")), "stop"))
                entries, output = self.script_run(client, [("text", "Alpha one.")],
                                                  generate_script._script_fingerprint(*arguments))
                self.assertIn("Ignoring script checkpoint", output)
                self.assertEqual((client.calls, [e["text"] for e in entries]), (1, ["Alpha one."]))

    def test_counts_of_halves_that_are_thrown_away_are_not_repeated(self):
        attributed = "– Пора, – сказал он тихо."
        items = [("text", "Alpha one."), ("text", attributed + "\n\nBeta two.")]
        down = [True]

        def reply(messages):
            source = _source(messages)
            if source == items[1][1]:
                return json.dumps(_entries("Wrong.")), "stop"
            if source == "Beta two." and down:
                raise RuntimeError("server is down")
            return json.dumps(_entries(source.replace("сказал он тихо.", "")), ensure_ascii=False), "stop"
        for _ in range(2):
            entries, output = self.script_run(FakeClient(reply), items)
            self.assertIsNone(entries)
            self.assertEqual((self.stats(output)["accepted_first_try"], self.stats(output)["restored_runs"]), (1, 0))
        down.clear()
        entries, output = self.script_run(FakeClient(reply), items)
        stats = self.stats(output)
        self.assertEqual((stats["accepted_first_try"], stats["restored_runs"]), (1, 1))
        # Every LLM call is counted: the first chunk, then per run the whole chunk 3 times and the first half.
        self.assertEqual((stats["replies"], stats["rejected_text"]), (1 + 3 * 4 + 1, 9))

    def test_an_api_failure_keeps_the_checkpoint_of_other_settings(self):
        items = [("text", "Alpha one."), ("text", "Beta two.")]
        replies = [(json.dumps(_entries("Alpha one.")), "stop")]

        def reply(messages):
            if not replies:
                raise RuntimeError("server is down")
            return replies.pop()
        self.script_run(FakeClient(reply), items)
        with open(self.progress_path, "rb") as f:
            saved = f.read()
        entries, output = self.script_run(FakeClient(reply), items, fingerprint="mistyped model")
        self.assertIsNone(entries)
        self.assertIn("Validation stats", output)
        with open(self.progress_path, "rb") as f:
            self.assertEqual(f.read(), saved)
        with open(self.progress_path, "wb") as f:
            f.write(b"{broken")
        entries, output = self.script_run(FakeClient(reply), items)
        self.assertIsNone(entries)
        self.assertIn("the earlier checkpoint, which cannot be used here, is kept", output)
        with open(self.progress_path, "rb") as f:
            self.assertEqual(f.read(), b"{broken")

    def test_structure_items_do_not_replace_the_checkpoint_of_other_settings(self):
        items = [(HEADING, "Глава 1"), (SCENE_BREAK, None), ("text", "Alpha one."), ("text", "Beta two.")]
        replies = [(json.dumps(_entries("Alpha one.")), "stop")]

        def reply(messages):
            if not replies:
                raise RuntimeError("server is down")
            return replies.pop()
        self.script_run(FakeClient(reply), items)
        with open(self.progress_path, "rb") as f:
            saved = f.read()
        entries, output = self.script_run(FakeClient(reply), items, fingerprint="mistyped model")
        self.assertIsNone(entries)
        self.assertNotIn("Progress is saved", output)
        with open(self.progress_path, "rb") as f:
            self.assertEqual(f.read(), saved)
        client = FakeClient(lambda m: (json.dumps(_entries("Beta two.")), "stop"))
        entries, _ = self.script_run(client, items)
        self.assertEqual((client.calls, len(entries)), (1, 4))

    def test_a_first_run_saves_its_counts_when_the_api_fails(self):
        items = [("text", "Alpha one.\n\nBeta two.")]

        def reply(messages):
            source = _source(messages)
            if source == "Beta two.":
                raise RuntimeError("server is down")
            return json.dumps(_entries("Wrong." if source == items[0][1] else source)), "stop"
        entries, output = self.script_run(FakeClient(reply), items)
        self.assertIsNone(entries)
        self.assertIn("Progress is saved", output)
        first = self.stats(output)
        self.assertEqual((first["replies"], first["rejected_text"]), (4, 3))
        _, output = self.script_run(FakeClient(lambda m: (json.dumps(_entries(_source(m))), "stop")), items)
        self.assertEqual(self.stats(output)["replies"], 5)

    def test_rejected_chunk_does_not_stop_the_script_and_is_retried_alone(self):
        items = [("text", "Alpha one goes here."), ("text", "Beta two goes here.\nGamma line three."),
                 ("text", "Delta four goes here.")]
        failing = {"Beta"}

        def reply(messages):
            source = _source(messages)
            if any(word in source for word in failing):
                return json.dumps(_entries("Wrong text entirely.")), "stop"
            return json.dumps(_entries(*source.split("\n"))), "stop"

        entries, output = self.script_run(FakeClient(reply), items)
        first = self.stats(output)
        self.assertEqual(first["unscripted_chunks"], 1)
        self.assertEqual([(e["text"], e["speaker"], e["src"], bool(e.get("_script_failed"))) for e in entries],
                         [("Alpha one goes here.", "NARRATOR", 0, False), ("Beta two goes here.", "NARRATOR", 1, True),
                          ("Gamma line three.", "NARRATOR", 1, False), ("Delta four goes here.", "NARRATOR", 2, False)])

        failing.clear()
        client = FakeClient(reply)
        entries, output = self.script_run(client, items)
        self.assertEqual(self.stats(output)["unscripted_chunks"], 0)
        self.assertEqual(self.stats(output)["replies"], first["replies"] + 1)
        self.assertEqual(client.calls, 1)   # only the chunk that failed
        self.assertEqual([e["text"] for e in entries], ["Alpha one goes here.", "Beta two goes here.",
                                                        "Gamma line three.", "Delta four goes here."])
        self.assertFalse(any(e.get("_script_failed") for e in entries))

    PARTS = ("– Alpha one, – said Bob.", "– Beta two!", "– Gamma three, – said Ann.", "– Delta four?")

    def parts_reply(self, failing, prompts=None):
        """A fake LLM that gives each paragraph to ANN and rejects the parts with a word of `failing`."""
        def reply(messages):
            source = _source(messages)
            if prompts is not None:
                prompts[source] = messages[-1]["content"]
            if any(word in source for word in failing):
                return json.dumps(_entries("Wrong text entirely.")), "stop"
            return json.dumps([{"speaker": "ANN", "text": p, "instruct": "a"} for p in source.split("\n\n")]), "stop"
        return FakeClient(reply)

    def marked(self, entries):
        return [(e["text"], e["speaker"], bool(e.get("_script_failed"))) for e in entries]

    def test_the_accepted_parts_of_a_rejected_chunk_keep_their_speakers(self):
        items = [("text", "\n\n".join(self.PARTS)), ("text", "– Omega five.")]
        prompts = {}
        entries, output = self.script_run(self.parts_reply({"Beta"}, prompts), items)
        self.assertEqual(self.marked(entries),
                         [(p, "NARRATOR" if "Beta" in p else "ANN", "Beta" in p) for p in self.PARTS]
                         + [("– Omega five.", "ANN", False)])
        self.assertEqual([e["src"] for e in entries], [0] * 4 + [1])
        stats = self.stats(output)
        self.assertEqual((stats["unscripted_chunks"], stats["accepted_first_try"]), (1, 1))
        # What follows a rejected part does not see its dialogue as narration.
        previous = prompts["\n\n".join(self.PARTS[2:])].split("Previous section ended with:")[1]
        self.assertIn("Alpha one", previous.split("SOURCE TEXT JUST BEFORE")[0])
        self.assertNotIn("Beta two", previous.split("SOURCE TEXT JUST BEFORE")[0])

        client = self.parts_reply(set())
        entries, output = self.script_run(client, items)
        self.assertEqual((client.calls, self.marked(entries)),
                         (1, [(p, "ANN", False) for p in (*self.PARTS, "– Omega five.")]))

    def test_a_rejected_part_becomes_one_narrator_line_per_paragraph(self):
        lines = [f"– Line {'x' * n} goes here." for n in range(1, 17)]
        entries, _ = self.script_run(self.parts_reply({"Line"}), [("text", "\n".join(lines))])
        self.assertEqual(self.marked(entries), [(line, "NARRATOR", True) for line in lines])

    def test_a_retry_that_fails_never_leaves_more_narrator_lines(self):
        items = [("text", "\n\n".join(self.PARTS)), ("text", "– Omega five.")]

        def failed(failing):
            entries, _ = self.script_run(self.parts_reply(failing), items)
            self.assertEqual([e["text"] for e in entries], [*self.PARTS, "– Omega five."])
            return [e["text"] for e in entries if e.get("_script_failed")]
        self.assertEqual(failed({"Beta", "Gamma"}), list(self.PARTS[1:3]))
        self.assertEqual(failed({"Beta", "Gamma"}), list(self.PARTS[1:3]))
        self.assertEqual(failed({"Alpha", "Beta", "Delta"}), [self.PARTS[1]])   # only the failed part is asked for
        self.assertEqual(failed({"Beta"}), [self.PARTS[1]])
        self.assertEqual(failed({"Alpha", "Gamma", "Delta"}), [])

    def main_run(self, reply, book, *arguments, language=None):
        """(exit code, output lines, written script) of generate_script.main() on the text `book`."""
        root = os.path.dirname(self.progress_path)
        config, book_path = os.path.join(root, "config.json"), os.path.join(root, "book.txt")
        utils.atomic_json_write({"generation": {"character_guide_section_chars": 0},
                                 **({"language": language} if language else {})}, config)
        with open(book_path, "w", encoding="utf-8") as f:
            f.write(book)
        out, code = io.StringIO(), 0
        with mock.patch.multiple(generate_script, SCRIPT_PROGRESS_PATH=self.progress_path,
                                 SCRIPT_SOURCES_PATH=os.path.join(root, "script_sources.json"),
                                 OpenAI=lambda **kwargs: FakeClient(reply)), \
                mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": config}), \
                mock.patch.object(sys, "argv", ["generate_script.py", book_path, *arguments]), \
                contextlib.redirect_stdout(out):
            try:
                generate_script.main()
            except SystemExit as e:
                code = e.code
        with open(os.path.join(root, "annotated_script.json"), encoding="utf-8") as f:
            return code, out.getvalue().splitlines(), json.load(f)

    def test_script_keeps_the_fallback_mark(self):
        book = "Alpha one goes here.\n\n***\n\nBeta two goes here.\n\nGamma line three.\n\n***\n\nDelta four."
        failing = {"Beta"}

        def reply(messages):
            source = _source(messages)
            wrong = any(word in source for word in failing)
            return json.dumps(_entries("Wrong text entirely." if wrong else source)), "stop"
        code, output, script = self.main_run(reply, book)
        self.assertEqual(code, 1)
        self.assertEqual([(e["text"], e.get("fallback")) for e in script if e["text"]],
                         [("Alpha one goes here.", None), ("Beta two goes here.", True), ("Gamma line three.", None),
                          ("Delta four.", None)])
        self.assertFalse([e for e in script if "_script_failed" in e])
        self.assertLess(output.index("Text check: the lines have every word of the book."), len(output) - 1)
        self.assertIn("Text check: 1 line(s) lost their speakers in a failed script chunk.", output)

        failing.clear()
        self.assertEqual(self.main_run(reply, book, "--only-failed")[0], 0)
        project.ProjectManager(os.path.dirname(self.progress_path)).put_retried_parts()     # as the app does
        self.assertEqual(self.read("annotated_script.json"),
                         [{k: v for k, v in {**e, "instruct": "n"}.items() if k != "fallback"} if "fallback" in e else e
                          for e in script])

    def test_replies_are_checked_in_the_language_of_the_settings(self):
        book = "The captain counted 42 ships before the night fell over the cold and quiet harbour."

        def reply(messages):
            return json.dumps(_entries(_source(messages).replace("42", "forty-two"))), "stop"
        code, output, script = self.main_run(reply, book, language="English")
        self.assertEqual((code, script[0]["text"]), (0, book.replace("42", "forty-two")))
        self.assertFalse([line for line in output if "Put back" in line])

    def test_script_reads_the_book_as_the_text_check_does(self):
        def reply(messages):
            return json.dumps(_entries(_source(messages))), "stop"
        for arguments in ((), ("--single-speaker",)):
            with self.subTest(arguments):
                code, _, script = self.main_run(reply, "He said \u00e2\u20ac\u0153no\u00e2\u20ac\x9d.", *arguments)
                self.assertEqual((code, script[0]["text"]), (0, "He said \u201cno\u201d."))

    def test_a_damaged_book_leaves_no_code_in_the_script(self):
        code, output, script = self.main_run(None, _read_as_cp1252(MojibakeTests.CLEAN), "--single-speaker",
                                             language="English")
        self.assertEqual((code, [e["text"] for e in script]), (0, [MojibakeTests.CLEAN]))
        self.assertIn("Text check: the lines have every word of the book.", output)

    def test_single_speaker_script_prints_the_text_check(self):
        code, output, _ = self.main_run(None, "Глава 1\n\nВечер был холодным.", "--single-speaker")
        self.assertEqual(code, 0)
        self.assertLess(output.index("Text check: the lines have every word of the book."), len(output) - 1)


    def read(self, name):
        with open(os.path.join(os.path.dirname(self.progress_path), name), encoding="utf-8") as f:
            return json.load(f)

    def test_single_mode_headings_use_the_narrator(self):
        sentences = {"English": ("Chapter 2", "The mill turned slowly while the rain went on.", "Nobody came."),
                     "Russian": ("Глава 2", "Мельница медленно вертелась, а дождь всё шёл.", "Никто не пришёл.")}
        for language, (heading, sentence, end) in sentences.items():
            gap = " " if language == "English" else "\n" + " " * 20
            book = "\n\n".join([heading, gap.join([sentence] * 90), sentence, "***", heading, end])
            for arguments, narrator in (((), "Narrator"), (("--speaker-name", " Ольга\u00a0"), "Ольга"),
                                        (("--speaker-name", "narrator"), "narrator"), (("--speaker-name", " "), "Narrator")):
                with self.subTest(language, narrator=narrator, arguments=arguments):
                    code, output, script = self.main_run(None, book, "--single-speaker", *arguments, language=language)
                    self.assertEqual(code, 0)
                    self.assertIn("Text check: the lines have every word of the book.", output)
                    self.assertEqual({e["speaker"] for e in script if e.get("structure") != SCENE_BREAK}, {narrator})
                    self.assertEqual([(e["structure"], e["text"]) for e in script if "structure" in e],
                                     [(HEADING, heading), (SCENE_BREAK, ""), (HEADING, heading)])
                    self.assertEqual(self.read("state.json")["narration"], {"mode": "single", "narrator": narrator})
                    # Each line has the book passage it is from, as in a multi-voice script; its spaces are its own.
                    chunks = [" ".join(chunk.split()) for chunk in self.read("script_sources.json")["chunks"]]
                    lines = [e for e in script if "structure" not in e]
                    self.assertEqual({e["src"] for e in lines}, {0, 1, 2})
                    self.assertEqual([line["text"] for line in lines
                                      if " ".join(line["text"].split()) not in chunks[line["src"]]], [])
                    self.assertTrue(all(len(line["text"]) <= 500 for line in lines))

    def test_the_log_names_marks_that_cannot_be_read(self):
        def reply(messages):
            return json.dumps(_entries(_source(messages))), "stop"
        for book, language, notes in (("– Пора, – сказал Олег.", "Russian", 0), ("– Пора, – сказал Олег.", "English", 1)):
            with self.subTest(language=language):
                code, output, _ = self.main_run(reply, book, language=language)
                self.assertEqual((code, sum("do not tell what is speech" in line for line in output)), (0, notes))

    def test_the_narration_mode_changes_only_with_the_script(self):
        def reply(messages):
            return json.dumps(_entries(_source(messages))), "stop"

        def down(messages):
            raise openai.APIError("server is down", httpx.Request("POST", "http://llm"), body=None)
        root, book = os.path.dirname(self.progress_path), "Alpha one goes here."
        single, multi = {"mode": "single", "narrator": "Olga"}, {"mode": "multi", "narrator": "NARRATOR"}
        utils.atomic_json_write({"input_file_path": "x", "other": 1}, os.path.join(root, "state.json"))
        utils.save_narration(root, "multi", "Vera", unreviewed=True, relabelled="Olga")
        for name, llm, text, arguments, code, narration in (
                ("one narrator", None, book, ("--single-speaker", "--speaker-name", "Olga"), 0, single),
                ("the LLM is down", down, book, (), 1, single),
                ("no text", None, "", ("--single-speaker",), 1, single),
                ("many voices", reply, book, (), 0, multi),
                ("no text again", None, "", ("--single-speaker",), 1, multi),
                ("one narrator again", None, book, ("--single-speaker", "--speaker-name", "Olga"), 0, single),
                ("a partial script", lambda messages: (json.dumps(_entries("Wrong.")), "stop"), book, (), 1, multi)):
            with self.subTest(name):
                self.assertEqual(self.main_run(llm, text, *arguments)[0], code)
                self.assertEqual(self.read("state.json"), {"input_file_path": "x", "other": 1, "narration": narration})

    def test_a_mode_that_cannot_be_saved_leaves_the_old_script_and_its_passages(self):
        names = "annotated_script.json", "script_sources.json", "state.json"
        self.main_run(None, "The old book.", "--single-speaker")
        before = [self.read(name) for name in names]
        with mock.patch.object(generate_script, "save_narration", side_effect=PermissionError("in use")), \
                self.assertRaises(PermissionError):
            self.main_run(None, "Alpha one goes here.", "--single-speaker")
        self.assertEqual([self.read(name) for name in names], before)

    def test_labels_are_written_without_outer_spaces(self):
        book = "Alpha one goes here."
        for name, (reply, *arguments) in {
                "reply": (lambda messages: (json.dumps([{"speaker": " ALPHA\u00a0", "text": _source(messages),
                                                         "instruct": ""}]), "stop"),),
                "single speaker": (None, "--single-speaker", "--speaker-name", " ALPHA ")}.items():
            with self.subTest(name):
                self.assertEqual([e["speaker"] for e in self.main_run(reply, book, *arguments)[2]], ["ALPHA"])

    def test_labels_are_written_without_markup(self):
        def reply(messages):
            return json.dumps([{"speaker": label, "text": text, "instruct": ""} for label, text in (
                ("**ALPHA**", "Alpha one goes here."), ("COUNTESS ***", "Good."), ("OLD_MAN", "Bad."))]), "stop"
        self.assertEqual([e["speaker"] for e in self.main_run(reply, "Alpha one goes here. Good. Bad.")[2]],
                         ["ALPHA", "COUNTESS", "OLD MAN"])
        [entry] = character_guide._normalize([{"label": "**Графиня ***", "also_called": ["графиня ***"],
                                               "replaces": ["`Старуха`"]}])
        self.assertEqual((entry["label"], entry["also_called"], entry["replaces"]),
                         ("ГРАФИНЯ", ["графиня ***"], ["СТАРУХА"]))


class ScriptRetryTests(unittest.TestCase):
    """Generate Script for the failed parts of a finished script alone (--only-failed): it asks only
    for these parts, and the app puts the answers into the lines."""

    PARTS = (("Alpha opens the old gate.", "Anna waits for him behind the wall."),
             ("– Beta calls from the yard.", "– Gamma answers from the roof.", "– Delta keeps quiet as ever.",
              "– Epsilon laughs at both of them."),
             ("– Zeta closes the heavy gate.", "Night falls over the empty yard."))

    def setUp(self):
        self.root = _fresh_data_dir(self)
        self.checkpoint = os.path.join(self.root, "script_progress.json")
        self.use_book("\n\n***\n\n".join("\n\n".join(part) for part in self.PARTS))
        self.configure()
        for patcher in (mock.patch.multiple(generate_script, SCRIPT_PROGRESS_PATH=self.checkpoint,
                                            SCRIPT_SOURCES_PATH=os.path.join(self.root, "script_sources.json")),
                        mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": os.path.join(self.root, "config.json")})):
            patcher.start()
            self.addCleanup(patcher.stop)
        guide_path = mock.patch.object(character_guide, "GUIDE_PATH", os.path.join(self.root, "character_guide.json"))
        guide_path.start()
        self.addCleanup(guide_path.stop)
        self.pm = project.ProjectManager(self.root)

    def use_book(self, text):
        self.book = os.path.join(self.root, "book.txt")
        with open(self.book, "w", encoding="utf-8") as f:
            f.write(text)
        utils.atomic_json_write({"input_file_path": self.book}, os.path.join(self.root, "state.json"))

    def configure(self, **generation):
        self.write("config.json", {"generation": {"character_guide_section_chars": 0, "chunk_size": 500, **generation},
                                   "tts": {"check_clips": False}})

    def write(self, name, data):
        utils.atomic_json_write(data, os.path.join(self.root, name))

    def read(self, name):
        with open(os.path.join(self.root, name), encoding="utf-8") as f:
            return json.load(f)

    def script_stage(self, *failing, arguments=(), stop_at=None, down_at=None, guide_refused=False):
        """(exit code, output) of generate_script.main(). The LLM gives each paragraph to its first word, and a
        wrong reply to a source with a word of `failing`; at `stop_at` the process ends, at `down_at` the server
        is down. `asked` has the source and the context of each request, a retry of the same source once.
        `guides` counts the requests for a character guide, each of which is answered with another one or refused as
        too large."""
        self.asked, self.guides = {}, 0

        def reply(messages):
            if "BOOK SECTION (" in messages[1]["content"]:
                self.guides += 1
                if guide_refused:
                    raise openai.BadRequestError("too large", response=httpx.Response(
                        400, request=httpx.Request("POST", "http://llm")), body=None)
                about = f"Waits {time.perf_counter()}."
                return _guide_reply({"label": "ANNA", "gender": "female", "about": about}), "stop"
            source = _source(messages)
            self.asked[source] = messages[1]["content"].split("SOURCE TEXT:", 1)[0]
            if stop_at and stop_at in source:
                raise KeyboardInterrupt
            if down_at and down_at in source:
                raise RuntimeError("server is down")
            if any(word in source for word in failing):
                return json.dumps(_entries("Wrong text entirely.")), "stop"
            return json.dumps([{"speaker": script_check.words(p)[0].upper(), "text": p, "instruct": "i"}
                               for p in source.split("\n") if p.strip()], ensure_ascii=False), "stop"
        out, code = io.StringIO(), 0
        with mock.patch.object(generate_script, "OpenAI", lambda **kwargs: FakeClient(reply)), \
                mock.patch.object(sys, "argv", ["generate_script.py", self.book, *arguments]), \
                contextlib.redirect_stdout(out):
            try:
                generate_script.main()
            except SystemExit as e:
                code = e.code
            except KeyboardInterrupt:
                code = "stopped"
        return code, out.getvalue()

    def generate(self, *failing, **kwargs):
        """script_stage and what the app does when it has ended: (exit code, output, report of put_retried_parts)."""
        code, output = self.script_stage(*failing, **kwargs)
        return code, output, self.pm.put_retried_parts()

    def retry(self, *failing, **kwargs):
        """generate for the failed parts of the script alone."""
        return self.generate(*failing, arguments=["--only-failed"], **kwargs)

    def script(self):
        return self.read("annotated_script.json")

    def lines(self, lines):
        return [(line["speaker"], line["text"], bool(line.get("fallback"))) for line in lines if line["text"]]

    def lost(self, lines):
        return [line["text"] for line in text_integrity.fallback_lines(lines)]

    def scripted(self, *failed):
        """The lines of a script whose parts with a word of `failed` have no speaker."""
        return [("NARRATOR", p, True) if any(word in p for word in failed) else
                (script_check.words(p)[0].upper(), p, False) for part in self.PARTS for p in part]

    def row(self, word):
        """The position of the row that has `word`."""
        [k] = [k for k, row in enumerate(self.pm.load_chunks()) if word in row["text"]]
        return k

    def uid(self, word):
        return uid_at(self.pm, self.row(word))

    def assert_text_is_whole(self):
        self.assertEqual(self.pm.text_check(force=True)["discrepancies"], [])

    def test_retry_keeps_reviewed_regions(self):
        code, output, report = self.generate("Beta", "Zeta")
        self.assertEqual((code, report, self.lines(self.script())), (1, None, self.scripted("Beta", "Zeta")))
        # The review gave a line before the failed part and one beside it, in the same chunk, other speakers.
        reviewed = self.script()
        for entry in reviewed:
            if "Alpha" in entry["text"] or "Gamma" in entry["text"]:
                entry.update(speaker="REVIEWED", instruct="reviewed")
        self.write("annotated_script.json", reviewed)
        state, sources = self.read("state.json"), self.read("script_sources.json")

        code, output, report = self.retry("Zeta")
        self.assertEqual((code, self.lost(self.script())), (1, [self.PARTS[2][0]]), output)
        code, output, report = self.retry()
        self.assertEqual(list(self.asked), [self.PARTS[2][0]])
        self.assertEqual(code, 0, output)
        after = self.script()
        self.assertEqual([e for e in after if e.get("speaker") not in ("BETA", "ZETA")],
                         [e for e in reviewed if not e.get("fallback")])
        self.assertEqual(self.lines(after), [("REVIEWED", t, f) if "Alpha" in t or "Gamma" in t else (s, t, f)
                                             for s, t, f in self.scripted()])
        self.assertEqual((self.read("state.json"), self.read("script_sources.json")), (state, sources))
        self.assertFalse(os.path.exists(self.checkpoint))
        self.assert_text_is_whole()

    def test_retry_keeps_editor_rows_of_other_sources(self):
        self.generate("Beta")
        rows = self.pm.load_chunks()
        for row in rows:
            if not row.get("fallback"):
                row.update(status="done", audio_path=f"voicelines/{row['uid']}.wav", render_sig="x")
        rows[0].update(speaker="EDITED", pause_after=700)
        self.pm.save_chunks(rows)
        code, output, report = self.retry()
        self.assertEqual((code, report), (0, {"replaced": 1, "new": 1, "left": []}), output)
        after = self.pm.load_chunks()
        self.assertEqual([row for row in after if row["speaker"] != "BETA"], [row for row in rows if not row.get("fallback")])
        [new] = [row for row in after if row["speaker"] == "BETA"]
        self.assertEqual({k: v for k, v in new.items() if k != "uid"},
                         {"speaker": "BETA", "text": self.PARTS[1][0], "instruct": "i", "id": 2, "src": [1],
                          "status": "pending", "audio_path": None})
        self.assertNotIn(new["uid"], [row["uid"] for row in rows])
        self.assertEqual(self.lines(self.script()), self.scripted())     # the script has the same replacement
        self.assert_text_is_whole()

    def test_retry_stops_on_edited_failed_rows(self):
        def split():
            k = self.row("Beta")
            self.pm.insert_chunk(uid_at(self.pm, k))
            self.pm.update_chunk(uid_at(self.pm, k), {"text": "– Beta calls"})
            self.pm.update_chunk(uid_at(self.pm, k + 1), {"text": "from the yard."})
        edits = {"text": lambda: self.pm.update_chunk(self.uid("Beta"), {"text": "– Beta shouts from the yard."}),
                 "direction": lambda: self.pm.update_chunk(self.uid("Beta"), {"instruct": "Loud."}),
                 "pause": lambda: self.pm.update_chunk(self.uid("Beta"), {"pause_after": 900}),
                 "empty line": lambda: self.pm.insert_chunk(self.uid("Beta")), "split": split}
        for name, edit in edits.items():
            with self.subTest(name):
                self.generate("Beta", "Zeta")
                self.pm.load_chunks()
                edit()
                edited = [row for row in self.pm.load_chunks() if row["speaker"] != "ZETA"]
                code, output, report = self.retry()
                self.assertEqual((code, list(self.asked)), (1, [self.PARTS[2][0]]), output)
                self.assertRegex(output, r"line(s 3-4| 3) \(«– Beta.*edited since")
                self.assertIn(("ZETA", self.PARTS[2][0], False), self.lines(self.pm.load_chunks()))
                self.assertEqual([{**row, "id": 0} for row in self.pm.load_chunks() if row["speaker"] != "ZETA"],
                                 [{**row, "id": 0} for row in edited if "Zeta" not in row["text"]])
                self.assertEqual(self.lines(self.script()), self.scripted("Beta"))

    def test_a_deleted_failed_row_stays_deleted(self):
        self.generate("Beta", "Zeta")
        self.pm.load_chunks()
        self.pm.delete_chunk(self.uid("Beta"))
        code, output, report = self.retry()
        self.assertEqual((code, list(self.asked)), (0, [self.PARTS[2][0]]), output)
        self.assertEqual(self.lines(self.pm.load_chunks()), [line for line in self.scripted() if "Beta" not in line[1]])
        [missing] = self.pm.text_check()["discrepancies"]
        self.assertEqual((missing["kind"], missing["book_text"]), ("missing", "Beta calls from the yard."))

    LONG = tuple(f"– {name} says {' '.join([word] * 38)}." for name, word in
                 (("Beta", "river"), ("Gamma", "stone"), ("Delta", "candle")))

    def test_a_failed_row_with_its_speaker_is_resolved(self):
        self.PARTS = (("Alpha opens the old gate.",), self.LONG, ("Night falls over the empty yard.",))
        self.configure(chunk_size=2000)
        self.use_book("\n\n***\n\n".join("\n\n".join(part) for part in self.PARTS))
        for name, resolve in {
                "a character": lambda k: self.pm.update_chunk(uid_at(self.pm, k), {"speaker": "BOB"}),
                "speaker is fine": lambda k: self.pm.set_speaker_ok(uid_at(self.pm, k), True)}.items():
            with self.subTest(name):
                self.generate("Beta", "Gamma", "Delta")
                self.assertEqual(len(self.lost(self.pm.load_chunks())), 3)
                resolve(self.row("Gamma"))
                resolved = self.pm.load_chunks()[self.row("Gamma")]
                code, output, report = self.retry()
                self.assertEqual((code, list(self.asked)), (0, [self.LONG[0], self.LONG[2]]), output)
                self.assertEqual(self.pm.load_chunks()[self.row("Gamma")], resolved)
                self.assertEqual(self.lines(self.pm.load_chunks()),
                                 [(resolved["speaker"], self.LONG[1], True) if line[1] == self.LONG[1] else line
                                  for line in self.scripted()])
                self.assertEqual(self.lines(self.script()), self.scripted("Gamma"))
                self.assert_text_is_whole()
                # The mark is still there: given back to the narrator, the line can be asked for again.
                self.pm.update_chunk(self.uid("Gamma"), {"speaker": "NARRATOR"})
                self.pm.set_speaker_ok(self.uid("Gamma"), False)
                self.assertEqual(self.retry()[0], 0)
                self.assertEqual(list(self.asked), [self.LONG[1]])
                self.assertEqual(self.lines(self.pm.load_chunks()), self.scripted())

    def test_a_retry_asks_with_the_text_around_the_part(self):
        self.generate("Gamma")
        self.pm.load_chunks()
        self.pm.update_chunk(self.uid("Beta"), {"speaker": "RENAMED"})
        self.retry()
        [(source, context)] = self.asked.items()
        self.assertEqual(source, self.PARTS[1][1])
        previous, before, after = re.split("SOURCE TEXT JUST (?:BEFORE|AFTER) THIS PART", context)
        self.assertIn('{"speaker": "RENAMED", "text": "– Beta calls', previous)
        self.assertIn(self.PARTS[1][0], before)
        self.assertNotIn(self.PARTS[1][1], context)
        self.assertIn("\n\n".join(self.PARTS[1][2:]), after)
        self.assertIn(self.PARTS[2][0], after)

    def test_a_part_is_asked_for_as_the_book_prints_it(self):
        chunks = ["Лодка стояла у берега. – Кто там? – крикнул рыбак. Никто не отозвался.",
                  "– Кто там? –\nповторил он тише. «Наверное, ветер», – подумал он."]
        entries = [{"speaker": "X", "text": text, "src": src} for src, text in (
            (0, "Лодка стояла у берега."), (0, "Кто там?"), (0, "крикнул рыбак."), (0, "Никто не отозвался."),
            (1, "Кто там?"), (1, "повторил он тише."), (1, "Наверное, ветер"), (1, "подумал он."))]
        for first, end, texts in ((0, 1, ["Лодка стояла у берега."]), (1, 2, ["– Кто там?"]), (2, 3, ["– крикнул рыбак."]),
                                  (3, 5, ["Никто не отозвался.", "– Кто там? –"]), (5, 6, ["повторил он тише."]),
                                  (6, 7, ["«Наверное, ветер»,"]), (7, 8, ["– подумал он."]), (0, 8, chunks)):
            with self.subTest(texts):
                spans = generate_script._book_spans(entries[first:end], entries[:first], entries[end:], chunks, "Russian")
                self.assertEqual([chunks[k][a:b].strip() for k, a, b in spans], texts)

    def test_a_part_with_other_words_than_the_book_stays(self):
        self.generate("Beta", "Zeta")
        script = self.script()
        script[3]["text"] = "– Beta calls nobody from the yard."
        self.write("annotated_script.json", script)
        code, output, report = self.retry()
        self.assertEqual((code, list(self.asked)), (1, [self.PARTS[2][0]]), output)
        self.assertRegex(output, "part of chunk 2 \\(«– Beta calls nobody.*is not in the book")
        self.assertEqual(self.script()[3], script[3])

    def test_a_part_gets_fewer_lines_without_a_speaker_or_stays(self):
        self.generate("Beta", "Gamma", "Delta", "Epsilon")
        self.assertEqual(self.lines(self.script()), self.scripted("Beta", "Gamma", "Delta", "Epsilon"))
        code, output, report = self.retry("Beta", "Delta")
        self.assertEqual((code, self.lines(self.script())), (1, self.scripted("Beta", "Delta")), output)
        saved = [self.read(name) for name in ("annotated_script.json", "script_progress.json")]
        code, output, report = self.retry("Beta", "Delta")
        self.assertEqual((code, report, self.lines(self.script())), (1, None, self.scripted("Beta", "Delta")))
        self.assertEqual(self.read("annotated_script.json"), saved[0])
        self.assertIn("– Beta", output.split("PARTIAL SCRIPT")[1])
        self.assertIn("– Delta", output.split("PARTIAL SCRIPT")[1])
        self.assertEqual(self.retry()[0], 0)
        self.assertEqual(self.lines(self.script()), self.scripted())
        self.assert_text_is_whole()

    def test_the_review_can_split_and_merge_failed_lines(self):
        self.generate("Beta", "Gamma", "Epsilon")
        script = self.script()
        beta = next(k for k, e in enumerate(script) if "Beta" in e["text"])
        epsilon = next(k for k, e in enumerate(script) if "Epsilon" in e["text"])
        fallback = {"speaker": "NARRATOR", "instruct": "reviewed", "src": 1, "fallback": True}
        script[epsilon:epsilon + 1] = [{**fallback, "text": "Epsilon laughs"}, {**fallback, "text": "at both of them."}]
        script[beta:beta + 2] = [{**fallback, "text": "Beta calls from the yard. Gamma answers from the roof."}]
        self.write("annotated_script.json", script)
        for with_rows in (False, True):
            with self.subTest(with_rows=with_rows):
                self.write("annotated_script.json", script)
                if with_rows:
                    self.pm.load_chunks()
                checkpoint = self.read("script_progress.json")
                code, output, report = self.retry()
                self.assertEqual((code, list(self.asked)), (0, ["\n\n".join(self.PARTS[1][:2]), self.PARTS[1][3]]), output)
                self.assertEqual(self.lines(self.script()), self.scripted())
                if with_rows:
                    self.assertEqual(self.lines(self.pm.load_chunks()), self.scripted())
                self.assert_text_is_whole()
                self.write("script_progress.json", checkpoint)

    def test_a_part_of_two_chunks_and_the_same_words_in_two_parts(self):
        same = "– Beta says again and again the same old thing."
        paragraphs = [f"Line{'x' * n} stands here on its own and waits for the next one to come." for n in range(1, 25)]
        paragraphs[2] = paragraphs[4] = paragraphs[20] = same
        self.PARTS = (paragraphs,)
        self.use_book("\n\n".join(paragraphs))
        chunks = [value for _, value in generate_script.book_items(utils.read_book(self.book), 500, "Russian")]
        last = chunks[0].split("\n\n")[-1]
        first = chunks[1].split("\n\n")[0]
        failing = (same, last, first)
        self.generate(*failing)
        lost = self.lost(self.script())
        self.assertEqual(sorted(lost), sorted(p for p in paragraphs if p in failing))
        rows = self.pm.load_chunks()
        self.assertTrue(any(len(row["src"]) == 2 for row in rows))
        code, output, report = self.retry()
        self.assertEqual((code, self.lines(self.pm.load_chunks())), (0, self.scripted()), output)
        self.assertEqual(self.lines(self.script()), self.scripted())
        for entry in self.script():
            self.assertIn(entry["text"], chunks[entry["src"]])
        self.assert_text_is_whole()

    def test_a_retry_keeps_the_scene_break_behind_the_part(self):
        self.generate("Epsilon")
        rows = self.pm.load_chunks()
        self.assertEqual([row["text"] for row in rows if row.get("scene_break_after")], [self.PARTS[0][1], self.PARTS[1][3]])
        self.retry()
        self.assertEqual([(row["speaker"], row["text"]) for row in self.pm.load_chunks() if row.get("scene_break_after")],
                         [("ANNA", self.PARTS[0][1]), ("EPSILON", self.PARTS[1][3])])

    def test_without_only_failed_the_script_is_a_new_one(self):
        """Also with failed lines, whatever became of them and also when the old lines cannot be read."""
        everything = ["\n\n".join(part) for part in self.PARTS]
        for name in ("untouched", "edited", "waiting answers", "damaged lines", "damaged script"):
            with self.subTest(name):
                self.generate("Beta", "Zeta")
                self.pm.load_chunks()
                if name == "edited":
                    self.pm.update_chunk(self.uid("Beta"), {"text": "– Beta shouts."})
                elif name == "waiting answers":
                    self.script_stage(arguments=["--only-failed"])
                elif name.startswith("damaged"):
                    with open(self.pm.chunks_path if "lines" in name else self.pm.script_path, "w") as f:
                        f.write("{broken")
                code, output, report = self.generate("Beta")
                self.assertEqual((code, report, list(self.asked)[0], os.path.exists(self.pm.chunks_path)),
                                 (1, None, everything[0], False), output)
                self.assertEqual(self.lines(self.script()), self.scripted("Beta"))
                self.assertEqual((self.generate()[0], list(self.asked)), (0, everything))
                self.assertEqual(self.lines(self.script()), self.scripted())
                self.assertFalse(os.path.exists(self.checkpoint))

    def test_a_new_script_that_cannot_start_keeps_the_failed_lines(self):
        self.generate("Beta")
        rows = self.pm.load_chunks()
        self.assertEqual(self.generate(down_at="Alpha")[0], 1)
        self.assertEqual((self.pm.load_chunks(), self.failed_lines()), (rows, (1, 0)))
        self.assertEqual((self.retry()[0], list(self.asked)), (0, [self.PARTS[1][0]]))

    def test_a_retry_without_parts_to_ask_for_changes_nothing(self):
        names = ("annotated_script.json", "chunks.json", "script_progress.json", "script_sources.json", "state.json")
        self.generate("Beta")
        self.pm.load_chunks()
        for name, change in {"nothing left": lambda: self.pm.update_chunk(self.uid("Beta"), {"speaker": "BOB"}),
                             "other settings": lambda: (self.pm.update_chunk(self.uid("Beta"), {"speaker": "NARRATOR"}),
                                                        self.configure(temperature=0.9))}.items():
            with self.subTest(name):
                self.assertEqual(self.failed_lines(), (1, 0))
                change()
                self.assertEqual((self.failed_lines(), self.excluded()), ((0, 0), int(name == "other settings")))
                before = [self.read(name) for name in names]
                code, output = self.script_stage(arguments=["--only-failed"])
                self.assertEqual((code, self.asked, [self.read(name) for name in names]), (1, {}, before))
                self.assertIn("Error: ", output)
                self.pm.update_chunk(self.uid("Beta"), {"speaker": "NARRATOR"})

    def failed_lines(self):
        """(how many lines a retry asks for, how many it leaves as they are)"""
        return generate_script.failed_lines(self.root, self.pm._load_config(), self.book)[:2]

    def excluded(self):
        """How many lines a retry with the settings of the script would ask for, with others."""
        return generate_script.failed_lines(self.root, self.pm._load_config(), self.book)[2]

    def test_the_app_knows_how_many_lines_the_settings_exclude(self):
        def other_model():
            self.write("config.json", {**self.read("config.json"), "llm": {"model_name": "other"}})
        for name, change in (("chunk size", lambda: self.configure(chunk_size=600)), ("model", other_model),
                             ("language", lambda: self.write("config.json", {**self.read("config.json"),
                                                                             "language": "English"}))):
            with self.subTest(name):
                self.configure()
                self.generate("Beta", "Delta", "Zeta")
                self.pm.load_chunks()
                self.pm.update_chunk(self.uid("Delta"), {"text": "– Delta says nothing."})
                self.pm.set_speaker_ok(self.uid("Zeta"), True)
                self.assertEqual((self.failed_lines(), self.excluded()), ((1, 1), 0))
                change()
                self.assertEqual((self.failed_lines(), self.excluded()), ((0, 0), 1))
                self.configure()
                self.assertEqual((self.failed_lines(), self.excluded()), ((1, 1), 0))
        self.retry("Beta")      # the checkpoint is written again
        self.configure(chunk_size=600)
        self.assertEqual(self.excluded(), 1)
        self.use_book("Another book.")
        self.assertEqual((self.failed_lines(), self.excluded()), ((0, 0), 0))

    def test_the_app_knows_how_many_lines_a_retry_asks_for(self):
        self.assertEqual(self.failed_lines(), (0, 0))
        self.script_stage("Beta", "Delta", down_at="Zeta")
        self.assertEqual(self.failed_lines(), (0, 0))   # an unfinished script
        self.generate("Beta", "Delta", "Zeta")
        self.assertEqual(self.failed_lines(), (3, 0))
        self.pm.load_chunks()
        self.assertEqual(self.failed_lines(), (3, 0))
        self.pm.set_speaker_ok(self.uid("Beta"), True)
        self.assertEqual(self.failed_lines(), (2, 0))
        self.pm.update_chunk(self.uid("Delta"), {"text": "– Delta says nothing."})
        self.assertEqual(self.failed_lines(), (1, 1))
        code, output, report = self.retry()
        self.assertEqual((code, list(self.asked)), (1, [self.PARTS[2][0]]), output)
        self.assertEqual(self.failed_lines(), (0, 1))

    def test_the_prompt_says_where_a_part_stands_in_the_book(self):
        """The first and the last text of the book are named as such, and no other part of their chunks."""
        beginning, end = "(Beginning of text)", "(End of text)"
        for failing, retried, expected in (
                (["Alpha"], [], {self.PARTS[0][0]: beginning}), (["Anna"], [], {self.PARTS[0][1]: "(Part 1 of 3)"}),
                (["Beta"], [], {self.PARTS[1][0]: "(Part 2 of 3)"}),
                (["Zeta"], [], {self.PARTS[2][0]: "(Part 3 of 3)"}), (["Night"], [], {self.PARTS[2][1]: end}),
                (["Zeta", "Night"], ["Zeta"], {"\n\n".join(self.PARTS[2]): end, self.PARTS[2][0]: "(Part 3 of 3)",
                                               self.PARTS[2][1]: end})):
            with self.subTest(failing):
                self.generate(*failing)
                self.assertIn(beginning, self.asked["\n\n".join(self.PARTS[0])])
                self.retry(*retried)
                self.assertEqual({source: next(label for label in (beginning, end, "(Part 1 of 3)", "(Part 2 of 3)",
                                                                   "(Part 3 of 3)") if label in context)
                                  for source, context in self.asked.items()}, expected)
                for source, context in self.asked.items():
                    self.assertEqual("SOURCE TEXT JUST AFTER THIS PART" in context, end not in context)

    def test_the_same_words_are_told_apart_by_the_lines_around_them(self):
        same, refrain = "– Beta says it again.", "– Gamma nods."
        repeated = [same, "– Gamma looks at the river.", same, "– Delta looks at the river.", same]
        text, direction = {"text": "– Beta stays silent."}, {"instruct": "Loud."}

        def edit(data):
            return lambda k: self.pm.update_chunk(uid_at(self.pm, k), data)

        def delete(k):
            self.pm.delete_chunk(uid_at(self.pm, k))
        for name, paragraphs, changes, asked in (
                *((f"{name} {k}", repeated, {2 * k: change}, [j for j in range(3) if j != k])
                  for name, change in (("text", edit(text)), ("direction", edit(direction)), ("deleted", delete))
                  for k in range(3)),
                ("two of them", repeated, {0: edit(text), 4: edit(direction)}, [1]),
                ("and a line beside one", repeated, {0: edit(text), 1: edit(text)}, [1, 2]),
                ("the same lines around them", [same, refrain, same, refrain, same], {2: edit(text)}, [0, 2])):
            with self.subTest(name):
                self.PARTS = (paragraphs,)
                self.use_book("\n\n".join(paragraphs))
                self.generate(same)
                self.pm.load_chunks()
                for k in sorted(changes, reverse=True):
                    changes[k](k)
                before = self.pm.load_chunks()
                places = [k for k, row in enumerate(before) if row.get("fallback") and row["text"] == same
                          and row["instruct"] != "Loud."]
                self.assertEqual(self.failed_lines()[0], len(asked))
                output = self.retry()[1]
                after = self.pm.load_chunks()
                self.assertEqual([row["speaker"] for row in after],
                                 ["BETA" if k in places else row["speaker"] for k, row in enumerate(before)], output)
                self.assertEqual([k for k, e in enumerate(self.script()) if e["speaker"] == "BETA"],
                                 [2 * k for k in asked])
                self.assertNotIn("tell", output)

    def test_the_same_words_that_cannot_be_told_apart_stay(self):
        same = "– Beta says it again."
        self.PARTS = ([same, "– Gamma looks at the river.", same, "– Delta looks at the river.", same],)
        self.use_book("\n\n".join(self.PARTS[0]))
        self.generate(same)
        self.pm.load_chunks()
        for k in (0, 1, 3):
            self.pm.update_chunk(uid_at(self.pm, k), {"text": "– Nobody says a word."})
        self.assertEqual(self.failed_lines(), (1, 2))
        rows = self.pm.load_chunks()
        code, output, report = self.retry()
        self.assertEqual((code, report), (1, {"replaced": 1, "new": 1, "left": []}), output)
        after = self.pm.load_chunks()
        self.assertEqual((after[:4], after[4]["speaker"]), (rows[:4], "BETA"))
        left = output.split("PARTIAL SCRIPT")[1]
        self.assertRegex(left, r"line 1 \(.*\): edited since the script was written")
        self.assertRegex(left, r"line 3 \(.*\): .*cannot tell .*same words")

    def test_a_retry_takes_the_guide_of_the_script_and_builds_none(self):
        guide = os.path.join(self.root, "character_guide.json")
        for name, before, after, refused in (("another section size", 1000, 400, False),
                                             ("the server refused the guide", 1000, 400, True),
                                             ("switched on since", 0, 1000, False)):
            with self.subTest(name):
                if os.path.exists(guide):
                    os.remove(guide)
                self.configure(character_guide_section_chars=before)
                self.generate("Beta", guide_refused=refused)
                self.assertEqual(self.guides, int(before > 0))
                has_guide = os.path.exists(guide)
                self.assertEqual(has_guide, before > 0 and not refused)
                saved = self.read("character_guide.json") if has_guide else None
                self.configure(character_guide_section_chars=after)
                self.assertEqual(self.failed_lines(), (1, 0))
                code, output, report = self.retry()
                self.assertEqual((code, self.guides, list(self.asked)), (0, 0, [self.PARTS[1][0]]), output)
                self.assertEqual("Waits " in self.asked[self.PARTS[1][0]], has_guide)
                self.assertEqual(self.lines(self.script()), self.scripted())
                self.assertEqual(self.read("character_guide.json") if os.path.exists(guide) else None, saved)

    def test_a_damaged_guide_makes_the_next_script_a_new_one(self):
        """The script stage builds the guide again, so its script is not the one the failed lines are from."""
        self.generate("Beta")
        self.configure(character_guide_section_chars=1000)
        self.assertEqual(self.failed_lines(), (1, 0))   # there is no guide yet, as for the script
        with open(os.path.join(self.root, "character_guide.json"), "w") as f:
            f.write("{broken")
        self.assertRaisesRegex(utils.ProjectFileError, "character_guide.json", self.failed_lines)

    def test_what_was_scripted_before_a_stop_is_put_in(self):
        for name, stop, code in (("the process ends", {"stop_at": "Zeta"}, "stopped"),
                                 ("the server is down", {"down_at": "Zeta"}, 1)):
            for rows in (False, True):
                with self.subTest(name, rows=rows):
                    self.generate("Beta", "Zeta")
                    if rows:
                        self.pm.load_chunks()
                    result = self.retry(**stop)
                    self.assertEqual((result[0], result[2]), (code, {"replaced": 1, "new": 1, "left": []}), result[1])
                    self.assertEqual(self.lines(self.script()), self.scripted("Zeta"))
                    self.assertEqual(self.lines(self.pm.load_chunks()), self.scripted("Zeta"))
                    self.assert_text_is_whole()
                    self.assertEqual((self.retry()[0], list(self.asked)), (0, [self.PARTS[2][0]]))
                    self.assertEqual(self.lines(self.script()), self.scripted())

    def test_every_stop_between_the_writes_is_finished_later(self):
        """A stop before each write of put_retried_parts, with rows that were there before the retry, that were
        built while it ran, and without rows; the rest of the parts can still be asked for."""
        real_write, real_remove = project.atomic_json_write, os.remove

        def put(stop_before=None):
            """Runs put_retried_parts up to its write number `stop_before`; returns the names of the writes."""
            writes = []

            def step(path):
                if len(writes) == stop_before:
                    raise KeyboardInterrupt
                writes.append(os.path.basename(path))

            def write(data, path, *args, **kwargs):
                step(path)
                real_write(data, path, *args, **kwargs)

            def remove(path, *args, **kwargs):
                if path == self.checkpoint:
                    step(path)
                real_remove(path, *args, **kwargs)
            with mock.patch.object(project, "atomic_json_write", write), mock.patch.object(os, "remove", remove), \
                    contextlib.suppress(KeyboardInterrupt):
                project.ProjectManager(self.root).put_retried_parts()
            return writes

        def content():
            rows = [{k: v for k, v in row.items() if k != "uid"} for row in self.read("chunks.json")] \
                if os.path.exists(self.pm.chunks_path) else None
            return rows, self.script(), os.path.exists(self.checkpoint) and self.read("script_progress.json")

        script, checkpoint = "annotated_script.json", "script_progress.json"
        for name, before, during, writes in (
                ("rows", True, False, ["chunks.json", script, checkpoint]),
                ("rows built meanwhile", False, True, [checkpoint, "chunks.json", script, checkpoint]),
                ("no rows", False, False, [script, checkpoint])):
            for failing in ((), ("Zeta",)):
                self.generate("Beta", "Gamma", "Zeta")
                if before:
                    self.pm.load_chunks()
                self.script_stage(*failing, arguments=["--only-failed"])
                if during:
                    self.pm.load_chunks()
                saved = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, saved)
                shutil.copytree(self.root, saved, dirs_exist_ok=True)

                self.assertEqual(put(), writes)
                expected = content()
                self.assertEqual(self.lines(expected[1]), self.scripted(*failing))
                self.assertEqual(bool(expected[2]), bool(failing))
                self.assert_text_is_whole()
                for stop in range(len(writes) + 1):
                    with self.subTest(name, failing=failing, stop=stop):
                        for file in ("chunks.json", script, checkpoint):
                            if os.path.exists(os.path.join(self.root, file)):
                                real_remove(os.path.join(self.root, file))
                        shutil.copytree(saved, self.root, dirs_exist_ok=True)
                        self.assertEqual(put(stop), writes[:stop])
                        self.assert_text_is_whole()
                        put()       # the next start of the app
                        self.assertEqual(content(), expected)
                        self.assertEqual(put(), [])
                        self.assertEqual(content(), expected)

    def test_rows_changed_before_the_results_are_put_in_stay(self):
        """The app could not put the results in when the retry ended, and the user went on."""
        self.generate("Beta", "Gamma", "Zeta")
        self.pm.load_chunks()
        code, output = self.script_stage(arguments=["--only-failed"])
        for index, data in ((self.row("Beta"), {"text": "– Beta shouts."}),):
            self.pm.update_chunk(uid_at(self.pm, index), data)
        report = self.pm.put_retried_parts()
        self.assertEqual((report["replaced"], report["new"], len(report["left"])), (1, 1, 1))
        self.assertIn("line 3 («– Beta shouts.»)", report["left"][0])
        self.assertEqual(self.lines(self.pm.load_chunks()),
                         [("NARRATOR", "– Beta shouts.", True) if "Beta" in line[1] else line
                          for line in self.scripted("Beta") if "Gamma" not in line[1]])
        self.assertEqual(self.lines(self.script()), self.scripted("Beta", "Gamma"))

    def test_results_of_another_script_are_dropped(self):
        self.generate("Beta")
        self.script_stage(arguments=["--only-failed"])
        script = self.script()
        script[0]["speaker"] = "REVIEWED"       # a review that ran before the results were put in
        self.write("annotated_script.json", script)
        self.assertEqual(self.pm.put_retried_parts(), {"replaced": 0, "new": 0, "left": []})
        self.assertEqual(self.script(), script)
        self.assertIsNone(self.pm.put_retried_parts())
        self.assertEqual((self.retry()[0], list(self.asked)), (0, [self.PARTS[1][0]]))
        self.assertEqual(self.script()[0]["speaker"], "REVIEWED")

    def test_a_first_script_that_stops_before_its_checkpoint_is_written_again(self):
        real = generate_script.atomic_json_write

        def write(data, path, *args, **kwargs):
            if path == self.checkpoint and "entries" not in data:
                raise KeyboardInterrupt
            real(data, path, *args, **kwargs)
        with mock.patch.object(generate_script, "atomic_json_write", write):
            self.assertEqual(self.script_stage("Beta")[0], "stopped")
        self.assert_text_is_whole()
        self.assertEqual(self.lines(self.script()), self.scripted("Beta"))
        self.assertEqual((self.failed_lines(), self.generate()[0], list(self.asked)), ((0, 0), 0, [self.PARTS[1][0]]))
        self.assertEqual(self.lines(self.script()), self.scripted())


class BookMarkTests(unittest.TestCase):
    """Missing text is judged by the book's paragraphs; a chunk can start or end inside one."""

    CHUNK_SIZE = 200
    BOOK = "\n".join([
        "Ветер гнал по улицам пепел.",
        "– Пора.",
        "– Погиб.",
        "– Где Ясарик? – сразу спросил Вальдор. – Отвечай!",
        "Над крышами медленно поднимался дым.",
        "Город спал.",
        "Наступило утро.",
    ] + ["Они долго шли вдоль реки и молчали."] * 4)
    # What the reply leaves out, and the entries restored for it (none: the reply is rejected).
    DROPS = (
        ("a speech line", "– Погиб.", []),
        ("a speech sentence after the author's words", "– Отвечай!", []),
        ("an attribution", "сразу спросил Вальдор.", ["сразу спросил Вальдор."]),
        ("narration paragraphs", "Над крышами медленно поднимался дым.\nГород спал.",
         ["Над крышами медленно поднимался дым.", "Город спал."]),
    )

    def setUp(self):
        self.tmp = _fresh_data_dir(self)

    def first_chunk(self):
        items = generate_script.book_items(self.BOOK, self.CHUNK_SIZE, "Russian")
        chunk = items[0][1]
        return chunk, generate_script.chunk_marks(self.BOOK, items, "Russian")[0]

    def dropping(self, dropped, rejected=None):
        """A fake LLM that copies the source without `dropped`; its reply to `rejected` has a wrong word."""
        def reply(messages):
            source = _source(messages)
            if source == rejected:
                return json.dumps(_entries("Совсем другое."), ensure_ascii=False), "stop"
            texts = [text.strip() for text in source.split(dropped) if script_check.words(text)]
            return json.dumps(_entries(*texts), ensure_ascii=False), "stop"
        return FakeClient(reply)

    def test_only_narration_of_the_book_is_restored(self):
        chunk, marks = self.first_chunk()
        for halves in (False, True):
            for name, dropped, restored in self.DROPS:
                with self.subTest(name, halves=halves):
                    self.assertIn(dropped, chunk)
                    client = self.dropping(dropped, rejected=chunk if halves else None)

                    with contextlib.redirect_stdout(io.StringIO()):
                        entries = generate_script.generate_chunk_entries(
                            client, "m", chunk, 1, 2, language="Russian", marks=marks, max_retries=0, **SAMPLING)
                    failed = [e["text"] for e in entries if e.get("_script_failed")]
                    self.assertEqual(bool(failed), not restored)
                    self.assertEqual(script_check.text_problems(chunk, entries, "Russian"), [])
                    texts = [e["text"] for e in entries]
                    for text in restored:
                        self.assertIn(text, texts)
                    if halves:
                        self.assertGreater(client.calls, 1)

    def test_a_chunk_that_starts_inside_speech_is_judged_by_the_book(self):
        speech = "– " + " ".join(["Город спал, и никто не стоял у ворот."] * 6) + " Потом пришёл сторож."
        book = speech + "\nСторож поднял фонарь."
        items = generate_script.book_items(book, self.CHUNK_SIZE, "Russian")
        [_, (_, chunk)], [_, marks] = items, generate_script.chunk_marks(book, items, "Russian")
        self.assertTrue(chunk.startswith("Город спал"), chunk)
        for dropped, restored in (("Потом пришёл сторож.", []), ("Сторож поднял фонарь.", ["Сторож поднял фонарь."])):
            with self.subTest(dropped):
                reply = _entries(*[t for t in chunk.split(dropped) if script_check.words(t)])
                self.assertEqual(script_check.restore_missing_text(chunk, reply, "Russian", marks=marks)[1], restored)

    def test_changed_words_are_judged_by_the_book(self):
        book = self.BOOK + "\nОни долго шли вдоль реки и молчали." * 10
        items = generate_script.book_items(book, 600, "Russian")
        chunk, marks = items[0][1], generate_script.chunk_marks(book, items, "Russian")[0]
        for name, words, others, put_back in (
                ("narration", "медленно поднимался", "быстро поднялся", True),
                ("a dropped attribution and as many added words", "– сразу спросил Вальдор.", "Говори мне быстро.", False)):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                self.assertIn(words, chunk)
                client = FakeClient(lambda messages: (json.dumps(
                    _entries(_source(messages).replace(words, others)), ensure_ascii=False), "stop"))
                entries = generate_script.generate_chunk_entries(
                    client, "m", chunk, 1, 1, language="Russian", marks=marks, max_retries=0, **SAMPLING)
                failed = [e["text"] for e in entries if e.get("_script_failed")]
                self.assertEqual([text for text in failed if words in text],
                                 [] if put_back else ["– Где Ясарик? – сразу спросил Вальдор."])
                self.assertEqual(bool(failed), not put_back)

    def test_the_script_stage_judges_by_the_book(self):
        book_path = os.path.join(self.tmp, "book.txt")
        with open(book_path, "w", encoding="utf-8") as f:
            f.write(self.BOOK)
        settings = _settings()
        settings["generation"].update(chunk_size=self.CHUNK_SIZE, character_guide_section_chars=0)
        for name, dropped, restored in self.DROPS:
            with self.subTest(name):
                out, code = io.StringIO(), 0
                with mock.patch.object(config_store, "effective", return_value=settings), \
                        mock.patch.object(generate_script, "SCRIPT_PROGRESS_PATH",
                                          os.path.join(self.tmp, f"{len(dropped)}.progress.json")), \
                        mock.patch.object(generate_script, "SCRIPT_SOURCES_PATH",
                                          os.path.join(self.tmp, "script_sources.json")), \
                        mock.patch.object(generate_script, "OpenAI", lambda **kw: self.dropping(dropped)), \
                        mock.patch.object(sys, "argv", ["generate_script.py", book_path]), \
                        contextlib.redirect_stdout(out):
                    try:
                        generate_script.main()
                    except SystemExit as e:
                        code = e.code
                output = out.getvalue()
                stats = json.loads(output.split("Validation stats: ", 1)[1].splitlines()[0])
                self.assertEqual((code, stats["unscripted_chunks"], stats["restored_runs"]),
                                 (0, 0, 1) if restored else (1, 1, 0), output)
                with open(os.path.join(self.tmp, "annotated_script.json"), encoding="utf-8") as f:
                    texts = [e["text"] for e in json.load(f)]
                for text in restored:
                    self.assertIn(text, texts)


    def test_marks_of_a_book_with_headings_breaks_and_markup(self):
        book = "\n".join(["Глава 1", "Город\u00a0спал &lt;Ур&gt;.", "– Пора.", "***",
                          "[Картинка: _4.jpg] Ветер стих, – сказал он.", "– Да, – ответил он."])
        items = generate_script.book_items(book, 3000, "Russian")
        marks = generate_script.chunk_marks(book, items, "Russian")
        chunks = [value for kind, value in items if kind == "text"]
        self.assertEqual(len(marks), len(chunks))
        narration = []
        for chunk, chunk_marks in zip(chunks, marks):
            flat = "".join(chunk.split())
            self.assertEqual(len(chunk_marks), len(flat))
            narration.append(script_check.words("".join(
                c if mark is not None else " " for c, mark in zip(flat, chunk_marks))))
        self.assertEqual(narration, [["городспал", "ур"], ["ветерстих", "сказалон", "ответилон"]])

    def test_a_retry_of_failed_chunks_judges_by_the_book(self):
        items = generate_script.book_items(self.BOOK, self.CHUNK_SIZE, "Russian")
        marks = generate_script.chunk_marks(self.BOOK, items, "Russian")
        chunks = [value for _, value in items]
        progress = os.path.join(self.tmp, "progress.json")

        def run(client):
            out = io.StringIO()
            with mock.patch.object(generate_script, "SCRIPT_PROGRESS_PATH", progress), \
                    contextlib.redirect_stdout(out):
                entries = generate_script.script_items(
                    client, "m", items, "fingerprint", None, "s", "SOURCE TEXT:\n{chunk}", SAMPLING, "Russian",
                    marks=marks)
            return entries, out.getvalue()

        def first_fails(messages):
            source = _source(messages)
            wrong = source in chunks[0]
            return json.dumps(_entries("Другое." if wrong else source), ensure_ascii=False), "stop"
        entries, _ = run(FakeClient(first_fails))
        self.assertTrue(any(e.get("_script_failed") for e in entries))
        shutil.copy(progress, progress + ".failed")
        entries, output = run(self.dropping("– Погиб."))
        self.assertIn("Retrying the 1 part", output)
        self.assertTrue(any(e.get("_script_failed") for e in entries), output)
        shutil.copy(progress + ".failed", progress)
        entries, output = run(self.dropping("сразу спросил Вальдор."))
        self.assertFalse(any(e.get("_script_failed") for e in entries), output)
        self.assertIn("сразу спросил Вальдор.", [e["text"] for e in entries])


    # The Sign of the Four, with straight and with curly single quotation marks.
    LOR = ("'Lor' bless you, sir, he is that, and forward. He gets a'most too much for me to manage, "
           "'specially when my man is away days at a time.'",
           "‘Lor’ bless you, sir, he is that, and forward. He gets a’most too much for me to manage, "
           "’specially when my man is away days at a time.")

    def restored(self, book, dropped, language="English"):
        """What is put back into a reply that left `dropped` out of its chunk of the book."""
        items = generate_script.book_items(book, 3000, language)
        marks = generate_script.chunk_marks(book, items, language)
        chunks = [value for kind, value in items if kind == "text"]
        self.assertEqual([len(m) for m in marks], [len("".join(chunk.split())) for chunk in chunks])
        [(chunk, chunk_marks)] = [(c, m) for c, m in zip(chunks, marks) if dropped in c]
        reply = _entries(*[t for t in chunk.split(dropped) if script_check.words(t)])
        return script_check.restore_missing_text(chunk, reply, language, marks=chunk_marks)[1]

    def test_only_sure_narration_of_a_book_with_dashes_is_restored(self):
        crossing = "– Мосты разобраны, – сказал Олег, – да и лодок нет, – чем вас переправить? – вздохнул он."
        for book, dropped, narration in (
                (crossing, "– сказал Олег,", True), (crossing, "– вздохнул он.", True),
                # Speech with a dash inside.
                (crossing, "– да и лодок нет,", False), (crossing, "– чем вас переправить?", False),
                ("– Пора, – сказал Олег. Он взял весло.", "Он взял весло.", True),
                # The end of the narrator's words is not marked.
                ("– Пора, – сказал Олег. Ты готова?", "Ты готова?", False),
                ("– Отчаливай! кричали гребцы.", "кричали гребцы.", True),
                ("– Отчаливай! кричали гребцы. Живее!", "Живее!", False),
                # What a character tells of somebody.
                ("– Сторож проснулся, окликнул Веру и зажёг фонарь.", "окликнул Веру и зажёг фонарь.", False),
                ("– Сосед заходил утром, спрашивал он про лодку.", "спрашивал он про лодку.", False),
                ("– Вот так история, – поверил он ей или нет?", "– поверил он ей или нет?", False),
                ("Дождь перестал. – Олег стоял у ворот.", "– Олег стоял у ворот.", False),
                ("Он спрашивал: далеко ли ещё? – есть ли там вода?", "есть ли там вода?", False)):
            with self.subTest(book=book, dropped=dropped):
                self.assertEqual([script_check.words(text) for text in self.restored(book, dropped, "Russian")],
                                 [script_check.words(dropped)] if narration else [])

    def test_speech_with_doubtful_marks_is_not_restored(self):
        gloria = "‘4th. Hudson came. Same old platform.\n\n‘7th. Set the pips on McCauley.\n\n‘9th. McCauley cleared.’"
        for book, dropped in (
                (self.LOR[0], "He gets a'most too much for me to manage,"),
                (self.LOR[1], "He gets a’most too much for me to manage,"),
                ("'I saw the boys' mother. She was 'ere,' he said.", "She was 'ere,"),
                (gloria, "‘7th. Set the pips on McCauley."), (gloria.replace("‘", "'").replace("’", "'"), "Hudson came."),
                ("Elena stood up.\n\n‘Tis late.\n\nMarcus nodded.", "‘Tis late."),
                ("Elena stood up.\n\n'Tis late.\n\nMarcus nodded.", "'Tis late."),
                ("Marcus stood up. ‘ Sit down, ’ said Elena.", "‘ Sit down, ’"),
                ("Marcus stood up. ' Sit down, ' said Elena.", "' Sit down, '"),
                ("“Yes,” said Elena. ‘ Sit down, ’ said Marcus.", "‘ Sit down, ’"),
                ("“Yes,” said Elena. ‘Sit down,’ said Marcus.", "‘Sit down,’")):
            with self.subTest(book=book, dropped=dropped):
                self.assertIn(dropped, book)
                self.assertEqual(self.restored(book, dropped), [])

    def test_speech_after_any_dash_is_not_restored(self):
        for dash in "―‒−⸺":
            with self.subTest(dash=dash):
                book = f"{dash}Where is he? asked Elena.\n\n{dash}No.\n\n{dash}Then we go home, said Marcus."
                self.assertEqual(self.restored(book, "No."), [])

    def test_a_stray_mark_far_behind_an_unreadable_paragraph_hides_nothing(self):
        book = "\n\n".join(["Elena said‘Sit down’ to him.", "“Come in,” said Elena.", "Marcus sat down.",
                             "“Thank you,” said Marcus.", "“There, sir—and there!”’", "He went out."])
        self.assertEqual(self.restored(book, "Marcus sat down."), ["Marcus sat down."])
        flags = speaker_checks.check_lines(_lines(("NARRATOR", "Come in,")), book, language="English")
        self.assertEqual([f["kind"] for f in flags], ["speech_in_narration"])

    def test_an_open_quotation_of_an_english_book_lasts_until_it_closes(self):
        letter = "\n\n".join(["Elena unfolded it.", "“{}ear John,", "I am well.", "I saw “The Folly” today.",
                             "“The Folly” is empty.", "Come soon, all of you.", "Mary.”", "Marcus nodded.",
                             "“Well?” asked Elena.", "He shrugged."])
        for quotes in ("“”", '""', "‘’", "''"):
            # "'dear" can be an elided word, until the letter closes.
            for first in "Dd":
                book = letter.format(first).replace("“", quotes[0]).replace("”", quotes[1])
                for dropped in ("I am well.", "today.", "is empty.", "Come soon, all of you."):
                    with self.subTest(quotes=quotes, first=first, dropped=dropped):
                        self.assertEqual(self.restored(book, dropped), [])
                for dropped in ("Elena unfolded it.", "Marcus nodded.", "He shrugged."):
                    with self.subTest(quotes=quotes, first=first, dropped=dropped):
                        self.assertEqual(self.restored(book, dropped), [dropped])

    def test_an_apostrophe_that_looks_like_an_opening_mark_is_no_open_quotation(self):
        for line in ("They called him 'Enry.", "They called him ‘Enry.", "'Enry had gone.", "‘Enry had gone."):
            with self.subTest(line):
                book = f"{line}\n\nHe was late.\n\n“Come in,” said Elena.\n\nMarcus sat down."
                self.assertEqual(self.restored(book, "Marcus sat down."), ["Marcus sat down."])

    def test_chunks_of_an_english_book_are_judged_as_the_whole_book(self):
        for between in ("***", "CHAPTER II.", "Chapter 2\n\n***"):
            book = f"“My story begins in the East.\n\n{between}\n\nIt was a hot day.\n\n“I was young.”\n\nHe sighed."
            with self.subTest(between):
                self.assertEqual(self.restored(book, "It was a hot day."), [])
                self.assertEqual(self.restored(book, "He sighed."), ["He sighed."])
                spoken = _lines(("NARRATOR", "It was a hot day."), ("MARCUS", "It was a hot day."))
                for line in spoken:
                    self.assertEqual(_flags([line], book, [{"label": "MARCUS"}], language="English"), [])
        # The next paragraph of a speech can stand behind a scene break.
        book = "“My story begins in the East.\n\n***\n\n“It was a hot day.”"
        self.assertEqual([f["kind"] for f in speaker_checks.check_lines(
            _lines(("NARRATOR", "My story begins in the East.")), book, language="English")], ["speech_in_narration"])

    def test_narration_of_an_english_book_is_restored(self):
        book = "\n\n".join([
            "The rain had stopped—at last.", "“Where is he?” asked Marcus—he didn’t look up. “Answer me!”",
            "“He’s dead.”", "'He was a good man,' said Elena.", "They called him \"The Duke,\" and nobody knew why."])
        items = generate_script.book_items(book, 3000, "English")
        [chunk], [marks] = [value for _, value in items], generate_script.chunk_marks(book, items, "English")
        for dropped, narration in (("The rain had stopped—at last.", True), ("asked Marcus—he didn’t look up.", True),
                                   ("said Elena.", True), ("Answer me!", False), ("“He’s dead.”", False),
                                   ("'He was a good man,'", False), ("\"The Duke,\"", False)):
            with self.subTest(dropped):
                self.assertIn(dropped, chunk)
                reply = _entries(*[t for t in chunk.split(dropped) if script_check.words(t)])
                self.assertEqual(script_check.restore_missing_text(chunk, reply, "English", marks=marks)[1],
                                 [dropped] if narration else [])


class CharacterGuideTests(unittest.TestCase):
    def test_the_guide_prompt_has_examples_of_the_language(self):
        english, russian = character_guide.guide_prompt("English"), character_guide.guide_prompt("Russian")
        self.assertNotRegex(english, "[А-Яа-яЁё]|Russian|example_")
        self.assertRegex(russian, "[А-Яа-я]")
        for prompt in (english, russian):
            for field in ("{guide}", "{part}", "{section}"):
                self.assertEqual(prompt.count(field), 1)

    def test_english_names_are_not_inflected(self):
        """"Marcus" is no form of "march", so only the names themselves are counted and found."""
        book = "Marcus Reed came in. Marcus sat down. Marcus's coat was wet. March was cold, and the marches were long. " \
               "Reed. " + "The reeds moved. " * 5
        guide = [{"label": "MARCUS REED", "also_called": ["Marcus", "Reed"], "about": ""}]
        self.assertEqual(character_guide.prefer_common_names(guide, book, "English"), {"MARCUS REED": "MARCUS"})
        for text, found in (("The marches were long.", []), ("Marcus's coat was wet.", ["MARCUS"])):
            self.assertEqual([e["label"] for e in review_script._relevant_cast(
                [{"speaker": "NARRATOR"}], text, [{"label": "MARCUS", "also_called": []}], "English")], found)

    def test_an_english_surname_after_another_title_is_not_the_characters(self):
        def renamed(book, label):
            guide = [{"label": label, "also_called": ["Hartley"], "about": ""}]
            return character_guide.prefer_common_names(guide, book, "English")
        others = "Mrs. Hartley rose. Miss Hartley left. Sir Hartley bowed. Lady Hartley sang. "
        self.assertEqual(renamed("Mr. Hartley sat down. " + others, "MR. HARTLEY"), {})
        self.assertEqual(renamed("Owen Hartley sat down. " + others, "OWEN HARTLEY"), {})
        self.assertEqual(renamed("Mr. Hartley sat down. Hartley rose. Hartley left. " + others, "MR. HARTLEY"),
                         {"MR. HARTLEY": "HARTLEY"})
        # A title of the label itself is the character's own.
        self.assertEqual(renamed("Owen Hartley sat down. Mr. Hartley rose. Mr. Hartley left.", "MR. OWEN HARTLEY"),
                         {"MR. OWEN HARTLEY": "HARTLEY"})

    def test_failed_section_is_not_marked_done(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "character_guide.json")
        book = "Some text. " * 20
        args = ("id", book, generate_script.split_into_chunks, 110000, 8192, "Russian")
        with mock.patch.object(character_guide, "GUIDE_PATH", path):
            with self.assertRaises(character_guide.GuideSectionFailed):
                character_guide.build_character_guide(FakeClient(lambda m: ("not json", "stop")), "m", *args)
            self.assertFalse(os.path.exists(path))
            good = FakeClient(lambda m: (_guide_reply({"label": "ANNA", "gender": "female"}), "stop"))
            guide = character_guide.build_character_guide(good, "m", *args)
        self.assertEqual((good.calls, [g["label"] for g in guide]), (1, ["ANNA"]))

    def test_a_guide_that_was_cut_off_says_to_raise_max_tokens(self):
        path = os.path.join(_fresh_data_dir(self), "character_guide.json")
        args = ("id", "Some text. " * 20, generate_script.split_into_chunks, 110000,
                8192, "Russian")
        for reply, advised in ((('{"told_by": null, "characters": [{"label": "ANNA"', "length"), True), (("not json", "stop"), False)):
            with self.subTest(reply), mock.patch.object(character_guide, "GUIDE_PATH", path), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    self.assertRaises(character_guide.GuideSectionFailed) as caught:
                character_guide.build_character_guide(FakeClient(lambda m: reply), "m", *args)
            self.assertEqual("raise Max Tokens" in str(caught.exception), advised)
            self.assertIn("lower Character Guide Section", str(caught.exception))

    def test_cut_off_guide_reply_is_rejected(self):
        """Wherever a reply ends, and also when the server does not say that it was cut off."""
        path = os.path.join(_fresh_data_dir(self), "character_guide.json")
        whole = _guide_reply({"label": "ANNA", "also_called": ["Anna"], "gender": "female", "replaces": []},
                             {"label": "BORIS", "also_called": ["Boris"], "gender": "male", "replaces": []})
        args = ("id", "Some text. " * 20, generate_script.split_into_chunks, 110000,
                8192, "English")
        before = 'It has the form {"told_by": "...", "characters": [...]}.\n'
        for reply in ((whole, "length"), *((text + whole[:end], "stop") for end in range(1, len(whole))
                                           for text in ("", before, f"{whole}\nCorrected:\n"))):
            with self.subTest(reply), mock.patch.object(character_guide, "GUIDE_PATH", path), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaises(character_guide.GuideSectionFailed):
                character_guide.build_character_guide(FakeClient(lambda m: reply), "m", *args, max_retries=0)
        self.assertFalse(os.path.exists(path))

    def test_the_guide_is_read_with_the_settings_of_the_script(self):
        root = _fresh_data_dir(self)
        book, config = os.path.join(root, "book.txt"), os.path.join(root, "config.json")
        with open(book, "w", encoding="utf-8") as f:
            f.write("Anna came in. ")
        utils.atomic_json_write({"generation": {"max_tokens": 4000}}, config)

        def reply(messages):
            return _guide_reply({"label": "ANNA"}) if "SOURCE TEXT:" not in messages[1]["content"] \
                else json.dumps(_entries(_source(messages))), "stop"
        client = FakeClient(reply)
        with mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": config}), \
                mock.patch.multiple(generate_script, SCRIPT_PROGRESS_PATH=os.path.join(root, "progress.json"),
                                    SCRIPT_SOURCES_PATH=os.path.join(root, "script_sources.json"),
                                    OpenAI=lambda **kw: client), \
                mock.patch.object(character_guide, "GUIDE_PATH", os.path.join(root, "character_guide.json")), \
                mock.patch.object(sys, "argv", ["generate_script.py", book]), contextlib.redirect_stdout(io.StringIO()):
            generate_script.main()
        self.assertEqual(client.max_tokens, [4000, 4000])   # the guide and the only chunk

    def test_other_forms_of_a_guide_name_get_the_guide_label(self):
        guide = [{"label": "КОНСТАНТИН ВАЛЬДОР", "also_called": ["Вальдор", "капитан-генерал", "кустодий"]},
                 {"label": "ЛЭНД", "also_called": ["Архан Лэнд"]},
                 {"label": "РА ЭНДИМИОН", "also_called": ["кустодий"]}]
        entries = [{"speaker": s} for s in ("ВАЛЬДОР", "АРХАН ЛЭНД", "КАПИТАН-ГЕНЕРАЛ", "КУСТОДИЙ",
                                            "ЗАГРЕЙ", "NARRATOR", "ВАЛЬДОР")]
        fixed = character_guide.guide_label_fixes(entries, guide)
        self.assertEqual(fixed, {"ВАЛЬДОР": "КОНСТАНТИН ВАЛЬДОР", "АРХАН ЛЭНД": "ЛЭНД"})
        # A title, an ambiguous name and a name not in the guide are left to the LLM.
        self.assertEqual([e["speaker"] for e in entries],
                         ["КОНСТАНТИН ВАЛЬДОР", "ЛЭНД", "КАПИТАН-ГЕНЕРАЛ", "КУСТОДИЙ", "ЗАГРЕЙ",
                          "NARRATOR", "КОНСТАНТИН ВАЛЬДОР"])

    def test_full_name_label_becomes_the_name_the_book_uses_more(self):
        book = ("Константин Вальдор вошёл. " + "Вальдор кивнул. Вальдору ответили. " * 2
                + "Ра Эндимион молчал. Ра ждал. Ра смотрел. "
                + "Архан Лэнд пришёл. Лэнд сел. Лэнда звали. Севик пел. Севик пел. Деврам Севик ушёл. ")
        guide = [{"label": "КОНСТАНТИН ВАЛЬДОР", "also_called": ["Вальдор", "кустодий"], "about": "Guard."},
                 {"label": "РА ЭНДИМИОН", "also_called": ["Ра"], "about": "Serves КОНСТАНТИН ВАЛЬДОР."},
                 {"label": "АРХАН ЛЭНД", "also_called": ["Лэнд"], "about": ""},
                 {"label": "ДЕВРАМ СЕВИК", "also_called": ["Севик"], "about": ""},
                 {"label": "СЕВИК", "also_called": ["герольд"], "about": ""}]
        renamed = character_guide.prefer_common_names(guide, book, "Russian")
        # "Ра" is too short to count reliably; СЕВИК is another character's label.
        self.assertEqual(renamed, {"КОНСТАНТИН ВАЛЬДОР": "ВАЛЬДОР", "АРХАН ЛЭНД": "ЛЭНД"})
        self.assertEqual(guide[0]["also_called"], ["кустодий", "Константин Вальдор"])
        self.assertEqual(guide[1]["about"], "Serves ВАЛЬДОР.")
        self.assertEqual(character_guide.prefer_common_names(guide, book, "Russian"), {})

    def test_renamed_labels_are_saved_with_the_guide(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "character_guide.json")
        book = "Архан Лэнд пришёл. Лэнд сел. Лэнд встал. "
        reply = _guide_reply({"label": "АРХАН ЛЭНД", "also_called": ["Лэнд"], "gender": "male"})
        with mock.patch.object(character_guide, "GUIDE_PATH", path), contextlib.redirect_stdout(io.StringIO()):
            guide = character_guide.build_character_guide(
                FakeClient(lambda m: (reply, "stop")), "m", "id", book,
                generate_script.split_into_chunks, 110000, 8192, "Russian")
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual([g["label"] for g in guide], ["ЛЭНД"])
        self.assertEqual(saved["guide"], guide)

    def test_entry_listed_among_another_entrys_names_is_merged_into_it(self):
        guide = [{"label": "ДЕВРАМ СЕВИК", "also_called": ["Севик", "рыцарь"], "gender": "male",
                  "about": "Knight of House Viridion."},
                 {"label": "СЕВИК", "also_called": ["придворный"], "gender": "unknown",
                  "about": "Courtier of ДЖАЯ."},
                 {"label": "ДЖАЯ", "also_called": ["баронесса"], "gender": "female", "about": ""}]
        merged = character_guide.merge_name_forms(guide)
        self.assertEqual(merged, {"СЕВИК": "ДЕВРАМ СЕВИК"})
        self.assertEqual([g["label"] for g in guide], ["ДЕВРАМ СЕВИК", "ДЖАЯ"])
        self.assertEqual(guide[0]["also_called"], ["Севик", "рыцарь", "придворный"])
        self.assertEqual(guide[0]["about"], "Knight of House Viridion. Courtier of ДЖАЯ.")
        self.assertEqual(character_guide.merge_name_forms(guide), {})

    def test_the_label_of_a_teller_without_a_name(self):
        """I (Я) is a label like any other; where the guide has the name, it is another name of that person."""
        for teller, named, other in (("I", "MR. HARTLEY", "ANNA"), ("Я", "ЛАПИН", "АННА")):
            with self.subTest(teller):
                entries = [{"label": teller, "also_called": [], "gender": "male", "about": "Tells the story."},
                           {"label": other, "also_called": ["сестра", "sister"]}]
                changes = character_guide._normalize([dict(entries[0], label=teller.lower()), entries[1]])
                self.assertEqual([e["label"] for e in changes], [teller, other])
                self.assertEqual(character_guide.merge_name_forms(entries), {})
                lines = [{"speaker": s} for s in (teller, other, "NARRATOR")]
                self.assertEqual(character_guide.guide_label_fixes(lines, entries), {})

                later = [entries[1], {"label": named, "also_called": [teller, "Hartley"], "gender": "unknown"}]
                self.assertEqual(character_guide.guide_label_fixes(lines, later), {teller: named})
                self.assertEqual([e["speaker"] for e in lines], [named, other, "NARRATOR"])
                # An entry of its own is another teller.
                guide = [entries[0], *later]
                self.assertEqual(character_guide.merge_name_forms(guide), {})
                self.assertIsNone(character_guide.guide_label_for(teller, guide))
                # Two people tell the book: the passage decides.
                both = [{"label": label, "also_called": [teller]} for label in (named, other)]
                self.assertIsNone(character_guide.guide_label_for(teller, both))
                self.assertEqual(character_guide.guide_role_candidates(teller, both), [named, other])

    def _guide_of(self, *replies, language="English", book=""):
        """The guide that build_character_guide makes of these replies, one for each section: (who tells the book,
        characters), or the text of a reply. The book has the text `book` in every section. `log` has the output."""
        path = os.path.join(_fresh_data_dir(self), "character_guide.json")
        replies = [reply if isinstance(reply, str) else _guide_reply(*reply[1], told_by=reply[0]) for reply in replies]
        text, self.log = "\n\n".join(f"Section {n}. {book} " * 100 for n in range(len(replies))), io.StringIO()
        with mock.patch.object(character_guide, "GUIDE_PATH", path), contextlib.redirect_stdout(self.log):
            guide = character_guide.build_character_guide(
                FakeClient(lambda messages: (replies.pop(0), "stop")), "m", "id", text,
                lambda text, max_size: text.split("\n\n"), len(text) // len(replies), 8192, language, max_retries=0)
        self.assertEqual(replies, [])
        self.assertEqual(utils.read_json(path)["guide"], guide)
        return guide

    def test_the_one_who_tells_the_book_has_an_entry(self):
        anna = {"label": "ANNA", "also_called": ["Anna Reed", "the nurse"], "gender": "female", "about": "A nurse."}
        teller = {"label": "I", "also_called": ["doctor"], "gender": "male", "about": "Tells how he lost his ship."}
        added = {"label": "I", "also_called": [], "gender": "unknown", "about": "Tells the book in the first person."}
        for name, sections, guide in (
                ("a book told by a narrator", [(None, [anna])], [anna]),
                ("null as text", [("null", [anna])], [anna]),
                ("a narrator who is no character", [(None, [dict(teller, label="NARRATOR"), anna])], [anna]),
                ("a character", [("ANNA", [anna])], [anna]),
                ("a character, and a narrator", [("ANNA", [dict(teller, label="NARRATOR"), anna])], [anna]),
                ("another of the character's names", [("Anna Reed", [anna])], [anna]),
                ("nobody names them", [("I", [teller, anna])], [teller, anna]),
                ("without an entry", [("I", [anna])], [anna, added]),
                ("NARRATOR", [("NARRATOR", [dict(teller, label="NARRATOR"), anna])], [teller, anna]),
                ("NARRATOR without an entry", [("NARRATOR", [anna])], [anna, added]),
                ("I, and an entry NARRATOR", [("I", [dict(teller, label="NARRATOR"), anna])], [teller, anna]),
                ("no label", [("the author", [anna])], [anna, added]),
                ("no characters", [("I", [])], [added]),
                ("a character of an earlier section", [(None, [anna]), ("ANNA", [])], [anna]),
                ("the teller of an earlier section", [("I", [teller]), ("I", [anna])], [teller, anna]),
                ("a second teller", [("ANNA", [anna]), ("I", [])], [anna, added])):
            with self.subTest(name):
                self.assertEqual(self._guide_of(*sections), guide)
        self.assertEqual([e["label"] for e in self._guide_of(("NARRATOR", []), language="Russian")], ["Я"])
        self.assertEqual([e["label"] for e in self._guide_of(("I", [teller]), language="Russian")], ["Я"])

    def test_a_reply_that_does_not_say_who_tells_the_book_is_asked_again(self):
        anna = {"label": "ANNA"}
        good = _guide_reply(anna, told_by="ANNA")
        bad = (json.dumps([anna]), json.dumps({"characters": [anna]}), json.dumps({"told_by": "ANNA"}),
               _guide_reply(anna, told_by=""), _guide_reply(anna, told_by="..."), _guide_reply(anna, told_by=["ANNA"]),
               json.dumps({"told_by": None, "characters": "ANNA"}), f"<think>{good}")
        for first in bad:
            with self.subTest(first), self.assertRaises(character_guide.GuideSectionFailed):
                self._guide_of(first)
        replies = [*bad[:2], good]
        path = os.path.join(_fresh_data_dir(self), "character_guide.json")
        with mock.patch.object(character_guide, "GUIDE_PATH", path), contextlib.redirect_stdout(io.StringIO()):
            guide = character_guide.build_character_guide(
                FakeClient(lambda messages: (replies.pop(0), "stop")), "m", "id", "Text.",
                generate_script.split_into_chunks, 110000, 8192, "English")
        self.assertEqual(([e["label"] for e in guide], replies), (["ANNA"], []))
        # Around and inside the object, the reply may have what LLMs write there.
        draft = _guide_reply({"label": "BORIS"})
        for reply in (f"```json\n{good}\n```", f"<think>[ANNA?]</think>\n{good}", good.replace("}]", "},]"),
                      f"Here is the JSON object:\n{good}", f'{good}\n\nNote: "told_by" is {{ANNA}} [the nurse].',
                      f"The guide {{as asked}} [1]:\n```json\n{good}\n```\nDone.", f"<think>{draft}</think>{good}",
                      f"{draft}\nCorrected:\n{good}", good.replace('"ANNA"}', '"ANNA", "about": "A\nnurse."}'),
                      good.replace("}]", ',} {"label": "ANNA", "gender": "female"}]')):
            with self.subTest(reply):
                self.assertEqual([e["label"] for e in self._guide_of(reply)], ["ANNA"])

    def test_a_misspelled_label_gets_the_spelling_of_the_book(self):
        def labels(label, also_called, book, language="Russian", told_by=None):
            return [e["label"] for e in self._guide_of(
                (told_by, [{"label": label, "also_called": also_called}]), language=language, book=book)]
        book = "Вошёл Аристарх Гаврилыч. Старый лоцман сел. Аристарха Гаврилыча знали все."
        for name, args, label in (
                ("a word of the name", ("АРИСТАРХ ГАРИЛЫЧ", ["старый лоцман"], book), "АРИСТАРХ ГАВРИЛЫЧ"),
                ("the only word of it", ("ГАРИЛЫЧ", ["лоцман", "добрый Гаврилыч"], book), "ГАВРИЛЫЧ"),
                ("both words", ("АРИСТРАХ ГАРИЛЫЧ", ["Аристарх Гаврилыч"], book), "АРИСТАРХ ГАВРИЛЫЧ"),
                ("ё is kept", ("СЕМЁН ПУХАЧЁВ", [], "Семён Пугачёв молчал."), "СЕМЁН ПУГАЧЁВ"),
                ("an English name", ("MRS. HARTLY", ["the widow"], "Mrs. Hartley rose.", "English"), "MRS. HARTLEY"),
                # The most similar word, then the more frequent one.
                ("the most similar", ("МИСС ФЕРФАКС", [], "Мисс Фейрфакс. " + "Мисс Фарфакс. " * 3), "МИСС ФЕЙРФАКС"),
                ("the more frequent", ("МИСС ФЕРАКС", [], "Мисс Форакс. " + "Мисс Фуракс. " * 2), "МИСС ФУРАКС"),
                # Right labels, and what is no other spelling of the name.
                ("as in the book", ("АРИСТАРХ ГАВРИЛЫЧ", ["старый лоцман"], book), "АРИСТАРХ ГАВРИЛЫЧ"),
                ("another case", ("ВЕРА", ["Веры"], "Веру не ждали. Вере не писали."), "ВЕРА"),
                ("a word of another name", ("АРИСТАРХ ЛЬВОВИЧ", [], book), "АРИСТАРХ ЛЬВОВИЧ"),
                ("nobody lists the name", ("ГАРИЛЫЧ", ["лоцман"], book), "ГАРИЛЫЧ"),
                ("not in the book either", ("ГАРИЛЫЧ", ["Гаврилич"], book), "ГАРИЛЫЧ"),
                ("a description", ("ПАССАЖИР", ["старый лоцман"], book), "ПАССАЖИР")):
            with self.subTest(name):
                self.assertEqual(labels(*args), [label])
                if label != args[0]:
                    self.assertIn(f"{args[0]} -> {label}", self.log.getvalue())
        self.assertIn("ПАССАЖИР", self.log.getvalue())
        # It is the same character for the teller, for the other entries and in the sections that follow.
        wrong = {"label": "АРИСТАРХ ГАРИЛЫЧ", "also_called": ["лоцман"], "about": "Pilot."}
        self.assertEqual(labels(wrong["label"], [], book, told_by=wrong["label"]), ["АРИСТАРХ ГАВРИЛЫЧ"])
        guide = self._guide_of((None, [wrong, {"label": "ВЕРА", "about": "Sister of АРИСТАРХ ГАРИЛЫЧ."}]),
                               (None, [dict(wrong, also_called=["старик"])]), language="Russian", book=book + " Вера.")
        self.assertEqual([(e["label"], e["about"]) for e in guide],
                         [("АРИСТАРХ ГАВРИЛЫЧ", "Pilot."), ("ВЕРА", "Sister of АРИСТАРХ ГАВРИЛЫЧ.")])
        self.assertEqual(guide[0]["also_called"], ["лоцман", "Аристарх Гарилыч", "старик"])
        # Also beside the right one, and for an entry that has it as "told_by" only.
        right = dict(wrong, label="АРИСТАРХ ГАВРИЛЫЧ")
        for sections in ([(None, [wrong]), (None, [right, wrong])], [("АРИСТАРХ ГАРИЛЫЧ", [right])],
                         [("ГАРИЛЫЧ", [dict(right, label="ГАВРИЛЫЧ")])]):
            self.assertEqual(len(self._guide_of(*sections, language="Russian", book=book)), 1)
        # Also where a later entry replaces it, and only as a whole word in the "about" of others.
        captain = {"label": "КАПИТАН", "about": "Not АРИСТАРХ ГАРИЛЫЧЕВ, but АРИСТАРХ ГАРИЛЫЧ.", "replaces": [wrong["label"]]}
        for first in (wrong, right):
            guide = self._guide_of((None, [first]), (None, [captain]), language="Russian", book=book + " Капитан.")
            self.assertEqual([e["label"] for e in guide], ["КАПИТАН"])
            self.assertIn("аристарх гаврилыч", guide[0]["also_called"])
        [_, vera] = self._guide_of((None, [wrong, dict(captain, label="ВЕРА", replaces=[])]), language="Russian",
                                   book=book + " Вера.")
        self.assertEqual(vera["about"], "Not АРИСТАРХ ГАРИЛЫЧЕВ, but АРИСТАРХ ГАВРИЛЫЧ.")

    def test_a_label_never_becomes_the_name_of_another_character(self):
        book = "Marion Hale rose. Marian's sister Marion Hale left. The old miller sat. Mr. Hale nodded."
        miriam = {"label": "MARYON HALE", "also_called": [], "about": "The elder sister."}
        marion = {"label": "MARION HALE", "also_called": ["the younger sister"], "about": "The younger sister."}
        listed = {"label": "THE LADY", "also_called": ["Marion Hale"], "about": "The younger sister."}
        for name, sections, labels in (
                ("in one reply", [(None, [miriam, marion])], ["MARYON HALE", "MARION HALE"]),
                ("in one reply, the other order", [(None, [marion, miriam])], ["MARION HALE", "MARYON HALE"]),
                ("another's other name", [(None, [miriam, listed])], ["MARYON HALE", "THE LADY"]),
                ("of an earlier section", [(None, [marion]), (None, [miriam])], ["MARION HALE", "MARYON HALE"]),
                ("another name of an earlier section", [(None, [listed]), (None, [miriam])], ["THE LADY", "MARYON HALE"]),
                ("changed later", [(None, [marion, miriam]), (None, [dict(miriam, also_called=["Miss Hale"])])],
                 ["MARION HALE", "MARYON HALE"]),
                ("two spellings of it", [(None, [miriam, dict(miriam, label="MARIOON HALE")])],
                 ["MARION HALE", "MARIOON HALE"])):
            with self.subTest(name):
                self.assertEqual([e["label"] for e in self._guide_of(*sections, book=book)], labels)
                if "MARYON HALE" in labels:
                    self.assertIn("the similar MARION HALE is another character's name", self.log.getvalue())
                    self.assertNotIn("->", self.log.getvalue())

    def test_the_log_names_the_entry_of_the_teller(self):
        anna = {"label": "ANNA REED", "also_called": ["Anna", "the nurse"]}
        for told_by, characters, named in (
                ("NARRATOR", [], "I"), ("Dr. John Reed", [anna], "I"), ("ANNA REED", [anna], "ANNA REED"),
                ("THE NURSE", [anna], "ANNA REED"), ("ANNA", [anna, {"label": "ANNA"}], "ANNA REED")):
            with self.subTest(told_by):
                guide = self._guide_of((told_by, characters), book="Anna Reed sat.")
                self.assertIn(f"Told in the first person by {named}.\n", self.log.getvalue())
                self.assertIn(named, [e["label"] for e in guide])
        self._guide_of((None, [anna]))
        self.assertNotIn("Told", self.log.getvalue())

    def test_the_book_is_split_into_words_once(self):
        book = "Marion Hale rose. "
        with mock.patch.object(character_guide, "located_words", side_effect=script_check.located_words) as split:
            self._guide_of((None, [{"label": f"MARYO{letter} HALE"} for letter in "ABCDEFG"]), book=book)
        self.assertEqual(sum(len(call.args[0]) > 1000 for call in split.call_args_list), 1)

    def test_two_tellers_of_a_frame_story_stay_two_people(self):
        marlow = {"label": "MARLOW", "also_called": ["I", "Charlie Marlow"], "gender": "male", "about": "Tells his voyage."}
        passenger = {"label": "I", "also_called": [], "gender": "unknown", "about": "Listens to Marlow on deck."}
        named = {"label": "HARTLEY", "also_called": [], "gender": "male", "about": "Tells part one.", "replaces": ["I"]}
        second = dict(passenger, gender="female", about="Tells part two.")
        for name, replies, first, about in (
                ("in one reply", [("I", [marlow, passenger])], "MARLOW", passenger["about"]),
                ("in one reply, the other order", [("MARLOW", [passenger, marlow])], "MARLOW", passenger["about"]),
                ("in two sections", [("MARLOW", [marlow]), ("I", [passenger])], "MARLOW", passenger["about"]),
                ("without an entry", [("MARLOW", [marlow]), ("I", [])], "MARLOW", "Tells the book in the first person."),
                ("after a name was revealed", [("I", [passenger]), ("HARTLEY", [named]), ("I", [second])], "HARTLEY",
                 second["about"])):
            with self.subTest(name):
                guide = {e["label"]: e for e in self._guide_of(*replies)}
                self.assertEqual(set(guide), {first, "I"})
                self.assertEqual(guide["I"]["about"], about)
                self.assertNotIn(about, guide[first]["about"])
                lines = [{"speaker": "I"}, {"speaker": first}]
                self.assertEqual(character_guide.guide_label_fixes(lines, list(guide.values())), {})
        # Without an entry of its own, the I of the script is the character who is called so.
        self.assertEqual(character_guide.guide_label_for("I", self._guide_of(("I", [passenger]), ("HARTLEY", [named]))),
                         "HARTLEY")

    def test_a_label_spelled_with_ye_is_the_one_with_yo(self):
        artyom = {"label": "АРТЁМ", "also_called": ["сын"], "gender": "male", "about": "Рыбак."}
        self.assertEqual(character_guide.guide_label_for("АРТЕМ", [artyom]), "АРТЁМ")
        self.assertEqual(character_guide.guide_role_candidates("АРТЕМ", [artyom]), [])
        guide = self._guide_of((None, [artyom]), (None, [dict(artyom, label="АРТЕМ", also_called=["Тёма"])]))
        self.assertEqual([(e["label"], e["about"]) for e in guide], [("АРТЁМ", "Рыбак.")])
        self.assertTrue({"сын", "Тёма"} <= set(guide[0]["also_called"]))

    def test_an_unusable_guide_file_is_built_again(self):
        path = os.path.join(_fresh_data_dir(self), "character_guide.json")
        fingerprint = character_guide._fingerprint("id", "Text.", 110000, "m", 8192, "English")
        for content in ("{broken", "[]", json.dumps({"fingerprint": fingerprint, "sections_done": 1, "guide": "x"})):
            with self.subTest(content):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(content)
                out = io.StringIO()
                with mock.patch.object(character_guide, "GUIDE_PATH", path), contextlib.redirect_stdout(out):
                    guide = character_guide.build_character_guide(
                        FakeClient(lambda messages: (_guide_reply({"label": "ANNA"}), "stop")), "m", "id", "Text.",
                        generate_script.split_into_chunks, 110000, 8192, "English")
                self.assertEqual([e["label"] for e in guide], ["ANNA"])
                self.assertIn("building it again", out.getvalue())
                self.assertEqual(utils.read_json(path)["guide"], guide)

    def test_similar_names_roles_and_descriptions_are_not_merged(self):
        guide = [{"label": "ЯРИК", "also_called": ["Ярик Остиан"]},
                 {"label": "ЯРИН", "also_called": ["сержант"]},
                 {"label": "КОНСТАНТИН ВАЛЬДОР", "also_called": ["кустодий"]},
                 {"label": "РА ЭНДИМИОН", "also_called": ["кустодий"]},
                 {"label": "КУСТОДИЙ", "also_called": []},
                 {"label": "МЕЕХАЛА", "also_called": ["девочка"]},
                 {"label": "ДЕВОЧКА", "also_called": []}]
        # КУСТОДИЙ is a role two characters share; ДЕВОЧКА is a description, not a form of the name.
        self.assertEqual(character_guide.merge_name_forms(guide), {})
        self.assertEqual(len(guide), 7)

    def test_role_words_in_also_called_are_candidates_not_aliases(self):
        guide = [{"label": "ИЕРОНИМА", "also_called": ["архимандрит", "жрица"]},
                 {"label": "ДАРК", "also_called": ["мальчик"]},
                 {"label": "ЛЕКС", "also_called": ["мальчик"]},
                 {"label": "КОНСТАНТИН ВАЛЬДОР", "also_called": ["Вальдор"]}]
        self.assertEqual(character_guide.guide_role_candidates("АРХИМАНДРИТ", guide), ["ИЕРОНИМА"])
        self.assertEqual(character_guide.guide_role_candidates("МАЛЬЧИК", guide), ["ДАРК", "ЛЕКС"])
        self.assertEqual(character_guide.guide_role_candidates("ВАЛЬДОР", guide), [])   # a name form
        self.assertEqual(character_guide.guide_role_candidates("ИЕРОНИМА", guide), [])
        self.assertEqual(character_guide.guide_role_candidates("NARRATOR", guide), [])

    def test_two_entries_for_one_person_in_one_reply_become_one(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "character_guide.json")
        reply = _guide_reply(
            {"label": "ДЕВРАМ СЕВИК", "also_called": ["Севик"], "gender": "male", "about": "Knight."},
            {"label": "СЕВИК", "also_called": ["придворный"], "gender": "male", "about": "Courtier."})
        with mock.patch.object(character_guide, "GUIDE_PATH", path), contextlib.redirect_stdout(io.StringIO()):
            guide = character_guide.build_character_guide(
                FakeClient(lambda m: (reply, "stop")), "m", "id", "Деврам Севик пришёл.",
                generate_script.split_into_chunks, 110000, 8192, "Russian")
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual([g["label"] for g in guide], ["ДЕВРАМ СЕВИК"])
        self.assertEqual(saved["guide"], guide)

    def test_saved_guide_with_two_entries_for_one_person_is_merged_when_used(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "character_guide.json")
        book = "Деврам Севик пришёл."
        guide = [{"label": "ДЕВРАМ СЕВИК", "also_called": ["Севик"], "gender": "male", "about": "Knight."},
                 {"label": "СЕВИК", "also_called": [], "gender": "male", "about": "Courtier."}]
        sections = generate_script.split_into_chunks(book, max_size=len(book) + 2000)
        with mock.patch.object(character_guide, "GUIDE_PATH", path), contextlib.redirect_stdout(io.StringIO()):
            character_guide._save_progress("id", character_guide._fingerprint("id", book, 110000, "m", 8192, "Russian"),
                                           len(sections), len(sections), guide)
            built = character_guide.build_character_guide(
                FakeClient(lambda m: self.fail("a saved guide needs no LLM call")), "m", "id", book,
                generate_script.split_into_chunks, 110000, 8192, "Russian")
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual([g["label"] for g in built], ["ДЕВРАМ СЕВИК"])
        self.assertEqual(saved["guide"], built)


class GuideOfTheBookTests(unittest.TestCase):
    """The working project has one character_guide.json. Books A and B both have a Вера and a landlady: in A
    they are one person, in B a girl and somebody else."""
    BOOK_A = "Вера Ильина держала постоялый двор. – Входите, – сказала хозяйка."
    BOOK_B = "– Пора, – сказала Вера.\n\n– Рано, – ответила хозяйка.\n\n– Поздно, – сказал он."
    LINES_B = [("ВЕРА", "Пора,"), ("NARRATOR", "сказала Вера."), ("ХОЗЯЙКА", "Рано,"),
               ("NARRATOR", "ответила хозяйка."), ("ВЕРА", "Поздно,"), ("NARRATOR", "сказал он.")]
    GUIDE = [{"label": "ВЕРА ИЛЬИНА", "also_called": ["Вера", "хозяйка"], "gender": "female", "about": "Keeps an inn."}]

    def setUp(self):
        self.root = _fresh_data_dir(self)
        env = mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": self.path("config.json")})
        env.start()
        self.addCleanup(env.stop)
        self.a, self.b = self.upload("a.txt", self.BOOK_A), self.upload("b.txt", self.BOOK_B)
        utils.atomic_json_write({"input_file_path": self.b}, self.path("state.json"))
        self.settings(True)

    def path(self, name):
        return os.path.join(self.root, name)

    def upload(self, name, text):
        path = self.path(name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def settings(self, guide_on):
        utils.atomic_json_write({"language": "Russian", "generation": {
            "character_guide_section_chars": 110000 if guide_on else 0}}, self.path("config.json"))

    def save_script(self):
        utils.atomic_json_write([{"speaker": speaker, "text": text, "instruct": "n", "src": 0}
                                 for speaker, text in self.LINES_B], self.path("annotated_script.json"))
        utils.atomic_json_write({"chunks": [self.BOOK_B]}, self.path("script_sources.json"))
        utils.atomic_json_write({}, self.path("voice_config.json"))

    def save_guide(self, book):
        guide = {"source_id": utils.source_id(book)} if book else {}
        utils.atomic_json_write({**guide, "guide": self.GUIDE}, self.path("character_guide.json"))

    def run_stage(self, module, *arguments, guide=()):
        """The prompts of a stage of book B whose LLM finds the characters `guide` and changes no line."""
        prompts = []

        def reply(messages):
            prompt = messages[1]["content"]
            prompts.append(prompt)
            if "BOOK SECTION (" in prompt:
                return _guide_reply(*guide), "stop"
            if module is generate_script:
                return json.dumps([{"speaker": s, "text": t, "instruct": "n"} for s, t in self.LINES_B]), "stop"
            if module is review_script:
                return prompt[prompt.rindex("ENTRIES TO REVIEW:") + len("ENTRIES TO REVIEW:"):].strip(), "stop"
            return '{"ВЕРА": {"features": ["calm"]}, "description": "A calm voice."}', "stop"
        out = io.StringIO()
        files = {name: self.path(os.path.basename(getattr(module, name))) for name in
                 ("SCRIPT_PROGRESS_PATH", "SCRIPT_SOURCES_PATH", "REVIEW_PROGRESS_PATH", "REVIEW_FAILED_PATH")
                 if hasattr(module, name)}
        with mock.patch.multiple(module, OpenAI=lambda **kw: FakeClient(reply), **files), \
                mock.patch.object(character_guide, "GUIDE_PATH", self.path("character_guide.json")), \
                mock.patch.object(sys, "argv", [module.__name__, *arguments]), \
                mock.patch("time.sleep"), contextlib.redirect_stdout(out):
            try:
                module.main()
            except SystemExit as e:
                self.fail(f"exit {e.code}: {out.getvalue()}")
        self.aliases = dict(re.findall(r"^Alias: (.+) -> (.+) \(", out.getvalue(), re.M))
        return prompts

    def outcome(self):
        """What the guide changes: (it is in the review's prompts, the labels after the review, it is in the
        prompts of the personas, the aliases they made, the speaker checks of the Editor)."""
        self.save_script()
        flags = [(f["index"], f["kind"], f["speaker"]) for f in project.ProjectManager(self.root).speaker_checks()]
        os.remove(self.path("chunks.json"))
        personas = self.run_stage(generate_personas, "--advanced", "--compile-only")
        aliases = self.aliases
        os.remove(self.path("persona_progress.json"))
        review = self.run_stage(review_script)
        with open(self.path("annotated_script.json"), encoding="utf-8") as f:
            labels = list(dict.fromkeys(e["speaker"] for e in json.load(f)))
        return (any("ИЛЬИНА" in p for p in review), labels, any("ИЛЬИНА" in p for p in personas), aliases, flags)

    WITHOUT_GUIDE = (False, ["ВЕРА", "NARRATOR", "ХОЗЯЙКА"], False, {}, [])

    def test_the_guide_of_another_book_is_not_read(self):
        for book in (self.a, None):     # a guide without a source_id belongs to no book
            with self.subTest(book=book):
                self.save_guide(book)
                self.assertEqual(self.outcome(), self.WITHOUT_GUIDE)

    def test_the_guide_of_the_book_is_read_only_when_it_is_switched_on(self):
        self.save_guide(self.b)
        in_review, labels, _, _, flags = self.outcome()
        self.assertEqual((in_review, labels), (True, ["ВЕРА ИЛЬИНА", "NARRATOR", "ХОЗЯЙКА"]))
        self.assertEqual(flags, [(4, "gender", None)])
        self.settings(False)
        self.assertEqual(self.outcome(), self.WITHOUT_GUIDE)

    def test_personas_use_the_guide_of_the_book(self):
        self.LINES_B = [*self.LINES_B[:4], ("ВЕРА ИЛЬИНА", "Поздно,"), self.LINES_B[5]]
        for book, facts, aliases in ((self.b, True, {"ВЕРА": "ВЕРА ИЛЬИНА"}), (self.a, False, {})):
            with self.subTest(book=book):
                self.save_guide(book)
                self.save_script()
                prompts = self.run_stage(generate_personas, "--advanced", "--compile-only")
                self.assertEqual(any("Keeps an inn." in p for p in prompts), facts)
                self.assertEqual(self.aliases, aliases)

    def test_an_alias_of_the_guide_is_kept_without_the_guide(self):
        self.LINES_B = [*self.LINES_B[:4], ("ВЕРА ИЛЬИНА", "Поздно,"), self.LINES_B[5]]
        compiled = ["ВЕРА ИЛЬИНА", "NARRATOR", "ХОЗЯЙКА"]
        # What the LLM says about ВЕРА goes to the speaker whose name it is a form of; an alias that the user set
        # can be somebody else with the same voice.
        for source, features in (("guide", ["calm"]), (None, [])):
            with self.subTest(alias_source=source):
                self.save_script()
                utils.atomic_json_write({"ВЕРА": {"alias_of": "ВЕРА ИЛЬИНА", **({"alias_source": source} if source else {})}},
                                        self.path("voice_config.json"))
                self.run_stage(generate_personas, "--advanced", "--compile-only")
                progress = utils.read_json(self.path("persona_progress.json"))
                self.assertEqual(set(progress["compiled"]), set(compiled))
                ref = generate_personas._load_character_ref(self.path("persona_refs"), compiled[0])
                self.assertEqual(ref["features"], features)
                os.remove(self.path("persona_progress.json"))

    def test_a_script_run_builds_the_guide_of_its_own_book(self):
        girl = {"label": "ВЕРА", "gender": "female", "about": "A girl."}
        self.save_guide(self.a)
        prompts = self.run_stage(generate_script, self.b, guide=[girl])
        self.assertEqual(len(prompts), 2)
        self.assertFalse(any("ИЛЬИНА" in p for p in prompts))
        self.assertIn("A girl.", prompts[1])
        saved = utils.read_json(self.path("character_guide.json"))
        self.assertEqual((saved["source_id"], [e["about"] for e in saved["guide"]]),
                         (utils.source_id(self.b), ["A girl."]))
        # The next run of the book needs no new guide; the same text in another file is another book.
        self.assertEqual(len(self.run_stage(generate_script, self.b)), 1)
        copy = self.path("copy.txt")
        with open(self.b, "rb") as f, open(copy, "wb") as g:
            data = f.read()
            g.write(data.replace(b"\r\n", b"\n") if b"\r\n" in data else data.replace(b"\n", b"\r\n"))
        self.assertEqual(utils.read_book(copy), utils.read_book(self.b))
        self.assertEqual(len(self.run_stage(generate_script, copy, guide=[girl])), 2)
        self.assertEqual(utils.read_json(self.path("character_guide.json"))["source_id"], utils.source_id(copy))
        # Switched off, the script has no guide, although the file of the book is there.
        self.settings(False)
        [prompt] = self.run_stage(generate_script, copy)
        self.assertNotIn("A girl.", prompt)

    def test_a_converted_book_gets_no_guide_of_the_book_before(self):
        """A run with one narrator builds no guide, so the file is still that of book A."""
        import app as app_module
        self.save_guide(self.a)
        self.run_stage(generate_script, self.b, "--single-speaker", "--speaker-name", "Вера")
        with mock.patch.multiple(app_module, DATA_DIR=self.root, CONFIG_PATH=self.path("config.json"),
                                 VOICE_CONFIG_PATH=self.path("voice_config.json")):
            asyncio.run(app_module.set_narration(app_module.NarrationRequest(mode="multi")))
        self.assertFalse(any("ИЛЬИНА" in p for p in self.run_stage(review_script)))
        with open(self.path("annotated_script.json"), encoding="utf-8") as f:
            self.assertEqual({e["speaker"] for e in json.load(f)}, {"Вера"})

    def test_a_project_without_its_book_has_no_guide(self):
        self.save_guide(self.b)
        self.save_script()
        os.remove(self.b)
        self.assertEqual(persona_stages.load_character_guide(self.root, True), {})
        self.assertEqual(speaker_checks.load_inputs(self.root, True), ("", [], {}))

    def test_a_damaged_guide_is_an_error_where_it_is_read(self):
        book = utils.source_id(self.b)
        self.assertEqual(character_guide.load_for(self.root, book, True), [])   # no file
        for content, reason in (("{broken", "Expecting"), ("[]", "not an object"),
                                (json.dumps({"source_id": book}), "no list of characters"),
                                (json.dumps({"source_id": book, "guide": [{"also_called": []}]}), "no list of characters")):
            with self.subTest(content):
                with open(self.path("character_guide.json"), "w", encoding="utf-8") as f:
                    f.write(content)
                with self.assertRaisesRegex(utils.ProjectFileError, f"{reason}.* or delete the file"):
                    character_guide.load_for(self.root, book, True)
                self.assertEqual(character_guide.load_for(self.root, book, False), [])


class ReviewTests(unittest.TestCase):
    def test_batches_stop_at_structure_records(self):
        entries = _entries("a", "b", "c") + [structure_entry(SCENE_BREAK)] + _entries("d")
        self.assertEqual(review_script.plan_review_batches(entries, 2), [(0, 2), (2, 3), (4, 5)])

    def test_entries_the_review_left_out_go_back_with_their_speaker(self):
        narration = ("Ветер гнал по улицам пепел и обрывки знамён, а над крышами медленно поднимался дым. " * 6).strip()
        batch = [{"speaker": "ВАЛЬДОР", "text": "– Где Ясарик?", "instruct": "Urgent."},
                 {"speaker": "NARRATOR", "text": "– сразу спросил Вальдор. " + narration, "instruct": "Somber."},
                 {"speaker": "ЗЕФОН", "text": "– Погиб.", "instruct": "Grim."}]
        reply = [dict(batch[1], text="сразу спросил Вальдор. " + narration)]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            entries = review_script.review_batch(
                FakeClient(lambda messages: (json.dumps(reply, ensure_ascii=False), "stop")), "m", batch, 1, 1,
                language="Russian", **SAMPLING)
        self.assertEqual([(e["speaker"], e["text"], e["instruct"]) for e in entries], [
            ("ВАЛЬДОР", "– Где Ясарик?", "Urgent."), ("NARRATOR", reply[0]["text"], "Somber."),
            ("ЗЕФОН", "– Погиб.", "Grim.")])
        self.assertIn("restored 2 passage(s)", out.getvalue())
        # A run that spans two entries is cut where the first one ends.
        source = [{"speaker": "А", "text": "Да.", "instruct": "a"}, {"speaker": "Б", "text": "Нет.", "instruct": "b"},
                  batch[1]]
        restored, _ = script_check.restore_missing_text(" ".join(e["text"] for e in source), reply, "Russian",
                                                        source_entries=source)
        self.assertEqual([(e["speaker"], e["text"]) for e in restored[:2]], [("А", "Да."), ("Б", "Нет.")])

    def test_parallel_batches_are_spliced_in_order(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        os.makedirs(os.path.join(root, "app"))
        script_path = os.path.join(root, "annotated_script.json")
        lines = [f"Строка номер {i}." for i in range(6)]
        with open(script_path, "w", encoding="utf-8") as f:
            json.dump([dict(e, src=0) for e in _entries(*lines)], f)
        with open(os.path.join(root, "script_sources.json"), "w", encoding="utf-8") as f:
            json.dump({"chunks": [" ".join(lines)]}, f)
        config_path = os.path.join(root, "app", "config.json")
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump({"generation": {"review_batch_size": 2, "review_parallel": 2}}, f)
        second_replied, lock, in_flight = threading.Event(), threading.Lock(), [0, 0]

        def create(**kwargs):
            batch = int(re.search(r"Batch (\d+) of", kwargs["messages"][1]["content"]).group(1))
            with lock:
                in_flight[0] += 1
                in_flight[1] = max(in_flight)
            if batch == 1:
                second_replied.wait(5)  # batch 1 answers after batch 2
            with lock:
                in_flight[0] -= 1
            if batch == 2:
                second_replied.set()
            reply = [{"speaker": f"S{batch}", "text": f"Строка номер {i}.", "instruct": "n"}
                     for i in (2 * batch - 2, 2 * batch - 1)]
            return types.SimpleNamespace(usage=None, choices=[types.SimpleNamespace(
                finish_reason="stop", message=types.SimpleNamespace(content=json.dumps(reply)))])

        client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
        state_paths = {name: os.path.join(root, os.path.basename(getattr(review_script, name)))
                 for name in ("REVIEW_PROGRESS_PATH", "REVIEW_FAILED_PATH", "SCRIPT_SOURCES_PATH")}
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere)
        with contextlib.ExitStack() as stack:
            for name, value in state_paths.items():
                stack.enter_context(mock.patch.object(review_script, name, value))
            stack.enter_context(mock.patch.dict(os.environ, {"ALEXANDRIA_DATA_DIR": root}))
            stack.enter_context(mock.patch.object(review_script, "OpenAI", return_value=client))
            stack.enter_context(mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": config_path}))
            stack.enter_context(mock.patch.object(sys, "argv", ["review_script.py", "--context-window", "1"]))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.chdir(elsewhere))
            review_script.main()
        with open(script_path, encoding="utf-8") as f:
            self.assertEqual([e["speaker"] for e in json.load(f)], ["S1", "S1", "S2", "S2", "S3", "S3"])
        self.assertEqual(in_flight[1], 2)
        self.assertFalse(os.path.exists(state_paths["REVIEW_PROGRESS_PATH"]))

    def test_review_evidence_has_passage_preceding_text_and_cast(self):
        sources = ["Old chunk text.", "Earlier words here. – Привал! – "
                   "сказал Кеннету "
                   "десятник."]
        batch = [{"speaker": "NARRATOR", "text": "сказал "
                  "Кеннету десятник.",
                  "instruct": "n", "src": 1}]
        guide = [{"label": "КЕННЕТ", "gender": "male", "also_called": []},
                 {"label": "ANNA", "gender": "female", "also_called": []}]
        passage = review_script.batch_book_passage(batch, sources, language="Russian")
        evidence = review_script.source_evidence(batch, passage, guide, "Russian")
        before, after = evidence.split("SOURCE PASSAGE OF THIS BATCH (the book text these entries were made from):\n")
        self.assertIn("Old chunk text.\n\nEarlier words here.", before)
        self.assertTrue(after.startswith(passage.text + "\n\nCHARACTER GUIDE"), after)
        self.assertIn("КЕННЕТ", evidence)
        self.assertNotIn("ANNA", evidence)
        self.assertEqual(review_script.source_evidence(batch, None, guide, "Russian"), "")

    def test_the_text_before_a_passage_has_one_length(self):
        chunks = ["а " * 400, "Начало главы.", "Он встал. Капитан вышел."]
        whole = "\n\n".join(chunks)
        for text in ("Он встал.", "Капитан вышел."):
            passage = review_script.batch_book_passage([dict(_entries(text)[0], src=2)], chunks, language="Russian")
            self.assertEqual(passage.before, whole[:whole.index(text)][-review_script.PRECEDING_SOURCE_CHARS:])

    def test_batch_hints_list_speaker_checks_and_role_labels(self):
        book = ("   –Я изучал их предания. Это не просто статуи героев. Многие из них изображают ложных "
                "богов,– сказал Диоклетиан.\n   – Дом, – произнёс архимандрит.\n")
        guide = [{"label": "ДИОКЛЕТИАН", "also_called": ["Диоклетиан"], "gender": "male"},
                 {"label": "ИЕРОНИМА", "also_called": ["архимандрит"], "gender": "female"}]
        entries = [structure_entry(SCENE_BREAK)] + [
            {"speaker": s, "text": t, "instruct": "n"} for s, t in (
                ("ДИОКЛЕТИАН", "Я изучал их предания."), ("NARRATOR", "Это не просто статуи героев."),
                ("ДИОКЛЕТИАН", "Многие из них изображают ложных богов,"), ("NARRATOR", "– сказал Диоклетиан."),
                ("АРХИМАНДРИТ", "Дом,"), ("NARRATOR", "– произнёс архимандрит."))]
        flags = review_script.speaker_flags(entries, book, guide, {}, "Russian")
        self.assertEqual(sorted(flags), [2])
        self.assertEqual(review_script.speaker_flags(entries, "", guide, {}, "Russian"), {})
        hints = review_script.batch_hints(entries, 1, len(entries), flags, guide)
        self.assertIn("SPEAKER CHECKS", hints)
        self.assertIn('entry 2 (NARRATOR) "Это не просто статуи героев."', hints)
        self.assertIn("ДИОКЛЕТИАН", hints.split("entry 2")[1].splitlines()[0])
        roles = hints.split("ROLE LABELS")[1]
        self.assertIn("АРХИМАНДРИТ", roles)
        self.assertIn("ИЕРОНИМА", roles)
        self.assertEqual(review_script.batch_hints(entries, 1, 2, flags, guide), "")

    def test_the_hints_of_a_converted_book_are_short(self):
        """One line for each entry: whose speech it is, or that it is narration."""
        book = "– Где ключ? – спросила Вера. – Я его не вижу.\n\nОна долго ждала ответа.\n\n– Под ковром.\n"
        entries = [structure_entry(SCENE_BREAK)] + [
            {"speaker": "Narrator", "text": text, "instruct": "n"} for text in book.strip().split("\n\n")]
        flags = review_script.speaker_flags(entries, book, [], {}, "Russian", {"Narrator"})
        self.assertEqual(review_script.batch_hints(entries, 0, 4, flags, []).splitlines()[1:], [
            '- entry 2 (Narrator) "– Где ключ? – спросила Вера. – Я его не вижу.": the book marks part of this line as '
            'speech; parts: whose?: "– Где ключ?" | NARRATOR: "– спросила Вера." | whose?: "– Я его не вижу."',
            '- entry 3 (Narrator) "Она долго ждала ответа.": the book has no speech marker here: narration?; '
            'suggested speaker: NARRATOR',
            '- entry 4 (Narrator) "– Под ковром.": the book marks this as speech: whose?'])

    def test_reply_with_other_words_is_rejected(self):
        original = _entries("Kenneth looked at the valley and smiled.")
        problems, corrections = review_script.review_problems(
            original, _entries("Quite other words are standing here."), None, "English")
        self.assertTrue(problems)
        self.assertEqual(corrections, 0)
        self.assertEqual(review_script.review_problems(
            original, [{"speaker": "NARRATOR", "text": "Kenneth looked at the valley", "instruct": "n"},
                       {"speaker": "NARRATOR", "text": "and smiled.", "instruct": "n"}], None, "English"), ([], 0))

    BOOK = "He did not know what to answer. The captain waited beside him."

    def judge(self, original, reply, book=BOOK):
        """review_problems of texts, one per entry."""
        original, reply = ([side] if isinstance(side, str) else side for side in (original, reply))
        return review_script.review_problems(_entries(*original), _entries(*reply), book and BookPassage(book), "English")

    def test_review_correction_towards_the_book_is_accepted(self):
        self.assertEqual(self.judge(self.BOOK.replace("not", "now"), self.BOOK), ([], 1))

    def test_review_change_away_from_the_book_is_rejected(self):
        changed = self.BOOK.replace("captain", "sailor")
        self.assertEqual(self.judge(self.BOOK, changed), ([
            "adds a difference from the book: changed words: 'captain' -> 'sailor'; the book has here: "
            "'to answer. The captain waited beside him'"], 0))
        # One wrong word for another is no correction, and a correction does not make up for a new error.
        problems, corrections = self.judge(changed, self.BOOK.replace("captain", "soldier"))
        self.assertEqual((len(problems), corrections), (1, 0))
        problems, corrections = self.judge(self.BOOK.replace("not know what to", "a b c d e to"),
                                           self.BOOK.replace("what to", "what too"))
        self.assertEqual((len(problems), corrections), (1, 0))

    def test_each_place_is_the_originals_or_the_books(self):
        """A reply that takes neither at an old error, or both, loses or adds words of the book."""
        not_, now = "He did not know what to say.", "He did now know what to say."
        forty, more = "Их было 40 человек тогда.", "Их было 45 человек тогда."
        for book, original, reply, change, there in (
                (not_, now, "He did know what to say.", "missing words: 'now'", "He did not know what to"),
                (not_, now, "He did now not know what to say.", "words not in the source: 'not'", "He did not know what to"),
                (forty, more, "Их было человек тогда.", "missing words: '45'", "Их было 40 человек тогда"),
                (forty, more, "Их было 45 40 человек тогда.", "words not in the source: '40'", "Их было 40 человек тогда")):
            with self.subTest(reply=reply):
                self.assertEqual(self.judge(original, reply, book),
                                 ([f"adds a difference from the book: {change}; the book has here: '{there}'"], 0))
                self.assertEqual(self.judge(original, original, book), ([], 0))
                problems, corrections = self.judge(original, book, book)
                self.assertEqual((problems, corrections > 0), ([], True))

    def test_a_half_moved_word_is_refused_with_its_counts(self):
        book, original = "Он не хотел идти в порт. Капитан ждал.", "Он хотел не идти в порт. Капитан ждал."
        for reply, change, times in ((original.replace("не ", ""), "missing words: 'не'", 0),
                                     (book.replace("идти", "не идти"), "words read twice, in the source once: 'не' "
                                      "(NARRATOR: 'Он не хотел не идти…'; NARRATOR: 'Он не хотел не идти в порт…')", 2)):
            with self.subTest(reply=reply):
                refused = (f"{change}; with this change the reply has 'не' {times} time(s), the book 1: move the words as "
                           "a whole or leave them where they were")
                self.assertEqual(self.judge(original, reply, book)[0], [refused])
                # Beside another error both are named.
                self.assertEqual(self.judge(original, reply.replace("Капитан", "Матрос"), book)[0], [
                    "adds a difference from the book: changed words: 'Капитан' -> 'Матрос'; the book has here: "
                    "'идти в порт. Капитан ждал'", refused])

        self.assertEqual(self.judge("Он взял щит и меч.", "Он взял меч и меч.", "Он взял меч и щит.")[0], [
            "changed words: 'щит' -> 'меч'; with this change the reply has 'щит' 0 time(s), the book 1; 'меч' 2 time(s), "
            "the book 1: move the words as a whole or leave them where they were"])

        # A doubled word is counted against the passage, not the book's text around it too.
        passage = BookPassage(book, ("не", "спи"))
        self.assertEqual(review_script.review_problems(
            _entries(original), _entries(book.replace("идти", "не идти")), passage, "Russian")[0], [
                "words read twice, in the source once: 'не' (NARRATOR: 'Он не хотел не идти…'; NARRATOR: 'Он не хотел не "
                "идти в порт…'); with this change the reply has 'не' 2 time(s), the book 1: move the words as a whole or "
                "leave them where they were"])

    def test_only_the_change_of_a_miscounted_number_is_named(self):
        book, original = "Их было 42 человека. Капитан ждал их в порту.", "Их 42 было человека. Капитан ждал его в порту."
        for reply, change, times in ((book.replace("42 ", ""), "missing words: '42'", 0),
                                     (book.replace("было", "42 было"), "words read twice, in the source once: '42' "
                                      "(NARRATOR: 'Их 42 было 42 человека…'; NARRATOR: 'Их 42 было 42 человека. Капитан "
                                      "ждал…')", 2)):
            with self.subTest(reply=reply):
                self.assertEqual(review_script.review_problems(
                    _entries(original), _entries(reply), BookPassage(book), "Russian")[0], [
                        f"{change}; with this change the reply has 'сорок' {times} time(s), the book 1; 'два' {times} "
                        "time(s), the book 1: move the words as a whole or leave them where they were"])

    def test_a_misplaced_word_is_not_lost_at_a_number_or_glued_words_of_the_book(self):
        for book, original, reply in (
                ("Прошло пять долгих лет, 7 месяцев и день.", "Прошло пять семь долгих лет, месяцев и день.",
                 "Прошло пять долгих лет, месяцев и день."),
                ("Кто выступит противнас после войны?", "Кто выступит против после нас войны?",
                 "Кто выступит против после войны?"),
                ("Кто выступит против нас после войны?", "Кто выступитнас против после войны?",
                 "Кто выступит против после войны?")):
            with self.subTest(book=book):
                entries = _entries(original)
                passage = BookPassage(book)
                self.assertTrue(review_script.review_problems(entries, _entries(reply), passage, "Russian")[0])
                problems, corrections = review_script.review_problems(entries, _entries(book), passage, "Russian")
                self.assertEqual((problems, corrections > 0), ([], True))

    def test_a_correct_move_is_not_blamed_for_another_error(self):
        book, original = "Он не хотел идти в порт. Капитан ждал.", "Он хотел не идти в порт. Капитан ждал."
        self.assertEqual(self.judge(original, book.replace("Капитан", "Матрос"), book)[0], [
            "adds a difference from the book: changed words: 'Капитан' -> 'Матрос'; the book has here: "
            "'идти в порт. Капитан ждал'"])

    def test_words_the_passage_does_not_reach_stay(self):
        """The passage starts and ends at words the batch has: what the book has beyond them is not known."""
        book, original = "не знал, что", "Она не знал, что отвечать."
        for reply in (book, "Она " + book, book + " отвечать."):
            with self.subTest(reply=reply):
                self.assertTrue(self.judge(original, reply, book)[0])
        self.assertEqual(self.judge(original, original, book), ([], 0))
        # A phrase that stands twice at the end is one the passage has.
        self.assertEqual(self.judge(book + " не знал, что", book, book), ([], 1))

    def test_without_the_book_passage_any_change_is_rejected(self):
        wrong = self.BOOK.replace("not", "now")
        self.assertEqual(self.judge(wrong, wrong, book=None), ([], 0))
        self.assertEqual(self.judge(wrong, self.BOOK, book=None), (["changed words: 'now' -> 'not'"], 0))

    def test_old_difference_kept_by_the_review_is_accepted(self):
        original = self.BOOK.replace("captain ", "")
        self.assertEqual(self.judge(original, original), ([], 0))
        # The lost "да" can be aligned with any of the three, and a correction beside it moves it.
        book = "Он сказал: да, да, да, и ушёл."
        for original, reply, corrections in (("Он сказал: да, да, и ушёл.", "Он сказал: да, да, и ушёл.", 0),
                                             ("Он крикнул: да, да, и ушёл.", "Он сказал: да, да, и ушёл.", 1),
                                             ("Он сказал: да, да, ушёл.", "Он сказал: да, да, и ушёл.", 1)):
            with self.subTest(original=original):
                self.assertEqual(self.judge(original, reply, book), ([], corrections))

    def test_a_correction_in_the_books_spelling_or_the_llms_is_accepted(self):
        for book, original, reply in (
                ("Он шёл с людьмилекарствами домой.", "Он шёл с домой.", "Он шёл с людьми лекарствами домой."),
                ("Он шёл с людьми лекарствами домой.", "Он шёл с людьми домой.", "Он шёл с людьмилекарствами домой."),
                ("Их было 42 тогда.", "Их было тогда.", "Их было сорок два тогда.")):
            with self.subTest(book=book):
                passage = BookPassage(book)
                self.assertEqual(review_script.review_problems(_entries(original), _entries(reply), passage, "Russian"),
                                 ([], 1))
                self.assertTrue(review_script.review_problems(
                    _entries(original), _entries(reply.replace("домой", "лишнее домой").replace("тогда", "лишнее тогда")),
                    passage, "Russian")[0])

    def test_old_errors_at_a_glued_book_word(self):
        book, original = "Он активировал все четыресвоих основных оружия.", "Он активировал четыре все своих основных оружия."
        self.assertEqual(self.judge(original, "Он активировал все четыре своих основных оружия.", book)[0], [])
        book, original = "Такой же, как ипослеболее чем тридцати лет.", "Такой же, как и после прочь чем тридцати лет."
        self.assertEqual(self.judge(original, "Такой же, как и после более чем тридцати лет.", book), ([], 1))
        self.assertEqual(self.judge(original, "Такой же, как и после более и чем тридцати лет.", book)[1], 0)
        self.assertTrue(self.judge(original, "Такой же, как и после более и чем тридцати лет.", book)[0])

    def test_speaker_split_and_instruct_changes_pass(self):
        reply = [{"speaker": "КЕННЕТ", "text": "He did not know", "instruct": "Calm."},
                 {"speaker": "NARRATOR", "text": "what to answer.", "instruct": "Even."},
                 {"speaker": "ANNA", "text": "The captain waited beside him.", "instruct": "Sad."}]
        self.assertEqual(review_script.review_problems(_entries(self.BOOK), reply, BookPassage(self.BOOK), "English"),
                         ([], 0))

    @staticmethod
    def allowed_replies(original, book):
        """The word tuples that have at each place, in some alignment of the two lists with the most
        equal words, all words of `original` or all words of `book`."""
        n, m = len(original), len(book)
        equal = [[0] * (m + 1) for _ in range(n + 1)]   # longest common subsequence from (i, j) on
        for i in reversed(range(n)):
            for j in reversed(range(m)):
                equal[i][j] = (1 + equal[i + 1][j + 1] if original[i] == book[j]
                               else max(equal[i + 1][j], equal[i][j + 1]))

        @functools.cache
        def texts(i, j):
            if not equal[i][j]:
                return {tuple(original[i:]), tuple(book[j:])}
            found = set()
            for x in range(i, n):
                if equal[x][j] < equal[i][j]:
                    break
                for y in range(j, m):
                    if equal[x][y] < equal[i][j]:
                        break
                    if original[x] == book[y] and equal[x + 1][y + 1] == equal[i][j] - 1:
                        found.update((*place, *tail) for tail in texts(x + 1, y + 1)
                                     for place in (original[i:x + 1], book[j:y + 1]))
            return found
        return texts(0, 0)

    def test_random_replies_are_judged_by_what_they_change(self):
        """Originals with random errors, and replies that correct some, half-correct one or add a new one."""
        rng = random.Random(3)
        book = script_check.words(ScriptCheckTests.RU_SRC + " " + ScriptCheckTests.REPEAT_SRC)

        def distance(a, b):
            row = [0] * (len(b) + 1)    # longest common subsequence
            for x in a:
                previous = 0
                for k, y in enumerate(b, 1):
                    previous, row[k] = row[k], previous + 1 if x == y else max(row[k], row[k - 1])
            return len(a) + len(b) - 2 * row[-1]

        def an_error(words, position):
            """(start, end, words put there)"""
            kind, size = rng.choice(("drop", "change", "add", "repeat", "move")), rng.randint(1, 3)
            end = min(len(words) - 1, position + size)
            after = min(len(words) - 1, end + rng.randint(1, 2))
            return {"drop": (position, end, []), "change": (position, end, [rng.choice(["ошибка", "не", "да"])]),
                    "add": (position, position, [rng.choice(["лишнее", "не", "да"])]),
                    "repeat": (end, end, words[position:end]),
                    "move": (position, after, words[end:after] + words[position:end])}[kind]

        def with_errors(words, errors):
            for start, end, put in sorted(errors, reverse=True):
                words = words[:start] + put + words[end:]
            return words

        def as_entries(words):
            cuts = sorted({0, len(words), *(rng.randrange(len(words) + 1) for _ in range(rng.randint(0, 4)))})
            return [{"speaker": rng.choice("АБВ"), "text": " ".join(words[a:b]), "instruct": rng.choice("xy")}
                    for a, b in zip(cuts, cuts[1:])]

        judged = collections.Counter()
        for _ in range(400):
            first = rng.randrange(len(book) - 30)
            passage = ["начало", *book[first:first + 30], "конец"]
            errors, free = [], 1
            while free < len(passage) - 5:
                if rng.random() < 0.3:
                    errors.append(an_error(passage, free))
                    free = errors[-1][1] + 1    # a word of the book between two errors
                else:
                    free += rng.randint(1, 8)
            original = with_errors(passage, errors)
            if not errors or original == passage:
                continue
            kept = [e for e in errors if rng.random() < 0.6]
            corrected = with_errors(passage, kept)
            start, end, put = half = rng.choice(errors)
            others = [e for e in kept if e is not half]
            replies = {"corrected": corrected,
                       "half": with_errors(passage, others + [(start, end, rng.choice(
                           [put[:-1], put[1:], put + passage[start:end], passage[start:end] + put]))]),
                       "new error": with_errors(corrected, [an_error(corrected, rng.randrange(1, len(corrected) - 1))])}
            allowed = self.allowed_replies(original, passage)
            in_book, in_original = collections.Counter(passage), collections.Counter(original)
            # An error that makes up for a part of another one is no place of its own.
            apart = distance(original, passage) == sum(distance(put, passage[start:end]) for start, end, put in errors)
            for kind, reply in replies.items():
                counted = collections.Counter(reply)
                counts_fit = all(min(in_book[w], in_original[w]) <= counted[w] <= max(in_book[w], in_original[w])
                                 for w in {*counted, *in_book, *in_original})
                right = tuple(reply) in allowed and counts_fit
                problems, corrections = review_script.review_problems(
                    as_entries(original), as_entries(reply), BookPassage(" ".join(passage)), "Russian")
                self.assertEqual(not problems, right, (kind, passage, original, reply, problems))
                if right:
                    self.assertEqual(corrections > 0, reply != original, (passage, original, reply))
                if kind == "corrected" and apart and counts_fit:
                    self.assertTrue(right, (passage, original, reply))
                    judged["complete corrections"] += 1
                judged[kind, right] += 1
        self.assertGreater(min(judged[kind, right] for kind in ("half", "new error") for right in (True, False)), 3, judged)
        self.assertGreater(judged["complete corrections"], 150, judged)

    def review_reply(self, batch, reply, book):
        """(entries, stats, output) of review_batch when the LLM always answers `reply`; `book` is the
        batch's passage or its text."""
        _fresh_data_dir(self)
        book = BookPassage(book) if isinstance(book, str) else book
        stats = review_script.new_stats()
        client = FakeClient(lambda messages: (json.dumps(reply, ensure_ascii=False), "stop"))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            entries = review_script.review_batch(client, "m", batch, 1, 1, book_passage=book, language="Russian",
                                                 stats=stats, **SAMPLING)
        return entries, stats, out.getvalue()

    def test_duplicate_removed_by_the_review_is_not_restored(self):
        book = "Он вошёл в зал. – Да, да, – сказал Лэнд. Ветер стих."
        batch = [{"speaker": "NARRATOR", "text": "Он вошёл в зал.", "instruct": "n"},
                 {"speaker": "NARRATOR", "text": "Да, да, – сказал Лэнд.", "instruct": "n"},
                 {"speaker": "ЛЭНД", "text": "Да, да,", "instruct": "l"},
                 {"speaker": "NARRATOR", "text": "Ветер стих.", "instruct": "n"}]
        reply = [batch[0], {"speaker": "ЛЭНД", "text": "Да, да,", "instruct": "l"},
                 {"speaker": "NARRATOR", "text": "сказал Лэнд.", "instruct": "n"}, batch[3]]
        entries, stats, _ = self.review_reply(batch, reply, book)
        self.assertEqual(entries, reply)
        self.assertEqual((stats["corrections"], stats["restored_runs"], stats["accepted_first_try"]), (1, 0, 1))
        # The duplicate and a real line dropped together: only the line goes back.
        entries, stats, _ = self.review_reply(batch, reply[:3], book)
        self.assertEqual(entries, reply[:3] + [dict(batch[3], text="Ветер стих.")])
        self.assertEqual((stats["corrections"], stats["restored_runs"]), (1, 1))
        # Without the passage nobody knows that it is a duplicate.
        entries, stats, _ = self.review_reply(batch, reply, None)
        self.assertEqual(" ".join(script_check.words(" ".join(e["text"] for e in entries))).count("да да"), 2)

    def test_a_dropped_line_with_other_words_in_the_book_is_not_lost(self):
        def lines(*parts):
            return [{"speaker": s, "text": t, "instruct": s.lower()} for s, t in parts]
        asked, no, wrong, sea = (("А", "Ты пойдёшь?"), ("Б", "Нет."), ("Б", "Я не желаю говорить."),
                                 ("В", "Он отвернулся и долго смотрел на море."))
        wind, waited, smoked = ("А", "Ветер стих к утру."), ("Б", "Капитан ждал."), ("В", "Матросы курили трубки.")
        for batch, dropped, book in (
                (lines(asked, no, sea), 1, "Ты пойдёшь? Да. Он отвернулся и долго смотрел на море."),
                (lines(asked, wrong, sea), 1, "Ты пойдёшь? Да. Он отвернулся и долго смотрел на море."),
                (lines(wind, waited, smoked), 1, "Капитан ждал. Ветер стих к утру. Матросы курили трубки."),
                (lines(waited, wind, smoked), 0, "Ветер стих к утру. Капитан ждал. Матросы курили трубки."),
                # At the edge of the batch the passage does not reach the line.
                (lines(asked, sea, no), 2, "Ты пойдёшь? Он отвернулся и долго смотрел на море"),
                (lines(no, sea, asked), 0, "Он отвернулся и долго смотрел на море. Ты пойдёшь")):
            with self.subTest(dropped=batch[dropped]["text"], book=book):
                book, reply = BookPassage(book), batch[:dropped] + batch[dropped + 1:]
                entries, restored = script_check.restore_missing_text(
                    " ".join(e["text"] for e in batch), reply, "Russian", source_entries=batch, book_passage=book)
                self.assertEqual((entries, restored), (batch, [batch[dropped]["text"]]))
                self.assertEqual(review_script.review_problems(batch, entries, book, "Russian"), ([], 0))
                self.assertTrue(review_script.review_problems(batch, reply, book, "Russian")[0])

    def test_a_line_dropped_beside_an_identical_one_keeps_its_speaker(self):
        for lines in ((("МАЛЬЧИК", "Предатели есть всегда, Ра."), ("РА ЭНДИМИОН", "Неудача."), ("МАЛЬЧИК", "Неудача,"),
                       ("NARRATOR", "– согласился мальчик.")),
                      (("ИМПЕРАТОР", "Вы умрёте за это."), ("КОЯ ЗУ", "Только за это?"), ("ИМПЕРАТОР", "Только за это."),
                       ("ИМПЕРАТОР", "Остальные предательства ничего не значат.")),
                      (("А", "Ты готов?"), ("Б", "Да."), ("В", "Да."), ("Г", "Да!"), ("NARRATOR", "Они вышли.")),
                      (("NARRATOR", "Голова повернулась."), ("ГОЛОС", "Не вижу его."), ("ГОЛОС", "Не вижу…"),
                       ("ГОЛОС", "Вот!")),
                      (("А", "Где он?"), ("Б", "Не вижу его."), ("А", "Его?"), ("Б", "Не вижу его."), ("А", "Его нет."))):
            batch = [{"speaker": s, "text": text, "instruct": f"i{k}"} for k, (s, text) in enumerate(lines)]
            book = " ".join(e["text"] for e in batch)
            for passage in (BookPassage(book), None):
                for dropped in range(len(batch)):
                    with self.subTest(dropped=batch[dropped], passage=passage is not None):
                        reply = batch[:dropped] + batch[dropped + 1:]
                        self.assertEqual(script_check.restore_missing_text(
                            book, reply, "Russian", source_entries=batch, book_passage=passage),
                            (batch, [batch[dropped]["text"]]))
        # The words of one dropped entry can be found missing in two parts ("Император" and "Человечества").
        batch = [{"speaker": s, "text": text, "instruct": "i"} for s, text in (
            ("NARRATOR", "Кровь текла из уголка его рта."), ("ИМПЕРАТОР", "Нет,"), ("NARRATOR", "возразил Император."),
            ("ИМПЕРАТОР", "Император Человечества."), ("NARRATOR", "Пленник отхаркнул кровь на снег."),
            ("ВОЕНАЧАЛЬНИК", "Теперь человечества?"))]
        reply = [e for k, e in enumerate(batch) if k not in (0, 3)]
        self.assertEqual(script_check.restore_missing_text(
            " ".join(e["text"] for e in batch), reply, "Russian", source_entries=batch),
            (batch, [batch[0]["text"], batch[3]["text"]]))
        # With another speaker on the kept line: whole entries, the first place.
        batch = [{"speaker": s, "text": text, "instruct": "i"} for s, text in (
            ("А", "Ты готов?"), ("Б", "Да, сир."), ("В", "Да, сир."), ("NARRATOR", "Они вышли."))]
        reply = [batch[0], dict(batch[1], speaker="Г"), batch[3]]
        entries, _ = script_check.restore_missing_text(" ".join(e["text"] for e in batch), reply, "Russian",
                                                       source_entries=batch)
        self.assertEqual(entries, [batch[0], batch[1], reply[1], batch[3]])

    def test_a_restored_entry_stays_on_its_side_of_an_entry_without_words(self):
        batch = _entries("[Картинка: _0.jpg]", "Он ушёл.", "А что завтра?", "[Картинка: _1.jpg]", "Они молчат.", "***",
                         "[Картинка: _2.jpg]", "Глава вторая.", "[Картинка: _3.jpg]")
        for dropped in ((1,), (2,), (4,), (7,), (1, 2), (2, 4), (4, 7), (1, 2, 4, 7)):
            with self.subTest(dropped=dropped):
                entries, _ = script_check.restore_missing_text(
                    " ".join(e["text"] for e in batch), [e for k, e in enumerate(batch) if k not in dropped], "Russian",
                    source_entries=batch)
                self.assertEqual(entries, batch)

    def test_a_restored_entry_has_its_own_text(self):
        for text in ("Керия Касрин – вигилятор отряда «Стальные лисы»", "– Уходи, – сказал он.", "THE HORUS HERESY®",
                     "«Дом»", "…и ушёл.", "(Тихо.)", "[вздох] Да."):
            with self.subTest(text=text):
                batch = _entries("Начало этой истории.", text, "Конец этой истории.")
                self.assertEqual(script_check.restore_missing_text(
                    " ".join(e["text"] for e in batch), [batch[0], batch[2]], "Russian", source_entries=batch),
                    (batch, [text]))

    # 110 words, one entry.
    LONG = _entries(" ".join(["Ветер гнал по улицам пепел, а над крышами медленно поднимался дым."] * 10))[0]

    def test_short_entry_dropped_by_the_review_is_restored(self):
        batch = [{"speaker": "NARRATOR", "text": "Он вошёл в зал.", "instruct": "n"},
                 {"speaker": "ВАЛЬДОР", "text": "Где Ясарик?", "instruct": "Urgent."},
                 {"speaker": "ЗЕФОН", "text": "Погиб в бою.", "instruct": "Grim."}, self.LONG]
        book = " ".join(e["text"] for e in batch)
        entries, stats, out = self.review_reply(batch, [batch[0], batch[3]], book)
        self.assertEqual(entries, batch)
        # Two entries, one run.
        self.assertEqual((stats["restored_runs"], stats["corrections"], stats["replies"]), (1, 0, 1))
        self.assertIn("restored 2 passage(s)", out)
        # An entry with an old error is closer to the book than no entry.
        batch[2]["text"] = "Погиб давно в бою."
        entries, stats, _ = self.review_reply(batch, [batch[0], batch[1], batch[3]], book)
        self.assertEqual((entries, stats["corrections"]), (batch, 0))
        # One entry under 4 words, whatever its share of the batch.
        for dropped in (0, 1):
            pair = [{"speaker": "ВАЛЬДОР", "text": "Где Ясарик?", "instruct": "Urgent."},
                    {"speaker": "ЗЕФОН", "text": "Погиб в бою.", "instruct": "Grim."}]
            entries, stats, _ = self.review_reply(pair, [pair[1 - dropped]], "Где Ясарик? Погиб в бою.")
            self.assertEqual((entries, stats["restored_runs"], stats["replies"]), (pair, 1, 1))

    def test_reply_that_leaves_out_much_of_the_batch_is_retried(self):
        batch = [dict(e, speaker=s) for e, s in zip(_entries(
            "Он вошёл в зал.", "Где Ясарик и остальные?", "Все погибли в бою.", "Ветер стих к утру."), "АБВГ")]
        book = " ".join(e["text"] for e in batch)
        _fresh_data_dir(self)
        for passage in (BookPassage(book), None):
            with self.subTest(passage=passage is not None):
                seen, stats = [], review_script.new_stats()

                def reply(messages):
                    seen.append(messages)
                    return json.dumps(batch[:2] if len(seen) == 1 else batch, ensure_ascii=False), "stop"
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    entries = review_script.review_batch(FakeClient(reply), "m", batch, 1, 1, book_passage=passage,
                                                         language="Russian", stats=stats, **SAMPLING)
                self.assertEqual(entries, batch)
                self.assertEqual(stats, {**review_script.new_stats(), "replies": 2, "retries": 1, "rejected_text": 1})
                problem = ("missing entries or parts of them: 2 (8 of the batch's 16 words), the first: "
                           "'Все погибли в бою.'")
                self.assertIn(f"- {problem}\n", seen[1][3]["content"])
                self.assertIn(problem, out.getvalue())
                self.assertNotIn("restored", out.getvalue())

    def test_limit_of_what_a_review_reply_may_leave_out(self):
        five = "Он вошёл в тёмный зал."
        for words_kept, dropped, accepted in ((95, [five], True), (94, [five], False), (50, ["Где он?", "Здесь."], False),
                                              (50, ["Где же он?"], True)):
            with self.subTest(words_kept=words_kept, dropped=dropped):
                kept = _entries(" ".join(script_check.words(self.LONG["text"])[:words_kept]))
                batch = kept + _entries(*dropped)
                entries, stats, _ = self.review_reply(batch, kept, " ".join(e["text"] for e in batch))
                self.assertEqual((entries, stats["replies"]), (batch, 1) if accepted else (None, 3))
        # What the book does not have there was left out rightly and does not count.
        batch = _entries("Где он?", self.LONG["text"], self.LONG["text"])
        entries, stats, _ = self.review_reply(batch, batch[:2], " ".join(e["text"] for e in batch[:2]))
        self.assertEqual((entries, stats["corrections"], stats["restored_runs"]), (batch[:2], 1, 0))

    def test_dropped_entry_that_begins_or_ends_like_its_neighbour_is_restored(self):
        batch = [dict(e, speaker=s) for e, s in zip(
            _entries("Дверь открыл он.", "Он долго молчал.", "Он встал.", "– Уходи, – сказал он.", "Да, – ответил он."),
            "АБВГД")]
        book = " ".join(e["text"] for e in batch)
        for passage in (book, None):
            for dropped in range(len(batch)):
                with self.subTest(dropped=batch[dropped]["text"], passage=passage is not None):
                    reply = batch[:dropped] + batch[dropped + 1:]
                    entries, stats, _ = self.review_reply(batch, reply, passage)
                    self.assertEqual([(e["speaker"], script_check.words(e["text"])) for e in entries],
                                     [(e["speaker"], script_check.words(e["text"])) for e in batch])
                    self.assertEqual((stats["restored_runs"], stats["corrections"]), (1, 0))

    def test_word_dropped_inside_an_entry_by_the_review_is_rejected(self):
        batch = _entries("Он не знал, что ответить, и долго смотрел на тёмные волны за бортом, пока капитан ждал.")
        reply = [dict(batch[0], text=batch[0]["text"].replace("не ", ""))]
        for book in (batch[0]["text"], None):
            with self.subTest(book=book):
                entries, stats, out = self.review_reply(batch, reply, book)
                self.assertIsNone(entries)
                self.assertEqual(stats, {**review_script.new_stats(), "replies": 3, "retries": 2, "rejected_text": 3})
                self.assertIn("missing words: 'не'", out)

    def passage(self, script, start, end, chunks):
        return review_script.batch_book_passage(script[start:end], chunks, before=script[:start], after=script[end:],
                                                language="Russian")

    def test_batch_passage_is_the_books_text_of_the_batch(self):
        chunks = ["Ночь была тихой. Он вошёл в зал.", "– 40! – крикнул он. Все встали. Ветер", "стих к утру."]
        script = [dict(e, src=src) for e, src in zip(
            _entries("Ночь была тихой.", "Он вошёл в зал.", "Сорок!", "крикнул он.", "Все встали.",
                     "Ветер стих к утру."), (0, 0, 1, 1, 1, 1))]
        self.assertEqual(self.passage(script, 1, 3, chunks).text, "Он вошёл в зал.\n\n– 40")
        self.assertEqual(self.passage(script, 2, 4, chunks).text, "40! – крикнул он")
        # An entry of two chunks has the src of one of them.
        self.assertEqual(self.passage(script, 4, 6, chunks).text, "Все встали. Ветер\n\nстих к утру")
        self.assertEqual(self.passage([dict(e, src=2) if k == 5 else e for k, e in enumerate(script)], 5, 6, chunks).text,
                         "Ветер\n\nстих к утру")
        self.assertEqual(review_script.batch_book_passage(script[1:2], chunks, language="Russian").text, "Он вошёл в зал")
        # What no entry has is around the passages of the batches near it.
        gap = script[:3] + script[4:]
        for start, end in ((0, 1), (1, 3), (3, 5)):
            self.assertEqual(self.passage(gap, start, end, chunks).around, ("крикнул", "он"))
        self.assertEqual(self.passage(gap, 2, 4, chunks).around, ())
        self.assertEqual(self.passage(script[1:2], 0, 1, chunks[:1]).around, ("ночь", "была", "тихой"))
        self.assertIsNone(self.passage([dict(e, src=7) for e in script], 1, 3, chunks))
        self.assertIsNone(self.passage(_entries("Он вошёл в зал."), 0, 1, chunks))
        self.assertIsNone(self.passage(script[:1] + [dict(script[1], text="Совсем другие слова.")] + script[2:],
                                       1, 2, chunks))

    def test_a_misplaced_line_at_the_edge_of_a_batch_is_not_lost(self):
        first, wind, waited, smoked, last = lines = (
            "Они пришли в порт.", "Ветер стих только к самому утру.", "Капитан ждал.",
            "Матросы курили трубки и долго молчали на палубе старого корабля, потому что говорить было не о чем и незачем.",
            "Потом все ушли.")
        script = [dict(e, src=0, speaker=s) for e, s in zip(_entries(*lines), "АБВГД")]
        batch = [{k: e[k] for k in ("speaker", "text", "instruct")} for e in script[1:4]]
        without = [batch[0], batch[2]]
        for name, book, moved in (("start", (first, waited, wind, smoked, last), [batch[1], batch[0], batch[2]]),
                                  ("end", (first, wind, smoked, waited, last), [batch[0], batch[2], batch[1]])):
            for neighbours in (1, 0):   # 0: the batch is the whole book
                with self.subTest(place=name, neighbours=neighbours):
                    passage = self.passage(script[1 - neighbours:4 + neighbours], neighbours, neighbours + 3,
                                           [" ".join(book[1 - neighbours:4 + neighbours])])
                    entries, stats, out = self.review_reply(batch, without, passage)
                    self.assertEqual((entries, stats["restored_runs"], stats["corrections"]), (batch, 1, 0), out)
                    # Its right place lies outside the passage: the line stays where it was.
                    self.assertEqual(review_script.review_problems(batch, moved, passage, "Russian")[0], [
                        f"{change}: 'Капитан ждал'; these words cannot be moved like this: leave them only where they were"
                        for change in ("words in another place than in the source", "missing words")])
        # A line that a neighbouring entry has is one the script has twice.
        script = [dict(e, src=0) for e in _entries(first, waited, wind, waited, smoked, last)]
        passage = self.passage(script, 2, 5, [" ".join((first, waited, wind, smoked, last))])
        entries, stats, _ = self.review_reply(script[2:5], [script[2], script[4]], passage)
        self.assertEqual(([e["text"] for e in entries], stats["restored_runs"], stats["corrections"]), ([wind, smoked], 0, 1))

    def test_a_misplaced_line_at_the_edge_of_a_batch_is_not_doubled(self):
        """The line is the last or first of its batch and its right place lies inside the passage."""
        first, wind, waited, smoked, last = lines = _entries(
            "Они пришли в порт рано утром и сразу легли спать.", "Ветер стих только к самому утру.", "Капитан ждал.",
            "Матросы курили трубки и долго молчали на палубе старого корабля, потому что говорить было не о чем.",
            "Потом все ушли.")
        place = "Капитан ждал'; these words cannot be moved like this: leave them only where they were"
        for batch in ([wind, smoked, waited], [waited, wind, smoked]):
            with self.subTest(batch=[e["text"] for e in batch]):
                _fresh_data_dir(self)
                passage = self.passage([dict(e, src=0) for e in (first, *batch, last)], 1, 4,
                                       [" ".join(e["text"] for e in lines)])
                right = [wind, waited, smoked]
                doubled = [*right, waited] if batch[-1] is waited else [waited, *right]
                replies, seen, stats = iter((right, doubled, batch)), [], review_script.new_stats()

                def reply(messages):
                    seen.append(messages[-1]["content"])
                    return json.dumps(next(replies), ensure_ascii=False), "stop"
                with contextlib.redirect_stdout(io.StringIO()):
                    out = review_script.review_batch(FakeClient(reply), "m", batch, 1, 1, max_retries=2,
                                                     book_passage=passage, language="Russian", stats=stats,
                                                     **SAMPLING)
                self.assertEqual((out, stats["replies"], stats["corrections"]), (batch, 3, 0))
                self.assertIn(f"- missing words: '{place}\n", seen[1])
                self.assertIn(f"- words in another place than in the source: '{place}\n", seen[1])
                self.assertIn("- words read twice, in the source once: 'Капитан ждал' (NARRATOR: 'Капитан ждал.'; NARRATOR: "
                              "'Капитан ждал.'); with this change the reply has 'капитан' 2 time(s), the book 1; 'ждал' 2 "
                              "time(s), the book 1: leave them only where they were\n", seen[2])

    def test_a_refused_swap_of_two_lines_asks_to_leave_them(self):
        """Lines of equal length: each half of the swap is refused on its own."""
        first, last = "Они пришли в порт рано утром и сразу легли спать.", "Потом все ушли."
        wind = ("Ветер стих только к самому утру, и все долго молчали на палубе старого корабля, потому что говорить "
                "было не о чем.")
        waited, smoked = "Капитан долго ждал лодку.", "Матросы молча курили трубки."
        for batch, right in (((wind, smoked, waited), (wind, waited, smoked)),
                             ((smoked, waited, wind), (waited, smoked, wind))):
            with self.subTest(batch=batch):
                script = [dict(e, src=0) for e in _entries(first, *batch, last)]
                passage = self.passage(script, 1, 4, [" ".join((first, *right, last))])
                self.assertEqual(review_script.review_problems(script[1:4], _entries(*right), passage, "Russian")[0], [
                    f"{change}: 'Матросы молча курили трубки'; these words cannot be moved like this: leave them only where "
                    "they were" for change in ("missing words", "words in another place than in the source")])

    def test_a_misplaced_line_beyond_words_of_a_neighbour_is_not_lost(self):
        first, wind, ships, noise, smoked, last = (
            "Они пришли в порт.", "Ветер стих только к самому утру, и паруса повисли.",
            "Он услышал шум колёс на мокрой улице.", "Он молчал и долго слушал этот шум.",
            "Матросы курили трубки и долго молчали на палубе старого корабля, потому что говорить было не о чем и незачем. "
            "Корабль стоял у берега третью неделю, и никто уже не помнил, зачем его сюда привели.", "Потом все ушли.")
        for script, book, start in (
                # The next entry begins like the line and lacks a word of the book: its first word is
                # matched with the line's.
                ((first, smoked, ships, wind, noise, last),
                 (first, smoked, wind, ships, noise.replace("Он", "Он сидел,"), last), 1),
                # The line belongs between two neighbours.
                ((first, noise, wind, ships, smoked, last), (first, ships, noise, wind, smoked, last), 2)):
            script = [dict(e, src=0) for e in _entries(*script)]
            with self.subTest(start=start):
                passage = self.passage(script, start, start + 3, [" ".join(book)])
                self.assertNotIn("шум колёс", passage.text)
                batch = [{k: e[k] for k in ("speaker", "text", "instruct")} for e in script[start:start + 3]]
                entries, restored = script_check.restore_missing_text(
                    " ".join(e["text"] for e in batch), [batch[0], batch[2]], "Russian", source_entries=batch,
                    book_passage=passage)
                self.assertEqual((entries, restored), (batch, [ships]))

    def test_passage_of_an_entry_over_several_chunks(self):
        long = "Капитан долго смотрел на волны и молчал. Матросы курили трубки."
        chunks = ["Он встал и вышел на палубу.", "Капитан долго", "смотрел на волны и молчал.", "Матросы курили трубки.",
                  "Ветер стих к утру."]
        for src in (1, 3):      # the narrator lines were merged: the entry has the src of one chunk
            script = [dict(e, src=k) for e, k in zip(_entries("Он встал и вышел на палубу.", long, "Ветер стих к утру."),
                                                     (0, src, 4))]
            for start, end, words in ((1, 2, long), (0, 2, script[0]["text"] + long), (1, 3, long + script[2]["text"])):
                with self.subTest(src=src, start=start, end=end):
                    self.assertEqual(script_check.words(self.passage(script, start, end, chunks).text),
                                     script_check.words(words))
            short = [dict(script[1], text="Капитан долго смотрел на волны и молчал.")]
            self.assertTrue(review_script.review_problems(
                script[1:2], short, self.passage(script, 1, 2, chunks), "Russian")[0])

    def test_words_of_the_neighbouring_batch_are_rejected(self):
        chunks = ["Он встал и вышел. Капитан долго смотрел на волны. Матросы курили."]
        script = [dict(e, src=0) for e in _entries("Он встал и вышел.", "Капитан долго смотрел на волны.",
                                                   "Матросы курили.")]
        for text in (script[1]["text"], "И капитан долго смотрел на волны."):   # also beside an old error
            script[1]["text"] = text
            book = self.passage(script, 1, 2, chunks)
            for reply in (script[:2], script[1:], [dict(script[1], text="Встал и вышел. " + text)]):
                with self.subTest(text=text, reply=[e["text"] for e in reply]):
                    self.assertTrue(review_script.review_problems(script[1:2], reply, book, "Russian")[0])

    def test_retry_gets_the_rejected_reply_and_its_problems(self):
        _fresh_data_dir(self)
        batch = _entries("Люди отвечали: «Ничего, кроме падающих с неба коз».")
        repeated = batch + [{"speaker": "КЕННЕТ", "text": "Ничего, кроме падающих с неба коз.", "instruct": "n"}]
        seen = []

        def reply(messages):
            seen.append(messages)
            return json.dumps(repeated if len(seen) == 1 else batch, ensure_ascii=False), "stop"
        with contextlib.redirect_stdout(io.StringIO()):
            out = review_script.review_batch(FakeClient(reply), "m", batch, 1, 1, max_retries=1, language="Russian",
                                             **SAMPLING)
        self.assertEqual(out, batch)
        self.assertEqual([m["role"] for m in seen[1]], ["system", "user", "assistant", "user"])
        self.assertIn("КЕННЕТ", seen[1][2]["content"])
        self.assertIn("words read twice, in the source once: 'Ничего, кроме падающих с неба коз' (NARRATOR: 'Люди отвечали: "
                      "«Ничего, кроме падающих с неба коз».'; КЕННЕТ: 'Ничего, кроме падающих с неба коз.')",
                      seen[1][3]["content"])

    def test_retry_after_an_api_error_sends_the_plain_prompt(self):
        _fresh_data_dir(self)
        batch = _entries("Люди отвечали: «Ничего, кроме падающих с неба коз».")
        repeated = batch + [{"speaker": "КЕННЕТ", "text": "Ничего, кроме падающих с неба коз.", "instruct": "n"}]
        sizes = []

        def reply(messages):
            sizes.append(len(messages))
            if len(messages) > 2:   # the rejected reply made the prompt too long for the server
                raise openai.APIError("the request exceeds the available context size",
                                      httpx.Request("POST", "http://llm"), body=None)
            return json.dumps(repeated if len(sizes) == 1 else batch, ensure_ascii=False), "stop"
        with contextlib.redirect_stdout(io.StringIO()):
            out = review_script.review_batch(FakeClient(reply), "m", batch, 1, 1, max_retries=2, language="Russian",
                                             **SAMPLING)
        self.assertEqual(sizes, [2, 4, 2])
        self.assertEqual(out, batch)


class ReviewRunTests(unittest.TestCase):
    """review_script.main() on a script of 6 lines in batches of 2."""
    LINES = [f"Строка номер {name}." for name in ("один", "два", "три", "четыре", "пять", "шесть")]

    def setUp(self):
        self.root = _fresh_data_dir(self)
        self.progress_path = os.path.join(self.root, "review_progress.json")
        self.write("annotated_script.json", [dict(e, src=0) for e in _entries(*self.LINES)])
        self.write("script_sources.json", {"chunks": [" ".join(self.LINES)]})

    def write(self, name, data):
        with open(os.path.join(self.root, name), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def script(self):
        with open(os.path.join(self.root, "annotated_script.json"), encoding="utf-8") as f:
            return json.load(f)

    def saved_progress(self):
        with open(self.progress_path, "rb") as f:
            return f.read()

    def review(self, reply, model="m", parallel=1, window=1, language="Russian", prompts=None, **generation):
        """(exit code, output) of a review run; reply(batch number) gives the reply's texts, or
        whole entries, or raises openai.APIError. `generation` adds settings; the requests' prompts
        are appended to `prompts`."""
        def create(**kwargs):
            if prompts is not None:
                prompts.append(kwargs["messages"][1]["content"])
            batch = int(re.search(r"Batch (\d+) of", kwargs["messages"][1]["content"]).group(1))
            content = json.dumps([e if isinstance(e, dict) else _entries(e)[0] for e in reply(batch)],
                                 ensure_ascii=False)
            return types.SimpleNamespace(usage=None, choices=[types.SimpleNamespace(
                finish_reason="stop", message=types.SimpleNamespace(content=content))])

        self.write("config.json", {"llm": {"model_name": model}, "language": language,
                                   "generation": {"review_batch_size": 2, "review_parallel": parallel,
                                                  **generation}})
        client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
        out, code = io.StringIO(), 0
        with contextlib.ExitStack() as stack:
            for name, file in (("REVIEW_PROGRESS_PATH", "review_progress.json"),
                               ("REVIEW_FAILED_PATH", "review_failed.json"),
                               ("SCRIPT_SOURCES_PATH", "script_sources.json")):
                stack.enter_context(mock.patch.object(review_script, name, os.path.join(self.root, file)))
            stack.enter_context(mock.patch.dict(
                os.environ, {"ALEXANDRIA_CONFIG_PATH": os.path.join(self.root, "config.json")}))
            stack.enter_context(mock.patch.object(review_script, "OpenAI", return_value=client))
            stack.enter_context(mock.patch.object(
                sys, "argv", ["review_script.py", *(["--context-window", str(window)] if window else [])]))
            stack.enter_context(contextlib.redirect_stdout(out))
            try:
                review_script.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def lines(self, batch):
        return self.LINES[2 * batch - 2:2 * batch]

    def shown(self, prompts):
        """The entries that the newest of the prompts asks to review."""
        return json.loads(prompts[-1].rpartition("SCRIPT ENTRIES TO REVIEW:\n")[2])

    def down(self, batch=None):
        raise openai.APIError("server is down", httpx.Request("POST", "http://llm"), body=None)

    def stats(self, output):
        found = [line for line in output.splitlines() if line.startswith("Validation stats: ")]
        self.assertEqual(len(found), 1, output)
        return json.loads(found[0].split(": ", 1)[1])

    def test_the_log_names_marks_that_cannot_be_read(self):
        book = os.path.join(self.root, "book.txt")
        with open(book, "w", encoding="utf-8") as f:
            f.write("\n\n".join(f"– {line}" for line in self.LINES))
        self.write("state.json", {"input_file_path": book})
        for language, notes in (("Russian", 0), ("English", 1)):
            with self.subTest(language=language):
                code, output = self.review(self.lines, language=language)
                self.assertEqual((code, output.count("do not tell what is speech")), (0, notes), output)

    def test_a_script_with_one_narrator_is_reviewed_after_its_conversion(self):
        chunks = [" ".join([f"Строка {name}." for name in names]) for names in (("один", "два"), ("три", "четыре"))]
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.multiple(
                generate_script, SCRIPT_SOURCES_PATH=os.path.join(self.root, "script_sources.json"),
                SCRIPT_PROGRESS_PATH=os.path.join(self.root, "script_progress.json")):
            generate_script.run_single_speaker("\n\n***\n\n".join(chunks), "Ольга", "n", "Russian", 3000)
        before = self.script()

        def reply(batch):
            return [{"speaker": "ВЕРА", "text": chunks[batch - 1], "instruct": "n"}]
        code, output = self.review(reply)
        self.assertEqual((code, self.script()), (1, before))
        self.assertIn("Error: This book has one narrator: convert it to a multi-voice book first.\n", output)
        utils.save_narration(self.root, "multi", "Ольга")
        with open(os.path.join(self.root, "script_sources.json"), encoding="utf-8") as f:
            sources = json.load(f)["chunks"]
        self.assertEqual(review_script.batch_book_passage(before[2:], sources, before[:2], language="Russian").text,
                         chunks[1].rstrip("."))
        self.assertEqual(self.review(reply)[0], 0)
        self.assertEqual([(e["speaker"], e["text"]) for e in self.script()],
                         [("ВЕРА", chunks[0]), ("", ""), ("ВЕРА", chunks[1])])

    def test_the_review_of_a_converted_book_gives_its_headings_to_the_narration(self):
        """Ольга is the narrator's name, and in the second book also a character's."""
        book = "Глава 1\n\n– Где ключ?\n\nСтало темно.\n\n***\n\nГлава 2\n\n– Я ушёл.\n\nДверь закрылась."
        path = os.path.join(self.root, "book.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(book)
        character = {"label": "ОЛЬГА", "also_called": [], "gender": "female", "about": "Asks."}

        def reply(prompts):
            return [{"speaker": "ОЛЬГА" if line.startswith("–") else "NARRATOR", "text": line, "instruct": "n"}
                    for entry in self.shown(prompts) for line in entry["text"].split("\n") if line]
        for guide, unreviewed in (([], "Ольга"), ([character], "ОЛЬГА")):
            with self.subTest(guide=guide):
                self.write("character_guide.json", {"source_id": utils.source_id(path), "guide": guide})
                self.write("state.json", {"input_file_path": path})
                with contextlib.redirect_stdout(io.StringIO()), mock.patch.multiple(
                        generate_script, SCRIPT_SOURCES_PATH=os.path.join(self.root, "script_sources.json"),
                        SCRIPT_PROGRESS_PATH=os.path.join(self.root, "script_progress.json")):
                    generate_script.run_single_speaker(book, "Ольга", "n", "Russian", 3000)
                utils.save_narration(self.root, "multi", "Ольга", unreviewed=True)
                headings = [("Глава 1", "NARRATOR"), ("Глава 2", "NARRATOR")]

                def labels():
                    return [(e["text"], e["speaker"]) for e in self.script() if e.get("structure") == HEADING]
                prompts = []
                code, output = self.review(lambda batch: ["Другие слова."] if batch == 2 else reply(prompts),
                                           prompts=prompts)
                self.assertEqual((code, labels()), (1, headings), output)
                self.assertEqual({e["speaker"] for e in self.script() if "ушёл" in e["text"]}, {unreviewed})
                code, output = self.review(lambda batch: reply(prompts), prompts=prompts)
                self.assertEqual((code, labels()), (0, headings), output)
                self.assertEqual([(e["speaker"], e["text"]) for e in self.script() if not e.get("structure")],
                                 [("ОЛЬГА", "– Где ключ?"), ("NARRATOR", "Стало темно."),
                                  ("ОЛЬГА", "– Я ушёл."), ("NARRATOR", "Дверь закрылась.")])

    def test_a_reviewed_conversion_reads_the_narration_with_the_narrators_voice(self):
        """ВЕРА tells the book; the review gives her narration to NARRATOR and a line to КЕЛ."""
        import app as app_module
        self.write("annotated_script.json", [dict(e, src=0, speaker="ВЕРА") for e in _entries(*self.LINES)])
        clip = os.path.join(self.root, "vera.wav")
        sf.write(clip, np.zeros(2400, dtype=np.float32), 24000)
        voice = {"type": "clone", "ref_audio": "vera.wav", "ref_text": "Один, два."}
        self.write("voice_config.json", {"ВЕРА": voice, "КЕЛ": {"type": "custom", "voice": "Ryan"}})
        book = os.path.join(self.root, "book.txt")
        with open(book, "w", encoding="utf-8") as f:
            f.write("\n\n".join([*self.LINES[:5], "– " + self.LINES[5]]))
        self.write("state.json", {"input_file_path": book, "narration": {"mode": "single", "narrator": "ВЕРА"}})
        prompts = []
        with mock.patch.multiple(app_module, DATA_DIR=self.root, CONFIG_PATH=os.path.join(self.root, "config.json"),
                                 VOICE_CONFIG_PATH=os.path.join(self.root, "voice_config.json")):
            asyncio.run(app_module.set_narration(app_module.NarrationRequest(mode="multi")))
        code, output = self.review(lambda batch: [
            {"speaker": "КЕЛ" if text == self.LINES[5] else "NARRATOR", "text": text, "instruct": "n"}
            for text in self.lines(batch)], prompts=prompts)
        self.assertEqual(code, 0, output)
        self.assertEqual([p.count("narration?; suggested speaker: NARRATOR") for p in prompts], [2, 2, 1])
        self.assertIn(f'- entry 2 (ВЕРА) "{self.LINES[5]}": the book marks this as speech: whose?', prompts[2])

        pm = project.ProjectManager(self.root)
        self.assertEqual([c["speaker"] for c in pm.load_chunks()], ["NARRATOR", "КЕЛ"])
        voices, config = pm._load_voice_config(), pm._load_config()
        self.assertEqual(voices["NARRATOR"], voice)
        self.assertEqual(routing.resolve("NARRATOR", voices, config), routing.resolve("ВЕРА", voices, config))

    def test_the_retry_of_a_converted_book_has_the_hints_of_its_first_review(self):
        """Ольга tells the book and speaks in it; the reply for the third batch is refused."""
        spoken = ["– Где ключ? – спросила Вера.", "– Он у меня.", "Они ждали.", "Стало темно.",
                  "– Под ковром, – сказал он.", "– Я ушёл."]
        book = os.path.join(self.root, "book.txt")
        with open(book, "w", encoding="utf-8") as f:
            f.write("\n\n".join(spoken))
        labels = ("ВЕРА", "ОЛЬГА", "NARRATOR", "NARRATOR", "КЕЛ", "КЕЛ")
        reviewed = [{"speaker": label, "text": text, "instruct": "n"} for label, text in zip(labels, spoken)]
        self.write("script_sources.json", {"chunks": ["\n\n".join(spoken)]})

        def hints(prompt):
            return [line for line in prompt.splitlines() if line.startswith("- entry ")]
        guide_entry = {"label": "ОЛЬГА", "also_called": ["Ольга Ветрова"], "gender": "female"}
        for typed, guide, label in (("Ольга", [], "Ольга"), ("ОЛЬГА ВЕТРОВА", [guide_entry], "ОЛЬГА")):
            with self.subTest(typed):
                self.write("annotated_script.json", [dict(e, src=0, speaker=typed) for e in _entries(*spoken)])
                self.write("character_guide.json", {"source_id": utils.source_id(book), "guide": guide})
                self.write("state.json", {"input_file_path": book, "other": 1})
                utils.save_narration(self.root, "multi", typed, unreviewed=True, relabelled="Лена")
                first, retry = [], []
                code, output = self.review(
                    lambda batch: ["Другие слова."] if batch == 3 else reviewed[2 * batch - 2:2 * batch], prompts=first)
                self.assertEqual(code, 1, output)
                self.assertEqual([e["speaker"] for e in self.script()][-2:], [label, label])
                # The Editor's lines, which the relabel was about, are gone.
                self.assertEqual(utils.read_narration(self.root),
                                 {"mode": "multi", "narrator": label, "unreviewed": True})

                code, output = self.review(lambda batch: reviewed[4:], prompts=retry)
                self.assertEqual(code, 0, output)
                self.assertEqual(hints(retry[0]), [line.replace(f"({typed})", f"({label})") for line in hints(first[2])])
                self.assertEqual(hints(retry[0]), [
                    f'- entry 1 ({label}) "– Под ковром, – сказал он.": the book marks part of this line as speech; '
                    'parts: whose?: "– Под ковром," | NARRATOR: "– сказал он."',
                    f'- entry 2 ({label}) "– Я ушёл.": the book marks this as speech: whose?'])
                with open(os.path.join(self.root, "state.json"), encoding="utf-8") as f:
                    self.assertEqual(json.load(f), {"input_file_path": book, "other": 1,
                                                    "narration": {"mode": "multi", "narrator": label}})
                # The review has given every line its speaker, so her label is one too.
                again = []
                self.review(lambda batch: self.script()[2 * batch - 2:2 * batch], prompts=again)
                self.assertFalse(any(f"({label})" in line and "whose?" in line for p in again for line in hints(p)))

    def test_fallback_mark_stays_on_the_narration_of_a_reviewed_entry(self):
        script = [dict(e, src=0, **({"fallback": True} if k in (0, 1, 3, 4) else {}))
                  for k, e in enumerate(_entries(*self.LINES))]
        first = [{"speaker": "ВАЛЬДОР", "text": "Строка номер один.", "instruct": "n"},
                 {"speaker": "N\u0410RRATOR", "text": "Строка номер", "instruct": "n"}, "два."]
        replies = {1: first, 2: ["Строка номер три. Строка номер четыре."], 3: ["Другие слова."]}
        for merge in (False, True):
            with self.subTest(merge_narrators=merge):
                self.write("annotated_script.json", script)
                code, output = self.review(replies.get, merge_narrators=merge)
                self.assertEqual(code, 1)   # batch 3 stays as it was
                # Merging the narrator's lines joins no marked line with another one.
                self.assertEqual([(e["text"], e.get("fallback")) for e in self.script()], [
                    ("Строка номер один.", None), ("Строка номер", True), ("два.", True),
                    ("Строка номер три. Строка номер четыре.", True), ("Строка номер пять.", True),
                    ("Строка номер шесть.", None)])

    def test_merge_stops_at_source_and_failure_boundaries(self):
        """Lines 1 and 2 are of one source chunk, 3 begins the next, 4 and 5 have no speakers yet; line 8 is left
        unreviewed and line 9 has another direction."""
        names = ("один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять", "десять", "одиннадцать")
        lines = [f"Строка номер {name}." for name in names]
        script = [dict(e, src=int(k > 1), **({"fallback": True} if k in (3, 4) else {}),
                       **({"instruct": "Quiet."} if k == 8 else {})) for k, e in enumerate(_entries(*lines))]
        script.insert(6, structure_entry(SCENE_BREAK))
        self.write("script_sources.json", {"chunks": [" ".join(lines[:2]), " ".join(lines[2:])]})
        pm = project.ProjectManager(self.root)
        for window in (0, 1):
            with self.subTest(window=window):
                self.write("annotated_script.json", script)
                code, output = self.review(
                    lambda batch: ["Другие слова."] if "восемь" in self.shown(prompts)[-1]["text"] else self.shown(prompts),
                    window=window, merge_narrators=True, prompts=(prompts := []), review_batch_size=1)
                self.assertEqual(code, 1, output)
                reviewed = self.script()
                self.assertEqual([(e.get("text"), e.get("src"), e.get("fallback")) for e in reviewed], [
                    (" ".join(lines[:2]), 0, None), (lines[2], 1, None), (lines[3], 1, True), (lines[4], 1, True),
                    (lines[5], 1, None), ("", None, None), (lines[6], 1, None), (lines[7], 1, None), (lines[8], 1, None),
                    (" ".join(lines[9:]), 1, None)])
                self.assertIn("merged 2 consecutive narrator entries", output)
                with open(os.path.join(self.root, "review_failed.json"), encoding="utf-8") as f:
                    self.assertEqual([reviewed[start:end] for start, end in json.load(f)["ranges"]], [[reviewed[7]]])
                # A retry of the script finds the lines without speakers, in the script and in the Editor's rows.
                for rows in ([], pm.load_chunks()):
                    [part], kept = failed_parts.find(reviewed, rows)
                    self.assertEqual((reviewed[slice(*part.entries)], kept), (reviewed[2:4], []))
                os.remove(os.path.join(self.root, "chunks.json"))

    def test_a_rejected_batch_is_reviewed_in_halves(self):
        """Every reply doubles the line «семь»: only the three lines around it stay unreviewed."""
        names = ("один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять", "десять", "сто", "тысяча")
        lines = [f"Строка номер {name}." for name in names]
        script = [dict(e, src=0) for e in _entries(*lines)]
        self.write("script_sources.json", {"chunks": [" ".join(lines)]})

        def reply(prompts, wrong):
            sent = [dict(e, speaker="КЕЛ") for e in self.shown(prompts)]
            asked.append(len(sent))
            return [e for e in sent for _ in range(1 + (wrong in e["text"]))]
        for window in (0, 2):
            with self.subTest(window=window):
                self.write("annotated_script.json", script)
                prompts, asked = [], []
                settings = {"window": window, "review_batch_size": 12}
                code, output = self.review(lambda batch: reply(prompts, "семь"), prompts=prompts, **settings)
                self.assertEqual((code, asked), (1, [12] * 3 + [6] * 4 + [3] * 4), output)
                self.assertEqual(self.script(), [dict(e, speaker="NARRATOR" if 6 <= k < 9 else "КЕЛ")
                                                 for k, e in enumerate(script)])
                self.assertEqual(self.stats(output), {
                    "replies": 11, "accepted_first_try": 0, "retries": 6, "rejected_text": 9, "rejected_format": 0,
                    "cut_off": 0, "restored_runs": 0, "failed_batches": 1, "corrections": 0})
                self.assertIn("PARTIAL REVIEW: 1 part(s) of 1 batch(es) could not be reviewed and were kept unchanged:\n"
                              "  batch 1: input entries 7-9\n", output)
                # Each part has the lines beside it as context, and without the window these are the reviewed ones.
                self.assertRegex(prompts[4].rpartition("SCRIPT ENTRIES TO REVIEW")[0],
                                 '"speaker": "%s", "text": "Строка номер шесть' % ("NARRATOR" if window else "КЕЛ"))
                self.assertIn("words read twice, in the source once: 'Строка номер семь' (КЕЛ: 'Строка номер семь.'; КЕЛ: "
                              "'Строка номер семь.')", output)
                # The next review asks for these three lines alone.
                asked.clear()
                code, output = self.review(lambda batch: reply(prompts, "-"), prompts=prompts, **settings)
                self.assertEqual((code, asked, {e["speaker"] for e in self.script()}), (0, [3], {"КЕЛ"}), output)

    def test_an_api_failure_in_a_half_leaves_the_batch_to_the_next_run(self):
        asked, prompts = [], []

        def reply(batch):
            sent = self.shown(prompts)
            asked.append(len(sent))
            if len(sent) == 6 and len(asked) < 5:
                return ["Другие слова."]
            if sent[0]["text"] == self.LINES[3] and len(asked) < 10:
                self.down()
            return sent
        code, output = self.review(reply, prompts=prompts, review_batch_size=6)
        self.assertEqual((code, asked), (1, [6, 6, 6, 3, 3, 3, 3]), output)
        asked[:] = [0] * 10
        code, output = self.review(reply, prompts=prompts, review_batch_size=6)
        self.assertEqual((code, asked[10:], self.stats(output)["failed_batches"]), (0, [6], 0), output)

    def test_the_summary_counts_words_splits_and_merges(self):
        """The first batch only moves words between lines; the second changes a word to the book's."""
        script = [dict(e, src=0) for e in _entries(*self.LINES)]
        script[0].update(speaker="КЕЛ", text="– Строка номер один, – сказал он. – Да.")
        script[3]["text"] = "Строка номерок четыре."
        self.write("annotated_script.json", script)
        self.write("script_sources.json", {"chunks": [" ".join([script[0]["text"], *self.LINES[1:]])]})
        code, output = self.review(lambda batch: [
            {"speaker": "КЕЛ", "text": "Строка номер один,", "instruct": "n"},
            {"speaker": "NARRATOR", "text": "– сказал он.", "instruct": "Calm."},
            {"speaker": "КЕЛ", "text": "– Да.", "instruct": "n"}, self.LINES[1]] if batch == 1 else
            [" ".join(self.LINES[2:4])] if batch == 2 else self.lines(3))
        self.assertEqual(code, 0, output)
        for line in ("  Batch 1: 0 word(s), 1 speaker(s) and 1 instruct(s) changed, 2 line(s) split, 0 merged",
                     "  Batch 2: 1 word(s), 0 speaker(s) and 0 instruct(s) changed, 0 line(s) split, 1 merged",
                     "  Batch 3: no words, speakers or instructs changed",
                     "  Words changed:   1", "  Speaker changed: 1", "  Instruct changed:1", "  Entries split:   2",
                     "  Entries merged:  1", "  Total changes:   6"):
            self.assertIn(line, output.splitlines())

    def test_labels_are_saved_without_outer_spaces(self):
        """Those of the replies and those the script had, also of a batch that keeps its lines."""
        self.write("annotated_script.json", [dict(e, src=0, speaker=" КЕЛ ") for e in _entries(*self.LINES)])
        code, _ = self.review(lambda batch: ["Другие слова."] if batch == 3 else [
            {"speaker": "АНДРИС ", "text": text, "instruct": "n"} for text in self.lines(batch)])
        self.assertEqual(code, 1)
        self.assertEqual([e["speaker"] for e in self.script()], ["АНДРИС"] * 4 + ["КЕЛ"] * 2)

    def test_labels_are_saved_without_markup(self):
        labels = {1: "**ВЕРА**", 2: "`ГРАФИНЯ ***`", 3: "#NARRATOR#"}
        code, _ = self.review(lambda batch: [{"speaker": labels[batch], "text": text, "instruct": "n"}
                                             for text in self.lines(batch)])
        self.assertEqual((code, [e["speaker"] for e in self.script()][::2]), (0, ["ВЕРА", "ГРАФИНЯ", "NARRATOR"]))
        # A label of nothing else is none.
        code, output = self.review(lambda batch: [{"speaker": "***", "text": text, "instruct": "n"}
                                                  for text in self.lines(batch)])
        self.assertEqual((code, self.stats(output)["rejected_format"]), (1, 9))

    def test_the_narrator_written_another_way_is_the_narrator(self):
        self.write("annotated_script.json", [dict(e, src=0, fallback=True) for e in _entries(*self.LINES)])
        speakers = iter(("Narrator", " NARRATOR ", "narrator", "N\u0430rrator", "NARRATOR", "РАССКАЗЧИК"))
        code, output = self.review(lambda batch: [{"speaker": next(speakers), "text": text, "instruct": "n"}
                                                  for text in self.lines(batch)])
        self.assertEqual(code, 0)
        self.assertIn("Text check: not done, the book file is missing.\n"
                      "Text check: 5 line(s) lost their speakers in a failed script chunk.\n", output)
        self.assertEqual([(e["speaker"], e.get("fallback")) for e in self.script()],
                         [("NARRATOR", True)] * 5 + [("РАССКАЗЧИК", None)])

    def test_the_llm_is_shown_the_passage_its_reply_is_checked_against(self):
        book = ["Он встал и вышел.", "Он закрыл дверь.", "Капитан долго смотрел на волны.", "Матросы курили.",
                "Ветер стих.", "Все ушли."]
        # "И" is a word of the script only; the book has one in the text of the batch before.
        script = [dict(e, src=0) for e in _entries(*book[:2], "И капитан долго смотрел на волны.", *book[3:])]
        self.write("annotated_script.json", script)
        self.write("script_sources.json", {"chunks": [" ".join(book)]})
        for window in (0, 1):
            seen = []
            with self.subTest(window=window), mock.patch.object(
                    review_script, "review_batch",
                    side_effect=lambda client, model, batch, *args, **kwargs: seen.append(kwargs) or batch):
                self.assertEqual(self.review(self.fail, window=window)[0], 0)
                self.assertEqual([k["book_passage"].text for k in seen],
                                 [" ".join(book[k:k + 2]).rstrip(".") for k in (0, 2, 4)])
                for kwargs in seen:
                    self.assertIn("these entries were made from):\n" + kwargs["book_passage"].text,
                                  kwargs["source_context"])

    def test_replies_are_checked_in_the_language_of_the_settings(self):
        lines = ["He was forty-two.", *self.LINES[1:]]
        self.write("annotated_script.json", [dict(e, src=0) for e in _entries(*lines)])
        self.write("script_sources.json", {"chunks": [" ".join(lines)]})
        code, output = self.review(lambda batch: ["He was 42.", lines[1]] if batch == 1 else self.lines(batch),
                                   language="English")
        self.assertEqual((code, self.stats(output)["accepted_first_try"]), (0, 3), output)
        self.assertEqual(self.script()[0]["text"], "He was 42.")

    def test_a_checkpoint_of_another_language_is_ignored(self):
        self.review(lambda batch: self.lines(batch) if batch == 1 else self.down())
        asked = []
        code, output = self.review(lambda batch: asked.append(batch) or self.lines(batch), language="English")
        self.assertIn("Ignoring review checkpoint", output)
        self.assertEqual((code, asked), (0, [1, 2, 3]))

    def test_review_prints_the_text_check(self):
        _, output = self.review(self.lines)
        self.assertIn("Text check: not done, the book file is missing.", output.splitlines()[:-1])
        book = os.path.join(self.root, "book.txt")
        text = " ".join(self.LINES).replace("пять", "пять с половиной")
        with open(book, "w", encoding="utf-8") as f:
            f.write(text)
        self.write("state.json", {"input_file_path": book})
        _, output = self.review(self.lines)
        self.assertIn("Text check: 1 discrepancies (1 missing)\n"
                      f"  missing at {text.index('с половиной')}: 'с половиной.' / ''\n", output)
        self.assertFalse(output.splitlines()[-1].startswith("  missing"))
        self.assertNotIn("lost their speakers", output)

    def test_review_without_sources_stops(self):
        script = self.script()
        message = ('Error: the script has no saved book passages (script_sources.json, or "src" on its entries): '
                   'generate the script again.')
        self.write("annotated_script.json", _entries(*self.LINES))
        code, output = self.review(self.fail)
        self.assertEqual(code, 1)
        self.assertIn(message, output.splitlines())
        self.write("annotated_script.json", script)
        os.remove(os.path.join(self.root, "script_sources.json"))
        code, output = self.review(self.fail)
        self.assertEqual(code, 1)
        self.assertIn(message, output.splitlines())
        self.assertEqual(self.script(), script)

    def test_both_review_modes_check_against_the_book(self):
        self.write("annotated_script.json",
                   [dict(e, src=0) for e in _entries(self.LINES[0].replace("один", "одна"), *self.LINES[1:])])
        script = self.script()
        for window in (0, 1):
            with self.subTest(window=window):
                self.write("annotated_script.json", script)
                code, output = self.review(
                    lambda batch: self.lines(batch) if batch < 3 else ["Строка номер пять.", "Строка номер семь."],
                    window=window)
                self.assertEqual(code, 1)
                self.assertEqual([e["text"] for e in self.script()], self.LINES)
                self.assertIn("adds a difference from the book: changed words: 'шесть' -> 'семь'", output)
                self.assertEqual(self.stats(output), {
                    "replies": 5, "accepted_first_try": 2, "retries": 2, "rejected_text": 3, "rejected_format": 0,
                    "cut_off": 0, "restored_runs": 0, "failed_batches": 1, "corrections": 1})

    def test_a_batch_whose_replies_stop_early_is_recorded_for_the_next_review(self):
        self.LINES = [line.replace("Строка", "Следующая длинная строка") for line in self.LINES]
        script = [dict(e, src=0) for e in _entries(*self.LINES)]
        self.write("annotated_script.json", script)
        self.write("script_sources.json", {"chunks": [" ".join(self.LINES)]})
        code, output = self.review(lambda batch: self.lines(batch)[:1] if batch == 2 else self.lines(batch))
        self.assertEqual(code, 1)
        self.assertEqual(self.script(), script)
        stats = self.stats(output)
        self.assertEqual((stats["failed_batches"], stats["rejected_text"], stats["restored_runs"]), (1, 3, 0))
        with open(os.path.join(self.root, "review_failed.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["ranges"], [[2, 4]])
        asked = []
        code, _ = self.review(lambda batch: asked.append(batch) or self.lines(2))
        self.assertEqual((code, asked), (0, [1]))

    def test_validation_stats_go_on_after_a_resume(self):
        self.write("annotated_script.json",
                   [dict(e, src=0) for e in _entries(self.LINES[0].replace("один", "одна"), *self.LINES[1:])])
        for parallel in (1, 2):
            with self.subTest(parallel=parallel):
                script, third_done = self.script(), threading.Event()

                def failing(batch):
                    if batch == 2:
                        if parallel == 2:
                            third_done.wait(5)
                        self.down()
                    if batch == 3:
                        third_done.set()
                    return self.lines(batch)
                code, output = self.review(failing, parallel=parallel)
                self.assertEqual(code, 1)
                first = self.stats(output)
                # In parallel, batch 3 was reviewed before batch 2 failed: its reply counts, but it is not
                # in the checkpoint and is reviewed again.
                self.assertEqual((first["replies"], first["accepted_first_try"], first["corrections"],
                                  first["retries"]), (parallel, 1, 1, 2))
                self.assertIn("Progress is saved", output)
                self.assertLess(output.index("Validation stats"), output.index("Error: LLM API unavailable"))
                code, output = self.review(self.lines, parallel=parallel)
                self.assertEqual(code, 0, output)
                self.assertEqual(self.stats(output), {**first, "replies": first["replies"] + 2, "accepted_first_try": 3})
                self.assertFalse(os.path.exists(self.progress_path))
                self.write("annotated_script.json", script)

    def test_failed_parts_are_retried_only_with_the_guide_of_the_review_before(self):
        book, script = os.path.join(self.root, "book.txt"), self.script()
        with open(book, "w", encoding="utf-8") as f:
            f.write(" ".join(self.LINES))
        self.write("state.json", {"input_file_path": book})
        for name, before, after in (("the same guide", (110000, "Old."), (110000, "Old.")),
                                    ("switched on", (0, "Old."), (110000, "Old.")),
                                    ("switched off", (110000, "Old."), (0, "Old.")),
                                    ("built again", (110000, "Old."), (110000, "New.")),
                                    ("built again while it is off", (0, "Old."), (0, "New."))):
            with self.subTest(name):
                self.write("annotated_script.json", script)
                asked = []

                def review(settings, reply):
                    size, about = settings
                    self.write("character_guide.json", {"source_id": utils.source_id(book), "guide": [
                        {"label": "АННА", "also_called": [], "gender": "female", "about": about}]})
                    return self.review(reply, character_guide_section_chars=size)[0]
                self.assertEqual(review(before, lambda b: self.lines(b) if b < 3 else ["Другие слова."]), 1)
                retried = name in ("the same guide", "built again while it is off")
                self.assertEqual(review(after, lambda b: asked.append(b) or self.lines(3 if retried else b)), 0)
                self.assertEqual(asked, [1] if retried else [1, 2, 3])

    def test_a_failure_names_the_batch_the_next_run_starts_with(self):
        third_failed = threading.Event()

        def reply(batch):
            if batch == 1:
                return self.lines(1)
            if batch == 2:
                third_failed.wait(5)
                time.sleep(0.2)     # batch 3 has failed by the time batch 2 does
            else:
                attempts.append(batch)
                if len(attempts) == 3:
                    third_failed.set()
            self.down()
        attempts = []
        code, output = self.review(reply, parallel=2)
        self.assertEqual(code, 1)
        self.assertIn("LLM API unavailable at batch 3/3", output)
        self.assertIn("Progress is saved; run the review again to resume from batch 2.", output)
        asked = []
        self.review(lambda batch: asked.append(batch) or self.lines(batch))
        self.assertEqual(asked, [2, 3])

    def test_a_batch_finished_while_another_fails_is_kept(self):
        second_failed = threading.Event()

        def reply(batch):
            if batch == 2:
                second_failed.set()
                self.down()
            second_failed.wait(5)
            time.sleep(0.2)     # batch 2 has failed by the time batch 1 is done
            return self.lines(batch)
        code, output = self.review(reply, parallel=2)
        self.assertEqual((code, self.stats(output)["accepted_first_try"]), (1, 1))
        asked = []
        code, output = self.review(lambda batch: asked.append(batch) or self.lines(batch))
        self.assertEqual((code, asked, self.stats(output)["replies"]), (0, [2, 3], 3))

    def test_an_api_failure_keeps_the_checkpoint_of_other_settings(self):
        self.review(lambda batch: self.lines(batch) if batch == 1 else self.down())
        saved = self.saved_progress()
        code, output = self.review(self.down, model="mistyped model")
        self.assertEqual(code, 1)
        self.assertIn("Validation stats", output)
        self.assertNotIn("Progress is saved", output)
        self.assertEqual(self.saved_progress(), saved)
        # The old settings resume; other settings replace the checkpoint once a batch of theirs is done.
        asked = []
        self.review(lambda batch: asked.append(batch) or self.down())
        self.assertEqual(set(asked), {2})
        self.review(lambda batch: self.lines(batch) if batch == 1 else self.down(), model="other")
        self.assertNotEqual(json.loads(self.saved_progress())["fingerprint"], json.loads(saved)["fingerprint"])

    def test_a_first_run_saves_its_counts_when_the_api_fails(self):
        replies = [["Другие слова."]]
        code, output = self.review(lambda batch: replies.pop() if replies else self.down())
        self.assertEqual(code, 1)
        self.assertIn("Progress is saved", output)
        self.assertEqual((self.stats(output)["replies"], self.stats(output)["rejected_text"]), (1, 1))
        code, output = self.review(self.lines)
        self.assertEqual((code, self.stats(output)["replies"]), (0, 4))

    def test_checkpoint_and_failed_ranges_of_the_old_check_are_ignored(self):
        self.review(lambda batch: self.lines(batch) if batch < 3 else ["Другие слова."])
        self.assertTrue(os.path.exists(os.path.join(self.root, "review_failed.json")))
        asked = []
        with mock.patch.object(review_script, "CHECK_VERSION", 1):
            self.review(lambda batch: asked.append(batch) or (self.lines(batch) if batch == 1 else self.down()))
        self.assertEqual(asked[0], 1)
        asked.clear()
        code, output = self.review(lambda batch: asked.append(batch) or self.lines(3))
        self.assertIn("Ignoring review checkpoint", output)
        self.assertEqual((code, asked), (0, [1]))   # the one range the first run could not review


class SpeakerLinesTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def _write(self, name, data):
        with open(os.path.join(self.root, name), "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))

    def test_editor_lines_win_over_the_generated_script(self):
        self._write("annotated_script.json", [{"speaker": "NARRATOR", "text": "Он сказал.", "src": 0},
                                              {"speaker": "NARRATOR", "text": "– Пора.", "src": 0}])
        self._write("chunks.json", [{"speaker": "NARRATOR", "text": "Он сказал.", "uid": "a", "id": 0,
                                     "status": "done", "audio_path": "voicelines/a.wav"},
                                    {"speaker": "ВАЛЬДОР", "text": "– Пора.", "uid": "b", "id": 1,
                                     "status": "pending", "audio_path": None}])
        self.assertEqual(utils.load_speaker_lines(self.root),
                         [{"speaker": "NARRATOR", "text": "Он сказал."}, {"speaker": "ВАЛЬДОР", "text": "– Пора."}])

    def test_generated_script_is_used_until_the_editor_has_lines(self):
        self._write("annotated_script.json", [{"type": "NARRATOR", "text": "Он сказал.", "structure": "heading"}])
        for chunks in (None, "[]"):
            with self.subTest(chunks=chunks):
                path = os.path.join(self.root, "chunks.json")
                if os.path.exists(path):
                    os.remove(path)
                if chunks is not None:
                    self._write("chunks.json", chunks)
                self.assertEqual(utils.load_speaker_lines(self.root), [{"speaker": "NARRATOR", "text": "Он сказал."}])

    def test_unreadable_editor_lines_are_an_error(self):
        self._write("annotated_script.json", [{"speaker": "NARRATOR", "text": "Он сказал."}])
        for chunks in ("{broken", "{}"):
            with self.subTest(chunks=chunks):
                self._write("chunks.json", chunks)
                with self.assertRaises(utils.ProjectFileError):
                    utils.load_speaker_lines(self.root)

    def test_no_script_gives_no_lines(self):
        self.assertEqual(utils.load_speaker_lines(self.root), [])


class AtomicCopyTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.target = os.path.join(self.dir, "voice_config.json")
        with open(self.target, "w", encoding="utf-8") as f:
            f.write('{"OLD": {}}')

    def test_copy_replaces_the_target(self):
        src = os.path.join(self.dir, "saved.json")
        with open(src, "w", encoding="utf-8") as f:
            f.write('{"NEW": {}}')
        utils.atomic_copy(src, self.target)
        with open(self.target, encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"NEW": {}}')
        self.assertEqual(sorted(os.listdir(self.dir)), ["saved.json", "voice_config.json"])

    def test_failed_copy_leaves_the_target_and_no_temp_file(self):
        with self.assertRaises(OSError):
            utils.atomic_copy(os.path.join(self.dir, "missing.json"), self.target)
        with open(self.target, encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"OLD": {}}')
        self.assertEqual(os.listdir(self.dir), ["voice_config.json"])


class ConfigStoreTests(unittest.TestCase):
    """config_store: the defaults, and reading and writing config.json."""

    # A config.json with an unknown setting, tts.language.
    OLD = {"llm": {"base_url": "http://llm/v1", "api_key": "k", "model_name": "m"},
           "tts": {"mode": "local", "language": "English", "clone_engine": "qwen", "drama3_model": "mine",
                   "pause_same_speaker_ms": 0},
           "prompts": {"system_prompt": "Mine."}, "generation": {"temperature": 0.3, "review_parallel": 2}}

    # An API key that is not in its place, llm.api_key.
    MISPLACED_KEYS = ({"LLM": {"api_key": "sk-SECRET"}, "tts": {"language": "English"}}, {"api_key": "sk-SECRET"},
                      {"llm_config": {"api_key": "sk-SECRET"}}, {"tts": {"api_key": "sk-SECRET"}},
                      {"language": {"api_key": "sk-SECRET"}}, {"llm": {"api_key": ["sk-SECRET"]}})

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "config.json")

    def _write(self, config):
        with open(self.path, "wb") as f:
            f.write(config if isinstance(config, bytes) else json.dumps(config).encode())

    def _bytes(self):
        with open(self.path, "rb") as f:
            return f.read()

    def _refused(self, call, *args):
        """The ConfigError that `call` must raise, without a change of the file."""
        before = self._bytes()
        with self.assertRaises(config_store.ConfigError) as caught:
            call(*args)
        self.assertEqual((self._bytes(), os.listdir(self.dir)), (before, ["config.json"]))
        return caught.exception

    def test_fresh_defaults_match_the_ui_and_dispatch(self):
        import app
        defaults = config_store.AppConfig()
        self.assertEqual((defaults.language, defaults.tts.mode), ("Russian", "local"))
        for content in (None, {}, {"generation": None, "prompts": None}, {"tts": {}}):
            with self.subTest(content=content):
                if content is not None:
                    self._write(content)
                self.assertEqual(config_store.load(self.path), defaults)
                config = config_store.effective(self.path)
                self.assertEqual(config, defaults.model_dump())
                engine = tts.TTSEngine(config)
                self.assertEqual((engine._language, routing.clone_route(engine.config).engine), ("Russian", "drama3"))
                with mock.patch.object(app, "CONFIG_PATH", self.path):
                    shown = asyncio.run(app.get_config())
                self.assertEqual({key: shown[key] for key in ("language", "llm", "tts", "generation")},
                                 {key: config[key] for key in ("language", "llm", "tts", "generation")})

    def test_capabilities_are_exactly_the_core_set(self):
        self.assertEqual(config_store.CAPABILITIES, {
            "languages": ["English", "Russian"], "clone_engines": ["drama3", "qwen"],
            "voice_types": ["custom", "clone"], "tts_modes": ["local"]})

    def test_a_value_outside_the_release_is_refused(self):
        self._write({"language": "English"})
        for partial, name in (*(({"language": language}, "language") for language in (
                                  "Auto", "Ukrainian", "French", "Chinese", "russian", "Klingon")),
                              *(({"tts": {"clone_engine": engine}}, "tts.clone_engine") for engine in (
                                  "espeech", "qwen_stress", "Drama3")),
                              ({"tts": {"mode": "external"}}, "tts.mode")):
            value = partial.get("language") or next(iter(partial["tts"].values()))
            with self.subTest(value):
                problems = [f"{name}: {value} is not available in this release"]
                error = self._refused(config_store.save, self.path, partial)
                self.assertIsInstance(error, config_store.InvalidSettings)
                self.assertEqual(error.problems, problems)
                invalid = os.path.join(self.dir, "invalid.json")
                utils.atomic_json_write(partial, invalid)
                with self.assertRaises(config_store.ConfigError) as caught:
                    config_store.load(invalid)
                os.remove(invalid)
                self.assertEqual(caught.exception.problems, problems)
                self.assertEqual(caught.exception.usable, config_store.AppConfig())
        long = self._refused(config_store.save, self.path, {"language": "x" * 5000}).problems[0]
        self.assertLess(len(long), 200)

    def test_partial_save_keeps_the_other_fields(self):
        first = config_store.save(self.path, {"language": "English", "tts": {"drama3_model": "mine", "batch_seed": 5},
                                              "generation": {"banned_tokens": ["a", "b"]}})
        self.assertEqual(config_store.load(self.path), first)
        saved = config_store.save(self.path, {"tts": {"check_clips": False, "batch_seed": None},
                                              "generation": {"banned_tokens": ["c"]}})
        self.assertEqual(config_store.load(self.path), saved)
        expected = first.model_dump()
        expected["tts"].update(check_clips=False, batch_seed=None)
        expected["generation"]["banned_tokens"] = ["c"]
        self.assertEqual(saved.model_dump(), expected)
        self.assertEqual(json.loads(self._bytes()), expected)

    def test_save_creates_the_folder_of_the_file(self):
        path = os.path.join(self.dir, "config", "config.json")
        config_store.save(path, {"language": "English"})
        self.assertEqual(config_store.load(path).language, "English")

    def test_null_section_is_rejected(self):
        for content in ({"tts": None}, {"llm": None}, {"tts": []}, {"generation": 5}, b"{broken", b"null"):
            with self.subTest(content=content):
                self._write(content)
                for error in (self._refused(config_store.load, self.path),
                              self._refused(config_store.save, self.path, {"language": "English"})):
                    self.assertIsNone(error.usable)
                    self.assertRegex(str(error), "^config.json is unreadable .*open a saved project, or fix the file.$")
                    self.assertEqual(error.problems, [str(error)])

    def test_invalid_config_file_is_reported_not_replaced(self):
        self._write({"tts": {"clone_engine": "new", "parallel_workers": 0, "url": None}, "language": 5})
        error = self._refused(config_store.load, self.path)
        self.assertIsInstance(error, utils.ProjectFileError)
        self.assertEqual(error.path, self.path)
        self.assertEqual(sorted(p.split(":")[0] for p in error.problems),
                         ["language", "tts.clone_engine", "tts.parallel_workers", "tts.url"])
        for problem in error.problems:
            self.assertIn(problem, str(error))
        self.assertIn("tts.parallel_workers: Input should be greater than or equal to 1 (value: 0)", error.problems)
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit) as stop:
            utils.read_or_exit(config_store.effective, self.path)
        self.assertEqual((stop.exception.code, out.getvalue()), (1, f"Error: {error}\n"))

    def test_unknown_settings_are_named(self):
        self._write({**self.OLD, "extra": 1, "llm": {"apikey": "k"}})
        error = self._refused(config_store.load, self.path)
        self.assertEqual(sorted(error.problems), ["extra: unknown setting", "llm.apikey: unknown setting",
                                                  "tts.language: unknown setting"])

    def test_an_error_has_no_api_key(self):
        for content in self.MISPLACED_KEYS + ({"tts": "sk-SECRET"},):
            for call in ("load", "save"):
                with self.subTest(content=content, call=call):
                    self._write(content if call == "load" else {})
                    error = self._refused(*((config_store.load, self.path) if call == "load"
                                            else (config_store.save, self.path, content)))
                    # As a log shows it, with the errors it came from.
                    self.assertNotIn("sk-SECRET", "".join(traceback.format_exception(error)))
                    self.assertNotIn("sk-SECRET", str(error.problems))

    def test_the_form_has_the_limits_of_the_settings(self):
        with open(os.path.join(paths.APP_DIR, "static", "index.html"), encoding="utf-8") as f:
            page = f.read()
        inputs = {tag["id"]: tag for tag in (dict(re.findall(r'([\w-]+)="([^"]*)"', text))
                                             for text in re.findall(r"<input ([^>]*)>", page)) if "id" in tag}
        fields = re.search(r"const CONFIG_FIELDS = \{\n(.*?)\n {8}\};", page, re.S)[1]
        compared = 0
        for section, names in re.findall(r"(\w+): \{(.*?)\}", fields, re.S):
            model = config_store.AppConfig if section == "app" else type(getattr(config_store.AppConfig(), section))
            for name, field_id in re.findall(r"(\w+): '([\w-]+)'", names):
                tag = inputs.get(field_id, {})
                if tag.get("type") != "number":
                    continue
                compared += 1
                with self.subTest(setting=f"{section}.{name}"):
                    limits = {k: getattr(m, k) for m in model.model_fields[name].metadata
                              for k in ("ge", "le") if hasattr(m, k)}
                    self.assertEqual({k: float(tag[k]) for k in ("min", "max") if k in tag},
                                     {k: limits[limit] for k, limit in (("min", "ge"), ("max", "le")) if limit in limits})
        self.assertEqual(compared, page.split('id="config-form"')[1].split("</form>")[0].count('type="number"'))

    def test_the_page_renders_only_what_the_release_offers(self):
        with open(os.path.join(paths.APP_DIR, "static", "index.html"), encoding="utf-8") as f:
            page = f.read()
        rendered = re.sub(r"<template\b.*?</template>", "", page, flags=re.S)
        tabs = re.findall(r'class="nav-link[^"]*" data-tab="([^"]+)"', rendered)
        self.assertEqual(tabs, ["setup", "script", "voices", "editor", "audio", "designer"])
        self.assertEqual(sorted(re.findall(r'<div id="([\w-]+)-tab" class="tab-content"', rendered)), sorted(tabs))
        # The options come from GET /api/capabilities; the page has the name of each.
        names = re.search(r"const OFFERED_NAMES = \{\n(.*?)\n {8}\};", page, re.S)[1]
        for field in ("tts-language", "tts-clone-engine", "tts-mode"):
            self.assertEqual(re.search(rf'id="{field}"[^>]*>(.*?)</select>', rendered, re.S)[1].strip(), "", field)
        for capability in ("clone_engines", "voice_types", "tts_modes"):
            for value in config_store.CAPABILITIES[capability]:
                self.assertRegex(names, rf"\b{value}: '")

    def test_the_stages_have_no_llm_settings_of_their_own(self):
        for call in (generate_script.process_chunk, review_script.review_batch, character_guide.build_character_guide):
            defaults = [name for name, p in inspect.signature(call).parameters.items()
                        if name in (*config_store.SAMPLING_SETTINGS, "section_chars") and p.default is not p.empty]
            self.assertEqual(defaults, [], call.__name__)

    def test_save_over_an_invalid_file_keeps_its_valid_fields(self):
        self._write({**self.OLD, "generation": {"temperature": "warm", "review_parallel": 2, "banned_tokens": ["a", 5]}})
        usable = self._refused(config_store.load, self.path).usable
        expected = config_store.AppConfig().model_dump()
        old = json.loads(json.dumps(self.OLD))
        del old["tts"]["language"]
        for section in ("llm", "tts", "prompts"):
            expected[section].update(old[section])
        expected["generation"]["review_parallel"] = 2
        self.assertEqual(usable.model_dump(), expected)
        saved = config_store.save(self.path, {"language": "English"})
        self.assertEqual(saved.model_dump(), {**expected, "language": "English"})
        self.assertEqual(config_store.load(self.path), saved)

    def test_invalid_settings_are_not_saved(self):
        for content in ({"tts": {"check_threads": 3}}, self.OLD):
            self._write(content)
            for partial, name in (({"tts": None}, "tts"), ({"generation": None}, "generation"),
                                  ({"tts": {"language": "Russian"}}, "tts.language"), ({"current_file": "x"}, "current_file"),
                                  ({"tts": {"mode": "remote"}}, "tts.mode"), ({"tts": {"drama3_url": ""}}, "tts.drama3_url"),
                                  ({"tts": {"voice_design_engine": "gpu"}}, "tts.voice_design_engine"),
                                  ({"tts": {"pause_same_speaker_ms": -1}}, "tts.pause_same_speaker_ms"),
                                  ({"generation": {"chunk_size": 499}}, "generation.chunk_size"),
                                  ({"generation": {"max_tokens": 255}}, "generation.max_tokens"),
                                  ({"generation": {"top_k": 201}}, "generation.top_k"),
                                  ({"generation": {"temperature": None}}, "generation.temperature"),
                                  ({"generation": {"top_p": float("nan")}}, "generation.top_p"), ({"tts": 5}, "tts")):
                with self.subTest(content=content, partial=partial):
                    error = self._refused(config_store.save, self.path, partial)
                    self.assertIsInstance(error, config_store.InvalidSettings)
                    self.assertEqual([p.split(":")[0] for p in error.problems], [name])
                    self.assertIn(error.problems[0], str(error))

    def test_save_is_atomic(self):
        self._write({"tts": {"check_threads": 3}})
        before = self._bytes()
        with mock.patch.object(utils.os, "replace", side_effect=OSError("disk full")), \
                self.assertRaisesRegex(OSError, "disk full"):
            config_store.save(self.path, {"language": "English"})
        self.assertEqual((self._bytes(), os.listdir(self.dir)), (before, ["config.json"]))


class SettingsFileTests(unittest.TestCase):
    """config.json and voice_config.json: a missing file means defaults, a damaged one is an error."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "config.json")

    def _write(self, content):
        with open(self.path, "wb") as f:
            f.write(content)

    def test_missing_file_is_empty(self):
        for read in (utils.read_json_object, utils.read_config):
            self.assertEqual(read(self.path), {})

    def test_damaged_file_is_an_error_that_does_not_advise_to_delete_it(self):
        for content, reason in ((b"{broken", "Expecting"), (b"", "Expecting"), (b"\xff\xfe", "codec"),
                                (b"[]", "not an object"), (b"null", "not an object")):
            for read in (utils.read_json_object, utils.read_config):
                with self.subTest(content=content, read=read.__name__):
                    self._write(content)
                    with self.assertRaises(utils.ProjectFileError) as caught:
                        read(self.path)
                    self.assertEqual(caught.exception.path, self.path)
                    self.assertIn(reason, str(caught.exception))
                    self.assertTrue(str(caught.exception).endswith("open a saved project, or fix the file."))
        self.assertIn("fix or delete the file", str(utils.ProjectFileError("chunks.json", "x")))

    def test_config_section_that_is_not_an_object_is_damage(self):
        for section in ("llm", "tts", "generation", "prompts"):
            for value in (b"[]", b"5", b'"x"') + ((b"null",) if section in ("llm", "tts") else ()):
                with self.subTest(section=section, value=value):
                    self._write(b'{"%s": %s}' % (section.encode(), value))
                    with self.assertRaisesRegex(utils.ProjectFileError, f'"{section}" is not an object'):
                        utils.read_config(self.path)

    def test_sections_saved_without_a_value_are_missing(self):
        self._write(b'{"tts": {"mode": "local"}, "generation": null, "prompts": null}')
        self.assertEqual(utils.read_config(self.path), {"tts": {"mode": "local"}})


class PersonaTests(unittest.TestCase):
    def test_guide_names_are_flagged_not_merged(self):
        guide = {"KENNETH": {"label": "KENNETH", "also_called": ["lieutenant"]},
                 "VEL": {"label": "VEL", "also_called": ["sergeant", "lieutenant"]}}
        found = persona_stages.same_person_candidates(["LIEUTENANT", "SERGEANT", "KENNETH", "NARRATOR"], guide)
        self.assertEqual(found, {"LIEUTENANT": ["KENNETH", "VEL"], "SERGEANT": ["VEL"]})

    def test_short_form_of_a_speaking_full_label_becomes_an_alias(self):
        guide = {"КОНСТАНТИН ВАЛЬДОР": {"label": "КОНСТАНТИН ВАЛЬДОР", "also_called": ["Вальдор", "кустодий"]},
                 "РА ЭНДИМИОН": {"label": "РА ЭНДИМИОН", "also_called": ["кустодий"]},
                 "ИЕРОНИМА": {"label": "ИЕРОНИМА", "also_called": ["архимандрит"]},
                 "KRRJ-1211": {"label": "KRRJ-1211", "also_called": ["KRRJ-1211 (F)"]},
                 "ИЛЬМАРИЙ НОВ": {"label": "ИЛЬМАРИЙ НОВ", "also_called": ["Нов"]}}
        script_speakers = {"КОНСТАНТИН ВАЛЬДОР": [], "ВАЛЬДОР": [], "КУСТОДИЙ": [], "ИЕРОНИМА": [],
                           "АРХИМАНДРИТ": [], "KRRJ-1211 (F)": [], "НОВ": []}
        aliases = persona_stages.guide_aliases(list(script_speakers), script_speakers, guide)
        # A role word, an ambiguous name and a non-speaking target stay separate.
        self.assertEqual(aliases, {"ВАЛЬДОР": "КОНСТАНТИН ВАЛЬДОР"})

    def test_only_labels_spelled_the_same_are_aliased_and_similar_names_are_reported(self):
        names = ["ДЖАЯ Д'АРК", "MR. HOLMES", "КОНСТАНТИН ВАЛЬДОР", "ДЖАЯ Д’АРК", "ДАРК", "MRS. HOLMES", "ВАЛЬДОР"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            aliases = persona_stages.same_spelling_aliases(names[3:], names)
        self.assertEqual(aliases, {"ДЖАЯ Д’АРК": "ДЖАЯ Д'АРК"})
        # ДАРК is a boy, not the baroness, so the user decides; MRS. HOLMES cannot be MR. HOLMES.
        self.assertEqual([line.split(" (")[0] for line in out.getvalue().splitlines() if "Check:" in line],
                         ["Check: ДАРК may be ДЖАЯ Д'АРК", "Check: ВАЛЬДОР may be КОНСТАНТИН ВАЛЬДОР"])

    def test_two_spellings_of_one_label_do_not_alias_each_other(self):
        with contextlib.redirect_stdout(io.StringIO()):
            aliases = persona_stages.same_spelling_aliases(["ДЖАЯ Д'АРК", "ДЖАЯ Д’АРК"],
                                                              ["ДЖАЯ Д'АРК", "ДЖАЯ Д’АРК"])
        self.assertEqual(aliases, {"ДЖАЯ Д'АРК": "ДЖАЯ Д’АРК"})

    def test_similar_names_are_reported_once_and_not_when_already_aliased(self):
        voice_config = {"ВАЛЬДОР": {"alias_of": "КОНСТАНТИН ВАЛЬДОР"}, "КОНСТАНТИН ВАЛЬДОР": {},
                        "ДЖАЯ Д'АРК": {}, "ДАРК": {}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            persona_stages.apply_same_spelling_aliases(
                ["КОНСТАНТИН ВАЛЬДОР", "ДЖАЯ Д'АРК", "ДАРК"], list(voice_config), voice_config)
        self.assertEqual(out.getvalue().count("Check:"), 1)
        self.assertIn("ДАРК", out.getvalue())

    def test_saving_keeps_voices_tab_edits_made_during_the_run(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "voice_config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"ANNA": {"type": "custom"}, "BOB": {"type": "custom"}}, f)
        saver = generate_personas.VoiceConfigSaver(path)
        voice_config = saver.load()
        voice_config["ANNA"] = {"type": "clone", "ref_audio": "a.wav"}
        # The user edits BOB and adds CAROL in the Voices tab while the run works on ANNA.
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"ANNA": {"type": "custom"}, "BOB": {"type": "design"}, "CAROL": {}}, f)
        saver.save(voice_config)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"ANNA": {"type": "clone", "ref_audio": "a.wav"},
                                            "BOB": {"type": "design"}, "CAROL": {}})
        # A later save writes only what changed since this one.
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"ANNA": {"type": "clone", "ref_audio": "a.wav", "alias_of": "BOB"}}, f)
        saver.save(voice_config)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["ANNA"]["alias_of"], "BOB")

    def _saver_with_changed_anna(self):
        """(path, saver, voice_config): ANNA and BOB on disk, ANNA changed by the run."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "voice_config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"ANNA": {"type": "custom"}, "BOB": {"type": "custom"}}, f)
        saver = generate_personas.VoiceConfigSaver(path)
        voice_config = saver.load()
        voice_config["ANNA"] = {"type": "clone"}
        return path, saver, voice_config

    def test_save_stops_when_the_file_cannot_be_read(self):
        path, saver, voice_config = self._saver_with_changed_anna()
        # Another process is half-way through copying a saved config over the file.
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"BOB": {"ty')
        with self.assertRaisesRegex(RuntimeError, "cannot be read"):
            saver.save(voice_config)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"BOB": {"ty')

    def test_a_file_that_holds_no_object_is_not_saved_over(self):
        path, saver, voice_config = self._saver_with_changed_anna()
        with open(path, "w", encoding="utf-8") as f:
            f.write("[]")
        with self.assertRaisesRegex(RuntimeError, "cannot be read"):
            saver.save(voice_config)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "[]")

    def test_save_waits_for_a_file_that_is_being_replaced(self):
        path, saver, voice_config = self._saver_with_changed_anna()
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"BOB": {"ty')

        def finish_copy():
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"ANNA": {"type": "custom"}, "BOB": {"type": "design"}}, f)
        timer = threading.Timer(0.1, finish_copy)
        timer.start()
        self.addCleanup(timer.cancel)
        saver.save(voice_config)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"ANNA": {"type": "clone"}, "BOB": {"type": "design"}})

    def test_first_save_creates_the_file(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "voice_config.json")
        saver = generate_personas.VoiceConfigSaver(path)
        voice_config = saver.load()
        voice_config["ANNA"] = {"type": "clone"}
        saver.save(voice_config)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"ANNA": {"type": "clone"}})

    def test_spelling_alias_cleared_in_the_voices_tab_stays_cleared(self):
        voice_config = {"ДЖАЯ Д'АРК": {}, "ДЖАЯ Д’АРК": {"type": "clone", "alias_source": "spelling"},
                        "ЛЭНД.": {}}
        with contextlib.redirect_stdout(io.StringIO()):
            remaining, aliased = persona_stages.apply_same_spelling_aliases(
                ["ДЖАЯ Д’АРК", "ЛЭНД"], list(voice_config) + ["ЛЭНД"], voice_config)
        self.assertEqual((remaining, aliased), (["ДЖАЯ Д’АРК"], {"ЛЭНД": "ЛЭНД."}))
        self.assertEqual(voice_config["ЛЭНД"], {"alias_of": "ЛЭНД.", "alias_source": "spelling"})

    def test_guide_alias_cleared_in_the_voices_tab_stays_cleared(self):
        guide = {"АРХАН ЛЭНД": {"label": "АРХАН ЛЭНД", "also_called": ["Лэнд"]},
                 "КЕРИЯ КАСРИН": {"label": "КЕРИЯ КАСРИН", "also_called": ["Керия"]},
                 "КОНСТАНТИН ВАЛЬДОР": {"label": "КОНСТАНТИН ВАЛЬДОР", "also_called": ["Вальдор"]}}
        speakers = ["АРХАН ЛЭНД", "ЛЭНД", "КЕРИЯ КАСРИН", "КЕРИЯ", "КОНСТАНТИН ВАЛЬДОР", "ВАЛЬДОР"]
        voice_config = {"КЕРИЯ": {"type": "clone", "alias_source": "guide"},
                        "ВАЛЬДОР": {"alias_of": "КЕРИЯ КАСРИН", "alias_source": "guide"}}
        with contextlib.redirect_stdout(io.StringIO()):
            remaining, aliased = persona_stages.apply_guide_aliases(
                list(speakers), {s: [] for s in speakers}, voice_config, guide)
        self.assertEqual(aliased, {"ЛЭНД": "АРХАН ЛЭНД"})
        self.assertEqual(voice_config["ЛЭНД"], {"alias_of": "АРХАН ЛЭНД", "alias_source": "guide"})
        # КЕРИЯ's alias was cleared: it gets a persona. ВАЛЬДОР's was changed: it is kept.
        self.assertEqual(remaining, ["АРХАН ЛЭНД", "КЕРИЯ КАСРИН", "КЕРИЯ", "КОНСТАНТИН ВАЛЬДОР"])
        self.assertEqual(voice_config["ВАЛЬДОР"]["alias_of"], "КЕРИЯ КАСРИН")

    def test_guide_names_of_characters_who_never_speak_are_not_reported(self):
        guide = {"ИЕРОНИМА": {"label": "ИЕРОНИМА", "also_called": ["архимандрит"]},
                 "ИЛЬМАРИЙ НОВ": {"label": "ИЛЬМАРИЙ НОВ", "also_called": ["Пёс войны"]}}
        script_speakers = {"ИЕРОНИМА": [], "АРХИМАНДРИТ": [], "ПЁС ВОЙНЫ": []}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            persona_stages.report_same_person_candidates(list(script_speakers), script_speakers, guide)
        self.assertIn("АРХИМАНДРИТ", out.getvalue())
        self.assertNotIn("ПЁС ВОЙНЫ", out.getvalue())

    @staticmethod
    def _discovery(speakers, batch_size):
        progress = persona_stages.new_progress("")
        persona_stages.start_discovery(progress, "", speakers, batch_size)
        return progress["discovery"]

    def _discover(self, reply, lines, selected=None, voices=None, batches=1, guide=None):
        """({speaker: (features, sample lines)} of the reference files that discovery writes when the LLM
        answers every batch with `reply`, what the run prints). `lines`: (speaker, text) of the script."""
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        client = FakeClient(lambda messages: (json.dumps(reply), "stop"))
        script = [{"speaker": speaker, "text": text} for speaker, text in lines] * batches
        samples = {speaker: [text] for speaker, text in lines}
        selected = selected or list(samples)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            generate_personas.discover_characters(
                script, samples, voices or {}, client, "m", root, self._discovery(selected, len(lines)), lambda: None,
                100, guide)
        found = {}
        for speaker in selected:
            ref = generate_personas._load_character_ref(os.path.join(root, "persona_refs"), speaker)
            if ref.get("observations"):
                found[speaker] = ref["features"], ref["sample_lines"]
        return found, out.getvalue()

    def test_discovery_keeps_people_with_one_surname_apart(self):
        for people in (("MR. HOLMES", "MRS. HOLMES"), ("ГОСПОДИН ПЕТРОВ", "ГОСПОЖА ПЕТРОВА")):
            lines = [(name, f"The line of {name}.") for name in people]
            facts = {name: ([f"fact of {name}"], [text]) for name, text in lines}
            reply = {name.title(): {"features": [f"fact of {name}"], "sample_lines": [0, 1]} for name in people}
            for order in (lines, lines[::-1]):
                with self.subTest(order=order):
                    self.assertEqual(self._discover(reply, order)[0], facts)
            # A run for one of them, or for a label that only shares the surname, takes nothing of the other.
            with self.subTest("one selected", people=people):
                self.assertEqual(self._discover(reply, lines, [people[1]])[0], {people[1]: facts[people[1]]})
                surname = people[0].split()[1]
                self.assertEqual(self._discover(reply, [*lines, (surname, "Mine.")], [surname])[0], {})

    def test_discovery_leaves_out_a_name_that_is_no_label(self):
        guide = {"SHERLOCK HOLMES": {"label": "SHERLOCK HOLMES", "also_called": ["Holmes"]}}
        for name, speakers, message in (
                ("Holmes", ["MR. HOLMES", "MRS. HOLMES"], "Check: Holmes may be MR. HOLMES or MRS. HOLMES ("),
                ("Holmes", ["MRS. HOLMES", "NARRATOR"], "Check: Holmes may be MRS. HOLMES ("),
                ("Anna", ["MOTHER OF ANNA"], "Check: Anna may be MOTHER OF ANNA ("),
                ("Sherlock Holmes", ["HOLMES"], "Sherlock Holmes is no speaker of the script"),
                ("Moriarty", ["HOLMES"], "Moriarty is no speaker of the script")):
            with self.subTest(name, speakers=speakers):
                found, log = self._discover({name: {"features": ["six years old"]}, name.upper(): {"features": ["tall"]}},
                                            [(speaker, "A line.") for speaker in speakers], batches=2, guide=guide)
                self.assertEqual(found, {})
                self.assertEqual((log.count(message), log.count("is left out")), (1, 1), log)

    def test_discovery_knows_the_other_spellings_of_a_label(self):
        lines = [("MR HOLMES", "One."), ("MR. HOLMES", "Two."), ("АРТЁМ", "Три.")]
        voices = {"MR HOLMES": {"alias_of": "MR. HOLMES", "alias_source": "spelling"}}
        found, log = self._discover({"Mr. Holmes": {"features": ["tall"]}, "Артем": {"features": ["рыбак"]}}, lines,
                                    ["MR. HOLMES", "АРТЁМ"], voices)
        self.assertEqual(found, {"MR. HOLMES": (["tall"], []), "АРТЁМ": (["рыбак"], [])})
        self.assertNotIn("left out", log)

    def test_discovery_of_a_name_form_belongs_to_its_speaker(self):
        lines = [("СЕРГЕЙ ОРЛОВ", "Раз."), ("ОРЛОВ", "Два."), ("ЮНГА", "Три.")]
        reply = {name: {"features": [name], "sample_lines": [0, 1, 2]} for name, _ in lines}
        guide = {"СЕРГЕЙ ОРЛОВ": {"label": "СЕРГЕЙ ОРЛОВ", "also_called": ["Орлов"]}}
        voices = {name: {"alias_of": "СЕРГЕЙ ОРЛОВ", "alias_source": "guide"} for name in ("ОРЛОВ", "ЮНГА")}
        # ЮНГА only borrows the voice. The alias holds also while the guide is switched off.
        for entries in (guide, {}):
            self.assertEqual(self._discover(reply, lines, ["СЕРГЕЙ ОРЛОВ"], voices, guide=entries)[0],
                             {"СЕРГЕЙ ОРЛОВ": (["СЕРГЕЙ ОРЛОВ", "ОРЛОВ"], ["Раз.", "Два."])})

    def test_the_teller_of_a_book_gets_a_persona(self):
        lines = [("Я", "Я пришёл один."), ("МАДАМ Я", "Кто там?"), ("I", "Me."), ("WILLIAM I", "The king.")]
        reply = {name: {"features": [name], "sample_lines": [0, 1, 2, 3]} for name, _ in lines}
        self.assertEqual(self._discover(reply, lines)[0], {name: ([name], [text]) for name, text in lines})
        self.assertEqual(self._discover({"I": {"features": ["x"]}}, lines[3:])[0], {})
        script = [{"speaker": "Я", "text": "Я пришёл один, и никто меня не встретил на пустой станции. " * 8}]
        candidates, from_narration = generate_personas.ref_candidates([script[0]["text"]], script, "Я")
        self.assertTrue(candidates and not from_narration)

    def test_the_guide_keeps_people_with_one_surname_apart(self):
        guide = {"MR. HOLMES": {"label": "MR. HOLMES", "also_called": ["Holmes"]},
                 "MRS. HOLMES": {"label": "MRS. HOLMES", "also_called": ["the landlady"]}}
        speakers = ["MRS. HOLMES", "HOLMES", "MR. HOLMES", "MISS HOLMES"]
        self.assertEqual(persona_stages.guide_aliases(speakers, speakers, guide), {"HOLMES": "MR. HOLMES"})
        guide["MRS. HOLMES"]["also_called"].append("Holmes")
        self.assertEqual(persona_stages.guide_aliases(speakers, speakers, guide), {})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            persona_stages.report_same_person_candidates(speakers, speakers, guide)
        self.assertIn("Check: HOLMES may be MR. HOLMES or MRS. HOLMES", out.getvalue())

    def test_the_llm_aliases_a_speaker_only_to_a_label(self):
        """--alias-check: a name of its reply that is only a part of labels gives no alias."""
        speakers = ["MRS. HOLMES", "THE DETECTIVE", "THE COOK"]
        answer = {"mrs. holmes": "MRS. HOLMES", "THE DETECTIVE": "Holmes", "THE COOK": "Mrs. Holmes"}
        prompts, out = [], io.StringIO()

        def reply(messages):
            prompts.append(messages[1]["content"])
            return json.dumps(answer), "stop"
        with contextlib.redirect_stdout(out):
            found = generate_personas.llm_aliases(speakers, {s: ["A line."] for s in speakers}, {}, {}, FakeClient(reply), "m")
        self.assertEqual(found, {"THE COOK": "MRS. HOLMES"})
        self.assertIn("Check: Holmes may be MRS. HOLMES (", out.getvalue())
        self.assertNotRegex(prompts[0], "(?i)darcy|bennet|lizzy")

    def test_discovery_quotes_are_copied_from_the_numbered_entries(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        reply = ('{"A": {"features": ["tall"], "evidence": [41, {"entry_index": 42}, "41", 7, "a made-up quote"],'
                 ' "sample_lines": [42, "Come in", "Words A never said."]}}')
        prompts = []

        def create(**kwargs):
            prompts.append(kwargs["messages"][-1]["content"])
            content = reply if len(prompts) == 2 else '{"NARRATOR": {"features": ["calm"]}}'
            return types.SimpleNamespace(choices=[types.SimpleNamespace(
                message=types.SimpleNamespace(content=content))])

        client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
        script = [{"speaker": "NARRATOR", "text": f"Line {i}."} for i in range(40)] + [
            {"speaker": "NARRATOR", "text": "Filler."},
            {"speaker": "A", "text": "Hello there."},
            {"speaker": "NARRATOR", "text": "He said quietly."},
            {"speaker": "A", "text": "Come in."}]
        with contextlib.redirect_stdout(io.StringIO()):
            generate_personas.discover_characters(script, {}, {}, client, "m", root, self._discovery(["A", "NARRATOR"], 40),
                                                  lambda: None, 100)
        self.assertIn("[41] A: Hello there.", prompts[1])
        ref = generate_personas._load_character_ref(os.path.join(root, "persona_refs"), "A")
        # Numbers outside the second batch (7) and quotes the batch does not have are dropped; a quote
        # the batch has stands for its entry. Entry 42 is evidence but no sample line: the narrator says it.
        self.assertEqual(ref["sample_lines"], ["Come in."])
        self.assertEqual(ref["observations"][0]["evidence"], [
            {"entry_index": 41, "quote": "Hello there."}, {"entry_index": 42, "quote": "He said quietly."}])
        self.assertEqual(ref["features"], ["tall"])

    def test_guide_facts_reach_the_compile_prompt(self):
        prompt = generate_personas._compile_character_prompt(
            {"name": "ANNA", "sample_lines": ["Hello there."]}, None, {"gender": "female", "about": "innkeeper"})
        self.assertIn("innkeeper", prompt)
        self.assertIn("voice_traits", prompt)
        prompt = generate_personas._compile_character_prompt(
            {"name": "ANNA"}, persona_prompts.load("Russian")[2], None, "1. A calm passage.")
        self.assertIn("ref_choice", prompt)
        self.assertIn("1. A calm passage.", prompt)

    def test_only_stable_traits_become_the_character_style(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        take = _write_tone(os.path.join(root, "take.wav"))
        voice_config = {}
        with mock.patch.object(generate_personas, "_design_reference", lambda *a, **k: (take, "Hello there.", None)), \
                contextlib.redirect_stdout(io.StringIO()):
            ok = generate_personas._save_generated_preview(
                root, None, voice_config, "ANNA", "Female, 30, warm. Usually anxious and fearful.",
                "Hello there.", {"route": routing.clone_route(_settings())}, voice_traits="Female, about 30, warm mid pitch.",
                save=_voices_saver(root, voice_config))
        self.assertTrue(ok)
        self.assertEqual(voice_config["ANNA"]["character_style"], "Female, about 30, warm mid pitch.")
        self.assertIn("fearful", voice_config["ANNA"]["description"])

    def _design(self, heard_texts, max_seconds=30.0, ref_text="Зъясьте, мама! Укъяю козю.", chars_per_second=None):
        """Run _design_reference with at most one fake take per item of heard_texts, what Whisper
        hears in the takes it gets, for a route whose reference limit is max_seconds. A take lasts
        1 s, or as long as its text at chars_per_second. Returns ((wav_path, ref_text, check),
        paths of the takes made); self.design_texts gets the text of each take."""
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        made = []
        self.design_texts = []
        test = self

        class Engine:
            def generate_voice_design(self, description, sample_text):
                test.design_texts.append(sample_text)
                path = os.path.join(root, f"take{len(made)}.wav")
                seconds = len(sample_text) / chars_per_second if chars_per_second else 1
                sf.write(path, np.full(int(24000 * seconds), 1000, dtype=np.int16), 24000)
                made.append(path)
                return path, 24000

        heard = iter(heard_texts)
        with mock.patch.object(ref_check, "transcribe", lambda path, language: next(heard)), \
                mock.patch.object(ref_check, "trim_silent_edges", lambda path: None), \
                contextlib.redirect_stdout(io.StringIO()):
            return generate_personas._design_reference(Engine(), "Girl, 6.", ref_text,
                                                       dataclasses.replace(routing.clone_route(_settings()),
                                                                           max_ref_seconds=max_seconds),
                                                       takes=len(heard_texts)), made

    SENTENCE = "Мы пойдём туда завтра утром, когда рассветёт."   # 45 characters, about 4 s

    def test_first_take_has_the_usual_reference_length(self):
        usual = " ".join([self.SENTENCE] * 7)   # 321 characters, about 27 s
        for max_seconds in (30.0, None):
            for sentences in (7, 12):
                with self.subTest(max_seconds=max_seconds, sentences=sentences):
                    text = " ".join([self.SENTENCE] * sentences)
                    (_, ref_text, _), _ = self._design([usual], max_seconds=max_seconds, ref_text=text)
                    self.assertEqual((self.design_texts, ref_text), ([usual], usual))

    def test_a_take_over_the_limit_is_redone_with_a_shorter_text(self):
        text, shorter = " ".join([self.SENTENCE] * 7), " ".join([self.SENTENCE] * 4)
        (wav_path, ref_text, check), made = self._design([shorter, ""], ref_text=text, chars_per_second=8)
        self.assertEqual((self.design_texts, ref_text, check), ([text, shorter], shorter, None))
        self.assertEqual((wav_path, os.path.exists(made[0])), (made[1], False))

    def test_a_take_below_the_match_bar_is_used_and_all_takes_are_kept(self):
        (wav_path, ref_text, check), made = self._design(["Ну мама.", "Здрасте, мама! Хочу козу."])
        self.assertEqual(wav_path, made[1])   # the better match
        self.assertEqual(ref_text, "Зъясьте, мама! Укъяю козю.")
        self.assertEqual([t["path"] for t in check["takes"]], [made[1], made[0]])
        self.assertEqual(check["takes"][0]["heard"], "Здрасте, мама! Хочу козу.")
        self.assertEqual(check["takes"][0]["text"], "Зъясьте, мама! Укъяю козю.")
        self.assertGreater(check["takes"][0]["match"], check["takes"][1]["match"])
        self.assertTrue(all(os.path.exists(p) for p in made))

    def test_a_take_that_matches_needs_no_check(self):
        (wav_path, ref_text, check), made = self._design(["Зъясьте, мама! Укъяю козю."])
        self.assertEqual((ref_text, check), ("Зъясьте, мама! Укъяю козю.", None))

    def test_takes_without_speech_fail(self):
        with self.assertRaisesRegex(RuntimeError, "no speech"):
            self._design(["", " "])

    def test_a_take_without_speech_is_not_offered(self):
        (wav_path, ref_text, check), made = self._design(["", "Здрасте, мама!"])
        self.assertEqual([t["path"] for t in check["takes"]], [made[1]])
        self.assertFalse(os.path.exists(made[0]))

    def _saved_low_match_voice(self):
        """A voice saved by _save_generated_preview from two takes that both missed the match bar.
        Returns (root, voice_config)."""
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        book = os.path.join(root, "book.txt")
        with open(book, "w", encoding="utf-8") as f:
            f.write("Здрасте, мама!")
        utils.atomic_json_write({"input_file_path": book}, os.path.join(root, "state.json"))
        takes = [_write_tone(os.path.join(root, f"t{level}.wav"), level) for level in (1000, 2000)]
        check = {"takes": [{"path": takes[0], "match": 0.78, "heard": "Здрасте, мама!", "text": "Зъясьте, мама!"},
                           {"path": takes[1], "match": 0.7, "heard": "Здесь мама!", "text": "Зъясьте, мама!"}]}
        voice_config = {}
        self.assertTrue(_design_persona(root, voice_config, "МЕЕХАЛА", takes[0], "Зъясьте, мама!", check))
        return root, voice_config

    def _fix(self, root, voice_config, speaker, take, use):
        generate_personas.resolve_ref_check(root, voice_config, speaker, take, use, _voices_saver(root, voice_config))

    def test_a_low_match_voice_keeps_its_takes_for_the_fix_window(self):
        root, voice_config = self._saved_low_match_voice()
        entry = voice_config["МЕЕХАЛА"]
        self.assertEqual(entry["ref_text"], "Зъясьте, мама!")
        self.assertEqual(entry["ref_check"]["ref_audio"], entry["ref_audio"])
        self.assertEqual([t["match"] for t in entry["ref_check"]["takes"]], [0.78, 0.7])
        for take in entry["ref_check"]["takes"]:
            self.assertTrue(take["audio"].startswith("designed_voices/takes/"))
            self.assertTrue(os.path.exists(os.path.join(root, take["audio"])))

    def test_a_matching_new_clip_clears_an_open_check(self):
        root, voice_config = self._saved_low_match_voice()
        old_takes = [os.path.join(root, t["audio"]) for t in voice_config["МЕЕХАЛА"]["ref_check"]["takes"]]
        _design_persona(root, voice_config, "МЕЕХАЛА", _write_tone(os.path.join(root, "good.wav"), 500), "Зъясьте!")
        self.assertNotIn("ref_check", voice_config["МЕЕХАЛА"])
        self.assertFalse(any(os.path.exists(p) for p in old_takes))

    def test_fix_uses_the_chosen_take_and_text(self):
        root, voice_config = self._saved_low_match_voice()
        entry = voice_config["МЕЕХАЛА"]
        take_files = [os.path.join(root, t["audio"]) for t in entry["ref_check"]["takes"]]
        second = sf.read(take_files[1], dtype="int16")[0]
        self._fix(root, voice_config, "МЕЕХАЛА", take=1, use="heard")
        self.assertEqual(entry["ref_text"], "Здесь мама!")
        self.assertNotIn("ref_check", entry)
        self.assertTrue(np.array_equal(sf.read(os.path.join(root, entry["ref_audio"]), dtype="int16")[0], second))
        self.assertFalse(any(os.path.exists(p) for p in take_files))
        with open(os.path.join(root, "designed_voices", "manifest.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)[0]["sample_text"], "Здесь мама!")

    def test_fix_with_the_script_text(self):
        root, voice_config = self._saved_low_match_voice()
        self._fix(root, voice_config, "МЕЕХАЛА", take=0, use="script")
        self.assertEqual(voice_config["МЕЕХАЛА"]["ref_text"], "Зъясьте, мама!")

    def test_fix_with_the_clip_in_use_leaves_the_clip_file_alone(self):
        # Its modification time is part of every rendered line's render signature.
        root, voice_config = self._saved_low_match_voice()
        entry = voice_config["МЕЕХАЛА"]
        ref = os.path.join(root, entry["ref_audio"])
        os.utime(ref, ns=(1_000_000_000, 1_000_000_000))
        self._fix(root, voice_config, "МЕЕХАЛА", take=0, use="script")
        self.assertEqual(os.stat(ref).st_mtime_ns, 1_000_000_000)
        self.assertNotIn("ref_check", entry)

    def test_a_fix_changes_only_the_voice_it_was_opened_for(self):
        for take, use, text in ((0, "heard", "Здрасте, мама!"), (1, "script", "Зъясьте, мама!")):
            with self.subTest(take=take):
                root, voice_config = self._saved_low_match_voice()
                shared = voice_config["МЕЕХАЛА"]
                voice_config["NARRATOR"] = json.loads(json.dumps(shared))
                voice_config["B"] = {"type": "clone", "ref_audio": shared["ref_audio"], "ref_text": "Напечатано."}
                voice_config["C"] = None
                others = {name: json.loads(json.dumps(voice_config[name])) for name in ("МЕЕХАЛА", "B", "C")}
                files = {rel: utils.file_sha256(os.path.join(root, rel)) for rel in voice_assets.voice_files(shared)}
                self._fix(root, voice_config, "NARRATOR", take=take, use=use)
                self.assertEqual(voice_config["NARRATOR"]["ref_text"], text)
                self.assertNotIn("ref_check", voice_config["NARRATOR"])
                self.assertEqual({name: voice_config[name] for name in others}, others)
                self.assertEqual({rel: utils.file_sha256(os.path.join(root, rel)) for rel in files}, files)
                # The clip that the others have keeps its library entry and its text.
                entries = voice_assets.read_library(root, voice_assets.DESIGNED)
                self.assertEqual([e["id"] for e in entries], [os.path.splitext(e["filename"])[0] for e in entries])
                clips = {f"designed_voices/{e['filename']}": (e["persona"], e["sample_text"]) for e in entries}
                self.assertEqual(clips, {shared["ref_audio"]: ("МЕЕХАЛА", "Зъясьте, мама!"), **(
                    {voice_config["NARRATOR"]["ref_audio"]: ("NARRATOR", text)} if take else {})})

    def test_a_fix_that_cannot_be_saved_changes_no_file(self):
        root, voice_config = self._saved_low_match_voice()
        before = project_files_of(root)

        def full():
            raise OSError(errno.ENOSPC, "No space")
        with self.assertRaises(OSError):
            generate_personas.resolve_ref_check(root, voice_config, "МЕЕХАЛА", 1, "heard", full)
        self.assertEqual(project_files_of(root), before)

    def test_a_new_persona_leaves_the_clip_that_another_voice_uses(self):
        root, voice_config = self._saved_low_match_voice()
        shared = voice_config["NARRATOR"] = json.loads(json.dumps(voice_config["МЕЕХАЛА"]))
        kept = voice_assets.voice_files(shared)

        def redesign(speaker):
            self.assertTrue(_design_persona(root, voice_config, speaker,
                                            _write_tone(os.path.join(root, "good.wav"), 500), "Новый текст."))
        redesign("МЕЕХАЛА")
        self.assertNotEqual(voice_config["МЕЕХАЛА"]["ref_audio"], shared["ref_audio"])
        self.assertEqual([path for path in kept if not os.path.isfile(os.path.join(root, path))], [])
        # The library still has the clip, so its card in the Voices tab can show it.
        self.assertIn(os.path.basename(shared["ref_audio"]),
                      [voice["filename"] for voice in voice_assets.read_library(root, voice_assets.DESIGNED)])
        voice_config["C"] = None
        redesign("NARRATOR")
        redesign("МЕЕХАЛА")
        self.assertEqual([path for path in kept if os.path.exists(os.path.join(root, path))], [])

    def test_fix_is_refused_without_an_open_check_or_after_the_clip_changed(self):
        root, voice_config = self._saved_low_match_voice()
        with self.assertRaisesRegex(ValueError, "take"):
            self._fix(root, voice_config, "МЕЕХАЛА", take=5, use="script")
        voice_config["МЕЕХАЛА"]["ref_audio"] = "clone_voices/other.wav"
        with self.assertRaisesRegex(ValueError, "another clip"):
            self._fix(root, voice_config, "МЕЕХАЛА", take=0, use="script")
        with self.assertRaisesRegex(ValueError, "no text check"):
            self._fix(root, {"A": {"type": "clone"}}, "A", take=0, use="script")


    def test_pick_ref_text_prefers_one_long_line(self):
        long_line = "з" * generate_personas.REF_TEXT_MIN_CHARS
        self.assertEqual(generate_personas.pick_ref_text(["Да.", "ж" * 50, long_line]), long_line)

    def test_pick_ref_text_skips_lines_far_under_30_seconds(self):
        # About 12 characters per second: 150 is ~12 s, 300 is ~25 s.
        self.assertEqual(generate_personas.pick_ref_text(["ж" * 150, "з" * 300]), "з" * 300)

    def test_pick_ref_text_joins_neighbouring_lines(self):
        half = generate_personas.REF_TEXT_MIN_CHARS // 2 + 1
        lines = ["а" * half, "б" * half, "в" * half]
        self.assertEqual(generate_personas.pick_ref_text(lines), lines[0] + " " + lines[1])

    def test_pick_ref_text_uses_all_a_quiet_speaker_has(self):
        lines = ["А если снова начнется?", "Мы пойдем туда завтра утром.", "Нет."]
        self.assertEqual(generate_personas.pick_ref_text(lines), " ".join(lines))

    def test_pick_ref_text_of_only_overlong_lines_is_the_first(self):
        too_long = generate_personas.REF_TEXT_MAX_CHARS
        self.assertEqual(generate_personas.pick_ref_text(["д" * (too_long + 80), "е" * (too_long + 30)]),
                         "д" * (too_long + 80))
        self.assertEqual(generate_personas.pick_ref_text([]), "")

    def test_persona_context_starts_with_the_narration_right_after_each_line(self):
        script = [{"speaker": "NARRATOR", "text": f"Before {i}."} for i in range(4)] + [
            {"speaker": "ОФИЦЕР", "text": "«Местонахождение: мир-корабль!»"},
            {"speaker": "NARRATOR", "text": "произнесла в тревоге одна из младших офицеров."},
            {"speaker": "NARRATOR", "text": "У неё не было доступа к карте."}]
        context = generate_personas._collect_narrator_context(script, "ОФИЦЕР", 4)
        self.assertEqual(context[:2], ["произнесла в тревоге одна из младших офицеров.", "Before 3."])
        self.assertEqual(len(context), 4)

    def test_reference_passages_come_from_the_book_and_the_llm_chooses_by_number(self):
        third = generate_personas.REF_TEXT_MIN_CHARS // 3 + 1
        lines = [f"{n} " + "ж" * (third - 2) for n in "абвгде"]
        candidates, from_narration = generate_personas.ref_candidates(lines, [], "A")
        # Neighbouring lines joined into passages that share no line.
        self.assertFalse(from_narration)
        self.assertEqual(len(candidates), 2)
        self.assertTrue(candidates[0].startswith("а ") and candidates[1].startswith("г "))
        self.assertTrue(all(generate_personas.REF_TEXT_MIN_CHARS <= len(c) <= generate_personas.REF_TEXT_MAX_CHARS
                            for c in candidates))
        self.assertIn("2. г ", generate_personas.format_ref_candidates(candidates, from_narration))
        self.assertEqual(generate_personas.chosen_ref_text({"ref_choice": "2"}, candidates, lines), candidates[1])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(generate_personas.chosen_ref_text({"ref_choice": 7}, candidates, lines), candidates[0])
            self.assertEqual(generate_personas.chosen_ref_text(None, candidates, lines), candidates[0])
        # A prompt that still asks for the text itself: a copied text is kept.
        self.assertEqual(generate_personas.chosen_ref_text({"ref_text": candidates[1]}, candidates, lines),
                         candidates[1])

    def test_reference_passages_with_codes_or_digits_are_offered_last(self):
        fill = "ж" * (generate_personas.REF_TEXT_MIN_CHARS - 5)
        lines = [f"Код KRRJ-1211 {fill}", f"Первый {fill}", f"Глава 23 {fill}", f"Второй {fill}"]
        candidates, _ = generate_personas.ref_candidates(lines, [], "A")
        self.assertEqual([c.split()[0] for c in candidates], ["Первый", "Второй", "Код", "Глава"])
        # Latin letters alone are a Latin book's text, not a code.
        self.assertFalse(generate_personas._hard_to_hear("The name of the maker, no doubt."))
        self.assertFalse(generate_personas._hard_to_hear("A naïve question, no doubt."))
        self.assertTrue(generate_personas._hard_to_hear("Пакс империалис, pax imperialis."))
        # Only as many as the limit, the easy ones kept.
        candidates, _ = generate_personas.ref_candidates(lines, [], "A", limit=3)
        self.assertEqual([c.split()[0] for c in candidates], ["Первый", "Второй", "Код"])

    def test_a_speaker_of_few_words_gets_narration_passages_from_their_scenes(self):
        narration = ["Юный голос, услышав который она закрыла глаза. " * 3, "Тени танцевали во мгле. " * 6]
        script = ([{"speaker": "NARRATOR", "text": "Она не могла разжать их."},
                   {"speaker": "ПРИЗРАК", "text": "– Джая,"}]
                  + [{"speaker": "NARRATOR", "text": t} for t in narration]
                  + [{"speaker": "ДЖАЯ", "text": "Нет."}, {"speaker": "NARRATOR", "text": "Конец сцены. " * 30}])
        candidates, from_narration = generate_personas.ref_candidates(["– Джая,"], script, "ПРИЗРАК")
        self.assertTrue(from_narration)
        # The nearest narration first: the run right after the line, then the one after the next speaker.
        self.assertEqual(candidates, [" ".join(" ".join(t.split()) for t in narration),
                                      generate_personas.shorten_ref_text("Конец сцены. " * 30, 340)])
        self.assertIn("narration passages", generate_personas.format_ref_candidates(candidates, True))
        self.assertEqual(generate_personas.ref_candidates(["Да."], [{"speaker": "A", "text": "Да."}], "A"), ([], True))
        self.assertIn("answer 0", generate_personas.format_ref_candidates([], True))

    def test_ref_text_may_span_two_lines(self):
        half = generate_personas.REF_TEXT_MIN_CHARS // 2
        a, b = "а" * half + ".", "б" * half + "."
        self.assertEqual(generate_personas._checked_ref_text(a + " " + b, [a, b, "Нет."]), a + " " + b)


class TaskLogTests(unittest.TestCase):
    def run_process(self, command, after=None, cancelled=False):
        """The job that ran the command."""
        import app as app_module
        registry = jobs.JobRegistry()
        job = registry.reserve("persona")

        def work(job):
            if cancelled:
                registry.cancel(job.id)
                job.logs.clear()
            app_module.run_process(command, job, after)
        registry.run(job, work)
        self.assertIsNone(registry.active())
        return job

    def test_task_output_is_saved_to_a_log_file(self):
        import sys
        import app as app_module
        logs_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, logs_dir)
        with mock.patch.object(app_module, "TASK_LOGS_DIR", logs_dir):
            job = self.run_process([sys.executable, "-c", "print('Глава 1'); print(); print('rejected (attempt 1)')"])
        [name] = os.listdir(logs_dir)
        self.assertTrue(name.startswith("persona_") and name.endswith(".log"))
        with open(os.path.join(logs_dir, name), encoding="utf-8") as f:
            lines = [line.split(" ", 1)[1] for line in f.read().splitlines()]
        self.assertTrue(lines[0].startswith("$ "))
        self.assertEqual(lines[1:], ["Глава 1", "rejected (attempt 1)", "Task persona completed successfully."])
        self.assertEqual((job.logs, job.state, job.error), (lines[1:], "succeeded", None))

    def test_log_that_cannot_be_written_ends_the_task(self):
        import sys
        import app as app_module
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        not_a_folder, alive = os.path.join(root, "file"), os.path.join(root, "alive")
        open(not_a_folder, "w").close()
        real_line, full = app_module._log_line, OSError(28, "No space left on device")

        def line(entry):
            if entry == "first":
                raise full
            return real_line(entry)

        # The child would write `alive` after its first line, whose log entry fails.
        child = [sys.executable, "-u", "-c",
                 f"import time; print('first'); time.sleep(1); open({alive!r}, 'w')"]
        for name, reason, broken in (
                ("folder", "file", mock.patch.object(app_module, "TASK_LOGS_DIR", not_a_folder)),
                ("file", "No space left", mock.patch.object(app_module, "open", side_effect=full, create=True)),
                ("line", "No space left", mock.patch.object(app_module, "_log_line", line))):
            with self.subTest(name), mock.patch.object(app_module, "TASK_LOGS_DIR", os.path.join(root, "logs")), broken:
                logging.disable(logging.ERROR)
                self.addCleanup(logging.disable, logging.NOTSET)
                job = self.run_process(child, lambda log: log("the step after it"))
                self.assertTrue(job.logs[-1].startswith("Error: "), job.logs)
                self.assertIn("the step after it", job.logs)
                self.assertIn(reason, job.logs[-1])
                self.assertEqual(job.state, "failed")
                self.assertIn(reason, job.error)
        time.sleep(1.5)
        self.assertFalse(os.path.exists(alive), "the child went on after its task had ended")

    def test_the_step_after_the_process_runs_however_it_ended(self):
        import app as app_module
        logs_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, logs_dir)
        logging.disable(logging.ERROR)
        self.addCleanup(logging.disable, logging.NOTSET)

        def fail(log):
            log("the step after it")
            raise RuntimeError("the step failed")
        after = {"done": lambda log: log("the step after it"), "failed": fail}
        for name, ended, last, state, error in (
                ("completed", {"return_value": 0}, "Task persona completed successfully.", "succeeded", None),
                ("failed", {"return_value": 3}, "Task persona failed with return code 3.", "failed",
                 "The process ended with return code 3."),
                ("cancelled", {"return_value": 1}, "Task persona cancelled.", "cancelled", None),
                ("raised", {"side_effect": ValueError("no output")}, "Error: no output", "failed", "no output")):
            for step in after:
                with self.subTest(name, step=step), mock.patch.object(app_module, "TASK_LOGS_DIR", logs_dir), \
                        mock.patch.object(app_module, "_stream_subprocess_to_logs", **ended):
                    job = self.run_process(["x"], after[step], cancelled=name == "cancelled")
                    expected = [last] if step == "done" else \
                        ["Error: the step failed", *([last] if name == "raised" else [])]
                    self.assertEqual(job.logs, ["the step after it", *expected])
                    self.assertEqual((job.state, job.error), (state, error) if step == "done" else (
                        "failed", error if name == "raised" else "the step failed"))


class JobTests(unittest.TestCase):
    def setUp(self):
        self.jobs = jobs.JobRegistry()

    def test_what_runs_excludes_what_it_would_be_mixed_with(self):
        for a, b in ((a, b) for a in jobs.KINDS for b in jobs.KINDS):
            with self.subTest(a, beside=b):
                self.assertEqual(jobs.conflicts(a, b), jobs.conflicts(b, a))
                registry = jobs.JobRegistry()
                running = registry.reserve(b)
                if jobs.conflicts(a, b):
                    with self.assertRaises(jobs.JobConflict) as caught:
                        registry.reserve(a)
                    self.assertIs(caught.exception.job, running)
                    registry.finish(running, "failed")
                registry.reserve(a)
        self.assertFalse(jobs.conflicts("line", "render"))
        self.assertTrue(all(jobs.conflicts("script", kind) for kind in jobs.KINDS))

    def test_late_finish_cannot_reset_the_successor(self):
        first = self.jobs.reserve("render")
        self.jobs.start(first)
        self.jobs.finish(first, "failed", "stopped")
        second = self.jobs.reserve("render")
        self.jobs.start(second)
        self.jobs.finish(first, "succeeded")
        self.assertEqual((first.state, first.error, second.state), ("failed", "stopped", "running"))
        self.assertIs(self.jobs.active(), second)
        self.assertIs(self.jobs.latest("audio"), second)

    def test_immediate_cancel(self):
        job, work = self.jobs.reserve("render"), mock.Mock()
        self.assertTrue(self.jobs.cancel(job.id))
        self.jobs.run(job, work)
        work.assert_not_called()
        self.assertEqual((job.state, self.jobs.active()), ("cancelled", None))
        self.assertFalse(self.jobs.cancel(job.id))
        self.assertFalse(self.jobs.cancel("nothing"))

    def test_the_state_is_how_the_work_ended(self):
        logging.disable(logging.ERROR)
        self.addCleanup(logging.disable, logging.NOTSET)
        for outcome, expected in (({"return_value": {"n": 1}}, ("succeeded", None, {"n": 1})),
                                  ({"return_value": None}, ("succeeded", None, {})),
                                  ({"side_effect": jobs.JobCancelled}, ("cancelled", None, {})),
                                  ({"side_effect": jobs.JobFailed("no")}, ("failed", "no", {})),
                                  ({"side_effect": MemoryError()}, ("failed", "MemoryError", {}))):
            with self.subTest(expected):
                job = self.jobs.reserve("merge")
                self.jobs.run(job, mock.Mock(**outcome))
                self.assertEqual((job.state, job.error, job.outputs), expected)
        with self.assertRaises(KeyboardInterrupt):
            self.jobs.run(job := self.jobs.reserve("merge"), mock.Mock(side_effect=KeyboardInterrupt))
        self.assertEqual(job.state, "failed")

    def test_old_jobs_are_forgotten_but_the_latest_of_each_task(self):
        merge, running = self.jobs.reserve("merge"), self.jobs.reserve("clip_check")
        self.jobs.finish(merge, "succeeded")
        lines = [self.jobs.reserve("line", str(n)) for n in range(3)]
        for job in lines:
            self.jobs.finish(job, "succeeded")
        with mock.patch.object(jobs, "FINISHED_KEPT", 1):
            last = self.jobs.reserve("line", "last")
        self.assertEqual([self.jobs.get(job.id) for job in (merge, running, *lines, last)],
                         [merge, running, None, None, lines[2], last])


class EpubTextTests(unittest.TestCase):
    def test_document_title_is_not_book_text(self):
        import app as app_module
        extractor = app_module._HTMLTextExtractor()
        extractor.feed("<html><head><title>Unknown</title></head><body><p>Глава.</p><p>Текст.</p></body></html>")
        self.assertEqual(extractor.get_text().split(), ["Глава.", "Текст."])

    def test_an_inline_tag_does_not_break_the_first_line(self):
        import app as app_module
        for start in ("", "<br/>", "<br/>\n", "<p></p>", "<p> </p>"):
            with self.subTest(start):
                extractor = app_module._HTMLTextExtractor()
                extractor.feed(f"<html><body>{start}<h1>Гла<b>ва</b> <i>1</i></h1><p>Ве<i>тер</i>.</p></body></html>")
                self.assertEqual(extractor.get_text().strip(), "Глава 1\nВетер.")


    def text(self, body):
        import app as app_module
        extractor = app_module._HTMLTextExtractor()
        extractor.feed(body)
        extractor.close()
        return extractor.get_text().strip()

    def test_all_text_of_a_document_is_read(self):
        for name, body, text in (
                ("CDATA", "<p>One.</p><p><![CDATA[Tom & Jerry <ran>.]]></p><p>Two.</p>", "One.\nTom & Jerry <ran>.\nTwo."),
                ("CDATA in a style", "<style><![CDATA[ p { } ]]></style><h:style><![CDATA[ p { } ]]></h:style><p>One.</p>", "One."),
                ("an unfinished entity at the end", "<p>One.</p>Two &amp", "One.\nTwo &"),
                ("a comment", "<p>One.<!-- <p>no</p> --> Two.</p>", "One. Two."),
                ("Word's conditions", "<p>One.<![if !supportLists]> Two.<![endif]></p>", "One. Two."),
                ("empty skipped tags", "<title/><script src='a.js'/><p>One.</p>", "One.")):
            with self.subTest(name):
                self.assertEqual(self.text(body), text)

    def test_blocks_are_on_lines_of_their_own(self):
        for body, text in (
                ("<h1>Chapter 1</h1>It rained.", "Chapter 1\nIt rained."),
                ("<h1>Chapter 1</h1> <i>It</i> rained.", "Chapter 1 \nIt rained."),
                ("<div>One<p>Two</p>Three</div>Four", "One\nTwo\nThree\nFour"),
                ("<dl><dt>Term</dt><dd>Meaning</dd></dl>", "Term\nMeaning"),
                ("<table><caption>Ages</caption><tr><td>Vera</td></tr></table>Later", "Ages\nVera\nLater"),
                *((f"One<{tag}>Two</{tag}>Three", "One\nTwo\nThree") for tag in (
                    "address", "aside", "center", "details", "figcaption", "figure", "footer", "form", "header",
                    "hgroup", "main", "menu", "nav", "ol", "pre", "summary", "ul")),
                # A break that is there gets no second one.
                ("<dl>\n<dt>Term</dt>\n<dd>Meaning</dd>\n</dl>", "Term\nMeaning"),
                ("<header>One</header>\n  <main>Two</main>\r\n<footer>Three</footer>", "One\n  Two\r\nThree"),
                ("One\n<pre>Two\nThree</pre>\nFour", "One\nTwo\nThree\nFour"),
                ("<p>One</p>\n<p>Two</p><p>Three</p>", "One\n\nTwo\nThree"),
                ("One<br/>Two<br/>\nThree<hr/>Four", "One\nTwo\nThree\nFour"),
                ("<ul>\n<li>One</li>\n<li>Two</li>\n</ul>", "One\n\nTwo"),
                # Inline tags never separate.
                ("O<span>n</span>e<sup>2</sup> t<a href='x'>w</a>o<img src='x'/>s", "One2 twos"),
                # A namespace prefix.
                ("<h:head><h:title>No</h:title></h:head><h:p>O<h:b>n</h:b>e</h:p><h:p>Two</h:p>", "One\nTwo")):
            with self.subTest(body):
                self.assertEqual(self.text(body), text)

    def test_the_cells_of_a_table_row_are_on_one_line(self):
        rows = (("Имя", "Лет"), ("Вера", "31"), ("Кел", "8"))
        compact = "<table>" + "".join(f"<tr><th>{a}</th><td>{b}</td></tr>" for a, b in rows) + "</table>"
        spaced = compact.replace("><", ">\n  <")
        for name, body in (("compact", compact), ("spaced", spaced), ("prefixed", re.sub(r"<(/?)", r"<\1h:", compact))):
            with self.subTest(name):
                text = self.text("<p>Список.</p>" + body)
                self.assertEqual([" ".join(line.split()) for line in text.splitlines() if line.strip()],
                                 ["Список.", "Имя Лет", "Вера 31", "Кел 8"])
                # A number in a line of its own would be the heading of a chapter.
                self.assertEqual([kind for kind, _ in book_structure.split_book(text, "Russian")], ["text"])
        self.assertEqual(self.text("<tr><td>O<b>n</b>e</td><td></td><td><p>Two</p></td><td>Three</td></tr>"), "One\nTwo\nThree")


class EpubImportTests(unittest.TestCase):
    def chapters(self, content):
        """app.epub_chapters of the EPUB `content`, and what the app logged."""
        import app as app_module
        path = os.path.join(tempfile.mkdtemp(), "book.epub")
        self.addCleanup(shutil.rmtree, os.path.dirname(path))
        with open(path, "wb") as f:
            f.write(content)
        with self.assertLogs(app_module.logger, "INFO") as logs:
            app_module.logger.info("start")
            chapters = app_module.epub_chapters(path)
        return chapters, [record.getMessage() for record in logs.records[1:]]

    def refused(self, content):
        import app as app_module
        with self.assertRaises(app_module.EpubError) as caught:
            self.chapters(content)
        return str(caught.exception)

    def test_the_package_names_the_files(self):
        for name, opf, hrefs, paths in (
                ("beside the package", "content.opf", ("ch1.xhtml", "ch2.xhtml"), ("ch1.xhtml", "ch2.xhtml")),
                ("a nested folder", "OEBPS/content.opf", ("Text/ch1.xhtml", "./Text/ch2.xhtml"),
                 ("OEBPS/Text/ch1.xhtml", "OEBPS/Text/ch2.xhtml")),
                ("a folder beside the package's", "OPS/package/content.opf", ("../Text/ch1.xhtml", "../../ch2.xhtml"),
                 ("OPS/Text/ch1.xhtml", "ch2.xhtml")),
                ("a space", "OEBPS/content.opf", ("Text/ch 1.xhtml", "Text/ch%202.xhtml"),
                 ("OEBPS/Text/ch 1.xhtml", "OEBPS/Text/ch 2.xhtml")),
                ("other letters", "OEBPS/content.opf", ("%D0%93лава.xhtml", "Первый.xhtml"),
                 ("OEBPS/Глава.xhtml", unicodedata.normalize("NFD", "OEBPS/Первый.xhtml"))),
                ("a fragment", "OEBPS/content.opf", ("ch1.xhtml#p3", "ch%232.xhtml#top"),
                 ("OEBPS/ch1.xhtml", "OEBPS/ch#2.xhtml")),
                ("an encoded name in the zip", "OEBPS/content.opf", ("ch%201.xhtml", "ch%25202.xhtml"),
                 ("OEBPS/ch%201.xhtml", "OEBPS/ch%202.xhtml"))):
            epub = _epub({paths[1]: _page("The end."), paths[0]: _page("The start.")},
                         [("b", hrefs[1], XHTML), ("a", hrefs[0], XHTML)], ["a", "b"], opf=opf)
            with self.subTest(name):
                self.assertEqual(self.chapters(epub), ([(unicodedata.normalize("NFC", paths[0]), "The start."),
                                                        (unicodedata.normalize("NFC", paths[1]), "The end.")], []))

    def test_zip_names_are_utf8_also_without_their_flag(self):
        epub = _epub({"OEBPS/Глава.xhtml": _page("The start.")}, [("a", "Глава.xhtml", XHTML)], ["a"])
        # The flag is bit 11: of a file's header at byte 6, of its entry in the zip directory at byte 8.
        for signature, flags in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            for match in re.finditer(re.escape(signature), epub):
                at = match.start() + flags + 1
                epub = epub[:at] + bytes([epub[at] & ~0x08]) + epub[at + 1:]
        self.assertNotIn("OEBPS/Глава.xhtml", zipfile.ZipFile(io.BytesIO(epub)).namelist())
        self.assertEqual(self.chapters(epub)[0], [("OEBPS/Глава.xhtml", "The start.")])

    def test_spine_order_and_non_text_items(self):
        files = {"nav.xhtml": _page("Contents."), "cover.xhtml": "<html><body><img src='cover.jpg'/></body></html>",
                 "ch1.xhtml": _page("One."), "note.html": _page("A note."), "ch2.xhtml": _page("Two."),
                 "old.htm": _page("Old."), "map.svg": "<svg><text>Map.</text></svg>"}
        manifest = [("nav", "nav.xhtml", XHTML), ("two", "ch2.xhtml", XHTML), ("one", "ch1.xhtml", "Application/XHTML+XML"),
                    ("note", "note.html", "text/html"), ("old", "old.htm", "text/x-oeb1-document"),
                    ("cover", "cover.xhtml", XHTML), ("map", "map.svg", "image/svg+xml"), ("gone", "gone.jpg", "image/jpeg")]
        spine = ["cover", ("note", 'linear="no"'), "two", "map", "gone", ("one", 'linear="yes"'), "old"]
        files = {f"OEBPS/{name}": content for name, content in files.items()}
        chapters, log = self.chapters(_epub(files, manifest, spine))
        self.assertEqual(chapters, [("OEBPS/note.html", "A note."), ("OEBPS/ch2.xhtml", "Two."),
                                    ("OEBPS/ch1.xhtml", "One."), ("OEBPS/old.htm", "Old.")])
        self.assertEqual(log, ["EPUB: skipped map.svg (image/svg+xml): not a text",
                               "EPUB: skipped gone.jpg (image/jpeg): not a text",
                               "EPUB: OEBPS/cover.xhtml has no text"])
        self.assertEqual([text for _, text in self.chapters(_epub(files, manifest, ["nav", "one"]))[0]],
                         ["Contents.", "One."])

    def test_chapters_in_another_format_refuse_the_book(self):
        files = {"OEBPS/ch1.xhtml": _page("One."), "OEBPS/ch2.xml": "<dtbook><p>Two.</p></dtbook>", "OEBPS/ch3.pdf": "%PDF"}
        manifest = [("one", "ch1.xhtml", XHTML), ("two", "ch2.xml", "application/x-dtbook+xml"),
                    ("three", "ch3.pdf", "application/pdf"), ("four", "ch4", ""), ("map", "map.svg", "image/svg+xml")]
        self.assertEqual(self.refused(_epub(files, manifest, ["one", "two", "map", "three", "four"])),
                         "the EPUB is incomplete. Missing or unreadable: OEBPS/ch2.xml (application/x-dtbook+xml: "
                         "the app reads only XHTML); OEBPS/ch3.pdf (application/pdf: the app reads only XHTML); "
                         "OEBPS/ch4 (no media type: the app reads only XHTML)")
        self.assertEqual(self.chapters(_epub(files, manifest, ["one", "map"]))[0], [("OEBPS/ch1.xhtml", "One.")])

    def test_a_document_that_does_not_end_refuses_the_book(self):
        files = {"OEBPS/1.xhtml": "<html><body><p>One.</p><!-- note <p>Two.</p></body></html>",
                 "OEBPS/2.xhtml": "<html><head><title>Two</head><body><p>Two.</p></body></html>",
                 "OEBPS/3.xhtml": "<html><body><p>Three.</p><style>p { }<p>Four.</p></body></html>",
                 "OEBPS/ok.xhtml": _page("One.")}
        manifest = [(name[6:], name[6:], XHTML) for name in files]
        self.assertEqual(self.refused(_epub(files, manifest, [m[0] for m in manifest])),
                         "the EPUB is incomplete. Missing or unreadable: OEBPS/1.xhtml (a comment in it has no end); "
                         "OEBPS/2.xhtml (a title, style or script in it has no end); "
                         "OEBPS/3.xhtml (a title, style or script in it has no end)")

    def test_a_file_is_read_once(self):
        files = {"OEBPS/ch1.xhtml": _page("One."), "OEBPS/ch2.xhtml": _page("Two.")}
        manifest = [("a", "ch1.xhtml#start", XHTML), ("b", "ch2.xhtml", XHTML), ("c", "ch1.xhtml#end", XHTML)]
        chapters, log = self.chapters(_epub(files, manifest, ["a", "b", "c", "b"]))
        self.assertEqual([text for _, text in chapters], ["One.", "Two."])
        self.assertEqual(log, ["EPUB: OEBPS/ch1.xhtml is in the reading order again: read once",
                               "EPUB: OEBPS/ch2.xhtml is in the reading order again: read once"])

    def test_missing_items_refuse_the_book(self):
        files = {"OEBPS/Text/ch1.xhtml": _page("One."), "OEBPS/Text/Ch4.xhtml": _page("Four.")}
        manifest = [("one", "Text/ch1.xhtml", XHTML), ("two", "Text/ch%202.xhtml", XHTML), ("four", "Text/ch4.xhtml", XHTML),
                    ("five", "", XHTML)]
        self.assertEqual(self.refused(_epub(files, manifest, ["one", "two", "three", "four", "five"])),
                         "the EPUB is incomplete. Missing or unreadable: OEBPS/Text/ch 2.xhtml; three (no file in the manifest); "
                         "OEBPS/Text/ch4.xhtml; five (no file in the manifest)")

    def test_a_document_is_read_in_its_encoding(self):
        text = "“Пора”, – сказал Кел."
        xml = '<?xml version="1.0" encoding="{}"?>\n'
        meta = '<html><head><meta charset="{}"/></head><body><p>' + text + "</p></body></html>"
        http = ('<html><head><META http-equiv="Content-Type" content="text/html; charset={}"></head><body><p>' + text
                + "</p></body></html>")
        for name, page, encoding in (
                ("UTF-8", _page(text), "utf-8"), ("UTF-8 with a mark", xml.format("utf-8") + _page(text), "utf-8-sig"),
                ("UTF-16", xml.format("UTF-16") + _page(text), "utf-16"),
                ("UTF-16 without a declaration", "\ufeff" + _page(text), "utf-16-be"),
                ("the mark before the declaration", xml.format("windows-1251") + _page(text), "utf-8-sig"),
                ("the XML declaration", xml.format("windows-1251") + _page(text), "cp1251"),
                ("single quotes", xml.format("Windows-1251").replace('"', "'") + _page(text), "cp1251"),
                ("a meta tag", meta.format("windows-1251"), "cp1251"),
                ("a meta tag of HTML 4", http.format("windows-1251"), "cp1251"),
                # A reader of XHTML ignores the tag, so nobody sees that it is wrong.
                ("a wrong meta tag in UTF-8", meta.format("windows-1251"), "utf-8"),
                ("the declaration before the meta tag", xml.format("windows-1251") + meta.format("koi8-r"), "cp1251")):
            epub = _epub({"OEBPS/ch1.xhtml": page.encode(encoding)}, [("a", "ch1.xhtml", XHTML)], ["a"])
            with self.subTest(name):
                self.assertEqual(self.chapters(epub), ([("OEBPS/ch1.xhtml", text)], []))
        # The quotation marks of Windows-1252, which ISO-8859-1 does not have.
        epub = _epub({"OEBPS/ch1.xhtml": (xml.format("ISO-8859-1") + _page("“Time”, said Kel.")).encode("cp1252")},
                     [("a", "ch1.xhtml", XHTML)], ["a"])
        self.assertEqual(self.chapters(epub)[0], [("OEBPS/ch1.xhtml", "“Time”, said Kel.")])

    def test_documents_that_cannot_be_decoded_refuse_the_book(self):
        def declared(encoding, saved):
            return f'<?xml version="1.0" encoding="{encoding}"?>{_page("Пора.")}'.encode(saved)
        documents = (("OEBPS/1.xhtml (its text is not utf-8)", _page("Пора.").encode("cp1251")),
                     ("OEBPS/2.xhtml (its text is not UTF-8)", declared("UTF-8", "cp1251")),
                     ("OEBPS/3.xhtml (its text is not ascii)", declared("ascii", "utf-8")),
                     ("OEBPS/4.xhtml (its text is not x-unknown)", declared("x-unknown", "utf-8")),
                     ("OEBPS/5.xhtml (its text is not UTF-16)", declared("UTF-16", "utf-8")),
                     ("OEBPS/9.xhtml (its text is not UTF-16)", declared("UTF-16", "utf-8") + b"\n"),
                     ("OEBPS/6.xhtml (its text is not utf-8)", _page("Time.").encode("utf-16-le")),
                     ("OEBPS/7.xhtml (its text is not utf-16)", "\ufeffПора.".encode("utf-16-le") + b"!"),
                     ("OEBPS/8.xhtml (its text is not base64)", declared("base64", "utf-8")))
        files = {name.split(" ")[0]: content for name, content in documents}
        files["OEBPS/ok.xhtml"] = _page("One.")
        manifest = [(os.path.basename(name), os.path.basename(name), XHTML) for name in files]
        self.assertEqual(self.refused(_epub(files, manifest, ["ok.xhtml", "gone", *(m[0] for m in manifest[:-1])])),
                         "the EPUB is incomplete. Missing or unreadable: gone (no file in the manifest); "
                         + "; ".join(name for name, _ in documents))

    def test_a_copy_protected_book_is_refused(self):
        def encrypted(*uris):
            return ('<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
                    'xmlns:enc="http://www.w3.org/2001/04/xmlenc#">' + "".join(
                        f'<enc:EncryptedData><enc:CipherData><enc:CipherReference URI="{uri}"/></enc:CipherData>'
                        '</enc:EncryptedData>' for uri in uris) + "</encryption>")
        files = {"OEBPS/ch 1.xhtml": b"\x00\xff", "OEBPS/ch2.xhtml": _page("Two."), "OEBPS/notes.xhtml": _page("Notes.")}
        manifest = [("a", "ch%201.xhtml", XHTML), ("b", "ch2.xhtml", XHTML), ("notes", "notes.xhtml", XHTML),
                    ("gone", "gone.xhtml", XHTML)]
        for uris in (("OEBPS/ch%201.xhtml",), ("OEBPS/font.otf", "OEBPS/ch2.xhtml"), ("/OEBPS/ch2.xhtml",)):
            with self.subTest(uris=uris):
                epub = _epub({**files, "META-INF/encryption.xml": encrypted(*uris)}, manifest, ["a", "b", "gone"])
                self.assertEqual(self.refused(epub), "the book is copy-protected: its text is encrypted")
        # Embedded fonts are often obfuscated; a file outside the reading order is not read.
        epub = _epub({**files, "META-INF/encryption.xml": encrypted("OEBPS/font.otf", "OEBPS/notes.xhtml")}, manifest, ["b"])
        self.assertEqual(self.chapters(epub)[0], [("OEBPS/ch2.xhtml", "Two.")])
        self.assertIn("META-INF/encryption.xml is no XML",
                      self.refused(_epub({**files, "META-INF/encryption.xml": "<encryption"}, manifest, ["b"])))

    def test_a_package_that_is_missing_or_unreadable_refuses_the_book(self):
        def without(name, content=None):
            buffer = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(_epub_bytes("Text."))) as old, zipfile.ZipFile(buffer, "w") as new:
                for entry in old.namelist():
                    if entry != name or content is not None:
                        new.writestr(entry, content if entry == name else old.read(entry))
            return buffer.getvalue()
        for name, content, reason in (
                ("META-INF/container.xml", None, "it has no META-INF/container.xml"),
                ("META-INF/container.xml", "<container/>", "META-INF/container.xml names no package"),
                ("META-INF/container.xml", "<container", "META-INF/container.xml is no XML"),
                ("c.opf", None, "it has no c.opf"), ("c.opf", "<package", "c.opf is no XML")):
            with self.subTest(name, content=content):
                self.assertIn(reason, self.refused(without(name, content)))

    def test_a_book_that_unpacks_to_too_much_is_refused_before_it_is_read(self):
        import app as app_module
        files = {f"OEBPS/{i}.xhtml": "a" * 40_000_000 for i in range(6)}
        epub = _epub(files, [(str(i), f"{i}.xhtml", XHTML) for i in range(6)], [str(i) for i in range(6)])
        self.assertLess(len(epub), 1_000_000)
        with mock.patch.object(app_module, "_HTMLTextExtractor", side_effect=AssertionError("a chapter was read")):
            self.assertIn("240 MB", self.refused(epub))
        with mock.patch.object(app_module, "MAX_EPUB_PACKAGE_BYTES", 100):
            self.assertIn("META-INF/container.xml is too large", self.refused(_epub_bytes("Text.")))

    def test_a_wrong_size_in_the_zip_directory_does_not_fill_the_memory(self):
        size = 40_000_000
        epub = _epub({"OEBPS/ch1.xhtml": "a" * size}, [("a", "ch1.xhtml", XHTML)], ["a"])
        epub = epub.replace(size.to_bytes(4, "little"), (1000).to_bytes(4, "little"))
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        with self.assertRaisesRegex(zipfile.BadZipFile, "CRC"):
            self.chapters(epub)
        self.assertLess(tracemalloc.get_traced_memory()[1], 5_000_000)


class _FakeDrama3Server:
    """Local HTTP server that answers /v1/audio/speech like audio.cpp and counts concurrent requests."""

    def __init__(self):
        self.bodies, self.active, self.max_active = [], 0, 0
        self.status, self.reply = 200, None
        self.refuse = lambda body: False    # the requests that get HTTP 400
        self._lock = threading.Lock()
        buf = io.BytesIO()
        sf.write(buf, np.zeros(2400, dtype=np.float32), 24000, format="WAV")
        self.wav = buf.getvalue()
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):   # /health
                self.send_response(200 if self.path == "/health" else 404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
                with fake._lock:
                    fake.bodies.append(body)
                    fake.active += 1
                    fake.max_active = max(fake.max_active, fake.active)
                time.sleep(0.2)
                with fake._lock:
                    fake.active -= 1
                refused = fake.refuse(body)
                data = fake.wav if fake.reply is None else fake.reply
                status = fake.status
                if refused:
                    status, data = 400, b"cannot read the reference"
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "audio/wav" if status == 200 else "text/plain")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except ConnectionError:
                    pass   # the client gave up (timeout test)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Drama3ClientTests(unittest.TestCase):
    def setUp(self):
        self.server = _FakeDrama3Server()
        self.addCleanup(self.server.close)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.ref = os.path.join(self.dir, "ангав.wav")
        sf.write(self.ref, np.zeros(2400, dtype=np.float32), 24000)
        self.client = drama3_tts.Drama3Client(self.server.url, "drama-3")

    def _out(self, name="out.wav"):
        return os.path.join(self.dir, name)

    def test_compose_input_puts_the_direction_in_brackets(self):
        self.assertEqual(drama3_tts.compose_input("Что?", "Brief, inquiring tone."), "[brief, inquiring tone] Что?")

    def test_compose_input_without_direction_is_the_text(self):
        self.assertEqual(drama3_tts.compose_input("Что?", "  "), "Что?")

    def test_compose_input_strips_brackets_and_adds_traits(self):
        self.assertEqual(drama3_tts.compose_input("Да.", "Sad [quiet].", "Male, low."), "[sad quiet; male, low] Да.")

    def test_brackets_in_the_text_become_parentheses(self):
        # Only the leading [direction] is a note to the model; text in parentheses is read.
        self.assertEqual(drama3_tts.compose_input("Глава 14 [Картинка: _3.jpg]", "Calm."),
                         "[calm] Глава 14 (Картинка: _3.jpg)")
        self.assertEqual(drama3_tts.compose_input("Сноска [1].", ""), "Сноска (1).")

    def test_request_carries_text_reference_and_seed(self):
        out = self._out()
        self.client.synthesize("[sad] Да.", self.ref, "Текст.", 7, out)
        self.assertEqual(self.server.bodies[-1], {"model": "drama-3", "input": "[sad] Да.", "voice_ref": self.ref,
                                                  "reference_text": "Текст.", "seed": 7})
        self.assertGreater(sf.info(out).frames, 0)

    def test_server_error_is_reported(self):
        self.server.status, self.server.reply = 500, b"boom"
        with self.assertRaisesRegex(drama3_tts.Drama3Error, "HTTP 500.*boom"):
            self.client.synthesize("Да.", self.ref, "Текст.", 1, self._out())

    def test_unreachable_server_says_how_to_start_it(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        client = drama3_tts.Drama3Client(f"http://127.0.0.1:{port}", "drama-3")
        with self.assertRaisesRegex(drama3_tts.Drama3Error, "not reachable.*Step 11"):
            client.synthesize("Да.", self.ref, "Текст.", 1, self._out())

    def test_slow_server_is_a_drama3_error(self):
        client = drama3_tts.Drama3Client(self.server.url, "drama-3", timeout=0.05)   # the fake answers after 0.2 s
        with self.assertRaisesRegex(drama3_tts.Drama3Error, "did not answer"):
            client.synthesize("Да.", self.ref, "Текст.", 1, self._out())

    def test_reply_that_is_not_audio_is_an_error(self):
        self.server.reply = b'{"error": "no"}'
        with self.assertRaisesRegex(drama3_tts.Drama3Error, "Drama 3 server did not return WAV"):
            self.client.synthesize("Да.", self.ref, "Текст.", 1, self._out())
        self.assertFalse(os.path.exists(self._out()))

    def test_requests_are_sent_one_at_a_time(self):
        clients = [self.client, drama3_tts.Drama3Client(self.server.url, "drama-3")]
        threads = [threading.Thread(target=clients[i % 2].synthesize,
                                    args=("Да.", self.ref, "Текст.", i, self._out(f"o{i}.wav")))
                   for i in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.server.bodies), 3)
        self.assertEqual(self.server.max_active, 1)

    def test_a_reference_is_probed_once_for_each_server_session(self):
        random.seed(5)
        expected = random.random()
        random.seed(5)
        before = os.listdir(self.dir)
        for client in (self.client, self.client, drama3_tts.Drama3Client(self.server.url + "/", "drama-3")):
            client.probe_reference(self.ref, "Текст.")
        self.assertEqual([(b["voice_ref"], b["reference_text"]) for b in self.server.bodies], [(self.ref, "Текст.")])
        # The audio is thrown away, and the seeds of the lines are those of a render without a probe.
        self.assertEqual((os.listdir(self.dir), random.random()), (before, expected))
        _write_tone(self.ref)
        self.client.probe_reference(self.ref, "Текст.")
        self.assertEqual(len(self.server.bodies), 2)
        # A server that did not answer may be another one afterwards.
        self.server.status, self.server.reply = 503, b"busy"
        with self.assertRaises(drama3_tts.Drama3NoAnswer):
            self.client.synthesize("Да.", self.ref, "Текст.", 1, self._out())
        self.server.status, self.server.reply = 200, None
        self.client.probe_reference(self.ref, "Текст.")
        self.assertEqual(len(self.server.bodies), 4)

    def test_a_refused_reference_is_probed_again(self):
        for status, reply, of_the_clip in ((400, b"cannot open", True), (422, b"bad clip", True), (500, b"boom", False),
                                           (502, b"", False), (200, b"no audio", False)):
            self.server.status, self.server.reply = status, reply
            with self.subTest(status):
                with self.assertRaises(drama3_tts.Drama3Error) as caught:
                    self.client.probe_reference(self.ref, "Текст.")
                self.assertEqual(not isinstance(caught.exception, drama3_tts.Drama3NoAnswer), of_the_clip)
        self.server.status, self.server.reply = 200, None
        self.client.probe_reference(self.ref, "Текст.")


class VoiceDesignClientTests(unittest.TestCase):
    def setUp(self):
        self.server = _FakeDrama3Server()
        self.addCleanup(self.server.close)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.out = os.path.join(self.dir, "preview.wav")
        self.client = audiocpp_design.DesignClient(self.server.url, "voice-design")

    def test_request_carries_description_text_language_and_seed(self):
        self.client.design("Male, low.", "Текст.", "Russian", 7, self.out)
        self.assertEqual(self.server.bodies[-1], {"model": "voice-design", "input": "Текст.", "seed": 7,
                                                  "options": {"instruct": "Male, low.", "language": "Russian"}})
        self.assertGreater(sf.info(self.out).frames, 0)

    def test_random_seed_is_left_to_the_server(self):
        self.client.design("Male, low.", "Текст.", "Russian", -1, self.out)
        self.assertNotIn("seed", self.server.bodies[-1])

    def test_server_error_is_reported(self):
        self.server.status, self.server.reply = 500, b"boom"
        with self.assertRaisesRegex(audiocpp_design.DesignError, "HTTP 500.*boom"):
            self.client.design("Male.", "Текст.", "Russian", 1, self.out)

    def test_unreachable_server_says_how_to_start_it(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        client = audiocpp_design.DesignClient(f"http://127.0.0.1:{port}", "voice-design")
        with self.assertRaisesRegex(audiocpp_design.DesignError, "not reachable.*Step 8"):
            client.design("Male.", "Текст.", "Russian", 1, self.out)

    def test_check_passes_when_the_server_answers(self):
        self.client.check()

    def test_check_says_how_to_start_a_missing_server(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with self.assertRaisesRegex(audiocpp_design.DesignError, "not reachable.*Step 8"):
            audiocpp_design.DesignClient(f"http://127.0.0.1:{port}", "voice-design").check()

    def test_reply_that_is_not_audio_is_an_error(self):
        self.server.reply = b'{"error": "no"}'
        with self.assertRaisesRegex(audiocpp_design.DesignError, "did not return WAV"):
            self.client.design("Male.", "Текст.", "Russian", 1, self.out)

    def test_slow_server_is_a_design_error(self):
        client = audiocpp_design.DesignClient(self.server.url, "voice-design", timeout=0.05)   # the fake answers after 0.2 s
        with self.assertRaisesRegex(audiocpp_design.DesignError, "Voice design server did not answer"):
            client.design("Male.", "Текст.", "Russian", 1, self.out)

    def test_requests_are_sent_one_at_a_time(self):
        threads = [threading.Thread(target=audiocpp_design.DesignClient(self.server.url, "voice-design").design,
                                    args=("Male.", "Текст.", "Russian", i, self.out + f"{i}.wav"))
                   for i in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.server.bodies), 3)
        self.assertEqual(self.server.max_active, 1)


class TTSSettingsTests(unittest.TestCase):
    def _engine(self, **tts_cfg):
        return tts.TTSEngine(_settings(**{"clone_engine": "qwen", **tts_cfg}))

    def _drama3_engine(self, fail_on=None, **tts_cfg):
        """Drama 3 engine with a fake client; returns (engine, fake, voices, ref path, output dir)."""
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out)
        ref = os.path.join(out, "ref.wav")
        sf.write(ref, np.zeros(2400, dtype=np.float32), 24000)
        voices = {"A": {"type": "clone", "ref_audio": ref, "ref_text": "Ref.",
                        "character_style": "Male, low.", "seed": 3}}

        class FakeClient:
            calls = []

            def synthesize(self, tts_input, ref_audio_path, ref_text, seed, output_path):
                if fail_on is not None and tts_input.endswith(fail_on):
                    raise drama3_tts.Drama3Error("Drama 3 server returned HTTP 500: boom")
                if tts_input.endswith("Сбой."):
                    raise OSError("disk full")
                self.calls.append((tts_input, ref_audio_path, ref_text, seed))
                sf.write(output_path, np.zeros(2400, dtype=np.float32), 24000)

        engine = self._engine(clone_engine="drama3", **tts_cfg)
        engine._drama3 = FakeClient()
        return engine, engine._drama3, voices, ref, out

    def test_drama3_clone_line_gets_its_direction(self):
        engine, fake, voices, ref, out = self._drama3_engine()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.generate_voice(_request("Да.", "Sad.", "Male, low.", 3), "A", voices, os.path.join(out, "a.wav"))
        self.assertEqual(fake.calls[-1], ("[sad; male, low] Да.", ref, "Ref.", 3))

    def test_drama3_batch_reports_every_chunk(self):
        engine, fake, voices, ref, out = self._drama3_engine(fail_on="Два.")
        chunks = [{"uid": i, "speaker": "A", "request": _request(t, seed=i)} for i, t in enumerate(["Раз.", "Два.", "Три."])]
        with contextlib.redirect_stdout(io.StringIO()):
            result = engine.generate_batch(chunks, voices, out)
        self.assertEqual(result["completed"], [0, 2])
        self.assertEqual(result["failed"], [(1, "Drama 3 server returned HTTP 500: boom")])
        self.assertTrue(os.path.exists(os.path.join(out, "temp_batch_2.wav")))
        self.assertEqual([seed for *_, seed in fake.calls], [0, 2])

    def test_drama3_batch_reports_a_line_that_fails_unexpectedly(self):
        engine, fake, voices, ref, out = self._drama3_engine()
        chunks = [{"uid": i, "speaker": "A", "request": _request(t)} for i, t in enumerate(["Раз.", "Сбой.", "Три."])]
        with contextlib.redirect_stdout(io.StringIO()):
            result = engine.generate_batch(chunks, voices, out)
        self.assertEqual(result["completed"], [0, 2])
        self.assertEqual(result["failed"], [(1, "disk full")])

    def _design(self, engine):
        """Run generate_voice_design; returns (wav_path, sample_rate) and deletes the preview afterwards."""
        with contextlib.redirect_stdout(io.StringIO()):
            wav_path, sr = engine.generate_voice_design("Male, low.", "Текст.", seed=5)
        self.addCleanup(os.remove, wav_path)
        return wav_path, sr

    def test_voice_design_uses_the_audiocpp_server_by_default(self):
        engine = self._engine()
        calls = []

        class FakeDesignClient:
            def design(self, description, text, language, seed, output_path):
                calls.append((description, text, language, seed))
                sf.write(output_path, np.zeros(2400, dtype=np.float32), 24000)

        engine._design_client = FakeDesignClient()
        with mock.patch.object(engine, "_init_local_design", side_effect=AssertionError("PyTorch model loaded")):
            wav_path, sr = self._design(engine)
        self.assertEqual(calls, [("Male, low.", "Текст.", "Russian", 5)])
        self.assertEqual(sr, 24000)
        self.assertGreater(sf.info(wav_path).frames, 0)

    def test_voice_design_pytorch_engine_loads_the_model(self):
        engine = self._engine(voice_design_engine="pytorch")
        model = types.SimpleNamespace(
            generate_voice_design=lambda **kw: ([np.zeros(2400, dtype=np.float32)], 24000))
        with mock.patch.object(engine, "_init_local_design", return_value=model):
            wav_path, sr = self._design(engine)
        self.assertEqual(sr, 24000)

    def test_voice_design_check_needs_no_server_with_pytorch(self):
        engine = self._engine(voice_design_engine="pytorch", voice_design_url="http://127.0.0.1:1")
        engine.check_voice_design()

    def test_voice_design_check_asks_the_audiocpp_server(self):
        engine = self._engine()
        engine._design_client = mock.Mock()
        engine.check_voice_design()
        engine._design_client.check.assert_called_once_with()

    def _lora_batch(self, batch_seed):
        """Run _local_batch_lora on a fake model; returns [(seed, texts, instructs)] per generate call."""
        adapter = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, adapter)
        sf.write(os.path.join(adapter, "ref_sample.wav"), np.zeros(2400, dtype=np.float32), 24000)
        with open(os.path.join(adapter, "training_meta.json"), "w", encoding="utf-8") as f:
            json.dump({"ref_sample_text": "x"}, f)
        voices = {"A": {"adapter_path": adapter, "character_style": "Calm.", "seed": 3},
                  "B": {"adapter_path": adapter, "character_style": "Gruff.", "seed": 3},
                  "C": {"adapter_path": adapter, "character_style": "", "seed": 9}}
        chunks = [{"uid": 0, "speaker": "A", "text": "aa", "instruct": "Soft."},
                  {"uid": 1, "speaker": "B", "text": "bbb", "instruct": ""},
                  {"uid": 2, "speaker": "C", "text": "c", "instruct": "Loud."}]
        calls, seeds = [], []
        model = types.SimpleNamespace(
            _tokenize_texts=lambda texts: [t.replace("<|im_start|>user\n", "").replace("<|im_end|>\n", "")
                                           for t in texts],
            generate_voice_clone=lambda **kw: calls.append(
                (seeds[-1] if seeds else -1, kw["text"], kw.get("instruct_ids"))))
        engine = self._engine()
        engine._lora_prompt_cache[adapter] = [types.SimpleNamespace(ref_code=None, ref_text="")]
        engine._warmup_needed = False

        def run_sub_batch(generate, indices, output_dir, results):
            generate(list(range(len(indices))))
            return 0.0

        import torch
        with (mock.patch.object(engine, "_init_local_lora", lambda path: model),
              mock.patch.object(engine, "_estimate_max_batch_size", lambda *a: 10),
              mock.patch.object(engine, "_run_sub_batch", run_sub_batch),
              mock.patch.object(torch, "manual_seed", seeds.append),
              contextlib.redirect_stdout(io.StringIO())):
            engine._local_batch_lora(chunks, voices, adapter, batch_seed)
        return sorted(calls)

    def test_lora_batch_uses_each_speakers_style_and_seed(self):
        self.assertEqual(self._lora_batch(-1), [
            (3, ["aa", "bbb"], ["Soft. Calm.", "Gruff."]),   # A and B share the adapter and seed
            (9, ["c"], ["Loud."]),
        ])
        self.assertEqual(self._lora_batch(5), [(5, ["c", "aa", "bbb"], ["Loud.", "Soft. Calm.", "Gruff."])])

    def test_qwen_clones_read_the_line_as_written(self):
        calls = []

        def generate(text, non_streaming_mode, **kwargs):
            calls.append((text, non_streaming_mode))
            return [np.full(2400, 0.1, dtype=np.float32) for _ in ([text] if isinstance(text, str) else text)], 24000

        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out)
        ref = os.path.join(out, "ref.wav")
        sf.write(ref, np.zeros(2400, dtype=np.float32), 24000)
        voices = {"A": {"type": "clone", "ref_audio": ref, "ref_text": "Ref."}}
        engine = self._engine()
        engine._warmup_needed = False
        lines = ["Еще один за́мок.", "Замок."]
        chunks = [{"uid": n, "speaker": "A", "request": _request(text)} for n, text in enumerate(lines)]
        with (mock.patch.object(engine, "_init_local_clone", lambda: types.SimpleNamespace(generate_voice_clone=generate)),
              mock.patch.object(engine, "_get_clone_prompt", lambda *a: [types.SimpleNamespace(ref_code=None, ref_text="")]),
              mock.patch.object(engine, "_estimate_max_batch_size", lambda *a: 10),
              contextlib.redirect_stdout(io.StringIO())):
            engine.generate_voice(_request(lines[0]), "A", voices, os.path.join(out, "a.wav"))
            result = engine.generate_batch(chunks, voices, out)
        self.assertEqual((sorted(result["completed"]), result["failed"]), ([0, 1], []))
        self.assertEqual(calls, [(lines[0], True), (lines[::-1], True)])   # a batch is sorted by length

    def test_clip_at_the_token_ceiling_fails(self):
        engine = self._engine(max_new_tokens=256)   # ~20 s of audio
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out)
        results = {"completed": [], "failed": []}
        engine._save_batch_wav(np.zeros(24000 * 21, dtype=np.float32), 24000, 0, out, results)
        engine._save_batch_wav(np.zeros(24000 * 5, dtype=np.float32), 24000, 1, out, results)
        self.assertEqual((results["completed"], [i for i, _ in results["failed"]]), ([1], [0]))


class GroupingTests(unittest.TestCase):
    def test_scene_break_ends_chunk_and_heading_stands_alone(self):
        entries = ([structure_entry(HEADING, "Chapter 1")] + _entries("End of scene.")
                   + [structure_entry(SCENE_BREAK)] + _entries("Start of scene."))
        chunks = project.group_into_chunks(entries)
        self.assertEqual([(c["text"], c.get("heading"), c.get("scene_break_after")) for c in chunks],
                         [("Chapter 1", True, None), ("End of scene.", None, True), ("Start of scene.", None, None)])

    def test_fallback_mark_is_on_every_chunk_with_text_of_a_marked_entry(self):
        entries = _entries("One sentence.", "Another one.", "Long text goes on. " * 40, "Last one.")
        entries[1]["fallback"] = entries[2]["fallback"] = True
        entries[3]["instruct"] = "other"
        chunks = project.group_into_chunks(entries)
        self.assertGreater(len(chunks), 3)
        self.assertEqual([c.get("fallback") for c in chunks], [None] + [True] * (len(chunks) - 2) + [None])

    def test_rows_have_the_sources_of_their_entries(self):
        entries = [{**entry, "src": src} for entry, src in zip(_entries(
            "One sentence.", "Another one.", "Long text goes on. " * 40, "Last one."), (0, 1, 1, 2))]
        entries[3]["instruct"] = "other"
        chunks = project.group_into_chunks([structure_entry(HEADING, "Глава 1"), *entries])
        self.assertEqual([c.get("src") for c in chunks], [None, [0, 1], [1], [1], [2]])

    def test_a_label_with_outer_spaces_is_the_same_speaker(self):
        entries = _entries("This is the first sentence.", "This is the second sentence.")
        entries[0]["speaker"], entries[1]["speaker"] = " A ", "A"
        chunks = project.group_into_chunks(entries)
        self.assertEqual([(c["speaker"], c["text"]) for c in chunks],
                         [("A", "This is the first sentence. This is the second sentence.")])

    def test_long_entry_is_split_below_the_limit(self):
        chunks = project.group_into_chunks(_entries("This is a sentence of medium length. " * 30))
        self.assertTrue(all(len(c["text"]) <= project.MAX_CHUNK_CHARS for c in chunks))
        self.assertEqual(" ".join(c["text"] for c in chunks).split(),
                         ("This is a sentence of medium length. " * 30).split())

    def test_split_in_two_prefers_the_sentence_end_nearest_the_middle(self):
        self.assertEqual(project.split_in_two("One two three. Four five six. Seven eight nine."),
                         ["One two three. Four five six.", "Seven eight nine."])
        self.assertEqual(project.split_in_two("alpha bravo charlie delta"), ["alpha bravo", "charlie delta"])
        self.assertEqual(project.split_in_two("word"), ["word"])

    def test_split_in_two_keeps_short_words_with_the_next_half(self):
        # Real line (chunk 161 of example1.txt): a half ending in "и" made Drama 3 add a junk word after it.
        self.assertEqual(project.split_in_two("Офицер легко улыбнулся и перешел к интересующей его теме:"),
                         ["Офицер легко улыбнулся и перешел", "к интересующей его теме:"])
        self.assertEqual(project.split_in_two("a b c d"), ["a b", "c d"])   # only short words: any space


class ClipCheckTests(unittest.TestCase):
    LINE = ("Между некоторыми до сих пор существует вражда, потому не дайте себя втянуть в любой спор. "
            "Если дойдет до драки, хватайте всех и волоките к бургомистру. Вопросы?")

    def test_cut_line_fails(self):
        # Real transcripts of renders of one line (chunk 23 of example1.txt).
        self.assertFalse(clip_check.ending_heard(
            self.LINE, "Между некоторыми до сих пор существует вражда. Потому не дайте себя втянуть в любой спор."))
        self.assertFalse(clip_check.ending_heard(
            self.LINE, "Если дойдет до драки, хватайте всех и волоките к бургомистру."))   # lost "Вопросы?"
        self.assertFalse(clip_check.ending_heard(self.LINE, "...втянуть в любой спор. Если дойдет,"))

    def test_complete_line_passes(self):
        self.assertTrue(clip_check.ending_heard(
            self.LINE, "втянуть в любой спор, если дойдет до драки. Хватайте всех и волоките к бургомистру. Вопросы?"))
        self.assertTrue(clip_check.ending_heard(
            self.LINE, "спор если дойдет до драки хватайте всех и волоките бургомистру вопросы"))
        self.assertTrue(clip_check.ending_heard("Это около трёх миль от Терандиха.", "это около трех миль от Тирандиха"))
        self.assertTrue(clip_check.ending_heard("Хорошо́, э́то Тринадцатый полк.", "Хорошо, это Тринадцатый полк. Спасибо."))

    def test_apostrophe_inside_a_word_does_not_split_it(self):
        # Real render of chunk 13 of example1.txt: an invented name written with a stress apostrophe.
        self.assertTrue(clip_check.ending_heard(
            "охранять дорогу от атаки… ну скажем, Винде'канна.",
            "охранять дорогу от атаки, ну скажем, виндеканно.", "Russian"))

    def test_short_lines_are_not_checked(self):
        self.assertFalse(clip_check.needs_check("Да, господин."))
        self.assertTrue(clip_check.needs_check("Да, господин лейтенант."))

    def test_review_marks_each_word(self):
        line, heard = clip_check.compare_words(
            self.LINE, "т. Если дойдет до драки, хватайте всех и волакити к бургомистру.", "Russian")
        states = dict(zip([w for w, _ in line], [s for _, s in line]))
        self.assertEqual(states["спор."], "before")          # before the part the transcript covers
        self.assertEqual(states["драки,"], "same")
        self.assertEqual(states["волоките"], "similar")      # misheard
        self.assertEqual(states["Вопросы?"], "missing")      # the cut ending
        self.assertEqual(heard[0], ["т.", "before"])
        line, heard = clip_check.compare_words("Их было 5-ти.", "их было пяти и всё", "Russian")
        self.assertEqual(line, [["Их", "same"], ["было", "same"], ["5-ти.", "similar"]])
        self.assertEqual([s for _, s in heard], ["same", "same", "similar", "extra", "extra"])

    def test_number_tokens_are_suppressed(self):
        # Whisper writes "в 426-й раз" for a line that spells the number out.
        class Tokenizer:
            vocab = {"Ġ426": 1, "-": 2, "й": 3, "Ġраз": 4, "7": 5}

            def get_vocab(self):
                return self.vocab

            def convert_tokens_to_string(self, tokens):
                return "".join(tokens).replace("Ġ", " ")

        self.assertEqual(ref_check.digit_token_ids(Tokenizer()), [1, 5])

    def test_digits_in_the_line_match_spelled_numbers(self):
        # Whisper spells numbers out, so a line written with digits must still pass.
        self.assertTrue(clip_check.ending_heard(
            "В этом году луна будет светить в 426-й раз.",
            "В этом году Луна будет светить в четыреста двадцать шестой раз.", "Russian"))
        self.assertTrue(clip_check.ending_heard(
            "Их было не больше 5-ти, а потом пришли ещё 12.",
            "их было не больше пяти а потом пришли еще двенадцать", "Russian"))
        self.assertTrue(clip_check.ending_heard(
            "The parade passed by on the 21st", "the parade passed by on the twenty-first", "English"))
        self.assertFalse(clip_check.ending_heard(
            "В этом году луна будет светить в 426-й раз.", "В этом году Луна будет светить", "Russian"))
        self.assertGreater(ref_check.text_match("Мне 30 лет.", "Мне тридцать лет.", "Russian"), 0.95)
        self.assertEqual(ref_check.spell_numbers("в 426-й раз", None), "в 426-й раз")   # Auto: unchanged
        # Letters glued to a number beyond an ending are a word; such a number is read as an ordinal.
        self.assertEqual(ref_check._normalize("Глава 23РАССВЕТ", "Russian"), "глава двадцать третий рассвет")
        for text in ("все\u0300 пи\u0300ре", "всѐ пѝре", "ВСЀ ПЍРЕ", "все́ пи́ре"):
            self.assertEqual(ref_check._normalize(text, "Russian"), "все пире")
        # Digit groups are one number; leading zeros and the letters of a code are read one by one.
        self.assertEqual(ref_check._normalize("Warhammer 40,000 и 200 000", "Russian"),
                         "вархаммер сорок тысяч и двести тысяч")
        self.assertEqual(ref_check._normalize("AL-141-0-CVI-55-(0023)", "Russian"),
                         "ал сто сорок один ноль кви пятьдесят пять ноль ноль двадцать три")

    def test_latin_words_match_their_cyrillic_transcript(self):
        # Real accepted renders of example1.txt: Whisper writes Latin words in Cyrillic.
        problem = clip_check.whole_line_problem
        self.assertEqual(problem("Император покорил всех и Pax Imperialis поднялся из руин.",
                                 "Император покорил всех, и Пакс Империалис поднялся из руин.", 5.0, "Russian"), "")
        self.assertEqual(problem("В богохульных текстах, погребённых в Гексархионских хранилищах, оно называлосьcruciamen.",
                                 "В богохульных текстах, погребенных в гексархионских хранилищах, оно называлось «круциамен».",
                                 7.0, "Russian"), "")
        self.assertEqual(problem("Warhammer 40,000 всегда был о том, что всё рушится на части.",
                                 "Вор Хаммерд Сорок Тысяч всегда был о том, что все рушится на части.", 6.0, "Russian"), "")
        self.assertEqual(problem("Император покорил всех и Pax Imperialis поднялся из руин.",
                                 "Император покорил всех, и Пакс Империалис Чарли поднялся из руин.", 5.0, "Russian"),
                         "extra words")

    def test_lines_with_codes_are_heard_with_digits(self):
        self.assertEqual([clip_check.has_code(t) for t in (
            "KRRJ-1211 (F) приказал", "Альфа-Ро-25 видел", "о проходе HG-245-12-12?", "в 426-й раз",
            "Глава 24СМЕРТЬ МЕЧТЫ", "не больше 5-ти", "Warhammer 40,000")],
            [True, True, True, False, False, False, False])
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out)
        path = os.path.join(out, "clip.wav")
        sf.write(path, np.zeros(16000 * 5, dtype=np.float32), 16000)
        line = "KRRJ-1211 (F) приказал остановиться."
        with mock.patch.object(ref_check, "transcribe", return_value="KRRJ-1211 (F) приказал остановиться") as hear:
            self.assertTrue(clip_check.check_clip(path, line, "Russian", whole=True)[0])
            clip_check.check_clip(path, "Он приказал всем остановиться.", "Russian")
        self.assertEqual([c.kwargs["digits"] for c in hear.call_args_list], [True, False])
        # Real renders of example1.txt: Whisper groups a code's digits its own way, so the digits of a
        # line with a code are left out on both sides; the clip may still be as long as the whole line.
        problem = clip_check.whole_line_problem
        self.assertEqual(problem("– произнесла AL-141-0-CVI-55-(0023).", "Произнесла АЛ-10410CVI-55-0023.",
                                 7.5, "Russian"), "")
        self.assertEqual(problem("Эхо-Эхо-71 задумался.", "Эхо-эхо 71 задумался.", 2.5, "Russian"), "")
        self.assertEqual(problem("существо. AL-141-0-CVI-55-(0023)запустила в своих замедленных мозговых процессах",
                                 "существо. AL-1410CVI-55-0023 запустила в своих замедленных мозговых процессах",
                                 6.0, "Russian"), "")
        self.assertEqual(problem("существо. AL-141-0-CVI-55-(0023)запустила в своих замедленных мозговых процессах",
                                 "существо. AL-1410CVI-55-0023 запустила мозговых процессах", 6.0, "Russian"),
                         "misses words")

    def test_text_match_scores_a_long_reference_text_by_its_differences(self):
        # A child's lisp spelled out in the book; Whisper writes the words it hears in normal spelling.
        expected = ("Зъясьте, мама! Укъяю козю, И ты? Ага… а баяська? Сьо такое взюсенний? Сьо, спьясиваю! Хм! "
                    "Яя спит. Мама сисяс пьиет. Я озьна бить тут. Селий ень спи. Я тозе спая и не укьяя козек. "
                    "Они убизяли. Йозовие. Хацю козю, Яя боеет? Я… я хацю укьясть козю сицяс! "
                    "Пасиму у ниво язисованае лисо?")
        heard = ("Здрасте, мама! Укьяй, указуй ты! Ага, обаясь-ка! Все такое взященний! Все, спиасиваю? Ммм, "
                 "Яя спит! Мама сейчас спит! Я знабить тут, все ли ень спи! Я тоже спая и не укьяй, а козек! "
                 "Они убежали, Ёзовье! Хачу козю, яя обаят! Я, я хочу китос козю сейчас! Пасиму, у него "
                 "язисована Иллиса!")
        self.assertGreater(ref_check.text_match(expected, heard, "Russian"), 0.7)


    def test_speech_windows_cut_at_a_quiet_point(self):
        rng = np.random.default_rng(0)
        audio = rng.uniform(-0.5, 0.5, 16000 * 40).astype(np.float32)
        audio[16000 * 22:16000 * 22 + 8000] = 0.0
        windows = ref_check.speech_windows(audio, 16000)
        self.assertEqual(len(windows), 2)
        self.assertTrue(22.0 <= windows[0][1] / 16000 <= 22.5)
        self.assertEqual((windows[0][0], windows[1][0], windows[1][1]), (0, windows[0][1], len(audio)))
        self.assertEqual(ref_check.speech_windows(audio[:160000], 16000), [(0, 160000)])

    def test_whole_line_problem_reasons(self):
        first, middle, last = ("Между некоторыми до сих пор существует вражда, потому не дайте себя втянуть в любой спор.",
                               "Если дойдет до драки, хватайте всех и волоките к бургомистру.", "Вопросы?")
        self.assertEqual(" ".join((first, middle, last)), self.LINE)
        problem = clip_check.whole_line_problem
        self.assertEqual(problem(self.LINE, self.LINE, 14.0, "Russian"), "")
        self.assertEqual(problem(self.LINE, middle + " " + last, 10.0, "Russian"), "misses words")
        self.assertEqual(problem(self.LINE, self.LINE + " " + self.LINE, 28.0, "Russian"), "repeats words")
        self.assertEqual(problem(self.LINE, self.LINE, 60.0, "Russian"), "too long")
        self.assertEqual(problem(self.LINE, first + " " + middle, 13.0, "Russian"), "ends early")

    # Real Drama 3 renders of example1.txt (chunks 2, 4, 23) with their whole-clip transcripts.
    REPEAT_LINE = 'Долина Маверс открывалась перед ними постепенно, как цветок распускает лепестки на рассвете. Это было лучшим сравнением, которое пришло Кеннету в голову. Они двигались по дороге над долиной, направляясь в сторону ближайшего спуска, и по мере того, как уходила утренняя мгла, видели все больше и больше. Сначала крыши домов лежащего у подножия горы городка, потом панораму полей и лугов, затем серую ленту реки, окруженной блестящими стеклышками рыбных прудов.'
    REPEAT_HEARD = 'Долина Маверс открывалась перед ними постепенно, как цветок распускает лепестки на рассвете. Цветок распускает лепестки на рассвете. Это было лучшим сравнением, которое пришло к Кеннету в голову. Они двигались по дороге над долиной, направляясь в сторону ближайшего спуска, и по мере того, как уходила утренняя мгла, видели все больше и больше. Сначала крыши домов, лежащего у подножия горы городка, потом панораму полей и лугов, затем серую ленту реки, окруженной блестящими стеклышками рыбных прудов.'
    JUNK_LINE = 'Между двумя городками насчитал несколько селений, и не каких–то деревушек, а полноценных богатых сел, по несколько десятков домов в каждой.'
    JUNK_HEARD = 'Между двумя городками насчитал несколько селений, и не продились каких-то деревушек, а полноценных богатых сел, по несколько десятков домов в каждой.'
    LOOP_LINE = 'Хорошо, это около трех миль от Терандиха. Если нужно отлучиться, обращаетесь ко мне или своему десятнику. Центр долины под охраной парней из Тринадцатого и Восьмого полков, дальний конец долины выпал Четвертому, значит это не наши проблемы. За городом будет торг, на который соберутся люди со всей долины, все местные рода. Между некоторыми до сих пор существует вражда, потому не дайте себя втянуть в любой спор. Если дойдет до драки, хватайте всех и волоките к бургомистру. Вопросы?'
    LOOP_HEARD = 'Хорошо. Это около трех миль от Муша. Тирандиха. Если нужно отлучиться, обращайтесь ко мне или своему десятнику. Центр долины под охраной парней из тринадцатого и восьмого полков. Дальний конец долины выпал четвертому. Значит, Это не наши. Хорошо. Это около трех миль от Мше. За городом будет торг, на который соберутся люди со всей долины. Все местные рода. Между некоторыми до сих пор существует вражда. Потому не дайте себя втянуть в любой спор. Если дойдет до драки, хватайте всех и волоките к бургомистру. Вопросы?'

    def test_repeated_phrase_in_a_long_line_fails(self):
        self.assertEqual(clip_check.whole_line_problem(self.REPEAT_LINE, self.REPEAT_HEARD, 39.5, "Russian"),
                         "repeats words")
        self.assertEqual(clip_check.whole_line_problem(self.LOOP_LINE, self.LOOP_HEARD, 42.1, "Russian"),
                         "repeats words")

    def test_inserted_junk_word_fails(self):
        self.assertEqual(clip_check.whole_line_problem(self.JUNK_LINE, self.JUNK_HEARD, 11.9, "Russian"),
                         "extra words")

    def test_small_transcript_differences_pass(self):
        problem = clip_check.whole_line_problem
        # Whisper adds a preposition, hears a child's lisp as other words, or appends a sign-off.
        self.assertEqual(problem("Это было лучшим сравнением, которое пришло Кеннету в голову.",
                                 "Это было лучшим сравнением, которое пришло к Кеннету в голову.", 5.0, "Russian"), "")
        self.assertEqual(problem("Яя спит. Мама сисяс пьиет. Я озьна бить тут.",
                                 "Яя спит, мама сися спит, Я ось набить тут.", 7.1, "Russian"), "")
        self.assertEqual(problem(self.LINE, self.LINE + " Спасибо.", 14.0, "Russian"), "")

    # Real Drama 3 render of chunk 911 of example1.txt, cut by the server after "мягким": the clip
    # reads the first sentence twice, Whisper writes it once, so only the two dropped words show.
    DROP_LINE = 'Черноволосый мужчина, представленный как Баленн-дит-Варес, отозвался мягким тихим голосом. Но улыбка была как у злого пса.'
    DROP_HEARD = 'Черноволосый мужчина, представленный как Бален Дит Варес, отозвался мягким. Но улыбка была как у злого пса.'

    def test_dropped_phrase_inside_the_line_fails(self):
        self.assertEqual(clip_check.whole_line_problem(self.DROP_LINE, self.DROP_HEARD, 15.0, "Russian"),
                         "misses words")

    def test_unwritten_laughter_and_joined_name_pass(self):
        # Real passing renders (chunks 784 and 489): Whisper writes no laughter and hears a
        # hyphenated invented name as one word.
        problem = clip_check.whole_line_problem
        self.assertEqual(problem(
            'Местные быстро смекнули, прямо с неба падает добро, которое не исчезнет, вот так то. Много животных было… ха–ха–ха… присвоено. Это была настоящая гонка – кто окажется быстрее: мы или ближайший горожанин.',
            'Местные быстро смекнули. Прямо с неба падает добро, которое не исчезнет. Вот так-то. Много животных было присвоено. Это была настоящая гонка. Кто окажется быстрее? Мы или ближайший горожанин?',
            15.0, "Russian"), "")
        self.assertEqual(problem(
            'Берения–кас–Онелль преждевременно рожает. Должна быть двойня, трудные роды. Когда умерла старая Вельда, я стала акушеркой в этом городе, от племянницы чародея другого и не ждали.',
            'Берения Касанель преждевременно рожает. Должна быть двойня. Трудные роды. Когда умерла старая Вельда, я стала акушеркой в этом городе. От племянницы-чародея другого и не ждали.',
            14.0, "Russian"), "")

    def test_other_word_boundaries_pass_but_junk_spoken_into_them_fails(self):
        # Real complete renders of example1.txt that failed before: a word glued in the book,
        # "не правда" heard as one word, an invented name heard as two, a heading that lost its line break.
        problem = clip_check.whole_line_problem
        self.assertEqual(problem("Он наполовинуподнял руку с оружием, прежде чем Диоклетиан встал перед ним:",
                                 "Он наполовину поднял руку с оружием, прежде чем Диоклетиан встал перед ним.",
                                 6.0, "Russian"), "")
        self.assertEqual(problem("Не правда. Ты плакал ночью, когда умерла твоя мать. Ты просто не помнишь.",
                                 "Неправда. Ты плакал ночью, когда умерла твоя мать. Ты просто не помнишь.",
                                 6.0, "Russian"), "")
        self.assertEqual(problem("Чжаньмадао покачал головой:", "Джань Мадао покачал головой.", 3.0, "Russian"), "")
        self.assertEqual(problem(
            "Глава 23РАССВЕТ. ПРИЧИНА ПРОСВЕЩЕНИЯ. КОГДА ОСТАНУТСЯ ТОЛЬКО ПЕПЕЛ И ПЫЛЬ",
            "Глава двадцать третья. Рассвет. Причина просвещения. Когда останутся только пепел и пыль.",
            8.0, "Russian"), "")
        self.assertEqual(problem("Чжаньмадао покачал головой и отвернулся к окну.",
                                 "Кхем Джань Мадао покачал головой и отвернулся к окну.", 4.0, "Russian"),
                         "extra words")
        self.assertEqual(problem("Он наполовинуподнял руку с оружием, прежде чем Диоклетиан встал перед ним:",
                                 "Он наполовину ааам поднял руку с оружием, прежде чем Диоклетиан встал перед ним.",
                                 6.0, "Russian"), "extra words")

    def test_whole_check_hears_the_whole_clip(self):
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out)
        path = os.path.join(out, "clip.wav")
        sf.write(path, np.zeros(16000 * 14, dtype=np.float32), 16000)
        with mock.patch.object(ref_check, "transcribe", return_value=self.LINE) as transcribe:
            self.assertEqual(clip_check.check_clip(path, self.LINE, "Russian", whole=True), (True, self.LINE, ""))
        self.assertEqual(transcribe.call_count, 1)
        self.assertIsNone(transcribe.call_args.kwargs.get("last_seconds"))

    def test_tail_check_reports_its_reason(self):
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out)
        path = os.path.join(out, "clip.wav")
        sf.write(path, np.zeros(16000 * 14, dtype=np.float32), 16000)
        with mock.patch.object(ref_check, "transcribe", return_value="Между некоторыми до сих пор"):
            self.assertEqual(clip_check.check_clip(path, self.LINE, "Russian"),
                             (False, "Между некоторыми до сих пор", "ends early"))


def _request(text, direction="", traits="", seed=3):
    return render_request.RenderRequest(text, direction, traits, seed, "voice")


class _Engine:
    """Writes a short tone for every request; drop_last leaves the last batch item unreported.
    line_by_line reports each batch item through on_item, then calls after_item, as Drama 3 does.
    `config` is always that of the config file."""
    config = property(lambda self: config_store.effective(paths.config_path()))

    def __init__(self, drop_last=False):
        self.drop_last = drop_last
        self.line_by_line = False
        self.after_item = lambda uid: None

    def reference_error(self, speaker, voice_config):
        return None

    def generate_voice(self, request, speaker, voice_config, output_path):
        sf.write(output_path, np.full(2400, 1000, dtype=np.int16), 24000)
        return True

    def generate_batch(self, chunks, voice_config, output_dir, on_item=None):
        done = chunks[:-1] if self.drop_last else chunks
        for c in done:
            self.generate_voice(c["request"], c["speaker"], voice_config,
                                os.path.join(output_dir, f"temp_batch_{c['uid']}.wav"))
            if self.line_by_line and on_item:
                on_item(c["uid"])
                self.after_item(c["uid"])
        return {"completed": [c["uid"] for c in done], "failed": []}


class _RecordingEngine(_Engine):
    """_Engine that records the texts and the sources of the seeds of every batch call."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def generate_batch(self, chunks, voice_config, output_dir, on_item=None):
        self.calls.append(([c["request"].text for c in chunks], {c["request"].seed_source for c in chunks}))
        return super().generate_batch(chunks, voice_config, output_dir, on_item)


class RoutingTests(unittest.TestCase):
    """routing: the engine, language, input budget and clip check of a voice, and every caller that asks it."""

    def setUp(self):
        self.root = _fresh_data_dir(self)
        self.config = os.path.join(self.root, "config.json")
        env = mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": self.config})
        env.start()
        self.addCleanup(env.stop)
        with open(os.path.join(self.root, "ref.wav"), "wb") as f:
            f.write(b"x")
        self.voices = {"CLONE": {"type": "clone", "ref_audio": "ref.wav", "ref_text": "Ref."},
                       "CUSTOM": {"type": "custom", "voice": "Ryan"}}

    def refused(self, speaker, voices, **tts_cfg):
        """The RouteError for `speaker`, which must name it."""
        with self.assertRaises(routing.RouteError) as caught:
            routing.resolve(speaker, voices, _settings(**tts_cfg))
        self.assertEqual(caught.exception.speaker, speaker)
        self.assertIn(speaker, str(caught.exception))
        self.assertIn(caught.exception.reason, str(caught.exception))
        return caught.exception.reason

    def project(self, speakers=("CUSTOM", "CLONE"), **tts_cfg):
        """A ProjectManager on the voices of setUp with a line of each of these speakers."""
        utils.atomic_json_write({"tts": tts_cfg}, self.config)
        utils.atomic_json_write(self.voices, os.path.join(self.root, "voice_config.json"))
        utils.atomic_json_write([{"speaker": s, "text": f"This is line number {n}.", "instruct": ""}
                                 for n, s in enumerate(speakers)], os.path.join(self.root, "annotated_script.json"))
        pm = project.ProjectManager(self.root)
        pm.engine = _RecordingEngine()
        pm.load_chunks()
        return pm

    def renders(self, pm, indices):
        """{name: call} of every way ProjectManager renders these lines."""
        return {"line": lambda: [pm.generate_chunk_audio(uid_at(pm, i)) for i in indices],
                "parallel": lambda: pm.generate_chunks_parallel(uids_at(pm, indices), 2),
                "batch": lambda: pm.generate_chunks_batch(uids_at(pm, indices), 4),
                "halves": lambda: pm.generate_chunks_batch(uids_at(pm, indices), 4, attempt=1, split_parts=True)}

    def test_four_routes(self):
        drama3 = dict(engine="drama3", sends_traits=False, provider="audiocpp:http://127.0.0.1:8035", max_input_chars=300,
                      check="whole_line", model_id="drama-3", max_ref_seconds=30.0)
        qwen = dict(engine="qwen_base", sends_traits=False, one_seed_per_call=True, provider="local", max_input_chars=None, check="ending",
                    model_id="Qwen/Qwen3-TTS-12Hz-1.7B-Base")
        for language in ("English", "Russian"):
            for clone_engine, expected in (("drama3", drama3), ("qwen", qwen)):
                with self.subTest(language=language, clone_engine=clone_engine):
                    route = routing.resolve("CLONE", self.voices, _settings(language, clone_engine=clone_engine))
                    self.assertEqual(route, routing.Route(language=language, **expected))
                    # After a restart of the app, which reads the saved settings.
                    config_store.save(self.config, {"language": language, "tts": {"clone_engine": clone_engine}})
                    settings = project.ProjectManager(self.root).engine_and_settings()[1]
                    self.assertEqual(routing.resolve("CLONE", self.voices, settings), route)

    def test_language_and_engine_switch_independently(self):
        def saved(partial):
            route = routing.resolve("CLONE", self.voices, config_store.save(self.config, partial).model_dump())
            return route.language, route.engine
        self.assertEqual(saved({"language": "English"}), ("English", "drama3"))
        self.assertEqual(saved({"tts": {"clone_engine": "qwen"}}), ("English", "qwen_base"))
        self.assertEqual(saved({"language": "Russian"}), ("Russian", "qwen_base"))
        self.assertEqual(saved({"tts": {"clone_engine": "drama3"}}), ("Russian", "drama3"))

    def test_routes_of_the_other_voice_types(self):
        for clone_engine in ("drama3", "qwen"):
            custom = routing.resolve("CUSTOM", self.voices, _settings(clone_engine=clone_engine))
            self.assertEqual(custom, routing.Route("qwen_custom", "local", "Russian", None, "ending",
                                                   "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice", default_direction="neutral",
                                                   one_seed_per_call=True))

    def test_route_of_voice_design(self):
        self.assertEqual(routing.design_route(_settings("English")), routing.Route(
            "qwen_design", "audiocpp:http://127.0.0.1:8036", "English", None, "ending", "qwen3-tts-voicedesign"))
        self.assertEqual(routing.design_route(_settings(voice_design_engine="pytorch")), routing.Route(
            "qwen_design", "local", "Russian", None, "ending", "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"))

    def test_deferred_voice_type_is_refused(self):
        for voice_type in ("lora", "builtin_lora", "external", "unknown", ["custom"]):
            with self.subTest(voice_type):
                reason = self.refused("A", {"A": {"type": voice_type, "voice": "Ryan", "adapter_path": "x"}})
                self.assertIn(f"{voice_type} is not available in this release", reason)
        for voices in ({}, {"A": {}}, {"A": {"type": "custom"}}, {"A": {"type": "custom", "voice": None}},
                       {"A": {"voice": "Ryan"}}):
            with self.subTest(voices=voices):
                self.assertIn("no voice", self.refused("A", voices))
        self.assertEqual(self.refused("A", {"A": {"type": "design", "description": "Male, low."}}),
                         "Design a reference and save it as a clone voice.")

    def test_missing_reference_is_refused(self):
        whole = self.voices["CLONE"]
        for change, expected in (({"ref_audio": None}, "no reference"), ({"ref_text": ""}, "no reference"),
                                 ({"ref_audio": "gone.wav"}, "gone.wav")):
            with self.subTest(change):
                self.assertIn(expected, self.refused("A", {"A": {**whole, **change}}))

    def test_aliases_lead_to_the_voice(self):
        voices = {**self.voices, "A": {"alias_of": "B", "type": "custom", "voice": "Ryan"}, "B": {"alias": "CLONE"},
                  "SELF": {"alias_of": "SELF", "type": "custom", "voice": "Ryan"}, "BLANK": {"alias_of": " "},
                  "ONE": {"alias_of": "TWO"}, "TWO": {"alias_of": "ONE"}, "LOST": {"alias_of": "NOBODY"},
                  **{f"L{n}": {"alias_of": f"L{n + 1}"} for n in range(20)}, "L20": self.voices["CUSTOM"]}
        for speaker, canonical in (("A", "CLONE"), ("CLONE", "CLONE"), ("SELF", "SELF"), ("BLANK", "BLANK"),
                                   ("LOST", "NOBODY"), ("unknown", "unknown"), ("L0", "L20")):
            self.assertEqual(routing.canonical_speaker(speaker, voices), canonical)
            self.assertEqual(routing.canonical_speaker(f" {speaker}\n", voices), canonical)
        self.assertEqual(routing.canonical_speaker("X", {"X": {"alias_of": " CLONE "}}), "CLONE")
        self.assertEqual(routing.resolve("A", voices, _settings()).engine, "drama3")
        self.assertIn("NOBODY", self.refused("LOST", voices))
        reason = self.refused("ONE", voices)
        self.assertIn("ONE -> TWO -> ONE", reason)

    def test_an_alias_chain_has_one_voice_however_it_is_rendered(self):
        self.voices.update({"A": {"alias_of": "B", "type": "custom", "voice": "Serena"}, "B": {"alias_of": "C"},
                            "C": {"type": "custom", "voice": "Ryan"}})
        for name in self.renders(None, []):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                pm, used = self.project(["A", "B", "C"], check_clips=False), []

                def generate_voice(request, speaker, voice_config, output_path):
                    used.append((speaker, routing.resolve(speaker, voice_config, pm.engine.config).engine))
                    return _Engine.generate_voice(pm.engine, request, speaker, voice_config, output_path)
                with mock.patch.object(pm.engine, "generate_voice", generate_voice):
                    self.renders(pm, [0, 1, 2])[name]()
                self.assertEqual(set(used), {("C", "qwen_custom")})
                self.assertEqual({c["status"] for c in pm.load_chunks()}, {"done"})
                os.remove(pm.chunks_path)

    def test_routing_loads_no_engine(self):
        loaded = subprocess.run([sys.executable, "-c", "import routing, sys; print(*sys.modules)"], cwd=paths.APP_DIR,
                                capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual({"torch", "tts", "qwen_tts", "drama3_tts", "audiocpp_design"} & set(loaded), set())

    def test_only_what_changes_the_sound_is_signed(self):
        pm = self.project()
        chunks = {s: {"speaker": s, "text": "Да.", "instruct": "Sad."} for s in self.voices}

        def changed(**tts_cfg):
            """The speakers whose signature these settings change."""
            return [s for s, c in chunks.items() if pm.render_signature(c, self.voices, _settings())
                    != pm.render_signature(c, self.voices, _settings(**tts_cfg))]
        self.assertEqual(changed(drama3_url="http://x:1", voice_design_url="http://x:2", drama3_max_input_chars=100,
                                 check_clips=False, max_chunk_chars=100, parallel_workers=2), [])
        self.assertEqual(changed(voice_design_model="other", voice_design_engine="pytorch"), [])
        self.assertEqual(changed(language="English"), ["CLONE", "CUSTOM"])
        self.assertEqual(changed(clone_engine="qwen"), ["CLONE"])
        self.assertEqual(changed(drama3_model="other"), ["CLONE"])
        self.assertEqual(changed(clone_instruct_mode="reference_only"), ["CLONE"])

    def test_a_label_with_outer_spaces_has_the_signature_of_its_speaker(self):
        pm = self.project()
        plain, stray = ({"speaker": s, "text": "Да.", "instruct": "Sad."} for s in ("CLONE", " CLONE "))
        self.assertEqual(pm.render_signature(stray, self.voices, _settings()),
                         pm.render_signature(plain, self.voices, _settings()))

    def test_the_signature_reads_the_reference_that_is_rendered(self):
        """The file whose existence the route checks and the engine sends: in the data root."""
        pm = project.ProjectManager(tempfile.mkdtemp(dir=self.root))
        chunk = {"speaker": "CLONE", "text": "Да.", "instruct": "Sad."}
        before = pm.render_signature(chunk, self.voices, _settings())
        utils.atomic_json_write(self.voices, pm.voice_config_path)
        tag = pm.chunks_tag()
        with open(os.path.join(self.root, "ref.wav"), "wb") as f:
            f.write(b"another clip")
        self.assertNotEqual(pm.render_signature(chunk, self.voices, _settings()), before)
        self.assertNotEqual(pm.chunks_tag(), tag)

    def test_language_change_makes_clips_stale(self):
        pm = self.project(self.voices, check_clips=False)
        with contextlib.redirect_stdout(io.StringIO()):
            pm.generate_chunks_batch(uids_at(pm, [0, 1]), 2)
        self.assertEqual([c["status"] for c in pm.refresh_stale()], ["done"] * 2)
        config_store.save(self.config, {"language": "English"})
        self.assertEqual([c["status"] for c in pm.refresh_stale()], ["pending"] * 2)

    def test_a_clip_without_a_route_is_not_current(self):
        for name, change in (("voice", {"type": "lora"}), ("reference", {"ref_audio": "gone.wav"})):
            with self.subTest(name):
                pm = self.project(["CLONE"], check_clips=False)
                with contextlib.redirect_stdout(io.StringIO()):
                    pm.generate_chunks_batch(uids_at(pm, [0]), 1)
                utils.atomic_json_write({"CLONE": {**self.voices["CLONE"], **change}}, pm.voice_config_path)
                uid = uid_at(pm, 0)
                pm.update_chunk(uid, {"text": "Changed."})
                self.assertEqual(pm.update_chunk(uid, {"text": "This is line number 0."})["status"], "pending")
                self.assertEqual(pm.lines_made_stale(_settings()), {"rendered_lines": 0, "stale_lines": 0})
                utils.atomic_json_write(self.voices, pm.voice_config_path)
                os.remove(pm.chunks_path)

    def test_check_policy_follows_the_route(self):
        for name in self.renders(None, []):
            for clone_engine, expected in (("drama3", {"CUSTOM": False, "CLONE": True}),
                                           ("qwen", {"CUSTOM": False, "CLONE": False})):
                pm = self.project(clone_engine=clone_engine)
                heard = {}

                def check(path, text, language, whole):
                    heard[["CUSTOM", "CLONE"][int(text.rstrip(".")[-1])]] = whole
                    return True, text, ""
                pm.clip_checker = clip_check.ClipChecker(pm._apply_check_result, check_fn=check)
                for when, call in {
                        "render": self.renders(pm, [0, 1])[name],
                        "restart": lambda: pm.resume_interrupted_checks(),
                        "check clips": lambda: pm.check_existing_clips()}.items():
                    with self.subTest(render=name, when=when, clone_engine=clone_engine), \
                            contextlib.redirect_stdout(io.StringIO()):
                        heard.clear()
                        call()
                        pm.clip_checker.wait()
                        self.assertEqual(heard, expected)
                        pm.save_check_results()
                        change_lines(pm, {c["uid"]: {"status": "checking", "check": None}
                                                  for c in pm.load_chunks()})
                os.remove(pm.chunks_path)

    def test_an_unfinished_check_without_a_route_is_dropped(self):
        pm = self.project(["CLONE"])
        change_lines(pm, {pm.load_chunks()[0]["uid"]: {"status": "checking", "audio_path": "voicelines/x.wav"}})
        utils.atomic_json_write({}, pm.voice_config_path)
        self.assertEqual(pm.resume_interrupted_checks(), 0)
        self.assertEqual(pm.load_chunks()[0]["status"], "done")
        self.assertEqual(pm.refresh_stale()[0]["status"], "pending")

    def test_a_failed_write_keeps_the_waiting_checks(self):
        pm = self.project(["CLONE"], check_clips=False)
        uid = pm.load_chunks()[0]["uid"]
        change_lines(pm, {uid: {"status": "checking", "audio_path": "voicelines/x.wav"}})
        with mock.patch("project.atomic_json_write", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                pm.resume_interrupted_checks()
        pm._resume_waiting_checks()
        self.assertEqual(pm.load_chunks()[0]["status"], "done")

    def test_a_line_without_a_route_fails_with_the_reason(self):
        """Its voice was changed after the request was accepted. The engine never sees the line."""
        for name in self.renders(None, []):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                pm = self.project(["CUSTOM", "NOBODY", "CLONE"], check_clips=False)
                asked = []
                pm.engine.generate_voice = lambda request, speaker, *args: (
                    asked.append(speaker), _Engine.generate_voice(pm.engine, request, speaker, *args))
                self.renders(pm, [0, 1, 2])[name]()
                chunks = pm.load_chunks()
                self.assertEqual([c["status"] for c in chunks], ["done", "error", "done"])
                self.assertIn("NOBODY: no voice", chunks[1]["error"])
                self.assertEqual(set(asked), {"CUSTOM", "CLONE"})
                # The reason goes when the line has a clip.
                utils.atomic_json_write({**self.voices, **_custom_voices("NOBODY")}, pm.voice_config_path)
                self.renders(pm, [1])[name]()
                self.assertEqual([(c["status"], c["error"]) for c in pm.load_chunks()], [("done", None)] * 3)
                os.remove(pm.chunks_path)

    def test_a_failed_render_keeps_its_reason(self):
        for name in ("line", "batch"):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()) as log:
                _write_tone(os.path.join(self.root, "ref.wav"))
                pm = self.project(["CLONE"], drama3_url="http://127.0.0.1:1")
                pm.engine = None
                with mock.patch.object(tts.TTSEngine, "_load_model", side_effect=AssertionError("a Qwen model was loaded")):
                    self.renders(pm, [0])[name]()
                chunk = pm.load_chunks()[0]
                self.assertEqual(chunk["status"], "error")
                self.assertIn("start it", chunk["error"])
                self.assertIn("start it", log.getvalue())
                os.remove(pm.chunks_path)

    def test_engine_renders_each_line_by_its_route(self):
        voices = {**self.voices, "LORA": {"type": "lora", "adapter_path": "x"},
                  "DESIGN": {"type": "design", "description": "Male, low."}}
        engine = tts.TTSEngine(_settings())
        used = []

        def batch(name):
            return lambda chunks, *args: (used.append((name, [c["speaker"] for c in chunks])),
                                          {"completed": [c["uid"] for c in chunks], "failed": []})[1]
        with (mock.patch.object(engine, "_local_batch_custom", batch("custom")),
              mock.patch.object(engine, "_drama3_batch_clone", batch("drama3")),
              mock.patch.object(engine, "_local_batch_clone", batch("base")),
              mock.patch.object(engine, "_local_batch_lora", batch("lora")),
              mock.patch.object(engine, "generate_voice_design", lambda *args, **kwargs: used.append(("design", args))),
              contextlib.redirect_stdout(io.StringIO())):
            result = engine.generate_batch([{"uid": n, "speaker": s, "request": _request(s)}
                                            for n, s in enumerate([*voices, "NOBODY"])], voices, self.root)
        self.assertEqual(sorted(used), [("custom", ["CUSTOM"]), ("drama3", ["CLONE"])])
        self.assertEqual(sorted(result["completed"]), [0, 1])
        self.assertEqual([i for i, _ in result["failed"]], [2, 3, 4])
        self.assertEqual(result["failed"][1][1], "DESIGN: Design a reference and save it as a clone voice.")
        self.assertIn("NOBODY: no voice", result["failed"][2][1])
        for speaker in ("LORA", "NOBODY"):
            with self.assertRaises(routing.RouteError):
                engine.generate_voice(_request("x"), speaker, voices, os.path.join(self.root, "x.wav"))

    def test_no_code_path_picks_a_preset_for_a_voice_that_names_none(self):
        engine = tts.TTSEngine(_settings())
        client = mock.Mock(**{"predict.side_effect": AssertionError("the server was asked")})
        chunk = {"uid": 0, "speaker": "A", "text": "One.", "instruct": "", "request": _request("One.")}
        with (mock.patch.object(engine, "_init_external", return_value=client),
              mock.patch.object(engine, "_init_local_custom", side_effect=AssertionError("the model was loaded")),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            for name, call in {
                    "external": lambda: engine._sequential_custom([chunk], {"A": {"type": "custom"}}, self.root),
                    "batch": lambda: engine.generate_batch([chunk], {"A": {"type": "custom"}}, self.root)}.items():
                with self.subTest(name):
                    result = call()
                    self.assertEqual((result["completed"], [i for i, _ in result["failed"]]), ([], [0]))
        self.assertEqual(client.predict.call_count, 0)

    def test_a_render_signs_with_the_settings_of_its_engine(self):
        """Settings that are saved while a render takes its engine: the route, the signature and the clip are those
        of the engine's settings, so what it made with the old ones is not the line's."""
        for name in self.renders(None, []):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                pm = self.project(["CLONE"], check_clips=False)
                pm.engine = None
                used, saves = [], []

                class Engine(_Engine):
                    def __init__(self, config):
                        super().__init__()
                        self.made_from = config

                    config = property(lambda self: self.made_from)

                    def generate_voice(self, *args):
                        used.append(self.made_from)
                        return super().generate_voice(*args)

                def load_config(read=pm._load_config):
                    """The settings; they are saved with another engine as soon as they were read."""
                    config = read()
                    if not saves:
                        saves.append(threading.Thread(target=pm.reset_engine, args=(
                            lambda: config_store.save(self.config, {"tts": {"clone_engine": "qwen"}}),)))
                        saves[0].start()
                        saves[0].join(0.3)
                    return config
                with mock.patch.object(project, "TTSEngine", Engine), mock.patch.object(pm, "_load_config", load_config):
                    self.renders(pm, [0])[name]()
                saves[0].join(5)
                chunk = pm.load_chunks()[0]
                self.assertEqual(([c["tts"]["clone_engine"] for c in used], chunk["status"], chunk["audio_path"]),
                                 (["drama3"] if name == "line" else [], "pending", None))
                self.assertEqual(os.listdir(pm.voicelines_dir), [])
                with mock.patch.object(project, "TTSEngine", Engine):
                    self.renders(pm, [0])[name]()
                chunk = pm.load_chunks()[0]
                self.assertEqual(chunk["render_sig"], pm.render_signature(chunk, self.voices, used[-1]))
                shutil.rmtree(pm.voicelines_dir)
                os.makedirs(pm.voicelines_dir)
                self.assertEqual(config_store.load(self.config).tts.clone_engine, "qwen")
                self.assertEqual(pm.engine_and_settings()[1]["tts"]["clone_engine"], "qwen")
                os.remove(pm.chunks_path)

    def test_an_edited_config_file_gets_a_new_engine(self):
        pm = self.project()
        pm.engine = None
        with contextlib.redirect_stdout(io.StringIO()):
            engine, settings = pm.engine_and_settings()
            self.assertIs(pm.engine_and_settings()[0], engine)
            utils.atomic_json_write({"tts": {"clone_engine": "qwen"}}, self.config)
            new, changed = pm.engine_and_settings()
        self.assertIsNot(new, engine)
        self.assertEqual((settings["tts"]["clone_engine"], changed["tts"]["clone_engine"], new.config),
                         ("drama3", "qwen", changed))


class _CapturedRequests:
    """The clients and models of a real TTSEngine, which write a short tone. `sent`: what each line was rendered
    from, as (text, instruct, seed)."""

    def __init__(self, engine):
        import torch
        self.sent, self.calls, self._seed = [], 0, None
        self.patches = [
            mock.patch.object(engine, "_drama3", self),
            mock.patch.object(engine, "_init_local_custom", lambda: self),
            mock.patch.object(engine, "_init_local_clone", lambda: self),
            mock.patch.object(engine, "_get_clone_prompt", lambda *a: [types.SimpleNamespace(ref_code=None, ref_text="")]),
            mock.patch.object(engine, "_estimate_max_batch_size", lambda *a, **k: 10),
            mock.patch.object(engine, "_warmup_needed", False),
            mock.patch.object(torch, "manual_seed", self._set_seed)]

    def __enter__(self):
        for patch in self.patches:
            patch.start()
        return self

    def __exit__(self, *error):
        for patch in self.patches:
            patch.stop()

    def _set_seed(self, seed):
        self._seed = seed

    def probe_reference(self, path, text):
        pass

    def synthesize(self, tts_input, ref_audio_path, ref_text, seed, output_path):
        self.calls += 1
        self.sent.append((tts_input, "", seed))
        _write_tone(output_path)

    @staticmethod
    def _tokenize_texts(texts):
        return [t.removeprefix("<|im_start|>user\n").removesuffix("<|im_end|>\n") for t in texts]

    def _generate(self, text, instructs):
        self.calls += 1
        texts = [text] if isinstance(text, str) else text
        self.sent += [(t, i or "", self._seed) for t, i in zip(texts, instructs or [""] * len(texts))]
        self._seed = None
        return [np.full(2400, 0.1, dtype=np.float32) for _ in texts], 24000

    def generate_custom_voice(self, text, instruct, **kwargs):
        return self._generate(text, [instruct] if isinstance(instruct, str) else instruct)

    def generate_voice_clone(self, text, instruct_ids=None, **kwargs):
        return self._generate(text, instruct_ids)


class RenderRequestTests(unittest.TestCase):
    """What the engines get for a line, however it is rendered."""
    LINE = "Он шел домой. Было уже темно."
    HALVES = ["Он шел домой.", "Было уже темно."]

    def setUp(self):
        self.root = _fresh_data_dir(self)
        self.config = os.path.join(self.root, "config.json")
        env = mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": self.config})
        env.start()
        self.addCleanup(env.stop)
        _write_tone(os.path.join(self.root, "ref.wav"))
        self.clone = {"type": "clone", "ref_audio": "ref.wav", "ref_text": "Ref.", "character_style": "Male, low."}

    def rendered(self, voices, rows, how, **tts_cfg):
        """Render `rows` [(speaker, text, instruct)] by the button `how`: (what was sent, the lines, calls of the engine)."""
        utils.atomic_json_write({"language": "Russian", "tts": {"check_clips": False, **tts_cfg}}, self.config)
        utils.atomic_json_write(voices, os.path.join(self.root, "voice_config.json"))
        pm = project.ProjectManager(self.root)
        pm.save_chunks([{"id": n, "uid": f"u{n}", "speaker": s, "text": t, "instruct": i, "status": "pending", "audio_path": None}
                        for n, (s, t, i) in enumerate(rows)])
        uids = [f"u{n}" for n in range(len(rows))]
        with contextlib.redirect_stdout(io.StringIO()):
            engine, _ = pm.engine_and_settings()
            with _CapturedRequests(engine) as captured:
                {"line": lambda: [pm.generate_chunk_audio(uid) for uid in uids],
                 "parallel": lambda: pm.generate_chunks_parallel(uids, 1),
                 "batch": lambda: pm.generate_chunks_batch(uids, 4),
                 "retry": lambda: pm.generate_chunks_batch(uids, 4, attempt=1),
                 "halves": lambda: pm.generate_chunks_batch(uids, 4, attempt=1, split_parts=True)}[how]()
        lines = pm.load_chunks()
        self.assertEqual([(c["status"], c.get("error")) for c in lines], [("done", None)] * len(rows))
        return captured.sent, lines, captured.calls

    def test_every_button_sends_the_same_request(self):
        """The three modes of clones, preset voices, an alias, a line without a direction."""
        custom = {"type": "custom", "voice": "Ryan", "character_style": "Old, hoarse."}
        both, line, nothing = "line_and_traits", "line_only", "reference_only"
        drama3 = lambda direction: (lambda text: (f"[{direction}] {text}" if direction else text, ""))
        qwen = lambda instruct: (lambda text: (text, instruct))
        cases = [
            ("drama3", both, self.clone, "Sad.", drama3("sad; male, low")), ("drama3", both, self.clone, "", drama3("male, low")),
            ("drama3", line, self.clone, "Sad.", drama3("sad")), ("drama3", nothing, self.clone, "Sad.", drama3("")),
            ("qwen", both, self.clone, "Sad.", qwen("Sad. Male, low.")), ("qwen", both, self.clone, "", qwen("Male, low.")),
            ("qwen", line, self.clone, "Sad.", qwen("Sad.")), ("qwen", nothing, self.clone, "Sad.", qwen("")),
            *(("drama3", mode, custom, "Sad.", qwen("Sad. Old, hoarse.")) for mode in (both, line, nothing)),
            ("drama3", line, custom, "", qwen("neutral Old, hoarse.")),
            ("drama3", line, {**custom, "character_style": "", "default_style": "Calm."}, "Sad.", qwen("Sad. Calm.")),
            ("drama3", line, {"type": "custom", "voice": "Ryan"}, "", qwen("neutral"))]
        for engine, mode, voice, instruct, expected in cases:
            voices = {"A": {**voice, "seed": 3}, "ALIAS": {"alias_of": "A"}}
            for how in ("line", "parallel", "batch", "retry", "halves"):
                with self.subTest(engine=engine, mode=mode, type=voice["type"], instruct=instruct, how=how):
                    sent, _, _ = self.rendered(voices, [("ALIAS", self.LINE, instruct)], how, clone_engine=engine,
                                               clone_instruct_mode=mode)
                    self.assertEqual(sorted(s[:2] for s in sent),
                                     sorted(expected(text) for text in (self.HALVES if how == "halves" else [self.LINE])))
                    if how in ("line", "parallel", "batch"):
                        self.assertEqual({s[2] for s in sent}, {3})

    def test_the_seed_of_a_line_and_its_record(self):
        """The voice's, else the batch's, else a drawn one; a retry draws a new one. The line says which."""
        custom = {"type": "custom", "voice": "Ryan"}
        for engine, voice in (("drama3", self.clone), ("qwen", self.clone), ("drama3", custom)):
            for own, batch, seed, source in ((3, 5, 3, "voice"), (0, 5, 0, "voice"), (3, None, 3, "voice"), (-1, 5, 5, "batch"),
                                             (None, 0, 0, "batch"), (-1, None, None, "random"), (None, -1, None, "random")):
                voices = {"A": {**voice, **({} if own is None else {"seed": own})}}
                for how in ("line", "parallel", "batch", "retry", "halves"):
                    with self.subTest(engine=engine, type=voice["type"], own=own, batch=batch, how=how):
                        sent, [line], _ = self.rendered(voices, [("A", self.LINE, "")], how, clone_engine=engine, batch_seed=batch)
                        retry = how in ("retry", "halves")
                        self.assertEqual({s[2] for s in sent}, {line["clip_seed"]})
                        self.assertEqual(line["clip_seed_source"], "retry" if retry else source)
                        self.assertNotIn("seed", line)
                        if seed is None or retry:
                            self.assertTrue(5 < line["clip_seed"] < 2 ** 31)
                        else:
                            self.assertEqual(line["clip_seed"], seed)

    def test_lines_that_one_call_renders_have_one_seed(self):
        """Random seeds do not break the batches of Qwen; another seed of a voice needs a call of its own."""
        rows = [(s, f"Строка {n}.", "") for n, s in enumerate("AABBC")]
        custom = {"type": "custom", "voice": "Ryan"}
        voices = {"A": custom, "B": {**custom, "voice": "Serena"}, "C": {**custom, "seed": 7}}
        sent, lines, calls = self.rendered(voices, rows, "batch", sub_batch_enabled=False, parallel_workers=5)
        by_text = {s[0]: s[2] for s in sent}
        self.assertEqual([by_text[c["text"]] for c in lines], [c["clip_seed"] for c in lines])
        # batch_size 4 of `rendered`: the lines 0-3 share a drawn seed, the last one has its own call.
        self.assertEqual((len({c["clip_seed"] for c in lines[:4]}), lines[4]["clip_seed"], calls), (1, 7, 2))
        sent, lines, _ = self.rendered({s: self.clone for s in "ABC"}, rows, "batch")
        self.assertEqual(len({c["clip_seed"] for c in lines}), 5)      # Drama 3 renders line by line

    ENGLISH = ("The road went on along the river, and nobody said a word for a long time. " * 7)[:488].strip() + "!"
    RUSSIAN = ("Дорога шла вдоль реки, и до́лго никто не говорил ни слова [так было всегда]. " * 7).strip()
    HEADING = "ГЛАВА ПЕРВАЯ, в которой " + "отряд покидает город и отправляется на север " * 8 + "без проводника"

    def assert_segments(self, sent, line, text, direction="", budget=300):
        """The requests `sent` for the row `line` hold `text` word for word and fit the budget; the row has one clip."""
        parts = [request.removeprefix(direction) for request, _, _ in sent]
        self.assertTrue(all(request.startswith(direction) and len(request) <= budget for request, _, _ in sent), sent)
        self.assertEqual(" ".join(parts).split(), text.replace("[", "(").replace("]", ")").split())
        self.assertEqual(line["text"], text)
        self.assertEqual(os.listdir(os.path.join(self.root, "voicelines")), [os.path.basename(line["audio_path"])])
        self.assertAlmostEqual(sf.info(os.path.join(self.root, line["audio_path"])).duration,
                               0.1 * len(parts) + 0.3 * (len(parts) - 1), places=3)
        self.assertEqual([name for name in os.listdir(self.root) if name.startswith("temp_")], [])
        return parts

    def test_long_row_renders_as_segments(self):
        self.assertEqual(len(self.ENGLISH), 489)
        traits = {**self.clone, "character_style": "Male, low, " + "calm, " * 15 + "slow."}
        for text in (self.ENGLISH, self.RUSSIAN, self.HEADING):
            for voice, mode, direction in ((self.clone, "line_only", "[sad] "),
                                           (traits, "line_and_traits", f"[sad; m{traits['character_style'][1:-1]}] ")):
                segments = None
                for how in ("line", "parallel", "batch", "retry", "halves"):
                    with self.subTest(text[:9], mode=mode, how=how):
                        shutil.rmtree(os.path.join(self.root, "voicelines"), ignore_errors=True)
                        sent, [line], _ = self.rendered({"A": voice}, [("A", text, "Sad.")], how, clone_instruct_mode=mode)
                        parts = self.assert_segments(sent, line, text, direction)
                        segments = segments or parts
                        self.assertGreater(len(segments), 1)
                        self.assertEqual(len(parts), len(segments) * (2 if how == "halves" else 1))
                        self.assertEqual({seed for _, _, seed in sent}, {line["clip_seed"]})
                        if how != "halves":
                            self.assertEqual(parts, segments)
        # An engine without a limit gets the whole line.
        for how in ("line", "batch"):
            shutil.rmtree(os.path.join(self.root, "voicelines"))
            sent, _, _ = self.rendered({"A": self.clone}, [("A", self.ENGLISH, "Sad.")], how, clone_engine="qwen")
            self.assertEqual([text for text, _, _ in sent], [self.ENGLISH])

    def test_a_line_that_was_built_to_fit_is_one_segment(self):
        """chunk_text_limit and segments_for agree on what fits."""
        config, voices = _settings(clone_instruct_mode="line_and_traits"), {"A": self.clone}
        lines = project._LineRoutes(voices, config)
        for instruct in ("", "Sad.", "x" * 200, "x" * 238):
            entry = {"speaker": "A", "text": self.RUSSIAN * 3, "instruct": instruct}
            rows = project.group_into_chunks([entry], text_limit=project.chunk_text_limit(voices, config))
            self.assertGreater(len(rows), 4)
            for row in rows:
                self.assertEqual([request.text for request in lines.requests(row)], [row["text"]])

    def test_where_a_long_text_is_cut(self):
        for text, expected in (("One is here. Two is there, and three is not", ["One is here.", "Two is there,", "and three is not"]),
                               ("Alpha bravo, charlie delta echo", ["Alpha bravo,", "charlie delta echo"]),
                               ("Alpha bravo charlie is it so", ["Alpha bravo charlie", "is it so"]),
                               ("Он ушел далеко и он не был с ней", ["Он ушел далеко", "и он не был с ней"]),
                               ("Он не был с ней и не был один", ["Он не был с ней и не был", "один"]),
                               ("x" * 30, ["x" * 25, "x" * 5])):
            with self.subTest(text):
                self.assertEqual(render_request.split_long_text(text, 25), expected)
        # No piece without a word: an engine makes up sounds for one.
        self.assertEqual(render_request.split_long_text("Alpha bravo charlie delta. …", 26), ["Alpha bravo charlie", "delta. …"])
        self.assertEqual(render_request.split_in_two("Alpha. — —"), ["Alpha. — —"])

    def test_a_direction_that_leaves_no_room_fails_with_the_reason(self):
        """It became too long after the request was accepted."""
        long = "x" * 305
        for mode, instruct, style, advice in (("line_only", long, "", "at least 48 characters"),
                                              ("line_and_traits", "x" * 200, "y" * 100, "at least 45 characters"),
                                              ("line_and_traits", "Sad.", "y" * 290, "Line emotion only")):
            utils.atomic_json_write({"tts": {"clone_instruct_mode": mode, "check_clips": False}}, self.config)
            utils.atomic_json_write({"A": {**self.clone, "character_style": style}}, os.path.join(self.root, "voice_config.json"))
            for how in ("line", "parallel", "batch"):
                with self.subTest(mode=mode, how=how), contextlib.redirect_stdout(io.StringIO()):
                    pm = project.ProjectManager(self.root)
                    pm.save_chunks([{"id": n, "uid": f"u{n}", "speaker": "A", "text": "Да.", "instruct": i, "status": "pending",
                                     "audio_path": None} for n, i in enumerate((instruct, ""))])
                    pm.engine = _Engine()
                    {"line": lambda: [pm.generate_chunk_audio(uid) for uid in ("u0", "u1")],
                     "parallel": lambda: pm.generate_chunks_parallel(["u0", "u1"], 2),
                     "batch": lambda: pm.generate_chunks_batch(["u0", "u1"], 2)}[how]()
                    lines = pm.load_chunks()
                    self.assertEqual(lines[0]["status"], "error")
                    self.assertIn(advice, lines[0]["error"])
                    self.assertEqual(lines[1]["status"], "error" if len(style) > 262 else "done")
                    self.assertEqual([c["status"] for c in pm.refresh_stale()], [c["status"] for c in lines])
        # 40 characters are enough, one less is not.
        lines = project._LineRoutes({"A": self.clone}, _settings())
        row = {"speaker": "A", "text": "Да.", "instruct": "x" * 257}
        self.assertEqual(len(lines.requests(row)), 1)
        with self.assertRaises(routing.RouteError):
            lines.requests({**row, "instruct": "x" * 258})

    def test_the_route_says_what_a_voice_uses(self):
        for mode, used in (("line_and_traits", (True, True)), ("line_only", (True, False)), ("reference_only", (False, False))):
            for engine in ("drama3", "qwen"):
                route = routing.clone_route(_settings(clone_instruct_mode=mode, clone_engine=engine))
                self.assertEqual((route.sends_direction, route.sends_traits), used)
            route = routing.custom_route(_settings(clone_instruct_mode=mode))
            self.assertEqual((route.sends_direction, route.sends_traits), (True, True))


class CurrentClipTests(unittest.TestCase):
    """Which lines show as pending when something that made their clips changes."""

    def setUp(self):
        self.root = _fresh_data_dir(self)
        self.config = os.path.join(self.root, "config.json")
        env = mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": self.config})
        env.start()
        self.addCleanup(env.stop)
        for n, name in enumerate(("a.wav", "b.wav")):
            _write_tone(self.path(name), n)
        clone = {"type": "clone", "ref_text": "Ref.", "character_style": "Low."}
        self.voices = {"A": {**clone, "ref_audio": "a.wav"}, "B": {**clone, "ref_audio": "b.wav", "seed": 3},
                       "C": {"type": "custom", "voice": "Ryan"}, "A2": {"alias_of": "A"}}
        self.pm = project.ProjectManager(self.root)
        self.pm.engine = _Engine()
        self.pm.engine.reference_error = lambda *a: None

    def path(self, name):
        return os.path.join(self.root, name)

    def save(self, voices=None, **tts_cfg):
        utils.atomic_json_write({"language": "Russian", "tts": {"check_clips": False, **tts_cfg}}, self.config)
        utils.atomic_json_write(voices or self.voices, self.pm.voice_config_path)

    def render(self, texts=None):
        """A done line of each speaker, whose uid is that of its speaker."""
        self.save()
        self.pm.save_chunks([{"id": n, "uid": s, "speaker": s, "text": (texts or {}).get(s, f"Строка {s}."), "instruct": "Sad.",
                              "status": "pending", "audio_path": None} for n, s in enumerate(self.voices)])
        with contextlib.redirect_stdout(io.StringIO()):
            self.pm.generate_chunks_batch(list(self.voices), 4)
        self.assertEqual({c["status"] for c in self.pm.refresh_stale()}, {"done"})
        self.tag = self.pm.chunks_tag()

    def pending(self):
        """The lines that are not done; the page's next poll has to ask for them."""
        tag, rows = self.pm.chunks_tag(), self.pm.refresh_stale()
        self.assertLessEqual({c["status"] for c in rows}, {"done", "pending"})
        pending = " ".join(c["uid"] for c in rows if c["status"] != "done")
        self.assertFalse(pending and tag == self.tag)
        return pending

    def edited(self, speaker, **fields):
        return {**self.voices, speaker: {**self.voices[speaker], **fields}}

    def test_what_makes_a_clip_stale(self):
        for name, change, expected in (
                ("text", lambda: self.pm.update_chunk("A", {"text": "Другая."}), "A"),
                ("direction", lambda: self.pm.update_chunk("A", {"instruct": "Loud."}), "A"),
                ("the same direction", lambda: self.pm.update_chunk("A", {"instruct": " sad"}), ""),
                ("pause", lambda: self.pm.update_chunk("A", {"pause_after": 900}), ""),
                ("speaker with the same voice", lambda: self.pm.update_chunk("A", {"speaker": "A2"}), ""),
                ("seed of a voice", lambda: self.save(self.edited("A", seed=4)), "A A2"),
                ("seed of a voice becomes random", lambda: self.save(self.edited("B", seed=-1)), "B"),
                ("seed of the batch", lambda: self.save(batch_seed=9), "A C A2"),
                ("a random seed by another name", lambda: self.save(self.edited("A", seed=-1), batch_seed=-1), ""),
                ("preset voice", lambda: self.save(self.edited("C", voice="Aiden")), "C"),
                ("traits of a preset voice", lambda: self.save(self.edited("C", character_style="Old.")), "C"),
                ("traits that are not sent", lambda: self.save(self.edited("A", character_style="High.")), ""),
                ("traits are sent", lambda: self.save(clone_instruct_mode="line_and_traits"), "A B A2"),
                ("description", lambda: self.save(self.edited("A", description="x")), ""),
                ("transcript", lambda: self.save(self.edited("A", ref_text="Other.")), "A A2"),
                ("bytes of a reference", lambda: _write_tone(self.path("a.wav"), 7, 0.2), "A A2"),
                ("reference with other times", lambda: os.utime(self.path("a.wav"), (1, 1)), ""),
                ("reference with another name", lambda: (shutil.copy(self.path("a.wav"), self.path("c.wav")),
                                                         self.save(self.edited("A", ref_audio="c.wav"))), ""),
                ("model", lambda: self.save(drama3_model="drama-4"), "A B A2"),
                ("engine", lambda: self.save(clone_engine="qwen"), "A B A2"),
                ("address", lambda: self.save(drama3_url="http://127.0.0.1:9"), ""),
                ("checks and pauses", lambda: self.save(check_clips=True, check_retry_passes=1, pause_scene_break_ms=9), ""),
                ("input limit, all lines fit", lambda: self.save(drama3_max_input_chars=100), "")):
            with self.subTest(name):
                self.render()
                change()
                self.assertEqual(self.pending(), expected)
                _write_tone(self.path("a.wav"))

    def test_the_input_limit_counts_for_the_lines_that_it_cuts(self):
        self.render({"A": "Это длинная строка, которую нельзя прочитать за один раз. " * 3})
        self.save(drama3_max_input_chars=100)
        self.assertEqual(self.pending(), "A")

    def test_a_model_of_a_preset_voice(self):
        self.render()
        with mock.patch.object(routing, "QWEN_CUSTOM_MODEL", "Qwen/other"):
            self.assertEqual([c["uid"] for c in self.pm.refresh_stale() if c["status"] == "pending"], ["C"])

    def test_a_clip_of_a_drawn_seed_stays_current(self):
        self.render()
        self.pm.save_chunks([{**c, "clip_seed": 1, "clip_seed_source": "retry"} for c in self.pm.load_chunks()])
        self.assertEqual(self.pending(), "")

    def test_missing_and_damaged_clips(self):
        for name, damage in (("deleted", os.remove), ("without sound", lambda path: sf.write(path, np.zeros(0, dtype=np.int16), 24000)),
                             ("empty", lambda path: open(path, "wb").close()), ("another one", lambda path: _write_tone(path, 5, 0.3))):
            with self.subTest(name):
                self.render()
                clip = self.path(self.pm.load_chunks()[1]["audio_path"])
                self.assertEqual(self.pm.load_chunks()[1]["clip_bytes"], os.path.getsize(clip))
                damage(clip)
                self.assertEqual(self.pending(), "B")
                self.assertEqual([c["uid"] for c, _ in self.pm.export_plan()[1]], ["B"])
                self.assertEqual(self.pm.lines_made_stale(_settings(drama3_model="other")), {"rendered_lines": 3, "stale_lines": 2})
        self.render()
        os.remove(self.path(self.pm.load_chunks()[1]["audio_path"]))
        self.assertEqual([why for _, why in self.pm.export_plan()[1]], ["audio file missing"])

    def test_an_edit_that_is_undone_does_not_bring_a_damaged_clip_back(self):
        self.render()
        self.pm.update_chunk("A", {"text": "Другая."})
        with open(self.path(self.pm.load_chunks()[0]["audio_path"]), "r+b") as f:
            f.truncate(60)
        self.assertEqual(self.pm.update_chunk("A", {"text": "Строка A."})["status"], "pending")

    def test_the_listing_of_the_folder_is_not_trusted_against_a_clip(self):
        """A listing can name an old size for a file with several links; a file that cannot be asked is no damaged one."""
        self.render()
        scandir = os.scandir

        @contextlib.contextmanager
        def old_sizes(path):
            with scandir(path) as entries:
                yield [types.SimpleNamespace(name=e.name, stat=lambda: types.SimpleNamespace(st_size=1)) for e in entries]
        with mock.patch.object(project.os, "scandir", old_sizes):
            self.assertEqual(self.pending(), "")
            stat = os.stat
            no_answer = lambda path, *a, **k: (_ for _ in ()).throw(PermissionError("in use")) if "voiceline_" in str(path) else stat(path, *a, **k)
            with mock.patch.object(project.os, "stat", no_answer):
                self.assertEqual(self.pending(), "")

    def test_an_export_makes_a_clip_that_only_it_finds_pending(self):
        """A clip was edited through the link of a saved project: the folder still lists its old size."""
        self.render()
        rows = self.pm.load_chunks()
        with open(self.path(rows[1]["audio_path"]), "ab") as f:
            f.write(b"more")
        os.remove(self.path(rows[2]["audio_path"]))
        listed = [types.SimpleNamespace(name=os.path.basename(c["audio_path"]),
                                        stat=lambda size=c["clip_bytes"]: types.SimpleNamespace(st_size=size)) for c in rows]
        with mock.patch.object(project.os, "scandir", lambda path: contextlib.nullcontext(listed)):
            self.assertEqual(self.pending(), "")
            digest = text_integrity.lines_digest(rows)
            ok, message = self.pm.merge_audio(digest)
            self.assertFalse(ok)
            self.assertIn("2 of 4 lines have no up-to-date audio: #2 (audio file changed), #3 (audio file missing)", message)
            self.assertEqual([c["status"] for c in utils.read_json_list(self.pm.chunks_path)],
                             ["done", "pending", "pending", "done"])
            self.assertNotEqual(self.pm.chunks_tag(), self.tag)
            with contextlib.redirect_stdout(io.StringIO()):
                self.pm.generate_chunks_batch(["B", "C"], 4)
            listed[:] = []
            self.assertEqual(self.pm.export_plan()[1], [])

    def locked_reference(self, times):
        """Another program holds a.wav, which has new bytes, for so many tries to read it."""
        _write_tone(self.path("a.wav"), 7, 0.2)
        left, read = [times], utils.file_sha256

        def digest(path):
            if os.path.basename(path) == "a.wav" and left[0]:
                left[0] -= 1
                raise PermissionError(13, "in use")
            return read(path)
        return mock.patch.object(project, "file_sha256", digest)

    def test_a_reference_that_is_in_use_for_a_moment(self):
        self.render()
        held = []
        with self.locked_reference(2), mock.patch("time.sleep", lambda s: held.append(self.pm._chunks_lock.in_process().locked())):
            self.assertEqual(self.pending(), "A A2")
        self.assertEqual(held, [False, False])      # nobody waits for the lines meanwhile

    def test_a_reference_that_stays_in_use(self):
        """Nothing is known of the lines of its voices, so they stay as they are; the others go on."""
        self.render()
        before = self.pm.load_chunks()
        with self.locked_reference(10 ** 9), mock.patch("time.sleep") as sleep, contextlib.redirect_stdout(io.StringIO()):
            self.save(self.edited("B", seed=4))
            self.assertEqual(self.pending(), "B")
            self.assertLess(sum(call.args[0] for call in sleep.call_args_list), 1)
            sleep.reset_mock()
            self.assertEqual(self.pending(), "B")
            sleep.assert_not_called()               # each poll would wait for as long again
            self.assertNotEqual(self.pm.chunks_tag(), self.pm.chunks_tag())     # the next poll asks again
            self.assertEqual([(c["uid"], why) for c, why in self.pm.export_plan()[1]], [
                ("A", "the reference clip of its voice cannot be read now"), ("B", "out of date"),
                ("A2", "the reference clip of its voice cannot be read now")])
            self.assertEqual(self.pm.lines_made_stale(_settings()), {"rendered_lines": 3, "stale_lines": 0})
            self.assertEqual(self.pm.update_chunk("A2", {"text": "Другая."})["status"], "pending")
            self.assertEqual(self.pm.generate_chunk_audio("A")[0], project.FAILED)
            results = self.pm.generate_chunks_batch(["A2", "C"], 4)
            self.assertEqual((results["completed"], [uid for uid, _ in results["failed"]]), (["C"], ["A2"]))
            self.assertIn("the reference clip a.wav cannot be read now", self.pm.load_chunks()[0]["error"])
            self.assertEqual([c["audio_path"] for c in self.pm.load_chunks()][:2], [c["audio_path"] for c in before][:2])
        self.assertEqual([c["status"] for c in self.pm.refresh_stale()], ["error", "pending", "done", "error"])
        self.assertEqual(self.pm.chunks_tag(), self.pm.chunks_tag())

    def test_a_render_ends_while_the_reference_is_in_use(self):
        """Its clip was made with what the render read: it is recorded, and judged when the reference can be read."""
        self.render()
        self.pm.update_chunk("A", {"text": "Другая."})
        generate, locked = self.pm.engine.generate_batch, self.locked_reference

        def render(*args, **kwargs):
            lock = locked(10 ** 9)
            lock.start()
            self.addCleanup(lambda: lock.stop() if lock in mock._patch._active_patches else None)
            self.lock = lock
            return generate(*args, **kwargs)
        with mock.patch.object(self.pm.engine, "generate_batch", render), mock.patch("time.sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.pm.generate_chunks_batch(["A"], 4)["completed"], ["A"])
            self.assertEqual([c["status"] for c in self.pm.refresh_stale()], ["done"] * 4)
        self.assertEqual(self.pm._unsaved_ends, [])
        self.lock.stop()
        self.assertEqual(self.pending(), "A A2")

    def test_a_poll_lists_the_folder_once(self):
        self.render()
        clip = self.path(self.pm.load_chunks()[0]["audio_path"])
        with mock.patch.object(project.os, "scandir", wraps=os.scandir) as scandir, \
                mock.patch.object(sf, "info", side_effect=AssertionError("a clip was opened")):
            self.pm.chunks_tag()
            self.assertEqual(scandir.call_count, 1)
            self.pm.refresh_stale()
            self.assertEqual(scandir.call_count, 2)
        tag = self.pm.chunks_tag()
        os.remove(clip)
        self.assertNotEqual(self.pm.chunks_tag(), tag)


class LanguageProfileTests(unittest.TestCase):
    """The book's language (the `language` setting) alone decides the prompts, the checks, the speech
    recognition and which references can be used."""
    CODES = {"English": "en", "Russian": "ru"}
    # {argv of each stage: the module of its prompts}. The personas stop before voice design.
    STAGES = {("generate_script", "book.txt"): default_prompts, ("review_script",): review_prompts,
              ("generate_personas", "--advanced", "--compile-only"): persona_prompts}
    OWN = {"system_prompt": "Script.", "user_prompt": "{context}\nSOURCE TEXT:\n{chunk}",
           "review_system_prompt": "Review.", "review_user_prompt": "{context}\nENTRIES:\n{batch}",
           "persona_system_prompt": "Persona.", "persona_user_prompt": "Basic.",
           "persona_advanced_prompt": "Compile {character_ref} {ref_candidates}"}

    def setUp(self):
        self.root = _fresh_data_dir(self)
        self.config = os.path.join(self.root, "config.json")
        env = mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": self.config})
        env.start()
        self.addCleanup(env.stop)

    def path(self, name):
        return os.path.join(self.root, name)

    def saved_prompts(self):
        return {name: text for name, text in config_store.effective(self.config)["prompts"].items() if text}

    def run_stage(self, stage, fails_after=None):
        """(output, system prompts the LLM got) of a stage on a book of two chunks and their script. The
        LLM is down after `fails_after` replies."""
        name, *arguments = stage
        chunks = ["Alpha one goes here.", "Beta two goes here."]
        with open(self.path("book.txt"), "w", encoding="utf-8") as f:
            f.write("\n\n***\n\n".join(chunks))
        utils.atomic_json_write([dict(e, src=n) for n, e in enumerate(_entries(*chunks))],
                                self.path("annotated_script.json"))
        utils.atomic_json_write({"chunks": chunks}, self.path("script_sources.json"))
        for file in os.listdir(self.root):
            if file.endswith("_progress.json"):
                os.remove(self.path(file))
        systems = []

        def reply(messages):
            if fails_after is not None and len(systems) >= fails_after:
                raise openai.APIError("server is down", httpx.Request("POST", "http://llm"), body=None)
            systems.append(messages[0]["content"])
            if name == "generate_script":
                return json.dumps(_entries(_source(messages))), "stop"
            if name == "review_script":
                batch = messages[1]["content"].rsplit("ENTRIES", 1)[1]
                return batch[batch.index("["):], "stop"
            return '{"NARRATOR": {"features": ["calm"]}, "description": "A calm voice."}', "stop"
        out, module = io.StringIO(), sys.modules[name]
        files = {"SCRIPT_PROGRESS_PATH": "script_progress.json", "SCRIPT_SOURCES_PATH": "script_sources.json",
                 "REVIEW_PROGRESS_PATH": "review_progress.json", "REVIEW_FAILED_PATH": "review_failed.json",
                 "GUIDE_PATH": "character_guide.json"}
        with mock.patch.multiple(module, OpenAI=lambda **kw: FakeClient(reply),
                                 **{k: self.path(v) for k, v in files.items() if hasattr(module, k)}), \
                mock.patch.object(sys, "argv", [name, *(self.path(a) if a == "book.txt" else a for a in arguments)]), \
                mock.patch("time.sleep"), contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
            module.main()
        return out.getvalue(), set(systems)

    def test_every_offered_language_has_its_rules(self):
        for rules in (config_store.LANGUAGE_CODES, book_structure._HEADING_WORDS, character_guide._GUIDE_EXAMPLES,
                      generate_personas._LAST_REF_TEXT):
            self.assertEqual(sorted(rules), config_store.CAPABILITIES["languages"])

    def test_prompts_follow_the_language(self):
        for module in self.STAGES.values():
            for language in self.CODES:
                path = os.path.join(paths.REPO_DIR, "prompts", language, f"{module.__name__}.txt")
                with self.subTest(module.__name__, language=language), open(path, encoding="utf-8") as f:
                    prompts = module.load(language)
                    self.assertEqual(prompts, tuple(part.strip() for part in f.read().split("---SEPARATOR---")))
                    self.assertEqual(len(prompts), len(module.SETTINGS))
                    if language == "English":
                        self.assertNotRegex("".join(prompts), "[А-Яа-яЁё]|Russian|Cyrillic")
        for module in (default_prompts, review_prompts):
            self.assertRegex("".join(module.load("Russian")), "[А-Яа-я]")
        with self.assertRaisesRegex(utils.PromptFileError, "French.*default_prompts.txt"):
            default_prompts.load("French")
        for stage, module in self.STAGES.items():
            for language in self.CODES:
                changed = module.SETTINGS[0]
                for own in ({}, {changed: self.OWN[changed]}):
                    with self.subTest(stage=stage[0], language=language, own=own):
                        utils.atomic_json_write({"language": language, "prompts": own,
                                                 "generation": {"character_guide_section_chars": 0}}, self.config)
                        output, systems = self.run_stage(stage)
                        self.assertIn({**config_store.shipped_prompts(language), **own}[changed], systems, output)
                        file = f"prompts/{language}/{module.__name__}.txt"
                        self.assertIn("Prompts: " + "; ".join(
                            f"{name} from {'the settings' if name in own else file}" for name in module.SETTINGS) + "\n",
                            output)

    def test_a_stage_names_a_prompt_file_that_cannot_be_used(self):
        utils.atomic_json_write({"language": "English"}, self.config)
        for stage, module in self.STAGES.items():
            with self.subTest(stage[0]), _broken_prompt_file("English", module.__name__) as path:
                output, systems = self.run_stage(stage)
                self.assertEqual(systems, set())
                self.assertIn(f"Error: {path} must have {len(module.SETTINGS)} prompts", output)

    def test_a_saved_copy_of_a_shipped_prompt_is_no_prompt_of_the_user(self):
        """The page sends every prompt as its field shows it, so a changed Language alone changes the prompts."""
        def form(language, **prompts):
            """What the page sends: Windows line ends, and the outer blank lines a user may leave."""
            return {"language": language, "prompts": {
                name: "\n" + text.replace("\n", "\r\n") + "\r\n\r\n"
                for name, text in {**config_store.shipped_prompts(language), **prompts}.items()}}
        russian = form("Russian")
        for body in (russian, {"language": "English"}, form("English"), {**russian, "language": "English"},
                     {"prompts": {name: " \n" for name in self.OWN}}):
            config_store.save(self.config, body)
            self.assertEqual(self.saved_prompts(), {})
        # A copy that the file has already goes with the next save.
        utils.atomic_json_write({"prompts": russian["prompts"]}, self.config)
        config_store.save(self.config, {"language": "English"})
        self.assertEqual(self.saved_prompts(), {})
        # A prompt of the user stays, whatever the language.
        for body in (form("Russian", user_prompt="Mine. {chunk}"), {"language": "English"}, {"language": "Russian"}):
            config_store.save(self.config, body)
            self.assertEqual([text.strip() for text in self.saved_prompts().values()], ["Mine. {chunk}"])

    def test_whisper_gets_the_language_code(self):
        path = self.path("take.wav")
        sf.write(path, np.full(48000, 1000, dtype=np.int16), 24000)
        heard = []

        def transcribe(wav_path, language=None, **kwargs):
            heard.append(language)
            return "This is line number one."
        engine = types.SimpleNamespace(generate_voice_design=lambda description, sample_text: (path, 24000))
        with mock.patch.object(ref_check, "transcribe", transcribe), contextlib.redirect_stdout(io.StringIO()):
            for language, code in self.CODES.items():
                heard.clear()
                self.assertEqual(config_store.LANGUAGE_CODES[language], code)
                for whole in (False, True):
                    self.assertTrue(clip_check.check_clip(path, "This is line number one.", language, whole=whole)[0])
                generate_personas._design_reference(engine, "Calm.", "This is line number one.",
                                                    routing.clone_route(_settings(language)))
                # The check of a rendered line.
                config_store.save(self.config, {"language": language})
                utils.atomic_json_write(_custom_voices("A"), self.path("voice_config.json"))
                utils.atomic_json_write([{"speaker": "A", "text": "This is line number one.", "instruct": ""}],
                                        self.path("annotated_script.json"))
                pm = project.ProjectManager(self.root)
                pm.engine = _Engine()
                pm.generate_chunk_audio(uid_at(pm, 0))
                pm.clip_checker.wait()
                self.assertEqual(heard, [code] * 4)
                os.remove(pm.chunks_path)

    def test_language_is_in_every_checkpoint_fingerprint(self):
        """The LLM is down after its first reply, which leaves the checkpoint."""
        for stage in self.STAGES:
            with self.subTest(stage[0]):
                found = []
                for language in (*self.CODES, "Russian"):
                    utils.atomic_json_write({"language": language, "prompts": self.OWN, "generation": {
                        "character_guide_section_chars": 0, "review_batch_size": 1}}, self.config)
                    self.run_stage(stage, fails_after=1)
                    [progress] = [file for file in os.listdir(self.root) if file.endswith("_progress.json")]
                    with open(self.path(progress), encoding="utf-8") as f:
                        found.append(json.load(f)["fingerprint"])
                self.assertNotEqual(found[0], found[1])
                self.assertEqual(found[1], found[2])

    def test_reference_in_another_language_is_refused(self):
        with open(self.path("ref.wav"), "wb") as f:
            f.write(b"x")
        voice = {"type": "clone", "ref_audio": "ref.wav", "ref_text": "Ref."}
        for language, other in (("English", "Russian"), ("Russian", "English")):
            for recorded in ({}, {"ref_language": None}, {"ref_language": language}):
                route = routing.resolve("ANNA", {"ANNA": {**voice, **recorded}}, _settings(language))
                self.assertEqual(route.language, language)
            voices = {"ANNA": {**voice, "ref_language": other}, "ANN": {"alias_of": "ANNA"},
                      "BOB": {"type": "custom", "voice": "Ryan", "ref_language": other}}
            for speaker in ("ANNA", "ANN"):
                with self.assertRaises(routing.RouteError) as caught:
                    routing.resolve(speaker, voices, _settings(language))
                self.assertEqual(caught.exception.speaker, speaker)
                for name in (speaker, language, other):
                    self.assertIn(name, str(caught.exception))
            self.assertEqual(routing.resolve("BOB", voices, _settings(language)).engine, "qwen_custom")

    def test_a_switched_language_names_the_speakers_it_silences(self):
        with open(self.path("ref.wav"), "wb") as f:
            f.write(b"x")
        clone = {"type": "clone", "ref_audio": "ref.wav", "ref_text": "Ref."}
        utils.atomic_json_write({"ANNA": {**clone, "ref_language": "Russian"}, "OLD": clone, **_custom_voices("BOB")},
                                self.path("voice_config.json"))
        utils.atomic_json_write([{"speaker": s, "text": "Да.", "instruct": ""} for s in ("ANNA", "OLD", "BOB")],
                                self.path("annotated_script.json"))
        pm = project.ProjectManager(self.root)
        pm.load_chunks()
        lost = pm.routes_lost(_settings("English"))
        self.assertEqual((lost["loses_route"], list(lost["route_errors"])), (["ANNA"], ["ANNA"]))

    def test_designed_references_have_the_language_of_the_book(self):
        book = self.path("book.txt")
        with open(book, "w", encoding="utf-8") as f:
            f.write("Hello.")
        utils.atomic_json_write({"input_file_path": book}, self.path("state.json"))
        take = _write_tone(self.path("take.wav"))
        voices = {"ANNA": {"type": "clone", "ref_language": "Russian"}}
        for language in self.CODES:
            self.assertTrue(_design_persona(self.root, voices, "ANNA", take, "Hello.", language=language))
            self.assertEqual(voices["ANNA"]["ref_language"], language)
            with open(self.path("designed_voices/manifest.json"), encoding="utf-8") as f:
                self.assertEqual([entry["language"] for entry in json.load(f)], [language])

    def test_the_examples_are_of_no_book(self):
        """They are invented, so that the prompts are not made for the books they are tested with."""
        for language in self.CODES:
            texts = [*(prompt for module in self.STAGES.values() for prompt in module.load(language)),
                     character_guide.guide_prompt(language)]
            self.assertNotRegex("\n".join(texts), r"(?i)\b((Kenneth|Valdor|Diocletian|Sevik|Watson|Holmes|Lestrade|Stamford"
                                                  r"|Elizabeth|Lizzy|Bennet|Darcy|Gatsby|Spade|Eyre|Reed|Rochester|Hawkins"
                                                  r"|Hannay)\b|(Кеннет|Вархенн|Лиди|Меехал|Девочк|Бургомистр|Привал|Лэнд"
                                                  r"|Севик|Деврам|Вальдор|Ра\b))", language)

    def test_the_teller_of_a_book_is_a_character(self):
        """In a book told in the first person: with a label of their own when nobody names them."""
        for language, label in (("English", "I"), ("Russian", "Я")):
            with self.subTest(language):
                prompt = character_guide.guide_prompt(language)
                self.assertIn('Return ONLY a JSON object: {"told_by": "...", "characters": [...]}', prompt)
                self.assertIn(f"or {label} when nobody in the book names them", prompt)
                system, user = default_prompts.load(language)
                self.assertIn(f"{label} if neither names them)", system)
                self.assertIn("it is CHARACTER dialogue, also when", user)
                self.assertIn(f"replace a label that appears in neither, but keep {label}, ",
                              review_prompts.load(language)[0])

    def test_the_examples_of_the_prompts_pass_the_checks(self):
        """A reply like the examples is what the script and the review accept, word for word, with nothing
        to repair or restore, and in English the speaker checks agree with its labels (the Russian ones do
        not know the straight quotation marks of some examples)."""
        def compared(source, entries, language):
            self.assertEqual(entry_problems(entries, require_instruct="instruct" in entries[0]), [])
            self.assertEqual(text_problems(source, entries, language), [])
            self.assertEqual(script_check.repair_changed_words(source, entries, language), (entries, []))
            self.assertEqual(script_check.restore_missing_text(source, entries, language), (entries, []))
            if language == "English":
                # All but the quotation marks around speech is copied, dashes too.
                self.assertEqual(*(re.sub(r"[\s“”\"‘’']", "", text)
                                   for text in (" ".join(e["text"] for e in entries), source)))
                guide = [{"label": e["speaker"]} for e in entries]
                self.assertEqual(speaker_checks.check_lines(entries, source, guide, language=language), [])
        for language in self.CODES:
            prompts = "\n".join([*default_prompts.load(language), *review_prompts.load(language)])
            # Source: '...' -> LABEL: "..." -> LABEL: "..."
            arrows = re.findall(r"Source: '([\s\S]+?)'\n\s*→ (.+)", prompts)
            self.assertGreaterEqual(len(arrows), {"English": 9, "Russian": 6}[language])
            for source, reply in arrows:
                with self.subTest(language, source=source):
                    source = re.sub(r"\n +", "\n", source)     # the lines are indented in the prompt
                    entries = [dict(zip(("speaker", "text"), re.fullmatch(r'([^:]+): "(.*)"', part).groups()))
                               for part in reply.strip().split(" → ")]
                    compared(source, entries, language)
            # From '...' [and '...']: a JSON array
            arrays = re.findall(r"^.*From ('.+'):\n(\[\n.+?\n\])", prompts, re.M | re.S)
            self.assertEqual(len(arrays), 1)
            for source, reply in arrays:
                compared("\n".join(re.findall(r"'(.+?)'(?= and '|$)", source)), json.loads(reply), language)
            # WRONG: entries, RIGHT: entries: the review moves, splits and merges words, it changes none.
            pairs = re.findall(r"^ *WRONG[^\n{]*((?:\s*\{.*\}\n)+) *RIGHT[^\n{]*((?:\s*\{.*\}\n?)+)", prompts, re.M)
            self.assertGreaterEqual(len(pairs), 7)
            for sides in pairs:
                wrong, right = ([json.loads(line) for line in side.strip().splitlines()] for side in sides)
                with self.subTest(language, right=right):
                    self.assertEqual(entry_problems(right), [])
                    self.assertEqual(text_problems(" ".join(e["text"] for e in wrong), right, language), [])


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        cfg = os.path.join(self.root, "config.json")
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump({"tts": {"mode": "local"}}, f)
        env = mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": cfg, "ALEXANDRIA_DATA_DIR": self.root})
        env.start()
        self.addCleanup(env.stop)
        utils.atomic_json_write(_custom_voices("NARRATOR", "A"), os.path.join(self.root, "voice_config.json"))
        with open(os.path.join(self.root, "annotated_script.json"), "w", encoding="utf-8") as f:
            # Different instructs keep the three entries in three chunks.
            json.dump([{"speaker": "NARRATOR", "text": "One.", "instruct": "calm"},
                       {"speaker": "NARRATOR", "text": "Two.", "instruct": "tense"},
                       {"speaker": "A", "text": "Three!", "instruct": ""}], f)
        self.pm = project.ProjectManager(self.root)
        self.pm.engine = _Engine()

    def test_check_without_lines_reads_nothing(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        self.assertEqual(project.ProjectManager(root).check_existing_clips([]),
                         {"checked": 0, "failed": [], "stopped": False})
        self.assertFalse(os.path.exists(os.path.join(root, "chunks.json")))

    def test_unreadable_chunks_file_is_kept_and_reported(self):
        with open(self.pm.chunks_path, "w", encoding="utf-8") as f:
            f.write("{broken")
        with self.assertRaises(utils.ProjectFileError) as caught:
            self.pm.load_chunks()
        self.assertEqual(caught.exception.path, self.pm.chunks_path)
        with open(self.pm.chunks_path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{broken")

    def test_chunks_file_in_use_for_a_moment_is_read_again(self):
        lines = self.pm.load_chunks()
        for failures, expected in ((2, lines), (10 ** 6, None)):
            left = [failures]

            def opener(path, *args, **kwargs):
                if path == self.pm.chunks_path and left[0]:
                    left[0] -= 1
                    raise PermissionError(13, "in use")
                return open(path, *args, **kwargs)

            with mock.patch.object(utils, "open", opener, create=True), mock.patch("time.sleep") as sleep:
                if expected is None:
                    self.assertRaises(PermissionError, self.pm.load_chunks)
                else:
                    self.assertEqual(self.pm.load_chunks(), expected)
            self.assertLess(sum(call.args[0] for call in sleep.call_args_list), 2)

    def test_unreadable_script_is_reported(self):
        with open(self.pm.script_path, "w", encoding="utf-8") as f:
            f.write("{broken")
        with self.assertRaises(utils.ProjectFileError):
            self.pm.load_chunks()
        self.assertFalse(os.path.exists(self.pm.chunks_path))

    def _damage(self, name, content="{broken"):
        """Replace config.json or voice_config.json; returns a function that puts it back."""
        path = os.path.join(self.root, name)
        with open(path, "rb") as f:
            good = f.read()
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

        def repair():
            with open(path, "wb") as f:
                f.write(good)
        return repair

    def _chunks_bytes(self):
        with open(self.pm.chunks_path, "rb") as f:
            return f.read()

    def test_damaged_settings_compute_and_write_nothing(self):
        self.pm.load_chunks()
        with contextlib.redirect_stdout(io.StringIO()):
            self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        config, before = self.pm._load_config(), self._chunks_bytes()
        for name in ("config.json", "voice_config.json"):
            for content in ("{broken", "[]"):
                repair = self._damage(name, content)
                for what, call in {
                        "refresh": self.pm.refresh_stale, "export": self.pm.export_plan,
                        "impact": lambda: self.pm.lines_made_stale(config),
                        "check clips": self.pm.check_existing_clips,
                        "edit": lambda: self.pm.update_chunk(uid_at(self.pm, 0), {"text": "Edited."}),
                        "render": lambda: self.pm.render_with_checks(uids_at(self.pm, [0]), lambda idx: self.pm.generate_chunks_batch(idx, 1), 1),
                        "batch": lambda: self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1]), 2)}.items():
                    with self.subTest(file=name, content=content, call=what), \
                            contextlib.redirect_stdout(io.StringIO()), self.assertRaises(utils.ProjectFileError):
                        call()
                self.pm.chunks_tag()   # the request goes on to refresh_stale, which reports the file
                self.assertEqual(self._chunks_bytes(), before)
                repair()
                self.assertEqual([c["status"] for c in self.pm.refresh_stale()], ["done"] * 3)
                self.assertEqual(self._chunks_bytes(), before)

    def test_damaged_settings_build_no_lines(self):
        utils.atomic_json_write({"language": "Russian"}, self.pm.config_path)
        for name in ("config.json", "voice_config.json"):
            with self.subTest(name):
                repair = self._damage(name)
                self.assertRaises(utils.ProjectFileError, self.pm.load_chunks)
                self.assertFalse(os.path.exists(self.pm.chunks_path))
                repair()

    def test_damaged_config_creates_no_engine(self):
        self.pm.engine = None
        repair = self._damage("config.json")
        with mock.patch.object(project, "TTSEngine") as engine:
            self.assertRaises(utils.ProjectFileError, self.pm.get_engine)
            engine.assert_not_called()
            repair()
            self.assertIs(self.pm.get_engine(), engine.return_value)

    def test_line_keeps_its_status_when_its_render_cannot_read_the_settings(self):
        self.pm.load_chunks()
        self.pm.generate_chunk_audio(uid_at(self.pm, 0))
        before = self._chunks_bytes()
        for name in ("config.json", "voice_config.json"):
            repair = self._damage(name)
            with contextlib.redirect_stdout(io.StringIO()):
                for index in (0, 1):
                    outcome, message = self.pm.generate_chunk_audio(uid_at(self.pm, index))
                    self.assertEqual(outcome, project.FAILED)
                    self.assertIn(f"{name} is unreadable", message)
                results = self.pm.render_with_checks(uids_at(self.pm, [1, 2]), lambda idx: self.pm.generate_chunks_parallel(idx, 2), 2) \
                    if name == "voice_config.json" else self.pm.generate_chunks_parallel(uids_at(self.pm, [1, 2]), 2)
            self.assertEqual({uid for uid, _ in results["failed"]}, set(uids_at(self.pm, [1, 2])))
            self.assertEqual(self._chunks_bytes(), before)
            repair()

    def test_insert_does_not_share_audio_files(self):
        self.pm.load_chunks()
        self.pm.update_chunk(uid_at(self.pm, 1), {"speaker": "A"})
        for i in range(3):
            self.pm.generate_chunk_audio(uid_at(self.pm, i))
        self.pm.insert_chunk(uid_at(self.pm, 0))
        self.pm.update_chunk(uid_at(self.pm, 1), {"text": "New.", "speaker": "NARRATOR"})
        self.pm.generate_chunk_audio(uid_at(self.pm, 1))
        paths = [c["audio_path"] for c in self.pm.load_chunks()]
        self.assertEqual(len(set(paths)), 4)

    def test_line_deleted_while_it_renders_comes_back_pending(self):
        uid = self.pm.load_chunks()[1]["uid"]
        change_lines(self.pm, {uid: {"status": "generating"}})
        deleted, after, _ = self.pm.delete_chunk(uid)
        restored = self.pm.restore_chunk(after, deleted)[1]
        self.assertEqual((restored["uid"], restored["status"]), (uid, "pending"))
        self.assertEqual(self.pm.load_chunks()[1]["status"], "pending")

    def test_drama3_lines_are_built_to_fit_one_generation_pass(self):
        sentence = "Это довольно длинное предложение для проверки. "
        with open(os.environ["ALEXANDRIA_CONFIG_PATH"], "w", encoding="utf-8") as f:
            json.dump({"language": "Russian", "tts": {
                "clone_engine": "drama3", "clone_instruct_mode": "line_and_traits",
                "drama3_max_input_chars": 200}}, f)
        with open(os.path.join(self.root, "voice_config.json"), "w", encoding="utf-8") as f:
            json.dump({"A": {"type": "clone", "character_style": "Male, about 40, low-pitched."},
                       "Q": {"type": "custom", "voice": "Ryan"}, "NEW": {"type": "custom", "character_style": ""}}, f)
        with open(self.pm.script_path, "w", encoding="utf-8") as f:
            json.dump([{"speaker": "A", "text": sentence * 8, "instruct": "Calm, tired."},
                       {"speaker": "A", "text": sentence, "instruct": "Calm, tired."},
                       {"speaker": "Q", "text": sentence * 8, "instruct": "Calm."},
                       {"speaker": "NEW", "text": sentence * 8, "instruct": "Calm."}], f)
        chunks = self.pm.load_chunks()
        voices = self.pm._load_voice_config()
        a_chunks = [c for c in chunks if c["speaker"] == "A"]
        self.assertGreater(len(a_chunks), 2)
        for c in a_chunks:
            sent = drama3_tts.compose_input(c["text"], c["instruct"], voices["A"]["character_style"])
            self.assertLessEqual(len(sent), 200)
        # Voices Drama 3 does not render keep the general limit (max_chunk_chars, 500). A speaker without
        # a voice gets a clone voice from the persona stage.
        self.assertEqual([c["text"] for c in chunks if c["speaker"] == "Q"], [(sentence * 8).strip()])
        self.assertTrue(all(len(c["text"]) <= 200 for c in chunks if c["speaker"] == "NEW"))
        self.assertEqual(" ".join(c["text"] for c in a_chunks), (sentence * 9).strip())

    def test_a_line_length_follows_the_alias_of_a_voice_without_a_route(self):
        """The voice of an alias counts its traits, also while its reference clip is missing."""
        voice = {"type": "clone", "ref_audio": "gone.wav", "ref_text": "Ref.", "character_style": "x" * 100}
        utils.atomic_json_write({"A": voice, "A2": {"alias_of": "A"}, "ONE": {"alias_of": "TWO"}, "TWO": {"alias_of": "ONE"}},
                                self.pm.voice_config_path)
        limit = project.chunk_text_limit(self.pm._load_voice_config(),
                                         _settings(clone_instruct_mode="line_and_traits", drama3_max_input_chars=300))
        self.assertLess(limit("A", ""), 200)
        self.assertEqual((limit("A2", ""), limit(" A2 ", "")), (limit("A", ""),) * 2)
        self.assertGreater(limit("ONE", ""), 200)   # a circle of aliases has no voice

    def test_max_chunk_chars_comes_from_config(self):
        with open(os.environ["ALEXANDRIA_CONFIG_PATH"], "w", encoding="utf-8") as f:
            json.dump({"tts": {"mode": "local", "max_chunk_chars": 60}}, f)
        with open(self.pm.script_path, "w", encoding="utf-8") as f:
            json.dump(_entries("A sentence of some length here. " * 6), f)
        self.assertTrue(all(len(c["text"]) <= 60 for c in self.pm.load_chunks()))

    def test_render_reports_measured_speed(self):
        self.pm.load_chunks()
        result = self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        self.assertAlmostEqual(result["audio_seconds"], 0.3, places=2)
        self.assertIn("x real-time", project.throughput_text(result))

    def test_what_the_signature_hashes(self):
        # The stored render_sig of every clip is a hash of exactly this: another name or value makes all
        # clips of that engine stale.
        chunk = {"speaker": "A2", "text": "За́мок [1].", "instruct": "Sad."}
        ref = os.path.join(self.root, "ref.wav")
        with open(ref, "wb") as f:
            f.write(b"x")
        voice = {"type": "clone", "ref_audio": "ref.wav", "ref_text": "Ref.", "seed": 3,
                 "description": "What the clip was designed from."}
        digest = hashlib.sha256(b"x").hexdigest()
        for name, provider, engine, model, sent in (
                ("drama3", "audiocpp", "drama3", "drama-3", ["[sad] За́мок (1).", ""]),
                ("qwen", "local", "qwen_base", "Qwen/Qwen3-TTS-12Hz-1.7B-Base", ["За́мок [1].", "Sad."])):
            with self.subTest(engine=name), mock.patch("hashlib.sha256", wraps=hashlib.sha256) as sha256:
                self.pm.render_signature(chunk, {"A": voice, "A2": {"alias_of": "A"}}, _settings(clone_engine=name))
                self.assertEqual(json.loads(sha256.call_args.args[0]), {
                    "sent": [sent], "engine": engine, "provider": provider, "model": model, "language": "Russian",
                    "voice": {"reference": digest, "transcript": "Ref."}, "seed": 3})

    def test_unreported_batch_item_is_a_failure_not_a_cancel(self):
        self.pm.load_chunks()
        self.pm.engine = _Engine(drop_last=True)
        result = self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        self.assertEqual((len(result["completed"]), len(result["failed"]), result["cancelled"]), (2, 1, 0))

    def test_a_new_output_that_is_in_use_for_a_moment(self):
        """An export of an hour is not lost to a virus scanner that looks at its file."""
        self.pm.load_chunks()
        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        digest = text_integrity.lines_digest(self.pm.load_chunks())
        for name, export in (("cloned_audiobook.mp3", self.pm.merge_audio), ("audiobook.m4b", self.pm.merge_m4b),
                             ("audacity_export.zip", self.pm.export_audacity)):
            with self.subTest(name), _files_in_use_once(".mp3", ".m4b", ".zip"):
                self.assertTrue(export(digest)[0])
                self.assertTrue(os.path.getsize(os.path.join(self.root, name)))

    def test_a_damaged_seed_stops_only_its_voice(self):
        utils.atomic_json_write({"language": "Russian"}, self.pm.config_path)
        _write_tone(os.path.join(self.root, "ref.wav"))
        for seed in ("", "abc", "1.5", None, [1]):
            with self.subTest(seed=seed):
                voice = {"type": "clone", "ref_audio": "ref.wav", "ref_text": "Ref.", "seed": seed}
                utils.atomic_json_write({**_custom_voices("NARRATOR", "B"), "A": voice}, self.pm.voice_config_path)
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.pm.chunks_path)
                self.assertEqual(len(self.pm.load_chunks()), 3)
                self.assertEqual(len(self.pm.refresh_stale()), 3)
                self.assertEqual(list(self.pm.route_errors()), ["A"])
                self.assertIn("save its voice again", self.pm.route_errors()["A"])
                with contextlib.redirect_stdout(io.StringIO()):
                    results = self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
                self.assertEqual((len(results["completed"]), len(results["failed"])), (2, 1))

    def test_export_is_blocked_by_missing_or_stale_audio(self):
        self.pm.load_chunks()
        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        self.assertEqual(self.pm.export_plan()[1], [])
        self.pm.update_chunk(uid_at(self.pm, 2), {"text": "Changed!"})
        with open(os.path.join(self.root, "voice_config.json"), "w", encoding="utf-8") as f:
            json.dump({**_custom_voices("A"), "NARRATOR": {"type": "custom", "voice": "Other"}}, f)
        problems = self.pm.export_plan()[1]
        self.assertEqual(sorted(c["id"] for c, _ in problems), [0, 1, 2])
        ok, message = self.pm.merge_audio(text_integrity.lines_digest(self.pm.load_chunks()))
        self.assertFalse(ok)
        self.assertIn("3 of 3 lines", message)

    def test_lines_made_stale_by_a_setting(self):
        self.assertEqual(self.pm.lines_made_stale(_settings()), {"rendered_lines": 0, "stale_lines": 0})
        self.assertFalse(os.path.exists(self.pm.chunks_path))
        self.pm.load_chunks()
        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        change_lines(self.pm, {self.pm.load_chunks()[1]["uid"]: {"status": "error"}})
        with open(self.pm.chunks_path, encoding="utf-8") as f:
            chunks = json.load(f)
        del chunks[0]["uid"]   # reading the lines for any other purpose would write a new one
        utils.atomic_json_write(chunks, self.pm.chunks_path)
        with open(self.pm.chunks_path, "rb") as f:
            before = f.read()
        self.assertEqual(self.pm.lines_made_stale(self.pm._load_config()), {"rendered_lines": 3, "stale_lines": 0})
        self.assertEqual(self.pm.lines_made_stale(_settings("English")), {"rendered_lines": 3, "stale_lines": 3})
        self.assertEqual(self.pm.lines_made_stale(_settings(pause_scene_break_ms=9)),
                         {"rendered_lines": 3, "stale_lines": 0})
        with open(self.pm.chunks_path, "rb") as f:
            self.assertEqual(f.read(), before)

        # A line that is stale already and one whose clip is gone are not made stale by the setting.
        self.pm.update_chunk(uid_at(self.pm, 0), {"text": "Changed."})
        os.remove(os.path.join(self.root, self.pm.load_chunks()[2]["audio_path"]))
        self.assertEqual(self.pm.lines_made_stale(_settings("English")), {"rendered_lines": 1, "stale_lines": 1})

    def test_lines_made_stale_by_repairing_the_settings(self):
        self.pm.load_chunks()
        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        utils.atomic_json_write({"language": "English", "tts": {"check_threads": 99}}, self.pm.config_path)
        # Nothing tells which clips are current, so each counts.
        self.assertEqual(self.pm.lines_made_stale(_settings()), {"rendered_lines": 3, "stale_lines": 0})
        self.assertEqual(self.pm.lines_made_stale(_settings("English")), {"rendered_lines": 3, "stale_lines": 3})

    def test_undone_edit_gives_the_line_its_clip_status_back(self):
        self.pm.load_chunks()
        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        self.pm.update_chunk(uid_at(self.pm, 0), {"text": "Changed."})
        self.assertEqual(self.pm.load_chunks()[0]["status"], "pending")
        self.pm.update_chunk(uid_at(self.pm, 0), {"text": "One.", "instruct": "calm", "speaker": "NARRATOR"})
        self.assertEqual(self.pm.load_chunks()[0]["status"], "done")
        # A failed, unaccepted clip check belongs to the clip and comes back with it.
        uid = self.pm.load_chunks()[1]["uid"]
        change_lines(self.pm, {uid: {"status": "error", "check": {"ok": False, "reason": "ends early"}}})
        self.pm.update_chunk(uid_at(self.pm, 1), {"instruct": "calm"})
        self.assertEqual(self.pm.load_chunks()[1]["status"], "pending")
        self.pm.update_chunk(uid_at(self.pm, 1), {"instruct": "tense"})
        self.assertEqual(self.pm.load_chunks()[1]["status"], "error")
        # Saving unchanged fields (the Editor saves a row before rendering it) keeps the status.
        self.pm.update_chunk(uid_at(self.pm, 2), {"text": "Three!", "instruct": "", "speaker": "A"})
        self.assertEqual(self.pm.load_chunks()[2]["status"], "done")

    def test_speaker_checks_skip_lines_marked_fine_until_speaker_or_text_changes(self):
        book = os.path.join(self.root, "book.txt")
        with open(book, "w", encoding="utf-8") as f:
            f.write("   – Сагиттар, – произнёс Император голосом.\n   – Мой король?\n")
        with open(os.path.join(self.root, "state.json"), "w", encoding="utf-8") as f:
            json.dump({"input_file_path": book}, f)
        with open(self.pm.script_path, "w", encoding="utf-8") as f:
            json.dump([{"speaker": "ИМПЕРАТОР", "text": "Сагиттар,", "instruct": "a"},
                       {"speaker": "NARRATOR", "text": "– произнёс Император голосом.", "instruct": "b"},
                       {"speaker": "NARRATOR", "text": "Мой король?", "instruct": "c"}], f)
        uid = self.pm.load_chunks()[2]["uid"]
        flags = self.pm.speaker_checks()
        self.assertEqual([(f["uid"], f["id"], f["kind"]) for f in flags], [(uid, 2, "speech_in_narration")])

        self.assertTrue(self.pm.set_speaker_ok(uid, True)["speaker_ok"])
        self.assertEqual(self.pm.speaker_checks(), [])
        self.pm.update_chunk(uid_at(self.pm, 2), {"instruct": "d", "speaker": "NARRATOR", "text": "Мой король?"})
        self.assertEqual(self.pm.speaker_checks(), [])  # nothing the check reads changed
        self.pm.update_chunk(uid_at(self.pm, 2), {"speaker": "ИМПЕРАТОР"})
        self.pm.update_chunk(uid_at(self.pm, 2), {"speaker": "NARRATOR"})
        self.assertEqual(len(self.pm.speaker_checks()), 1)

        self.pm.set_speaker_ok(uid_at(self.pm, 2), True)
        self.pm.set_speaker_ok(uid_at(self.pm, 2), False)
        self.assertEqual(len(self.pm.speaker_checks()), 1)

    def test_relabel_renames_every_line_of_a_speaker(self):
        self.pm.load_chunks()
        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        self.pm.set_speaker_ok(uid_at(self.pm, 0), True)
        change_lines(self.pm, {self.pm.load_chunks()[1]["uid"]: {"status": "error"}})
        with open(os.path.join(self.root, "voice_config.json"), "w", encoding="utf-8") as f:
            json.dump({**_custom_voices("NARRATOR", "A"), "B": {"type": "custom", "voice": "Serena"}, "A2": {"type": "custom", "alias_of": "A"}}, f)

        self.assertEqual(self.pm.relabel_speaker("NARRATOR", "B"), 2)
        self.assertEqual(self.pm.relabel_speaker("A", "A2"), 1)
        chunks = self.pm.refresh_stale()
        self.assertEqual([c["speaker"] for c in chunks], ["B", "B", "A2"])
        self.assertNotIn("speaker_ok", chunks[0])
        # A new voice needs a new clip; another label of the same voice keeps it.
        self.assertEqual([c["status"] for c in chunks], ["pending", "pending", "done"])
        for old, new in (("B", " "), ("B", "B")):
            with self.assertRaises(ValueError):
                self.pm.relabel_speaker(old, new)

    def test_a_relabelled_narrator_stays_the_narrator(self):
        self.pm.load_chunks()
        single, unreviewed = {"mode": "single"}, {"mode": "multi", "unreviewed": True}
        for narration, old, new, relabelled in (
                (single, "NARRATOR", "Ольга", "Ольга"), (single, "A", "B", "Ольга"), (single, "nobody", "B", "Ольга"),
                (unreviewed, "Ольга", "Лена", "Лена"), (unreviewed, "NARRATOR", "B", "Лена"),
                ({"mode": "multi"}, "Лена", "NARRATOR", "Лена")):
            with self.subTest(narration, old=old):
                # The script keeps the label "NARRATOR", which a review reads.
                before = {"narrator": "NARRATOR", **utils.read_narration(self.root), **narration}
                if "unreviewed" not in narration:
                    before.pop("unreviewed", None)
                utils.save_narration(self.root, **before)
                self.pm.relabel_speaker(old, new)
                self.assertEqual(utils.read_narration(self.root),
                                 {**narration, "narrator": "NARRATOR", "relabelled": relabelled})

    def test_a_label_is_stored_without_outer_spaces(self):
        self.pm.load_chunks()
        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        same = self.pm.update_chunk(uid_at(self.pm, 2), {"speaker": " A "})
        self.assertEqual((same["speaker"], same["status"]), ("A", "done"))
        self.assertEqual(self.pm.update_chunk(uid_at(self.pm, 2), {"speaker": " B"})["speaker"], "B")
        deleted, after, _ = self.pm.delete_chunk(uid_at(self.pm, 2))
        self.assertEqual(self.pm.restore_chunk(after, {**deleted, "speaker": "B "})[2]["speaker"], "B")
        self.assertEqual(self.pm.relabel_speaker(" B ", " C "), 1)
        self.assertEqual(self.pm.load_chunks()[2]["speaker"], "C")
        with self.assertRaises(ValueError):
            self.pm.relabel_speaker("C", " C")

    def test_chunks_tag_changes_with_each_input_of_the_chunk_list(self):
        ref = os.path.join(self.root, "ref.wav")
        with open(ref, "wb") as f:
            f.write(b"x")
        voices_path = os.path.join(self.root, "voice_config.json")
        with open(voices_path, "w", encoding="utf-8") as f:
            json.dump({"NARRATOR": {"type": "clone", "ref_audio": "ref.wav", "ref_text": "Ref."},
                       "A": {"type": "clone", "ref_audio": "ref.wav", "ref_text": "Ref."}}, f)
        self.pm.load_chunks()
        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        # A refresh looks at a reference file once per speaker, and once for its stat, however many lines use it.
        for _ in range(20):
            self.pm.insert_chunk(uid_at(self.pm, 0))
        change_lines(self.pm, {c["uid"]: {"status": "done"} for c in self.pm.load_chunks()})
        with mock.patch("os.stat", wraps=os.stat) as stat:
            self.assertEqual([c["status"] for c in self.pm.refresh_stale()].count("done"), 3)
        self.assertLessEqual(sum(call.args[0] == ref for call in stat.call_args_list), 3)

        tags = [self.pm.chunks_tag()]
        self.assertEqual(self.pm.chunks_tag(), tags[0])

        def write(path, data):
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f)

        for change in (lambda: self.pm.update_chunk(uid_at(self.pm, 0), {"text": "Changed."}),
                       lambda: os.utime(ref, ns=(10 ** 18, 10 ** 18)),
                       lambda: write(voices_path, {"A": {"type": "clone", "ref_audio": "ref.wav", "seed": 1}}),
                       lambda: write(os.environ["ALEXANDRIA_CONFIG_PATH"], {"language": "English"})):
            change()
            tags.append(self.pm.chunks_tag())
        self.assertEqual(len(set(tags)), len(tags))

    def test_chunks_tag_names_the_script_that_has_no_rows_yet(self):
        # The browser asks with the tag of the last answer: with an equal tag it would go on showing that script's rows.
        def write_script(text):
            with open(self.pm.script_path, "w", encoding="utf-8") as f:
                json.dump([{"speaker": "NARRATOR", "text": text}], f)
            if os.path.exists(self.pm.chunks_path):
                os.remove(self.pm.chunks_path)
            tag = self.pm.chunks_tag()
            self.assertEqual([c["text"] for c in self.pm.refresh_stale()], [text])
            return tag

        self.assertNotEqual(write_script("The first script."), write_script("Another script."))

    def test_chunk_list_changes_hold_only_the_rows_that_changed(self):
        def apply(old, changes):
            rows = {c["uid"]: c for c in old}
            rows.update({c["uid"]: c for c in changes["rows"]})
            return [rows[uid] for uid in changes["order"] or [c["uid"] for c in old]]

        sent = self.pm.refresh_stale()
        version, changes = self.pm.chunk_list_changes(sent)
        self.assertIsNone(changes)
        self.assertEqual(self.pm.chunk_list_changes(self.pm.refresh_stale(), version),
                         (version, {"order": None, "rows": []}))

        self.pm.update_chunk(uid_at(self.pm, 1), {"text": "Changed."})
        current = self.pm.refresh_stale()
        new_version, changes = self.pm.chunk_list_changes(current, version)
        self.assertNotEqual(new_version, version)
        self.assertEqual(changes, {"order": None, "rows": [current[1]]})

        # An inserted line moves the rows after it (their ids change), so they are sent too.
        self.pm.insert_chunk(uid_at(self.pm, 0))
        inserted = self.pm.refresh_stale()
        _, changes = self.pm.chunk_list_changes(inserted, new_version)
        self.assertEqual(changes["order"], [c["uid"] for c in inserted])
        self.assertEqual(changes["rows"], inserted[1:])
        self.assertEqual(apply(current, changes), inserted)
        self.assertIsNone(self.pm.chunk_list_changes(inserted, "unknown")[1])

    def test_only_a_multi_voice_book_gets_speaker_checks(self):
        book = os.path.join(self.root, "book.txt")
        with open(book, "w", encoding="utf-8") as f:
            f.write("   – Где ключ? – спросила Вера.\n   – Под ковром.\n")
        utils.atomic_json_write({"input_file_path": book}, os.path.join(self.root, "state.json"))
        utils.atomic_json_write([
            {"speaker": "Ольга", "text": "– Где ключ? – спросила Вера.", "instruct": ""},
            {"speaker": "Ольга", "text": "– Под ковром.", "instruct": "calm"}], self.pm.script_path)
        self.pm.load_chunks()

        def flags():
            return [(f["id"], f["kind"], (f["parts"] or [{}])[0].get("speaker")) for f in self.pm.speaker_checks()]
        utils.save_narration(self.root, "single", "Ольга")
        self.assertEqual(flags(), [])
        utils.save_narration(self.root, "multi", "Ольга", unreviewed=True)
        self.assertEqual(flags(), [(0, "speech_in_narration", None), (1, "speech_in_narration", None)])
        self.pm.update_chunk(uid_at(self.pm, 1), {"speaker": "ВЕРА"})
        self.assertEqual(flags(), [(0, "speech_in_narration", None)])
        self.pm.relabel_speaker("Ольга", "Лена")
        self.assertEqual(flags(), [(0, "speech_in_narration", None)])
        utils.save_narration(self.root, "multi", "Лена")
        self.assertEqual(flags(), [(0, "mixed_line", "Лена"), (0, "unknown_label", None)])

    def test_speaker_checks_need_the_book(self):
        self.pm.load_chunks()
        self.assertIsNone(self.pm.speaker_checks())

    def test_store_clip_gives_every_take_a_file_of_its_own(self):
        row, contents = mock.Mock(uid="u", canonical="A"), {}
        for data in (b"ONE", b"TWO"):
            temp = os.path.join(self.root, "temp_chunk_u.wav")
            with open(temp, "wb") as f:
                f.write(data)
            contents[self.pm._store_clip(temp, row)] = data
        self.assertEqual(len(contents), 2)
        for clip, data in contents.items():
            self.assertRegex(clip, "^voicelines/voiceline_u_a_[0-9a-f]{12}.wav$")
            with open(os.path.join(self.root, clip), "rb") as f:
                self.assertEqual(f.read(), data)

    def test_audacity_export_replaces_its_zip(self):
        self.pm.load_chunks()
        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
        self.assertTrue(self.pm.export_audacity(text_integrity.lines_digest(self.pm.load_chunks()))[0])
        first, kept = os.path.join(self.root, "audacity_export.zip"), os.path.join(self.root, "keep.zip")
        with open(first, "rb") as f:
            before = f.read()
        os.link(first, kept)
        self.pm.update_chunk(uid_at(self.pm, 0), {"pause_after": 3000})
        self.assertTrue(self.pm.export_audacity(text_integrity.lines_digest(self.pm.load_chunks()))[0])
        with open(kept, "rb") as f:
            self.assertEqual(f.read(), before)
        with open(first, "rb") as f:
            self.assertNotEqual(f.read(), before)

    def test_reset_after_open_forgets_the_previous_project(self):
        self.pm.load_chunks()
        with mock.patch.object(clip_check, "needs_check", lambda text: True):
            line = self.pm.load_chunks()[0]
            fields, _ = self.pm._clip_fields("One.", "voicelines/x.wav", self.pm.render_signature(
                line, self.pm._load_voice_config(), self.pm._load_config()), _request("One."), _settings())
        uid = line["uid"]
        change_lines(self.pm, {uid: fields})
        job = {"uid": uid, **{k: fields[k] for k in ("audio_path", "render_sig", "clip_version")}}
        self.pm._apply_check_result(job, True, "one", None)
        self.pm._unsaved_clips["other"] = project._RenderEnd(None, {"status": "done"})
        self.pm._dropped_clips.add("voicelines/y.wav")
        version, _ = self.pm.chunk_list_changes(self.pm.load_chunks())
        timer, tag = self.pm._save_timer, self.pm.chunks_tag()
        self.assertEqual(self.pm.load_chunks()[0]["status"], "done")

        self.pm.reset_after_open()
        self.assertEqual((self.pm._unsaved_clips, self.pm._unsaved_checks, self.pm._unsaved_ends, self.pm._dropped_clips,
                          self.pm._save_timer, self.pm.engine), ({}, {}, [], set(), None, None))
        self.assertTrue(timer.finished.is_set())
        self.assertEqual(self.pm.load_chunks()[0]["status"], "checking")
        self.assertNotEqual(self.pm.chunks_tag(), tag)
        self.assertIsNone(self.pm.chunk_list_changes(self.pm.load_chunks(), version)[1])


class TextIntegrityTests(unittest.TestCase):
    """The lines of the script or the Editor compared with the whole book."""
    BOOK = ("Глава 1\n\nВечер был холодным. Ветер стих.\n\n– Где Ясарик? – спросил Вальдор.\n\n***\n\n"
            "Никто не ответил ему. Огни погасли один за другим.\n")
    LINES = [structure_entry(HEADING, "Глава 1"),
             {"speaker": "NARRATOR", "text": "Вечер был холодным. Ветер стих.", "instruct": "n"},
             {"speaker": "ВАЛЬДОР", "text": "– Где Ясарик?", "instruct": "n"},
             {"speaker": "NARRATOR", "text": "спросил Вальдор.", "instruct": "n"},
             structure_entry(SCENE_BREAK),
             {"speaker": "NARRATOR", "text": "Никто не ответил ему.", "instruct": "n"},
             {"speaker": "NARRATOR", "text": "Огни погасли один за другим.", "instruct": "n"}]

    def check(self, book, *texts):
        """book_discrepancies of rows with these texts and the uids "0", "1", ..."""
        return text_integrity.book_discrepancies(
            book, [{"uid": str(k), "text": text} for k, text in enumerate(texts)], "Russian")

    def texts(self, **replaced):
        """The texts of LINES, with those of the rows r<index> replaced by a list of texts."""
        return [text for k, line in enumerate(self.LINES) for text in replaced.get(f"r{k}", [line["text"]])]

    def test_faithful_lines_have_no_discrepancy(self):
        self.assertEqual(self.check(self.BOOK, *self.texts()), [])
        self.assertEqual(self.check(self.BOOK.replace("был холодным", "былхолодным"), *self.texts()), [])
        self.assertEqual(self.check(self.BOOK, *self.texts(r0=["Глава один"])), [])

    def test_digits_at_the_border_of_two_rows_stay_two_numbers(self):
        self.assertEqual(self.check("Их было 40.\n\n300 ушли.", "Их было 40", "300 ушли."), [])
        self.assertEqual(self.check("Их было 40 000 человек.", "Их было 40", "000 человек."), [])
        self.assertEqual([(d["book_text"], d["line_text"]) for d in self.check("Их было 12 и 3.", "Их было 1 и 23.")],
                         [("12", "1"), ("3.", "23.")])

    def test_each_kind_is_reported_once(self):
        cases = {
            "a sentence between two rows": ("missing", self.texts(r1=["Вечер был холодным."]), "Ветер стих.", "", [1, 2]),
            "a whole row": ("missing", self.texts(r5=[]), "Никто не ответил ему.", "", [3, 5]),
            "a word in a row": ("missing", self.texts(r5=["Никто ответил ему."]), "не", "", [5]),
            "the last words": ("missing", self.texts(r6=["Огни погасли один"]), "за другим.", "", [6]),
            "changed": ("changed", self.texts(r1=["Вечер был холодным. Ветер утих."]), "стих.", "утих.", [1]),
            "changed at a border": ("changed", self.texts(r5=["Никто не ответил"], r6=["ей. Огни погасли один за другим."]),
                                    "ему.", "ей.", [6]),
            "repeated": ("repeated", self.texts(r5=["Никто не ответил ему."] * 2), "", "Никто не ответил ему.", [6]),
            "repeated in a row": ("repeated", self.texts(r5=["Никто не не ответил ему."]), "", "не", [5]),
            "moved": ("moved", self.texts(r1=["Вечер был холодным."], r3=["спросил Вальдор.", "Ветер стих."]),
                      "Ветер стих.", "Ветер стих.", [4]),
            "extra": ("extra", self.texts(r5=["Никто так и не ответил ему."]), "", "так и", [5]),
        }
        for name, (kind, texts, book_text, line_text, rows) in cases.items():
            with self.subTest(name):
                found = self.check(self.BOOK, *texts)
                self.assertEqual([(d["kind"], d["book_text"], d["line_text"], d["rows"]) for d in found],
                                 [(kind, book_text, line_text, rows)])
                self.assertEqual(found[0]["uids"], [str(row) for row in rows])
                start, end = found[0]["context_range"]
                self.assertEqual(found[0]["context"][start:end], book_text)
                if book_text:
                    start, end = found[0]["book"]
                    self.assertEqual(self.BOOK[start:end], book_text)
                    self.assertEqual(found[0]["context"], self.BOOK[max(0, start - 60):end + 60])
                else:
                    self.assertIsNone(found[0]["book"])
                    self.assertIn(found[0]["context"], self.BOOK)
                self.assertRegex(found[0]["id"], "^[0-9a-f]{16}$")

    def test_words_the_book_does_not_have_are_placed_in_it(self):
        for texts, words, before, after in (
                (self.texts(r5=["Никто так и не ответил ему."]), "так и", "Никто", " не ответил ему."),
                (self.texts(r5=["Никто не не ответил ему."]), "не", "Никто не", " ответил ему."),
                (self.texts(r5=["Никто не ответил ему."] * 2), "Никто не ответил ему.", "ответил ему.", " Огни погасли"),
                (self.texts(r1=["Вечер был холодным. Ветер стих. Совсем."]), "Совсем.", "Ветер стих.", "\n\n– Где"),
                (self.texts(r0=["Вот Глава 1"]), "Вот", "", "Глава 1"),
                (self.texts(r6=["Огни погасли один за другим. Совсем."]), "Совсем.", "один за другим.", "\n")):
            with self.subTest(words=words, before=before):
                [found] = self.check(self.BOOK, *texts)
                start, end = found["context_range"]
                self.assertEqual((found["line_text"], start), (words, end))
                self.assertTrue(found["context"][:start].endswith(before), found)
                self.assertTrue(found["context"][start:].startswith(after), found)

    def test_long_quotations_are_cut_in_the_middle(self):
        limit = text_integrity.QUOTED_CHARS
        lines = self.long_book()[:60]
        book = "\n".join(lines)
        lost, extra = "\n".join(lines[20:40]), re.sub(r"(\w)\b", r"\1щ", " ".join(lines[:20]))   # words of no line
        for texts, kind, book_text, line_text in (
                (lines[:20] + lines[40:], "missing", lost, ""),
                (lines[:40] + [extra] + lines[40:], "extra", "", extra),
                (lines[:20] + [extra] + lines[40:], "changed", lost, extra)):
            with self.subTest(kind):
                [found] = self.check(book, *texts)
                self.assertEqual(found["kind"], kind)
                for quoted, whole in ((found["book_text"], book_text), (found["line_text"], line_text)):
                    if whole:
                        start, end = quoted.split(" … ")
                        self.assertTrue(whole.startswith(start) and whole.endswith(end), quoted)
                        self.assertTrue(abs(len(start) - len(end)) <= 1 and limit - 2 <= len(quoted) <= limit, quoted)
                    else:
                        self.assertEqual(quoted, "")
                start, end = found["context_range"]
                self.assertEqual(found["context"][start:end], found["book_text"])
                at = book.index(lines[20]) if book_text else book.index(lines[40]) - 1
                self.assertEqual((found["context"][:start], found["context"][end:]),
                                 (book[at - 60:at], book[at + len(book_text):][:60]))
                if book_text:   # the record is still of all words
                    self.assertEqual(found["book"], [at, at + len(lost)])
        # Records that differ only in the part that is not quoted are different ones.
        other = lines[:30] + ["Другие слова."] + lines[31:]
        ids = {self.check("\n".join(b), *b[:20], *b[40:])[0]["id"] for b in (lines, other)}
        self.assertEqual(len(ids), 2)
        # A text of just the limit is whole.
        for size, whole in ((limit, True), (limit + 1, False)):
            sentence = "х" * (size - 1) + "."
            self.assertEqual(self.check(sentence + " Конец.", "Конец.")[0]["book_text"] == sentence, whole)

    def test_structure_entries_are_part_of_the_book(self):
        self.assertEqual(text_integrity.book_discrepancies(self.BOOK, self.LINES, "Russian"), [])
        found = text_integrity.book_discrepancies(self.BOOK, self.LINES[1:], "Russian")
        self.assertEqual([(d["kind"], d["book_text"], d["rows"], d["uids"]) for d in found],
                         [("missing", "Глава 1", [0], [])])

    def test_whole_sentences_are_quoted_where_the_next_one_begins_alike(self):
        book = "Стало тихо. Он ждал ответа. Он ушёл. Он ждал утра."
        for texts, kind, quote, rows in (
                (["Стало тихо.", "Он ушёл.", "Он ждал утра."], "missing", "Он ждал ответа.", [0, 1]),
                (["Стало тихо.", "Он ждал ответа.", "Он ждал утра."], "missing", "Он ушёл.", [1, 2]),
                (["Стало тихо.", "Он ждал ответа.", "Он ушёл.", "Он молчал.", "Он ждал утра."], "extra", "Он молчал.", [3]),
                (["Стало тихо.", "Он ждал ответа.", "Он ждал ответа.", "Он ушёл.", "Он ждал утра."],
                 "repeated", "Он ждал ответа.", [2])):
            with self.subTest(texts=texts):
                self.assertEqual([(d["kind"], d["book_text"] or d["line_text"], d["rows"])
                                  for d in self.check(book, *texts)], [(kind, quote, rows)])

    def test_a_short_phrase_far_away_was_not_moved(self):
        middle = " ".join(f"слово{chr(1072 + k // 30)}{chr(1072 + k % 30)}" for k in range(400))
        for phrase, kinds in (("Он молчал.", ["missing", "extra"]), ("Он долго молчал и ждал.", ["moved"])):
            with self.subTest(phrase):
                book = f"Стало тихо. {phrase} {middle}. Наступила ночь."
                found = self.check(book, "Стало тихо.", f"{middle}.", phrase, "Наступила ночь.")
                self.assertEqual([d["kind"] for d in found], kinds)
        near = " ".join(middle.split()[:100])
        found = self.check(f"Стало тихо. Он молчал. {near}. Наступила ночь.",
                           "Стало тихо.", f"{near}.", "Он молчал.", "Наступила ночь.")
        self.assertEqual([(d["kind"], d["rows"]) for d in found], [("moved", [2])])

    def test_every_discrepancy_has_its_own_id_and_a_row(self):
        for book, texts in (("Да. Нет. Да. Нет. Да.", ["Да.", "Да.", "Нет.", "Нет."]), ("Да.", ["Да. Да.", "Да."]),
                            ("Да, нет, да.", ["", "***"]), ("Да.", ["***", "", "Да.", "", "Нет."]),
                            ("Нет. Да.", ["", "Да."]), ("", ["Да."])):
            with self.subTest(book=book, texts=texts):
                found = self.check(book, *texts)
                self.assertTrue(found)
                self.assertEqual(len({d["id"] for d in found}), len(found))
                self.assertTrue(all(d["rows"] for d in found), found)
        # The id of a discrepancy does not depend on the others.
        alone = self.check(self.BOOK, *self.texts(r5=["Никто ответил ему."]))
        both = self.check(self.BOOK, *self.texts(r1=["Ветер стих."], r5=["Никто ответил ему."]))
        self.assertEqual([d["id"] for d in both[1:]], [d["id"] for d in alone])

    @staticmethod
    def long_book(seed=1):
        """1,500 paragraphs of 8 words."""
        words = [f"{a}{b}{c}{d}" for a in "бвгджзк" for b in "аеиоу" for c in "лмнрст" for d in ("а", "ом", "ели")]
        chosen = random.Random(seed).choices(words, k=12_000)
        return [" ".join(chosen[k:k + 8]).capitalize() + "." for k in range(0, len(chosen), 8)]

    def test_soft_hyphens_in_the_book_are_no_discrepancies(self):
        lines = self.long_book()
        book = "\n".join(re.sub(r"(\w\w)(?=\w\w)", "\\1\u00ad", line) for line in lines)
        self.assertGreater(book.count("\u00ad"), 10_000)
        self.assertEqual(self.check(book, *lines), [])
        found = self.check(book, *lines[:700], *lines[701:])
        self.assertEqual([(d["kind"], d["book_text"], d["rows"], "other_book" in d) for d in found],
                         [("missing", book.split("\n")[700], [699, 700], False)])

    def test_words_cut_differently_are_not_another_book(self):
        text = " ".join(self.long_book())
        cut = re.sub(r"(\w\w)(?=\w)", r"\1 ", text)
        glued = re.sub(r"(\w) (\w+) ", r"\1\2 ", text)
        for book, lines in ((text, cut), (cut, text), (text, glued), (glued, cut)):
            with mock.patch.object(text_integrity, "word_differences", return_value=[]) as compare:
                self.assertEqual(self.check(book, lines), [])
            compare.assert_called_once()

    def test_lines_of_another_book_are_one_discrepancy(self):
        book, lines = "\n".join(self.long_book(1)), self.long_book(2)
        with mock.patch.object(text_integrity, "word_differences") as compare:
            found = self.check(book, *lines)
        compare.assert_not_called()
        # Only the starts of the two texts are quoted.
        self.assertEqual([{k: v for k, v in d.items() if k not in ("id", "rows", "uids")} for d in found],
                         [{"kind": "changed", "other_book": True, "book": [0, 60], "book_text": book[:60],
                           "line_text": " ".join(lines)[:60], "context": book[:120], "context_range": [0, 60]}])
        self.assertEqual((found[0]["rows"], len(found[0]["uids"])), (list(range(1500)), 1500))
        self.assertNotEqual(self.check(book, *lines[:-1])[0]["id"], found[0]["id"])

    def test_digest_is_that_of_the_texts_and_ids_in_order(self):
        digest = text_integrity.lines_digest(self.LINES)
        self.assertEqual(text_integrity.lines_digest([dict(line, uid=None) for line in self.LINES]), digest)
        self.assertEqual(text_integrity.lines_digest([dict(line, speaker="x") for line in self.LINES]), digest)
        for changed in (self.LINES[:4] + self.LINES[5:], self.LINES[::-1],
                        [dict(self.LINES[0], uid="u"), *self.LINES[1:]], [dict(self.LINES[0], text="Глава"), *self.LINES[1:]]):
            self.assertNotEqual(text_integrity.lines_digest(changed), digest)

    def test_summary(self):
        self.assertEqual(text_integrity.summary([]), "Text check: the lines have every word of the book.")
        found = self.check(self.BOOK, *self.texts(r1=["Вечер холодным. Ветер стих."],
                                                  r5=["Никто не ответил\nей."], r6=["Огни вдруг погасли один за другим."]))
        self.assertEqual(text_integrity.summary(found).splitlines(), [
            "Text check: 3 discrepancies (1 missing, 1 extra, 1 changed)",
            f"  missing at {self.BOOK.index('был ')}: 'был' / ''",
            f"  changed at {self.BOOK.index('ему.')}: 'ему.' / 'ей.'", "  extra in row 7: '' / 'вдруг'"])
        many = text_integrity.summary(self.check(" ".join(f"слово{c} да" for c in "абвгдежзиклм"), "да " * 12))
        self.assertEqual(len(many.splitlines()), 11)

    # --- ProjectManager.text_check --------------------------------------------

    def project(self, lines=None, book=BOOK):
        """A ProjectManager on a new root with the book and `lines` (LINES) as its script."""
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        config = os.path.join(self.root, "config.json")
        env = mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": config})
        env.start()
        self.addCleanup(env.stop)
        self.write("config.json", {"language": "Russian", "tts": {"clone_engine": "qwen"}})
        self.book_path = os.path.join(self.root, "book.txt")
        with open(self.book_path, "w", encoding="utf-8") as f:
            f.write(book)
        self.write("state.json", {"input_file_path": self.book_path})
        self.write("annotated_script.json", self.LINES if lines is None else lines)
        return project.ProjectManager(self.root)

    def write(self, name, data):
        utils.atomic_json_write(data, os.path.join(self.root, name))

    def stored(self):
        with open(os.path.join(self.root, "text_check.json"), encoding="utf-8") as f:
            return f.read()

    def test_result_is_reused_until_lines_change(self):
        pm = self.project()
        pm.load_chunks()
        first = pm.text_check()
        self.assertEqual((first["discrepancies"], first["unresolved"], first["fallback_rows"], first["source_id"]),
                         ([], 0, [], utils.source_id(self.book_path)))
        with mock.patch.object(text_integrity, "book_discrepancies", side_effect=AssertionError):
            self.assertEqual(pm.text_check(), first)
            self.assertEqual(project.ProjectManager(self.root).text_check(), first)
        pm.update_chunk(uid_at(pm, 1), {"text": "Вечер был холодным."})
        changed = pm.text_check()
        self.assertGreater(changed["checked_at"], first["checked_at"])
        self.assertEqual((changed["unresolved"], [(d["kind"], d["approved"], d["note"], d["uids"])
                                                  for d in changed["discrepancies"]]),
                         (1, [("missing", False, "", [c["uid"] for c in pm.load_chunks()[1:3]])]))
        time.sleep(0.02)    # longer than a tick of the clock
        self.assertGreater(pm.text_check(force=True)["checked_at"], changed["checked_at"])

    def test_result_is_not_reused_for_another_book_language_or_check(self):
        pm = self.project()
        pm.text_check()
        real, calls = text_integrity.book_discrepancies, []

        def compared():
            """Whether text_check compares again, now and at once after that."""
            calls.clear()
            with mock.patch.object(text_integrity, "book_discrepancies",
                                   side_effect=lambda *a: calls.append(a) or real(*a)):
                pm.text_check()
                pm.text_check()
            return len(calls)
        self.assertEqual(compared(), 0)
        self.write("config.json", {"language": "English"})
        self.assertEqual((compared(), calls[0][2]), (1, "English"))
        with open(self.book_path, "a", encoding="utf-8") as f:
            f.write("Конец.")
        self.assertEqual(compared(), 1)
        for module, name in ((script_check, "CHECK_VERSION"), (text_integrity, "FORMAT")):
            with mock.patch.object(module, name, 99):
                self.assertEqual(compared(), 1, name)

    def test_script_is_checked_until_the_editor_has_lines(self):
        pm = self.project(self.LINES[1:])
        self.assertEqual([(d["rows"], d["uids"]) for d in pm.text_check()["discrepancies"]], [([0], [])])
        self.assertFalse(os.path.exists(pm.chunks_path))
        uid = pm.load_chunks()[0]["uid"]
        self.assertEqual([(d["rows"], d["uids"]) for d in pm.text_check()["discrepancies"]], [([0], [uid])])

    def test_no_lines_give_no_check(self):
        self.assertIsNone(self.project([]).text_check())
        self.assertFalse(os.path.exists(os.path.join(self.root, "text_check.json")))

    def test_missing_book_is_an_error(self):
        pm = self.project()
        pm.text_check()
        before = self.stored()
        for state in ({"input_file_path": os.path.join(self.root, "gone.txt")}, {}, None):
            with self.subTest(state=state):
                if state is None:
                    os.remove(os.path.join(self.root, "state.json"))
                else:
                    self.write("state.json", state)
                with self.assertRaises(utils.ProjectFileError) as caught:
                    pm.text_check()
                self.assertEqual(str(caught.exception), "the book of this project is missing: upload it again")
        self.assertEqual(self.stored(), before)

    def test_damaged_files_are_an_error_and_stay(self):
        pm = self.project()
        pm.text_check()
        for name in ("text_check.json", "state.json", "annotated_script.json", "config.json", "book.txt"):
            path = os.path.join(self.root, name)
            with open(path, "rb") as f:
                good = f.read()
            for content in (b"\xff\xfe",) if name == "book.txt" else (b"{broken", b'"text"'):
                with self.subTest(file=name, content=content):
                    with open(path, "wb") as f:
                        f.write(content)
                    before = self.stored() if name != "text_check.json" else None
                    for force in (False, True):
                        with self.assertRaisesRegex(utils.ProjectFileError, f"^{name} is unreadable"):
                            pm.text_check(force)
                    with open(path, "rb") as f:
                        self.assertEqual(f.read(), content)
                    if before is not None:
                        self.assertEqual(self.stored(), before)
            with open(path, "wb") as f:
                f.write(good)

    def test_book_with_garbled_quotes_is_read_as_the_script_is_made(self):
        garbled = "I don\u00e2\u20ac\u2122t know, \u00e2\u20ac\u0153he said\u00e2\u20ac\u00a6 \u00e2\u20ac\u201d No.\u00e2\u20ac\x9d"
        meant = "I don\u2019t know, \u201che said\u2026 \u2014 No.\u201d"
        pm = self.project([{"speaker": "NARRATOR", "text": meant, "instruct": ""}], garbled)
        self.assertEqual(utils.read_book(self.book_path), meant)
        self.assertEqual(pm.text_check()["discrepancies"], [])
        self.assertEqual(speaker_checks.load_inputs(self.root, True)[0], utils.read_book(self.book_path))

    def test_book_in_decomposed_letters_is_read_in_composed_ones(self):
        text = "Новый корабль вошёл в гавань, и каждый моряк смотрел на него."
        decomposed = unicodedata.normalize("NFD", text)
        self.assertNotEqual(decomposed, text)
        pm = self.project([{"speaker": "NARRATOR", "text": text, "instruct": ""}], decomposed)
        self.assertEqual(utils.read_book(self.book_path), text)
        self.assertEqual(pm.text_check()["discrepancies"], [])

    def test_fallback_rows_are_listed_in_a_multi_voice_book(self):
        lines = [dict(line, **({"fallback": True} if k in (5, 6) else {})) for k, line in enumerate(self.LINES)]
        lines[6]["instruct"] = "other"  # its own row
        pm = self.project(lines)
        rows = pm.load_chunks()
        marked = [c["uid"] for c in rows[-2:]]
        self.assertEqual(pm.text_check()["fallback_rows"], marked)
        self.assertNotIn("fallback", self.stored())
        pm.set_speaker_ok(uid_at(pm, len(rows) - 1), True)
        self.assertEqual(pm.text_check()["fallback_rows"], marked[:1])
        pm.set_speaker_ok(uid_at(pm, len(rows) - 1), False)
        pm.update_chunk(uid_at(pm, len(rows) - 1), {"text": "Огни погасли один за другим!"})
        self.assertEqual(pm.text_check()["fallback_rows"], marked)
        pm.update_chunk(uid_at(pm, len(rows) - 2), {"speaker": "ВАЛЬДОР"})
        self.assertEqual(pm.text_check()["fallback_rows"], marked[1:])
        # Nobody has said that the narrator is right when the row gets it again.
        pm.update_chunk(uid_at(pm, len(rows) - 2), {"speaker": "NARRATOR"})
        self.assertEqual(pm.text_check()["fallback_rows"], marked)
        pm.relabel_speaker("NARRATOR", "РАССКАЗЧИК")
        self.assertEqual(pm.text_check()["fallback_rows"], [])
        pm.relabel_speaker("РАССКАЗЧИК", "NARRATOR")
        self.assertEqual(pm.text_check()["fallback_rows"], marked)
        # "Speaker is fine" was said about the speaker the row had then.
        for change in (lambda new: pm.update_chunk(uid_at(pm, len(rows) - 2), {"speaker": new}),
                       lambda new: pm.relabel_speaker(pm.load_chunks()[-2]["speaker"], new)):
            pm.set_speaker_ok(uid_at(pm, len(rows) - 2), True)
            self.assertEqual(pm.text_check()["fallback_rows"], marked[1:])
            change("ДОРН")
            change("NARRATOR")
            self.assertEqual(pm.text_check()["fallback_rows"], marked)

    def test_fallback_rows_are_listed_in_a_one_voice_book(self):
        marked = [dict(line, **({} if "structure" in line else {"speaker": "NARRATOR", "fallback": True}))
                  for line in self.LINES]
        one_read = [dict(line) for line in marked]
        del one_read[2]["fallback"]
        one_read[2]["instruct"] = "other"   # its own row
        pm = self.project(one_read)
        rows = pm.load_chunks()
        self.assertEqual([bool(c.get("fallback")) for c in rows], [False, True, False, True, True])
        self.assertEqual(pm.text_check()["fallback_rows"], [rows[k]["uid"] for k in (1, 3, 4)])

        pm = self.project(marked)
        rows = pm.load_chunks()
        self.assertEqual([bool(c.get("heading")) for c in rows], [True, False, False])
        self.assertEqual(pm.text_check()["fallback_rows"], [c["uid"] for c in rows[1:]])
        pm.insert_chunk(uid_at(pm, 0))      # a row without text is no line
        self.assertEqual(pm.text_check()["fallback_rows"], [c["uid"] for c in rows[1:]])
        pm.update_chunk(uid_at(pm, 2), {"speaker": "ВАЛЬДОР"})
        self.assertEqual(pm.text_check()["fallback_rows"], [rows[2]["uid"]])
        pm.update_chunk(uid_at(pm, 2), {"speaker": "NARRATOR"})
        self.assertEqual(pm.text_check()["fallback_rows"], [c["uid"] for c in rows[1:]])
        pm.set_speaker_ok(uid_at(pm, 2), True)
        self.assertEqual(pm.text_check()["fallback_rows"], [rows[2]["uid"]])

    def test_fallback_lines_are_counted_before_the_editor_opens(self):
        lines = [dict(line, **({"fallback": True} if k in (2, 5, 6) else {})) for k, line in enumerate(self.LINES)]
        lines[2]["speaker"] = "ВАЛЬДОР"
        lines[6]["instruct"] = "other"  # its own row
        pm = self.project(lines)
        check = pm.text_check()
        self.assertEqual((check["fallback_lines"], check["fallback_rows"]), (2, []))    # script entries have no uids
        self.assertFalse(os.path.exists(pm.chunks_path))
        pm.load_chunks()
        check = pm.text_check()
        self.assertEqual((check["fallback_lines"], len(check["fallback_rows"])), (2, 2))
        pm.set_speaker_ok(uid_at(pm, len(pm.load_chunks()) - 1), True)
        self.assertEqual(pm.text_check()["fallback_lines"], 1)
        self.assertEqual(self.project().text_check()["fallback_lines"], 0)

    def test_a_row_inserted_after_a_fallback_row_has_its_mark(self):
        pm = self.project([dict(line, **({"fallback": True} if k == 1 else {})) for k, line in enumerate(self.LINES)])
        row = pm.load_chunks()[1]
        pm.insert_chunk(uid_at(pm, 1))
        self.assertEqual(pm.text_check()["fallback_rows"], [row["uid"]])    # nothing to read in the new row yet
        pm.update_chunk(uid_at(pm, 1), {"text": "Вечер был холодным."})
        pm.update_chunk(uid_at(pm, 2), {"text": "Ветер стих."})
        check = pm.text_check()
        self.assertEqual((check["discrepancies"], check["fallback_rows"]),
                         ([], [c["uid"] for c in pm.load_chunks()[1:3]]))
        pm.insert_chunk(uid_at(pm, 0))
        self.assertNotIn("fallback", pm.load_chunks()[1])

    # --- Approvals --------------------------------------------------------------

    def project_with_a_cut(self):
        """(ProjectManager, the id of its only discrepancy): row 1 lacks its second sentence."""
        pm = self.project()
        pm.update_chunk(uid_at(pm, 1), {"text": "Вечер был холодным."})
        [found] = pm.text_check()["discrepancies"]
        return pm, found["id"]

    @staticmethod
    def approvals(check):
        """(how many are unresolved, {id: (approved, note)}) of a text_check."""
        return check["unresolved"], {d["id"]: (d["approved"], d["note"]) for d in check["discrepancies"]}

    def test_approval_resolves_a_discrepancy(self):
        pm, cut = self.project_with_a_cut()
        self.assertEqual(self.approvals(pm.text_check()), (1, {cut: (False, "")}))
        approved = pm.approve_text_discrepancies([cut], "a repeated sentence")
        self.assertEqual(self.approvals(approved), (0, {cut: (True, "a repeated sentence")}))
        self.assertEqual(pm.text_check(), approved)
        stored = json.loads(self.stored())["approvals"][cut]
        self.assertEqual((stored["note"], stored["rows_digest"]),
                         ("a repeated sentence", text_integrity.lines_digest(pm.load_chunks()[1:3])))
        self.assertGreaterEqual(stored["approved_at"], approved["checked_at"])
        # Another discrepancy is not approved with it, and a new comparison keeps the approval.
        pm.update_chunk(uid_at(pm, 4), {"text": "Никто не ответил ей."})
        unresolved, notes = self.approvals(pm.text_check())
        self.assertEqual((unresolved, len(notes), notes[cut]), (1, 2, (True, "a repeated sentence")))
        self.assertEqual(self.approvals(pm.text_check(force=True)), (unresolved, notes))

    def test_editing_an_approved_line_voids_the_approval(self):
        for checked in (False, True):
            with self.subTest(checked_in_between=checked):
                pm, cut = self.project_with_a_cut()
                pm.approve_text_discrepancies([cut], "fine")
                pm.update_chunk(uid_at(pm, 1), {"text": "Вечер стал холодным."})
                if checked:
                    unresolved, notes = self.approvals(pm.text_check())
                    self.assertEqual((unresolved, len(notes), notes[cut]), (2, 2, (False, "")))
                pm.update_chunk(uid_at(pm, 1), {"text": "Вечер был холодным."})
                self.assertEqual(self.approvals(pm.text_check()), (0, {cut: (True, "fine")}))
        # The words are the same, but it is another text than the one that was approved.
        pm.update_chunk(uid_at(pm, 1), {"text": "Вечер был холодным!"})
        self.assertEqual(self.approvals(pm.text_check()), (1, {cut: (False, "")}))
        # The row after the missing words belongs to the discrepancy too.
        pm.update_chunk(uid_at(pm, 1), {"text": "Вечер был холодным."})
        pm.update_chunk(uid_at(pm, 2), {"text": "– Где Ясарик?!"})
        self.assertEqual(self.approvals(pm.text_check()), (1, {cut: (False, "")}))
        pm.approve_text_discrepancies([cut], "still fine")
        self.assertEqual(self.approvals(pm.text_check()), (0, {cut: (True, "still fine")}))

    def test_moved_words_are_approved_at_their_place(self):
        pm = self.project([{"speaker": "NARRATOR", "text": text, "instruct": str(k)}
                           for k, text in enumerate(self.long_book()[:12])], "\n".join(self.long_book()[:12]))
        rows = pm.load_chunks()

        def order(*places):
            pm.save_chunks([dict(rows[k], id=n) for n, k in enumerate(places)])
            check = pm.text_check()
            self.assertEqual([(d["kind"], d["uids"]) for d in check["discrepancies"]], [("moved", [rows[2]["uid"]])])
            return check["unresolved"]
        there = (0, 1, 3, 4, 5, 2, 6, 7, 8, 9, 10, 11)
        self.assertEqual(order(*there), 1)
        [found] = pm.text_check()["discrepancies"]
        self.assertEqual(pm.approve_text_discrepancies([found["id"]], "fine")["unresolved"], 0)
        # The same words of the same row at other places, the last one between no two rows.
        for other in ((0, 1, 3, 4, 5, 6, 7, 8, 2, 9, 10, 11), (0, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 2)):
            self.assertEqual(order(*other), 1)
            self.assertEqual(pm.text_check()["discrepancies"][0]["id"], found["id"])
            self.assertEqual(order(*there), 0)
        for beside in (4, 6):
            text = pm.load_chunks()[beside]["text"]
            pm.update_chunk(uid_at(pm, beside), {"text": text + "!"})
            self.assertEqual(pm.text_check()["unresolved"], 1, "a changed row beside it")
            pm.update_chunk(uid_at(pm, beside), {"text": text})
            self.assertEqual(pm.text_check()["unresolved"], 0)
        pm.update_chunk(uid_at(pm, 8), {"text": pm.load_chunks()[8]["text"] + "!"})
        self.assertEqual(pm.text_check()["unresolved"], 0, "a changed row elsewhere")

    def test_approval_survives_a_restart(self):
        pm, cut = self.project_with_a_cut()
        approved = pm.approve_text_discrepancies([cut], "fine")
        self.assertEqual(project.ProjectManager(self.root).text_check(), approved)

    def test_approvals_end_with_their_book(self):
        pm, cut = self.project_with_a_cut()
        pm.approve_text_discrepancies([cut], "fine")
        with open(self.book_path, "a", encoding="utf-8") as f:
            f.write(" ")    # the same words, but another source_id
        self.assertEqual(self.approvals(pm.text_check()), (1, {cut: (False, "")}))
        with open(self.book_path, "w", encoding="utf-8") as f:
            f.write(self.BOOK)
        self.assertEqual(self.approvals(pm.text_check()), (1, {cut: (False, "")}))

    def test_only_a_current_discrepancy_can_be_approved(self):
        pm, cut = self.project_with_a_cut()
        before = self.stored()
        with self.assertRaises(KeyError):
            pm.approve_text_discrepancies([cut, "0" * 16], "fine")
        self.assertEqual(self.stored(), before)
        pm.update_chunk(uid_at(pm, 1), {"text": "Вечер был холодным. Ветер стих."})
        with self.assertRaises(KeyError):
            pm.approve_text_discrepancies([cut], "fine")
        with self.assertRaises(KeyError):
            self.project([]).approve_text_discrepancies([cut], "fine")

    def test_lines_of_another_book_cannot_be_approved(self):
        pm = self.project([{"speaker": "NARRATOR", "text": "Совсем другая книга о другом городе.", "instruct": ""}])
        with mock.patch.object(text_integrity, "ALIGNED_WORDS", 2):
            [found] = pm.text_check()["discrepancies"]
            self.assertTrue(found["other_book"])
            with self.assertRaisesRegex(ValueError, "made from another book.*generate the script again"):
                pm.approve_text_discrepancies([found["id"]], "fine")
            self.assertEqual(pm.text_check()["unresolved"], 1)

    def test_approval_is_of_the_editors_rows(self):
        lines = [dict(line) for line in self.LINES]
        lines[1]["text"] = "Вечер был холодным."
        pm = self.project(lines)
        [found] = pm.text_check()["discrepancies"]
        self.assertEqual((found["uids"], os.path.exists(pm.chunks_path)), ([], False))
        self.assertEqual(self.approvals(pm.approve_text_discrepancies([found["id"]], "fine")),
                         (0, {found["id"]: (True, "fine")}))
        pm.load_chunks()
        self.assertEqual(pm.text_check()["unresolved"], 0)

    def test_a_damaged_check_can_be_deleted(self):
        pm, cut = self.project_with_a_cut()
        pm.approve_text_discrepancies([cut], "fine")
        path = os.path.join(self.root, "text_check.json")
        for content in ("{broken", "[]"):
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            with self.assertRaisesRegex(utils.ProjectFileError, r"or fix or delete the file "
                                                                r"\(deleting it loses only the approvals of text differences\)\.$"):
                pm.text_check()
        os.remove(path)
        self.assertEqual(self.approvals(pm.text_check()), (1, {cut: (False, "")}))


def project_files_of(root):
    """{path: bytes} of the files in the data root `root`, except the saved projects."""
    files = {}
    for folder, folders, names in os.walk(root):
        if folder == root:
            folders[:] = [f for f in folders if f != "projects"]
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "rb") as f:
                files[os.path.relpath(path, root).replace("\\", "/")] = f.read()
    return files


def command_of(task):
    """The command of a stage process that waits to be started (app._start_stage)."""
    return task.args[1].args[0]


class ProjectAppCase(unittest.TestCase):
    """A small project of its own with the app. Endpoints are called as the event loop calls them:
    a started task stays in `tasks` and has not run yet."""

    def setUp(self):
        import app as app_module
        self.app = app_module
        logging.disable(logging.INFO)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.config = os.path.join(self.root, "config.json")
        utils.atomic_json_write({"tts": {"mode": "local", "check_clips": False}}, self.config)
        book = os.path.join(self.root, "uploads", "x", "book.txt")
        os.makedirs(os.path.dirname(book))
        with open(book, "w", encoding="utf-8") as f:
            f.write("One. Two.")
        self.source_id = utils.source_id(book)
        utils.atomic_json_write({"input_file_path": book}, os.path.join(self.root, "state.json"))
        utils.atomic_json_write([{"speaker": "A", "text": "One.", "instruct": ""},
                                 {"speaker": "B", "text": "Two.", "instruct": ""}],
                                os.path.join(self.root, "annotated_script.json"))
        utils.atomic_json_write(_custom_voices("A", "B"), os.path.join(self.root, "voice_config.json"))
        for patcher in (
                mock.patch.dict(os.environ, {"ALEXANDRIA_DATA_DIR": self.root, "ALEXANDRIA_CONFIG_PATH": self.config}),
                mock.patch.multiple(
                    app_module, DATA_DIR=self.root, CONFIG_PATH=self.config,
                    UPLOADS_DIR=os.path.join(self.root, "uploads"),
                    SCRIPT_PATH=os.path.join(self.root, "annotated_script.json"),
                    CHUNKS_PATH=os.path.join(self.root, "chunks.json"),
                    VOICE_CONFIG_PATH=os.path.join(self.root, "voice_config.json"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.pm = project.ProjectManager(self.root)
        self.pm.engine = _Engine()
        patcher = mock.patch.object(app_module, "project_manager", self.pm)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pm.load_chunks()
        self.tasks = app_module.BackgroundTasks()

    def end_jobs(self):
        """End what was started and never ran."""
        while job := self.pm.jobs.active():
            self.pm.jobs.finish(job, "cancelled")

    @contextlib.contextmanager
    def running(self, kind):
        """A job of this kind runs meanwhile."""
        job = self.pm.jobs.adopt(kind)
        try:
            yield job
        finally:
            self.pm.jobs.finish(job, "succeeded")

    def logs(self, task):
        """The log of the task's latest job."""
        return self.pm.jobs.latest(task).logs

    def generate(self, source_id=None):
        return asyncio.run(self.app.generate_script(self.tasks, self.app.GenerateScriptRequest(
            source_id=source_id or self.source_id, single_speaker=True, only_failed=False)))

    def upload(self, content=b"Another book.", name="new.txt"):
        return asyncio.run(self.app.upload_file(self.app.UploadFile(io.BytesIO(content), filename=name)))

    def save(self, name="a", **kwargs):
        return asyncio.run(self.app.save_project(self.app.ProjectSaveRequest(name=name, **kwargs)))

    def open(self, name="a"):
        return asyncio.run(self.app.open_project(name))

    def revisions(self):
        return [r["name"] for r in project_store.list_revisions(self.root)]

    def refused(self, status, call, *args):
        """The detail of the HTTPException, or of the JobConflict (a 409), that `call` must raise."""
        with self.assertRaises((self.app.HTTPException, jobs.JobConflict)) as caught:
            call(*args)
        if isinstance(caught.exception, jobs.JobConflict):
            self.assertEqual(status, 409)
            return str(caught.exception)
        self.assertEqual(caught.exception.status_code, status, caught.exception.detail)
        return caught.exception.detail

    def request(self, method, url, body=None, files=None):
        """The reply to an HTTP request, after the work that it started has ended."""
        async def send():
            transport = httpx.ASGITransport(app=self.app.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://app") as client:
                return await client.request(method, url, json=body, files=files)
        return asyncio.run(send())

    def revision(self):
        """The revision of the saved voices; of none while the file is damaged."""
        try:
            return self.pm.voices_revision()
        except utils.ProjectFileError:
            return ""

    def batch(self, indices):
        """The request to render the lines at these positions, from a page that shows the lines and voices of now."""
        return self.app.BatchGenerateRequest(uids=uids_at(self.pm, indices), voice_revision=self.revision(),
                                             chunks_version=self.lines_version())

    def lines_version(self):
        """The version that GET /api/chunks names for the lines of now."""
        return self.pm.chunk_list_changes(self.pm.load_chunks())[0]

    def render_request(self):
        return self.app.RenderRequest(voice_revision=self.revision())

    def save_voices(self, voices):
        """POST /api/save_voice_config from a page that shows the saved voices."""
        return self.request("POST", "/api/save_voice_config", {"revision": self.revision(), "voices": voices})

    def voices_request(self, items):
        """The same as a call of the endpoint, with VoiceConfigItems."""
        return self.app.save_voice_config(self.app.SaveVoicesRequest(revision=self.revision(), voices=items))

    def read(self, name):
        with open(os.path.join(self.root, name), "rb") as f:
            return f.read()

    def locked(self, from_write=1):
        """From this write on, chunks.json cannot be written, until the returned function is called."""
        real, writes = project.atomic_json_write, []

        def write(data, path, *args, **kwargs):
            if path == self.pm.chunks_path:
                writes.append(path)
                if len(writes) >= from_write:
                    raise PermissionError(13, "in use")
            return real(data, path, *args, **kwargs)
        patcher = mock.patch.object(project, "atomic_json_write", write)
        patcher.start()
        self.addCleanup(patcher.stop)
        return patcher.stop

    def saved_chunks(self, name):
        with open(os.path.join(self.root, "projects", name, "files", "chunks.json"), encoding="utf-8") as f:
            return json.load(f)


class ProjectApiTests(ProjectAppCase):
    """The endpoints that save, open or replace the project."""

    def test_a_prompt_file_that_cannot_be_used_is_named(self):
        with open(self.config, encoding="utf-8") as f:
            saved = f.read()
        for language in ("English", "Russian"):
            with _broken_prompt_file(language, "review_prompts") as path:
                for method, url, body in (("POST", "/api/config", {"language": "English"}),
                                          ("POST", "/api/config/impact", {"language": "English"}),
                                          ("GET", f"/api/default_prompts?language={language}", None)):
                    with self.subTest(url, broken=language):
                        reply = self.request(method, url, body)
                        self.assertEqual(reply.status_code, 409, reply.text)
                        self.assertIn(f"{path} must have 2 prompts", reply.json()["detail"])
                        self.assertEqual(reply.json()["file"], "review_prompts.txt")
        with open(self.config, encoding="utf-8") as f:
            self.assertEqual(f.read(), saved)

    def test_accepted_work_is_busy_before_it_starts(self):
        app = self.app
        batch = self.batch([0])
        for name, start in {
                "script": lambda tasks: app.generate_script(tasks, self.script_request(False)),
                "review": app.review_script,
                "contextual review": lambda tasks: app.review_script_contextual(app.ContextualReviewRequest(), tasks),
                "persona": app.generate_personas,
                "merge": app.merge_audio_endpoint,
                "audacity_export": app.export_audacity_endpoint,
                "m4b_export": lambda tasks: app.merge_m4b_endpoint(app.M4bExportRequest(), tasks),
                "batch": lambda tasks: app.generate_batch_endpoint(batch, tasks),
                "fast batch": lambda tasks: app.generate_batch_fast_endpoint(batch, tasks),
                "check clips": lambda tasks: app.check_clips_endpoint(app.CheckClipsRequest(), tasks),
                "line": lambda tasks: app.generate_chunk_endpoint(uid_at(self.pm, 0), self.render_request(), tasks)}.items():
            with self.subTest(name):
                self.assertIsNone(app._project_busy())
                tasks = app.BackgroundTasks()
                asyncio.run(start(tasks))
                self.assertEqual(len(tasks.tasks), 1)
                self.assertIsNotNone(app._project_busy())
                self.assertIn("wait until it has finished", self.refused(409, self.save))
                self.assertNotIn("a", self.revisions())
                self.assertEqual(self.pm.jobs.active().logs, [])
                self.end_jobs()

    def test_line_render_is_busy_until_its_clip_is_stored(self):
        busy = []

        def edit_while_rendering(*args):
            self.pm.update_chunk(uid_at(self.pm, 0), {"text": "Edited."})   # the line now reads "pending"
            busy.append(self.app._project_busy())
            return _Engine.generate_voice(self.pm.engine, *args)

        asyncio.run(self.app.generate_chunk_endpoint(uid_at(self.pm, 0), self.render_request(), self.tasks))
        with mock.patch.object(self.pm.engine, "generate_voice", edit_while_rendering), \
                contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(self.tasks())
        self.assertEqual(busy, ["a line is rendering"])
        self.assertIsNone(self.app._project_busy())

    def test_a_failed_write_or_batch_leaves_no_line_generating(self):
        app, real = self.app, project.atomic_json_write
        utils.atomic_json_write({"tts": {"mode": "local", "check_clips": False, "parallel_workers": 1}}, self.config)

        def locked_from(first, last):
            """Writes number first..last of chunks.json fail."""
            writes = []

            def write(data, path, *args, **kwargs):
                if path == self.pm.chunks_path:
                    writes.append(path)
                    if first <= len(writes) <= last:
                        raise PermissionError(13, "in use")
                return real(data, path, *args, **kwargs)
            return mock.patch.object(project, "atomic_json_write", write)

        # Write 1 marks both lines, 2 and 3 store their clips; each line is a batch.
        # A clip whose write fails is kept in memory, and the batch goes on.
        for name, failure, error, statuses in (
                ("first clip", locked_from(2, 2), None, ["done", "done"]),
                ("second clip", locked_from(3, 3), None, ["done", "done"]),
                ("engine", mock.patch.object(self.pm.engine, "generate_batch", side_effect=MemoryError("no memory")),
                 "no memory", ["pending", "pending"])):
            with self.subTest(name):
                change_lines(self.pm, {c["uid"]: {"status": "pending"} for c in self.pm.load_chunks()})
                tasks = app.BackgroundTasks()
                asyncio.run(app.generate_batch_fast_endpoint(self.batch([0, 1]), tasks))
                logging.disable(logging.ERROR)
                with failure, contextlib.redirect_stdout(io.StringIO()):
                    asyncio.run(tasks())
                job = self.pm.jobs.latest("audio")
                self.assertEqual((job.state, job.error), ("failed" if error else "succeeded", error))
                if error:
                    self.assertEqual(job.logs[-1], f"Error: {error}")
                self.assertEqual([c["status"] for c in self.pm.load_chunks()], statuses)
                self.assertIsNone(app._project_busy())

    def statuses(self):
        return [c["status"] for c in self.pm.load_chunks()]

    def test_a_line_whose_end_cannot_be_written_is_not_left_generating(self):
        uid = uid_at(self.pm, 0)
        for name, failure, status, state in (
                ("rendered", contextlib.nullcontext(), "done", "succeeded"),
                ("failed", mock.patch.object(self.pm.engine, "generate_voice", side_effect=MemoryError("no memory")),
                 "error", "failed")):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                change_lines(self.pm, {uid: {"status": "pending", "error": None}})
                tag, unlock = self.pm.chunks_tag(), self.locked(from_write=2)     # the first one marks the line
                asyncio.run(self.app.generate_chunk_endpoint(uid, self.render_request(), tasks := self.app.BackgroundTasks()))
                with failure:
                    asyncio.run(tasks())
                self.assertEqual(self.pm.jobs.latest("line").state, state)
                self.assertEqual(json.loads(self.read("chunks.json"))[0]["status"], "generating")
                self.assertEqual(self.statuses()[0], status)
                self.assertNotEqual(self.pm.chunks_tag(), tag)
                self.pm._save_unsaved()     # the timer: still locked, so it is set again
                self.assertIsNotNone(self.pm._save_timer)
                unlock()
                self.pm.save_check_results()    # as before a backup, or a moment later
                line = json.loads(self.read("chunks.json"))[0]
                self.assertEqual((line["status"], line.get("error")), (status, "no memory" if state == "failed" else None))
        # What waited belongs to that render: it does not end a later one.
        change_lines(self.pm, {uid: {"status": "generating"}})
        self.assertEqual(self.statuses()[0], "generating")

    def test_a_batch_whose_ends_cannot_be_written_does_not_leave_its_lines_generating(self):
        no_memory = {"side_effect": MemoryError("no memory")}
        for name, failure, status, error in (
                ("rendered", contextlib.nullcontext(), "done", None),
                ("engine error", mock.patch.object(self.pm.engine, "generate_batch", **no_memory), "pending", "no memory"),
                ("before the first batch", mock.patch.object(self.pm, "_reference_errors", **no_memory),
                 "pending", "no memory")):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                change_lines(self.pm, {c["uid"]: {"status": "pending"} for c in self.pm.load_chunks()})
                asyncio.run(self.app.generate_batch_fast_endpoint(self.batch([0, 1]), tasks := self.app.BackgroundTasks()))
                unlock = self.locked(from_write=2)
                logging.disable(logging.ERROR)
                with failure:
                    asyncio.run(tasks())
                self.assertEqual(self.pm.jobs.latest("audio").error, error)
                self.assertEqual({c["status"] for c in json.loads(self.read("chunks.json"))}, {"generating"})
                self.assertEqual(self.statuses(), [status] * 2)
                unlock()
                self.pm.update_chunk(uid_at(self.pm, 0), {"pause_after": 5})
                self.assertEqual([c["status"] for c in json.loads(self.read("chunks.json"))], [status] * 2)

    def test_a_model_that_cannot_be_loaded_ends_each_line_with_the_reason(self):
        for name in ("generate_batch_endpoint", "generate_batch_fast_endpoint"):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.object(self.pm, "engine_and_settings", lambda: (None, config_store.effective(self.config))):
                change_lines(self.pm, {c["uid"]: {"status": "pending", "error": None} for c in self.pm.load_chunks()})
                tasks = self.app.BackgroundTasks()
                asyncio.run(getattr(self.app, name)(self.batch([0, 1]), tasks))
                asyncio.run(tasks())
                self.assertEqual([(c["status"], c["error"]) for c in self.pm.load_chunks()],
                                 [("error", "TTS engine not initialized")] * 2)
                job = self.pm.jobs.latest("audio")
                self.assertEqual((job.state, job.error), ("failed", "2 of 2 line(s) were not rendered."))

    def test_an_app_killed_in_a_batch_leaves_only_the_unrendered_lines_pending(self):
        self.pm.insert_chunk(uid_at(self.pm, 1))
        self.pm.update_chunk(uid_at(self.pm, 2), {"text": "Two again."})
        code = ("import os, project, test_pipeline_checks as t\n"
                "from test_pipeline_checks import uids_at\n"
                "pm = project.ProjectManager(os.environ['ROOT'])\n"
                "pm.engine = t._Engine()\n"
                "real = pm.engine.generate_batch\n"
                "def generate_batch(chunks, *args, **kwargs):\n"
                "    if chunks[0]['request'].text == 'Two.': os._exit(9)\n"
                "    return real(chunks, *args, **kwargs)\n"
                "pm.engine.generate_batch = generate_batch\n"
                "pm._load_config = lambda: {**t.config_store.AppConfig().model_dump(), 'tts': {"
                "**t.config_store.AppConfig().model_dump()['tts'], 'check_clips': False}}\n"
                "pm.engine_and_settings = lambda: (pm.engine, pm._load_config())\n"
                "pm.render_with_checks(uids_at(pm, [0, 1, 2]), lambda idx: pm.generate_chunks_batch(idx, 1), 1)\n")
        run = subprocess.run([sys.executable, "-B", "-c", code], cwd=paths.APP_DIR, capture_output=True, timeout=120,
                             env={**paths.child_env(), "ROOT": self.root})
        self.assertEqual(run.returncode, 9, run.stderr.decode("utf-8", "replace"))
        self.assertEqual(self.statuses(), ["done", "generating", "generating"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.app._resume_lines("Startup")
        self.assertEqual(self.statuses(), ["done", "pending", "pending"])
        self.assertTrue(os.path.exists(os.path.join(self.root, self.pm.load_chunks()[0]["audio_path"])))

    def test_seeds_and_batch_limits_are_checked_before_any_work(self):
        lines, voices = self.read("chunks.json"), self.read("voice_config.json")
        for seed in ("abc", "-1", -2, 2 ** 31, 1.5, True):
            with self.subTest(voice_seed=seed):
                reply = self.save_voices({"A": {"seed": 5}, "B": {"seed": seed}})
                self.assertEqual(reply.status_code, 422, reply.text)
                self.assertEqual([e["loc"] for e in reply.json()["detail"]], [["body", "voices", "B", "seed"]])
        for seed in ("abc", -2, 2 ** 31):
            with self.subTest(batch_seed=seed):
                reply = self.request("POST", "/api/config", {"tts": {"batch_seed": seed}})
                self.assertEqual(reply.status_code, 422, reply.text)
                self.assertIn("batch_seed", reply.text)
        for url, body in (("/api/generate_batch", {**dict(self.batch([])), "uids": [0]}),
                          ("/api/check_clips", {"uids": [0]}),
                          ("/api/review_script_contextual", {"window_size": 0}),
                          ("/api/review_script_contextual", {"window_size": 13}),
                          ("/api/generate_personas", {"advanced": True, "batch_size": 201})):
            with self.subTest(url, body=body):
                reply = self.request("POST", url, body)
                self.assertEqual(reply.status_code, 422, reply.text)
        self.assertEqual((self.read("chunks.json"), self.read("voice_config.json")), (lines, voices))
        self.assertIsNone(self.pm.jobs.latest("audio"))
        self.assertEqual(self.save_voices({"B": {"seed": 5}}).status_code, 200)
        self.assertEqual(json.loads(self.read("voice_config.json"))["B"]["seed"], 5)

    def test_a_saved_seed_that_is_no_number_is_named_before_any_line_is_marked(self):
        voices = json.loads(self.read("voice_config.json"))
        voices["B"]["seed"] = "abc"
        utils.atomic_json_write(voices, self.app.VOICE_CONFIG_PATH)
        before = self.read("chunks.json")
        reply = self.request("POST", "/api/generate_batch", dict(self.batch([0, 1])))
        self.assertEqual((reply.status_code, reply.json()["route_errors"]), (409, {
            "B": "the seed of its voice is no whole number from -1 to 2147483647: save its voice again"}))
        self.assertEqual((self.read("chunks.json"), self.pm.jobs.latest("audio")), (before, None))

    def test_failed_batch_reports_its_error_when_its_lines_cannot_be_released(self):
        real = project.atomic_json_write
        writes = []

        def write(data, path, *args, **kwargs):
            writes.append(path)
            if len(writes) > 1:   # the lines are marked
                raise PermissionError(13, "in use")
            return real(data, path, *args, **kwargs)

        out = io.StringIO()
        with mock.patch.object(project, "atomic_json_write", write), contextlib.redirect_stdout(out), \
                mock.patch.object(self.pm.engine, "generate_batch", side_effect=ValueError("the engine's error")), \
                self.assertRaisesRegex(ValueError, "the engine's error"):
            self.pm.render_with_checks(uids_at(self.pm, [0, 1]), lambda idx: self.pm.generate_chunks_batch(idx, 2), 2)
        self.assertIn("in use", out.getvalue())

    def test_conflicting_jobs_409(self):
        with self.running("render") as job:
            for url, body in (("/api/merge", {}), ("/api/export_audacity", {"allow_partial": True}),
                              ("/api/merge_m4b", {}), ("/api/check_clips", {}),
                              ("/api/generate_batch", dict(self.batch([0]))),
                              ("/api/generate_batch_fast", dict(self.batch([0]))),
                              ("/api/review_script", {})):
                with self.subTest(url):
                    reply = self.request("POST", url, body)
                    self.assertEqual((reply.status_code, reply.json()), (409, {
                        "detail": "audio rendering is running: wait until it has finished.",
                        "job": {"id": job.id, "kind": "render"}}))
        for kind in ("merge", "audacity_export", "m4b_export", "persona"):
            with self.subTest("line", beside=kind), self.running(kind):
                self.refused(409, lambda: asyncio.run(self.app.generate_chunk_endpoint(
                    uid_at(self.pm, 0), self.render_request(), self.tasks)))
        for kind in ("script", "review", "persona"):
            with self.subTest("merge", beside=kind), self.running(kind):
                self.refused(409, lambda: asyncio.run(self.app.merge_audio_endpoint(self.tasks)))
        self.assertEqual((self.tasks.tasks, self.app._project_busy()), ([], None))

    def test_unload_and_open_refused_during_writes(self):
        self.save()
        self.pm.engine.unload_models = mock.Mock(return_value=["qwen"])
        for kind in ("render", "line"):
            with self.subTest(kind), self.running(kind):
                self.refused(409, lambda: asyncio.run(self.app.unload_models_endpoint()))
                self.refused(409, self.open)
                self.pm.engine.unload_models.assert_not_called()
        self.assertEqual(asyncio.run(self.app.unload_models_endpoint())["unloaded"], ["qwen"])
        self.assertEqual(self.open()["status"], "opened")

    def test_the_status_of_a_task_is_that_of_its_latest_job(self):
        none = {"running": False, "logs": [], "cancel": False, "job_id": None, "state": None, "error": None,
                "outputs": {}}
        self.assertEqual(self.request("GET", "/api/status/audio").json(), none)
        self.assertEqual(self.request("GET", "/api/jobs/nothing").status_code, 404)
        self.assertEqual(self.request("POST", "/api/jobs/nothing/cancel").status_code, 404)
        reply = self.request("POST", "/api/merge", {}).json()       # no line is rendered
        status = self.request("GET", "/api/status/audio").json()
        self.assertEqual((status["job_id"], status["running"], status["state"]), (reply["job_id"], False, "failed"))
        self.assertRegex(status["error"], "2 of 2 lines have no up-to-date audio")
        job = self.request("GET", f"/api/jobs/{reply['job_id']}").json()
        self.assertEqual({k: job[k] for k in ("kind", "scope", "state", "error", "logs")},
                         {"kind": "merge", "scope": "project", **{k: status[k] for k in ("state", "error", "logs")}})
        self.assertEqual(self.request("POST", f"/api/jobs/{job['id']}/cancel").json(),
                         {"status": "ended", "job_id": job["id"], "state": "failed"})
        self.assertEqual(self.request("GET", "/api/status/script").json(), none)

    def test_a_job_cancelled_before_its_first_line_changes_nothing(self):
        before = self.read("chunks.json")
        for start in (self.app.generate_batch_endpoint, self.app.generate_batch_fast_endpoint,
                      lambda batch, tasks: self.app.generate_chunk_endpoint(uid_at(self.pm, 0), self.render_request(), tasks),
                      lambda batch, tasks: self.app.merge_audio_endpoint(tasks, self.app.ExportRequest(allow_partial=True))):
            tasks = self.app.BackgroundTasks()
            job_id = asyncio.run(start(self.batch([0, 1]), tasks))["job_id"]
            self.assertEqual(asyncio.run(self.app.cancel_job(job_id))["status"], "cancelling")
            asyncio.run(tasks())
            self.assertEqual(self.pm.jobs.get(job_id).state, "cancelled")
            self.assertEqual(self.read("chunks.json"), before)
        self.assertIsNone(self.app._project_busy())

    def test_a_cancelled_batch_keeps_what_is_rendered_and_the_line_of_another_render(self):
        """The first line of the batch is rendering when it is cancelled, the second in a render of its own."""
        utils.atomic_json_write({"tts": {"mode": "local", "check_clips": False, "parallel_workers": 1}}, self.config)
        for name in ("generate_batch_endpoint", "generate_batch_fast_endpoint"):
            started, finish, real = threading.Event(), threading.Event(), _Engine.generate_voice
            change_lines(self.pm, {c["uid"]: {"status": "pending"} for c in self.pm.load_chunks()})
            tasks, job_ids = self.app.BackgroundTasks(), []

            def generate_voice(engine, request, *args):
                if request.text == "Two.":
                    started.set()
                    finish.wait(10)
                else:
                    self.assertTrue(started.wait(10))
                    self.pm.jobs.cancel(job_ids[0])
                return real(engine, request, *args)

            with self.subTest(name), mock.patch.object(_Engine, "generate_voice", generate_voice), \
                    contextlib.redirect_stdout(io.StringIO()):
                asyncio.run(self.app.generate_chunk_endpoint(uid_at(self.pm, 1), self.render_request(), self.tasks))
                line = self.tasks.tasks.pop()
                job_ids.append(asyncio.run(getattr(self.app, name)(self.batch([0, 1]), tasks))["job_id"])
                single = threading.Thread(target=line.func, args=line.args)
                single.start()
                self.assertTrue(started.wait(10))
                asyncio.run(tasks())
                self.assertEqual(self.pm.jobs.get(job_ids[0]).state, "cancelled")
                self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["done", "generating"])
                self.assertEqual(self.app._project_busy(), "a line is rendering")
                finish.set()
                single.join()
                self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["done", "done"])
                self.assertEqual(self.pm.jobs.latest("line").state, "succeeded")

    def slow_whisper(self):
        """Five lines whose clips are checked, by a Whisper that hears nothing before the returned event is set."""
        utils.atomic_json_write({"tts": {"mode": "local", "check_clips": True, "parallel_workers": 1}}, self.config)
        texts = [f"This is line number {n}." for n in range(5)]
        self.pm.save_chunks([{"id": n, "uid": f"u{n}", "speaker": "A", "text": text, "instruct": "", "status": "pending"}
                             for n, text in enumerate(texts)])
        with open(os.path.join(self.root, "uploads", "x", "book.txt"), "w", encoding="utf-8") as f:
            f.write(" ".join(texts))
        hear = threading.Event()

        def check(path, text, language, whole):
            hear.wait(10)
            return True, text, ""
        self.pm.clip_checker = checker = clip_check.ClipChecker(self.pm._apply_check_result, check_fn=check,
                                                                on_busy=self.pm._checks_busy)
        self.addCleanup(checker.wait)
        self.addCleanup(hear.set)
        return hear

    def checked(self):
        """Each line's status and whether Whisper heard its clip."""
        return [(c["status"], (c.get("check") or {}).get("ok")) for c in self.pm.load_chunks()]

    def test_a_cancel_drops_the_clip_checks_of_its_own_job_only(self):
        """The lines 0 to 2 are the job's. Lines 3 and 4, and line 2 once more, are rendered on their own."""
        waiting, passed, dropped = ("checking", None), ("done", True), ("done", None)
        for name in ("generate_batch_endpoint", "generate_batch_fast_endpoint", "check_clips_endpoint"):
            for locked in (False, True):
                with self.subTest(name, locked=locked), contextlib.redirect_stdout(io.StringIO()):
                    hear, tasks = self.slow_whisper(), self.app.BackgroundTasks()
                    request = self.batch([0, 1, 2])
                    if name == "check_clips_endpoint":
                        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
                        hear.set()
                        self.pm.clip_checker.wait()
                        hear.clear()
                        change_lines(self.pm, {f"u{n}": {"check": None} for n in range(3)})
                        request = self.app.CheckClipsRequest(uids=["u0", "u1", "u2"])
                    self.pm.generate_chunk_audio("u3")     # Whisper is at this one
                    self.pm.generate_chunk_audio("u4")
                    job = self.pm.jobs.get(asyncio.run(getattr(self.app, name)(request, tasks))["job_id"])
                    work = threading.Thread(target=lambda: asyncio.run(tasks()))
                    work.start()
                    deadline = time.monotonic() + 10
                    while self.pm.clip_checker.pending() < 5 and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.pm.generate_chunk_audio("u2")
                    self.assertEqual(self.checked(), [waiting] * 5)
                    unlock = self.locked() if locked else lambda: None
                    asyncio.run(self.app.cancel_job(job.id))
                    work.join(20)
                    self.assertEqual((job.state, job.error), ("cancelled", None))
                    self.assertEqual(self.checked(), [dropped, dropped, waiting, waiting, waiting])
                    checks = self.pm.jobs.latest("clip_check")
                    self.assertEqual((checks.active, checks.cancel.is_set()), (True, False))
                    hear.set()
                    self.pm.clip_checker.wait()
                    self.assertEqual(self.checked(), [dropped, dropped, passed, passed, passed])
                    self.assertEqual(checks.state, "succeeded")
                    unlock()
                    self.pm.save_check_results()
                    self.assertEqual([c["status"] for c in json.loads(self.read("chunks.json"))], ["done"] * 5)

    def test_clips_whose_check_was_dropped_can_be_checked_at_once(self):
        hear = self.slow_whisper()
        with contextlib.redirect_stdout(io.StringIO()):
            self.pm.generate_chunks_batch(uids_at(self.pm, range(5)), 5)
            while self.pm.clip_checker._hearing is None:
                time.sleep(0.01)
            asyncio.run(self.app.cancel_job(self.pm.jobs.latest("clip_check").id))
            self.assertEqual(self.checked(), [("checking", None)] + [("done", None)] * 4)
            hear.set()
            self.pm.clip_checker.wait()
            hear.clear()
            asyncio.run(self.app.check_clips_endpoint(self.app.CheckClipsRequest(), self.tasks))
            work = threading.Thread(target=lambda: asyncio.run(self.tasks()))
            work.start()
            deadline = time.monotonic() + 10
            while self.pm.clip_checker.pending() < 4 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(self.checked(), [("done", True)] + [("checking", None)] * 4)
            self.pm.save_check_results()    # a backup in between
            hear.set()
            work.join(20)
        self.assertEqual(self.checked(), [("done", True)] * 5)

    def test_cancelled_clip_checks_release_the_line_of_a_batch_that_still_renders(self):
        hear = self.slow_whisper()

        def after_item(uid):
            if uid == "u1":     # Whisper is at line 0; the fields of both lines wait for the end of the batch
                asyncio.run(self.app.cancel_job(self.pm.jobs.latest("clip_check").id))
                hear.set()
        self.pm.engine.line_by_line, self.pm.engine.after_item = True, after_item
        with contextlib.redirect_stdout(io.StringIO()):
            job_id = asyncio.run(self.app.generate_batch_fast_endpoint(self.batch([0, 1]), self.tasks))["job_id"]
            asyncio.run(self.tasks())
        self.assertEqual(self.pm.jobs.get(job_id).state, "succeeded")
        self.assertEqual(self.checked()[:2], [("done", True), ("done", None)])

    def test_a_cancelled_export_leaves_the_old_file(self):
        self.request("POST", "/api/generate_batch", dict(self.batch([0, 1])))
        starts = {"cloned_audiobook.mp3": lambda tasks: self.app.merge_audio_endpoint(tasks),
                  "audiobook.m4b": lambda tasks: self.app.merge_m4b_endpoint(self.app.M4bExportRequest(), tasks),
                  "audacity_export.zip": lambda tasks: self.app.export_audacity_endpoint(tasks)}
        for name, start in starts.items():
            for step in ("_write_timeline", "_run_ffmpeg"):
                if name.endswith(".zip") and step == "_run_ffmpeg":
                    continue
                with self.subTest(name, step=step):
                    path = os.path.join(self.root, name)
                    with open(path, "w") as f:
                        f.write("old")
                    tasks = self.app.BackgroundTasks()
                    job = self.pm.jobs.get(asyncio.run(start(tasks))["job_id"])
                    owner = self.pm if step == "_write_timeline" else project
                    real = getattr(owner, step)

                    def cancel_first(*args, **kwargs):
                        self.pm.jobs.cancel(job.id)
                        return real(*args, **kwargs)
                    popen = subprocess.Popen
                    # A process that would go on for a minute stands for a long encoding.
                    slow = [sys.executable, "-c", "import time; time.sleep(60)"]
                    with mock.patch.object(owner, step, cancel_first), \
                            mock.patch.object(project.subprocess, "Popen", lambda cmd, **kw: popen(
                                slow if step == "_run_ffmpeg" else cmd, **kw)):
                        asyncio.run(tasks())
                    self.assertEqual(job.state, "cancelled", job.logs)
                    with open(path) as f:
                        self.assertEqual(f.read(), "old")
                    self.assertEqual([n for n in os.listdir(self.root) if n.startswith("temp_merge_")], [])

    def stage_process(self, code="input()"):
        """A script process of another run of the app, which works until it gets a line of input."""
        process = subprocess.Popen(
            [sys.executable, "-c", f"import jobs\nwith jobs.stage_run('script'):\n  print('works', flush=True)\n  {code}"],
            cwd=paths.APP_DIR, env=paths.child_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline().strip(), "works")
        return process

    def test_a_stage_holds_its_lock_until_it_ends(self):
        for name, error, exit_code in (("done", None, 0), ("raises", ValueError("x"), 1), ("exits", SystemExit(3), 3)):
            with self.subTest(name):
                self.assertIsNone(jobs.running_stage(self.root))
                with self.assertRaises(type(error)) if error else contextlib.nullcontext(), jobs.stage_run("review"):
                    self.assertEqual(jobs.running_stage(self.root), "review")
                    if error:
                        raise error
                self.assertIsNone(jobs.running_stage(self.root))
                self.assertEqual(json.loads(self.read(".stage_run.json"))["exit_code"], exit_code)

    def wait_for_end(self, job):
        deadline = time.monotonic() + 20
        while job.active and time.monotonic() < deadline:
            time.sleep(0.05)
        return job.state, job.error

    def test_a_stage_process_that_outlived_its_app_is_busy_until_it_ends(self):
        self.assertFalse(self.app._adopt_earlier_stage())
        uid = uid_at(self.pm, 0)
        for name, code, expected in (("completes", "input()", ("succeeded", None)),
                                     ("fails", "input(); raise SystemExit(3)", ("failed", "The run failed with return code 3.")),
                                     ("killed", "input()", ("failed", "The run stopped before its end.")),
                                     ("cancelled", "input()", ("cancelled", None))):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                change_lines(self.pm, {uid: {"status": "generating"}})
                process = self.stage_process(code)
                self.assertTrue(self.app._adopt_earlier_stage())
                job = self.pm.jobs.latest("script")
                text = ("script generation is running (it was started before the app was started again): wait until it "
                        "has finished.")
                self.assertEqual(self.status()["earlier_run"], text)
                self.assertEqual(self.refused(409, self.generate), text)
                self.assertIn("will replace the lines", self.refused(409, lambda: asyncio.run(
                    self.app.generate_batch_endpoint(self.batch([0]), self.tasks))))
                time.sleep(0.5)
                self.assertEqual((job.state, self.pm.load_chunks()[0]["status"]), ("running", "generating"))
                if name == "cancelled":
                    asyncio.run(self.app.cancel_job(job.id))
                elif name == "killed":
                    process.kill()
                else:
                    process.stdin.write("\n")
                    process.stdin.flush()
                self.assertEqual(self.wait_for_end(job), expected)
                self.assertEqual(self.pm.load_chunks()[0]["status"], "pending")
                self.assertIsNone(self.status()["earlier_run"])

    def app_process(self, port):
        """A real app on the data root and the port; its output goes to a file outside of the root: (process, path)."""
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = os.path.join(folder, "app.log")
        with open(path, "wb") as log:
            process = subprocess.Popen([sys.executable, "-u", "app.py"], cwd=paths.APP_DIR, stdin=subprocess.DEVNULL,
                                       env={**paths.child_env(), "ALEXANDRIA_HOST": "127.0.0.1", "ALEXANDRIA_PORT": str(port)},
                                       stdout=log, stderr=subprocess.STDOUT)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process, path

    def answers(self, process, port, url="/api/instance"):
        """The reply of that app, which may still start."""
        deadline = time.monotonic() + 60
        while process.poll() is None and time.monotonic() < deadline:
            with contextlib.suppress(httpx.TransportError):
                return httpx.get(f"http://127.0.0.1:{port}{url}", timeout=5).json()
            time.sleep(0.1)
        self.fail(f"The app did not answer: exit code {process.poll()}")

    def test_a_second_app_on_the_same_data_root_ends_and_changes_nothing(self):
        """The first one renders: the clip of the first line is stored and waits for the end of its batch."""
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        first, _ = self.app_process(port)
        self.assertEqual(self.answers(first, port)["data_dir"], self.root)
        uids = [c["uid"] for c in self.pm.load_chunks()]
        change_lines(self.pm, dict.fromkeys(uids, {"status": "generating"}))
        _write_tone(os.path.join(self.root, "voicelines", f"voiceline_{uids[0]}_a_0123456789ab.wav"))
        _write_tone(os.path.join(self.root, f"temp_batch_{uids[1]}.wav"))
        before = project_files_of(self.root)
        second, log = self.app_process(port)
        self.assertEqual(second.wait(60), 1)
        with open(log, encoding="utf-8") as f:
            said = f.read()
        self.assertEqual(project_files_of(self.root), before, said)
        self.assertIn(f"Alexandria already runs on the data root {self.root}", said)
        self.assertNotIn("Traceback", said)
        self.assertIsNone(first.poll())

        # Killed, with a stage process that outlives it.
        stage = self.stage_process()
        first.kill()
        first.wait()
        third, _ = self.app_process(port)
        self.assertIn("script generation is running", self.answers(third, port, "/api/project/status")["earlier_run"])
        self.assertEqual(self.pm.load_chunks()[0]["status"], "generating")
        stage.stdin.write("\n")
        stage.stdin.flush()
        deadline = time.monotonic() + 20
        while self.pm.load_chunks()[0]["status"] == "generating" and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["pending", "pending"])

    def test_a_process_that_the_app_started_does_not_hold_its_data_root(self):
        code = ("import subprocess, sys\nimport app\nlock = app._hold_data_root()\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=subprocess.DEVNULL, "
                "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\nprint('child', child.pid, flush=True)\ninput()")
        parent = subprocess.Popen([sys.executable, "-c", code], cwd=paths.APP_DIR, env=paths.child_env(),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(parent.communicate)
        self.addCleanup(parent.kill)
        child = next(int(line.split()[1]) for line in parent.stdout if line.startswith("child"))
        self.addCleanup(os.kill, child, signal.SIGTERM)     # raises when it has ended before
        with self.assertRaises(TimeoutError), utils.file_lock(self.root, timeout=0):
            pass
        parent.kill()
        parent.wait()
        with utils.file_lock(self.root, timeout=5):
            pass

    def test_two_stage_processes_do_not_work_on_one_project(self):
        process, before = self.stage_process(), project_files_of(self.root)
        runs = {script: subprocess.Popen([sys.executable, script], cwd=paths.APP_DIR, env=paths.child_env(),
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
                for script in ("generate_script.py", "review_script.py", "generate_personas.py")}
        for script, run in runs.items():
            with self.subTest(script):
                output, _ = run.communicate(timeout=60)
                self.assertEqual(run.returncode, 1, output)
                self.assertIn("another script, review or persona run still works on this project", output)
        self.assertEqual(project_files_of(self.root), before)
        process.kill()

    def test_a_poll_of_the_lines_does_not_bring_the_old_ones_back(self):
        """The script process replaces the lines between the read and the write of a poll."""
        change_lines(self.pm, {c["uid"]: {"status": "done"} for c in self.pm.load_chunks()})    # no clip: stale
        new = [{"speaker": "C", "text": "New.", "instruct": ""}]
        reads, threads, real = [], [], self.pm._read_chunks

        def replace_lines():
            with mock.patch.object(generate_script, "SCRIPT_SOURCES_PATH", os.path.join(self.root, "script_sources.json")), \
                    contextlib.redirect_stdout(io.StringIO()):
                generate_script._write_script_output(new, "New.", "English", ["New."], utils.MULTI_VOICE)

        def read_then_wait():
            chunks = real()
            if not threads:
                threads.append(threading.Thread(target=replace_lines))
                threads[0].start()
                threads[0].join(1)
            return chunks
        with mock.patch.object(self.pm, "_read_chunks", read_then_wait):
            self.pm.refresh_stale()
        threads[0].join(20)
        self.assertEqual([c["text"] for c in self.pm.refresh_stale()], ["New."])
        self.assertEqual([c["text"] for c in json.loads(self.read("chunks.json"))], ["New."])

    def test_busy_project_is_not_replaced(self):
        self.save()
        for kind, text in (("line", "a line is rendering"), ("clip_check", "clips are being checked")):
            for call in (self.generate, self.upload, self.save, self.open,
                         lambda: asyncio.run(self.app.review_script(self.tasks)),
                         lambda: asyncio.run(self.app.review_script_contextual(
                             self.app.ContextualReviewRequest(), self.tasks))):
                with self.subTest(kind), self.running(kind):
                    self.assertEqual(self.refused(409, call), f"{text}: wait until it has finished.")
        self.assertEqual((self.revisions(), self.tasks.tasks), (["a"], []))

    def damage(self, name, content="{broken"):
        """Damage a JSON file of the project (created when missing); returns a function that repairs it."""
        path = os.path.join(self.root, name)
        if not os.path.exists(path):
            utils.atomic_json_write({}, path)
        with open(path, "rb") as f:
            good = f.read()
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

        def repair():
            with open(path, "wb") as f:
                f.write(good)
        return repair

    def test_damaged_settings_are_an_error_everywhere(self):
        app = self.app
        chunks = self.pm.load_chunks()
        config = {"llm": {"model_name": "x"}}
        for name, readers in {
                "config.json": {"config": app.get_config, "save": lambda: app.save_config(config),
                                "impact": lambda: app.config_impact(config),
                                "preview": lambda: app.voice_design_preview(app.VoiceDesignPreviewRequest(
                                    description="x", sample_text="x"))},
                "voice_config.json": {"voices": lambda: app.get_voices(app.Response()), "speaker checks": app.get_speaker_checks,
                                      "save voices": lambda: self.voices_request({"A": app.VoiceConfigItem()}),
                                      "ref check": lambda: app.resolve_voice_ref_check(
                                          "A", app.RefCheckChoice(use="script", ref_audio="a.wav"))}}.items():
            for content in ("{broken", "[]"):
                repair = self.damage(name, content)
                for what, call in readers.items():
                    self.pm.engine = None
                    with self.subTest(file=name, content=content, call=what), \
                            self.assertRaisesRegex(utils.ProjectFileError, f"{name} is unreadable"):
                        asyncio.run(call())
                self.assertEqual(self.read(name), content.encode())
                status = asyncio.run(app.get_project_status())
                self.assertEqual(status["lines"], 2)
                self.assertRegex(status["error"], f"^{name} is unreadable.*or fix the file\\.$")
                repair()
                self.assertIsNone(asyncio.run(app.get_project_status())["error"])
        self.assertEqual(self.pm.load_chunks(), chunks)

    def test_the_status_names_a_guide_that_its_readers_refuse(self):
        app = self.app

        def error():
            return asyncio.run(app.get_project_status())["error"]
        entries = [{"label": "ANNA", "also_called": []}]
        for content, refused in (({"source_id": self.source_id, "guide": entries}, False), ([], True),
                                 ({"source_id": self.source_id}, True), ({"source_id": "another"}, False)):
            with self.subTest(content):
                utils.atomic_json_write(content, os.path.join(self.root, "character_guide.json"))
                for enabled in (110000, 0):
                    utils.atomic_json_write({"generation": {"character_guide_section_chars": enabled}}, self.config)
                    if refused and enabled:
                        self.assertRegex(error(), "^character_guide.json is unreadable")
                        with self.assertRaises(utils.ProjectFileError):
                            asyncio.run(app.get_speaker_checks())
                    else:
                        self.assertIsNone(error())
                        asyncio.run(app.get_speaker_checks())

    def test_an_invalid_config_is_shown_and_saved_again(self):
        app = self.app
        uid = self.pm.load_chunks()[0]["uid"]
        change_lines(self.pm, {uid: {"status": "checking", "audio_path": "voicelines/x.wav"}})
        stored = {"language": "English", "tts": {"check_clips": False, "language": "English", "batch_seed": 7}}
        utils.atomic_json_write(stored, self.config)
        problems = ["tts.language: unknown setting"]
        reply = asyncio.run(app.get_config())
        shown = json.loads(reply.body)
        self.assertEqual((reply.status_code, shown["detail"], shown["problems"]),
                         (409, "config.json is invalid: save Settings again.", problems))
        self.assertEqual((shown["current_file"], shown["source_id"]), ("book.txt", self.source_id))
        self.assertTrue(shown["config"]["prompts"]["system_prompt"])
        self.assertIn(problems[0], asyncio.run(app.get_project_status())["error"])
        for what, call in {"text check": app.get_text_check, "lines": lambda: app.get_chunks(mock.Mock(headers={})),
                           "render": lambda: app.generate_chunk_endpoint(uid_at(self.pm, 1), self.render_request(), self.tasks)}.items():
            with self.subTest(what), self.assertRaises(config_store.ConfigError):
                asyncio.run(call())
        self.assertEqual(json.loads(self.read("config.json")), stored)

        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(app.save_config({}))
        expected = config_store.AppConfig(language="English", tts={"check_clips": False, "batch_seed": 7})
        self.assertEqual(json.loads(self.read("config.json")), expected.model_dump())
        self.assertIsNone(asyncio.run(app.get_project_status())["error"])
        # Its clip check could not be queued again with the invalid file; checks are off, so it is done.
        self.assertEqual(self.pm.load_chunks()[0]["status"], "done")

    def test_an_api_key_is_neither_logged_nor_sent(self):
        app = self.app
        for content in ConfigStoreTests.MISPLACED_KEYS:
            with self.subTest(content=content):
                utils.atomic_json_write(content, self.config)
                with contextlib.redirect_stdout(io.StringIO()) as log:
                    app._resume_lines("Startup")
                shown = [log.getvalue(), json.dumps(asyncio.run(app.get_project_status())),
                         asyncio.run(app.get_config()).body.decode()]
                with self.assertRaises(config_store.ConfigError) as caught:
                    asyncio.run(app.get_text_check())
                shown.append(asyncio.run(app.project_file_error(None, caught.exception)).body.decode())
                with self.assertRaises(config_store.InvalidSettings) as caught:
                    asyncio.run(app.save_config(content))
                shown.append(asyncio.run(app.invalid_settings(None, caught.exception)).body.decode())
                for text in shown:
                    self.assertIn(next(iter(content)), text)    # the setting is named
                    self.assertNotIn("sk-SECRET", text)

    def test_a_reset_drops_an_engine_that_is_being_made(self):
        for name, call in {"save": lambda: asyncio.run(self.app.save_config({"language": "English"})),
                           "personas": self.personas}.items():
            making, go_on = threading.Event(), threading.Event()

            def engine(config):
                making.set()
                go_on.wait(5)
                return _Engine()
            self.pm.engine = None
            with self.subTest(name), mock.patch.object(project, "TTSEngine", engine), \
                    contextlib.redirect_stdout(io.StringIO()):
                render = threading.Thread(target=self.pm.get_engine)
                render.start()
                self.assertTrue(making.wait(5))
                threading.Timer(0.2, go_on.set).start()
                call()
                render.join(5)
                self.assertIsNone(self.pm.engine)

    def test_a_render_during_a_save_has_the_new_settings_and_their_engine(self):
        """A render that starts while a save writes config.json."""
        with contextlib.redirect_stdout(io.StringIO()):
            self.pm.engine = tts.TTSEngine(_settings("Russian"))
            render_settings = []

            def take_engine():
                engine, settings = self.pm.engine_and_settings()
                render_settings.extend((settings["language"], engine._language))
            render = threading.Thread(target=take_engine)

            def save(*args, write=config_store.save):
                write(*args)
                render.start()
                render.join(0.3)
            with mock.patch.object(config_store, "save", save):
                asyncio.run(self.app.save_config({"language": "English"}))
            render.join(5)
        self.assertEqual(render_settings, ["English", "English"])

    def test_a_project_saved_with_settings_that_are_invalid_now_opens(self):
        utils.atomic_json_write({"tts": {"language": "English", "check_clips": False}}, self.config)
        self.save()
        utils.atomic_json_write({}, self.config)
        with contextlib.redirect_stdout(io.StringIO()):
            self.open()
        self.assertEqual(json.loads(self.read("config.json")), {"tts": {"language": "English", "check_clips": False}})
        self.assertIn("tts.language: unknown setting", asyncio.run(self.app.get_project_status())["error"])

    def test_status_names_every_damaged_file(self):
        names = ("chunks.json", "voice_config.json", "config.json", "text_check.json", "state.json")
        for name in names:
            self.damage(name)
        status = asyncio.run(self.app.get_project_status())
        for name in names:
            self.assertIn(f"{name} is unreadable", status["error"])
        self.assertIsNone(status["narration"])

    def test_text_check_needs_lines_and_a_complete_project(self):
        def check():
            return asyncio.run(self.app.get_text_check())
        self.assertEqual(check()["unresolved"], 0)
        os.remove(os.path.join(self.root, "text_check.json"))
        journal = os.path.join(self.root, project_store.OPEN_JOURNAL)
        utils.atomic_json_write({"revision": "r", "backup": None, "started_at": "x"}, journal)
        self.assertEqual(self.refused(409, check), "Opening project r was interrupted: open it again.")
        os.remove(journal)
        for name in ("chunks.json", "annotated_script.json"):
            os.remove(os.path.join(self.root, name))
        self.assertEqual(self.refused(404, check), "No lines to check.")
        self.assertFalse(os.path.exists(os.path.join(self.root, "text_check.json")))

    def renders(self, tasks=None):
        """{name: call} of every endpoint that renders lines."""
        app, tasks = self.app, tasks or self.tasks
        batch = self.batch([0, 1])
        return {name: lambda call=call: asyncio.run(call()) for name, call in {
            "line": lambda: app.generate_chunk_endpoint(uid_at(self.pm, 1), self.render_request(), tasks),
            "batch": lambda: app.generate_batch_endpoint(batch, tasks),
            "fast batch": lambda: app.generate_batch_fast_endpoint(batch, tasks)}.items()}

    def exports(self, allow_partial, tasks=None):
        """{name: call} of every endpoint that merges or exports the clips."""
        app, tasks = self.app, tasks or self.tasks
        request = app.ExportRequest(allow_partial=allow_partial)
        return {name: lambda call=call: asyncio.run(call()) for name, call in {
            "merge": lambda: app.merge_audio_endpoint(tasks, request),
            "audacity": lambda: app.export_audacity_endpoint(tasks, request),
            "m4b": lambda: app.merge_m4b_endpoint(app.M4bExportRequest(allow_partial=allow_partial), tasks)}.items()}

    def refused_reply(self, call):
        """The JSON reply of a request that rendering or exporting the lines refuses."""
        with self.assertRaises(self.app.LinesNotReady) as caught:
            call()
        reply = asyncio.run(self.app.lines_not_ready(None, caught.exception))
        self.assertEqual(reply.status_code, 409)
        return json.loads(reply.body)

    def test_an_interrupted_open_is_named_before_the_text_check(self):
        self.pm.update_chunk(uid_at(self.pm, 1), {"text": "Three."})
        calls = {**self.renders(), **self.exports(False), **{f"{n} preview": c for n, c in self.exports(True).items()}}
        utils.atomic_json_write({"revision": "r", "backup": None, "started_at": "x"},
                                os.path.join(self.root, project_store.OPEN_JOURNAL))
        for name, call in calls.items():
            with self.subTest(name):
                self.assertEqual(self.refused(409, call), "Opening project r was interrupted: open it again.")
        self.assertFalse(os.path.exists(os.path.join(self.root, "text_check.json")))

    def test_open_discrepancies_stop_renders_and_exports(self):
        calls = {**self.renders(), **self.exports(False),
                 **{f"{name} preview": call for name, call in self.exports(True).items()}}
        self.pm.update_chunk(uid_at(self.pm, 1), {"text": "Three."})
        for name, call in calls.items():
            with self.subTest(name):
                reply = self.refused_reply(call)
                self.assertEqual(reply["detail"], "1 text discrepancies are unresolved: fix or approve them in the "
                                                  "Editor (Text check).")
                self.assertEqual([(d["kind"], d["book_text"], d["line_text"]) for d in reply["discrepancies"]],
                                 [("changed", "Two.", "Three.")])
        self.assertEqual((self.tasks.tasks, self.app._project_busy()), ([], None))
        found = self.pm.text_check()["discrepancies"][0]["id"]
        checked = asyncio.run(self.app.approve_text_discrepancies(self.app.TextApprovalRequest(ids=[found], note="fine")))
        self.assertEqual(checked["unresolved"], 0)
        for name, call in calls.items():
            with self.subTest(name, approved=True):
                self.assertEqual(call()["status"], "started")
                self.end_jobs()

    def test_lines_of_another_book_are_refused_with_what_helps(self):
        self.pm.update_chunk(uid_at(self.pm, 0), {"text": "Completely different words of another book."})
        with mock.patch.object(text_integrity, "ALIGNED_WORDS", 1):
            for name, call in {**self.renders(), **self.exports(True)}.items():
                with self.subTest(name):
                    reply = self.refused_reply(call)
                    self.assertEqual(reply["detail"], "The lines were made from another book: generate the script again, "
                                                      "or open the project of these lines.")
                    self.assertEqual([d["other_book"] for d in reply["discrepancies"]], [True])

    def test_lines_of_another_book_are_not_reviewed(self):
        reviews = {name: work for name, work in self.multi_voice_work().items() if "review" in name}
        self.assertEqual(len(reviews), 2)
        lines = [{"speaker": "A", "text": "The gate was closed before the long night began.", "instruct": ""}]
        utils.atomic_json_write(lines, self.app.SCRIPT_PATH)
        self.upload(b"Completely different words of the next book.")
        revisions, book = self.revisions(), self.app._current_source()[0]
        with mock.patch.object(text_integrity, "ALIGNED_WORDS", 1):
            for name, start in reviews.items():
                for rows in (True, False):
                    with self.subTest(name, rows=rows):
                        utils.atomic_json_write(lines if rows else [], self.app.CHUNKS_PATH)
                        self.assertEqual(self.refused(409, start), text_integrity.OTHER_BOOK)
            self.assertEqual((self.revisions(), self.tasks.tasks, self.app._project_busy()), (revisions, [], None))
            self.assertFalse(os.path.exists(self.pm.text_check_path))
            self.damage("text_check.json")      # only the text check and what waits for it need the file
            os.remove(book)     # nobody knows any more
            for name, start in reviews.items():
                with self.subTest(name, book="gone"):
                    self.assertEqual(start()["status"], "started")
                    self.end_jobs()

    def test_only_the_first_discrepancies_are_named(self):
        with mock.patch.object(self.pm, "text_check", return_value={
                "unresolved": 7, "discrepancies": [{"id": str(n), "approved": n == 1} for n in range(8)]}):
            reply = self.refused_reply(self.exports(False)["merge"])
        self.assertTrue(reply["detail"].startswith("7 text discrepancies are unresolved"))
        self.assertEqual([d["id"] for d in reply["discrepancies"]], ["0", "2", "3", "4", "5"])

    def test_the_gate_checks_the_editors_rows_of_a_new_script(self):
        os.remove(self.app.CHUNKS_PATH)
        utils.atomic_json_write([{"speaker": "A", "text": "One.", "instruct": ""}], self.app.SCRIPT_PATH)
        reply = self.refused_reply(self.exports(False)["merge"])
        self.assertEqual([d["uids"] for d in reply["discrepancies"]], [[self.pm.load_chunks()[0]["uid"]]])

    def test_a_project_without_its_book_is_not_rendered_or_exported(self):
        os.remove(self.app._current_source()[0])
        for name, call in {**self.renders(), **self.exports(True)}.items():
            with self.subTest(name), self.assertRaisesRegex(utils.ProjectFileError, "the book of this project is missing"):
                call()
        self.assertEqual((self.tasks.tasks, self.app._project_busy()), ([], None))

    def test_approve_refuses_what_it_cannot_approve(self):
        app = self.app

        def approve(ids, note="fine"):
            return asyncio.run(app.approve_text_discrepancies(app.TextApprovalRequest(ids=ids, note=note)))
        self.assertIn("text discrepancy", self.refused(404, approve, ["0" * 16]))
        self.pm.update_chunk(uid_at(self.pm, 1), {"text": "Three."})
        found = self.pm.text_check()["discrepancies"][0]["id"]
        for note in ("", "  \n"):
            with self.subTest(note=note), self.assertRaises(ValueError):
                approve([found], note)
        with self.assertRaises(ValueError):
            approve([])
        with mock.patch.object(self.pm, "approve_text_discrepancies", side_effect=ValueError("another book")):
            self.assertEqual(self.refused(409, approve, [found]), "another book")
        self.assertEqual(self.pm.text_check()["unresolved"], 1)
        self.assertEqual(approve([found], " fine ")["discrepancies"][0]["note"], "fine")

    def fallback_root(self):
        """Lines of two voices; the second was not scripted by the LLM. Returns its uid."""
        os.remove(self.app.CHUNKS_PATH)
        utils.atomic_json_write([{"speaker": "A", "text": "One.", "instruct": ""},
                                 {"speaker": "NARRATOR", "text": "Two.", "instruct": "", "fallback": True}],
                                self.app.SCRIPT_PATH)
        return self.pm.load_chunks()[1]["uid"]

    def run_tasks(self, tasks):
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(tasks())

    def test_fallback_rows_block_their_render_and_the_final(self):
        uid = self.fallback_root()
        for name in ("batch", "fast batch"):
            with self.subTest(name):
                change_lines(self.pm, {c["uid"]: {"status": "pending"} for c in self.pm.load_chunks()})
                tasks = self.app.BackgroundTasks()
                reply = self.renders(tasks)[name]()
                self.assertEqual((reply["status"], reply["total_chunks"], reply["skipped_fallback"]), ("started", 1, [uid]))
                self.run_tasks(tasks)
                self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["done", "pending"])
                self.assertIn("1 line(s) are not rendered", " ".join(self.logs("audio")))
        reply = self.refused_reply(self.renders()["line"])
        self.assertEqual(reply["fallback_rows"], [uid])
        self.assertIn("Speaker is fine", reply["detail"])
        for name, call in self.exports(False).items():
            with self.subTest(name):
                self.assertEqual(self.refused_reply(call), {
                    "detail": "1 lines lost their speakers in a failed script chunk: relabel them or mark Speaker is fine, "
                              "or generate the script again.", "fallback_rows": [uid]})
        self.assertEqual((self.tasks.tasks, self.app._project_busy()), ([], None))
        tasks = self.app.BackgroundTasks()
        for name, call in self.exports(True, tasks).items():
            with self.subTest(name, preview=True):
                self.assertEqual(call()["status"], "started")
        self.run_tasks(tasks)
        self.assertRegex(" ".join(self.logs("audio")), "Merge complete: .*PARTIAL PREVIEW: 1 of 2")

    def script_stage(self, failing=(), arguments=()):
        """The exit code of the script stage on the project; the LLM's reply to a text with a word of `failing` is wrong."""
        def reply(messages):
            source = _source(messages)
            return json.dumps(_entries("Wrong.") if any(word in source for word in failing) else
                              [{"speaker": "BOB", "text": source, "instruct": "i"}]), "stop"
        with mock.patch.multiple(generate_script, OpenAI=lambda **kwargs: FakeClient(reply),
                                 SCRIPT_PROGRESS_PATH=os.path.join(self.root, "script_progress.json"),
                                 SCRIPT_SOURCES_PATH=os.path.join(self.root, "script_sources.json")), \
                mock.patch.object(sys, "argv", ["generate_script.py", *arguments]), \
                contextlib.redirect_stdout(io.StringIO()):
            try:
                generate_script.main()
            except SystemExit as e:
                return e.code
        return 0

    def script_request(self, only_failed):
        """Generate Script with voices."""
        return self.app.GenerateScriptRequest(source_id=self.source_id, only_failed=only_failed)

    def generate_voices(self, only_failed, failing=(), put=None):
        """(the reply of Generate Script with voices, the arguments of its process, the log of the task). `put`
        replaces put_retried_parts while the task runs."""
        tasks, arguments = self.app.BackgroundTasks(), []

        def process(command, *args, **kwargs):
            arguments.extend(command[3:])
            return self.script_stage(failing, command[3:])
        reply = asyncio.run(self.app.generate_script(tasks, self.script_request(only_failed)))
        with mock.patch.object(self.app, "_stream_subprocess_to_logs", process), \
                mock.patch.object(self.app, "TASK_LOGS_DIR", os.path.join(self.root, "logs")), \
                mock.patch.object(self.pm, "put_retried_parts", put or self.pm.put_retried_parts):
            self.run_tasks(tasks)
        return reply, arguments[1:], self.logs("script")

    def partial_script(self):
        """A script whose line "Two." has lost its speaker, with a clip of its other line; returns its rows."""
        utils.atomic_json_write({"tts": {"check_clips": False}, "generation": {"character_guide_section_chars": 0}},
                                self.config)
        _, arguments, logs = self.generate_voices(False, failing=["Two"])
        self.assertEqual((arguments, logs[-1]), ([], "Task script failed with return code 1."))
        rows = self.pm.load_chunks()
        self.assertEqual([(row["speaker"], row["text"]) for row in rows], [("BOB", "One."), ("NARRATOR", "Two.")])
        rows[0].update(status="done", audio_path="voicelines/one.wav", speaker="EDITED")
        self.pm.save_chunks(rows)
        return rows

    def status(self):
        return asyncio.run(self.app.get_project_status())

    def retry_lines(self):
        """(how many failed lines a retry asks for, how many it leaves as they are)"""
        status = self.status()
        return status["retry_lines"], status["retry_skips"]

    def test_the_status_counts_the_failed_lines_that_other_settings_exclude(self):
        self.partial_script()
        config = json.loads(self.read("config.json"))
        for change, counts in (({"llm": {"model_name": "other"}}, (0, 0, 1)), ({}, (1, 0, 0))):
            with self.subTest(change):
                utils.atomic_json_write({**config, **change}, self.config)
                self.assertEqual((*self.retry_lines(), self.status()["retry_excluded"]), counts)
                if not counts[0]:
                    self.assertIn("No line can be asked for again", self.refused_retry())
        utils.atomic_json_write({**config, "llm": {"model_name": "other"}}, self.config)
        self.damage("chunks.json")
        self.assertIsNone(self.status()["retry_excluded"])
        os.remove(self.app.CHUNKS_PATH)
        self.assertEqual(self.status()["retry_excluded"], 1)
        self.upload()
        self.assertEqual(self.status()["retry_excluded"], 0)

    def refused_retry(self):
        """The detail of the 409 to a retry, which must start nothing and save no backup."""
        before, tasks = self.revisions(), self.app.BackgroundTasks()
        detail = self.refused(409, lambda: asyncio.run(self.app.generate_script(tasks, self.script_request(True))))
        self.assertEqual((self.revisions(), tasks.tasks, self.app._project_busy()), (before, [], None))
        return detail

    def test_generate_script_asks_again_only_for_the_failed_lines(self):
        self.assertEqual(self.retry_lines(), (0, 0))
        rows = self.partial_script()
        self.assertEqual(self.retry_lines(), (1, 0))
        reply, arguments, logs = self.generate_voices(True, failing=["Two"])
        self.assertEqual((reply["retry_lines"], arguments, logs[-1]),
                         (1, ["--only-failed"], "Task script failed with return code 1."))
        self.assertEqual(self.pm.load_chunks(), rows)
        reply, arguments, logs = self.generate_voices(True)
        self.assertEqual((reply["retry_lines"], arguments), (1, ["--only-failed"]))
        self.assertEqual(self.saved_chunks(reply["backup"]), rows)
        self.assertEqual([re.sub(r"\d+ line", "N line", line) for line in logs], [
            "N line(s) without their speakers were replaced by N line(s); every other line and its clip stay as they were.",
            "Text check: the lines have every word of the book.", "Task script completed successfully."])
        after = self.pm.load_chunks()
        self.assertEqual((after[0], after[1]["speaker"], self.retry_lines()), (rows[0], "BOB", (0, 0)))
        self.assertIn("No line can be asked for again", self.refused_retry())
        self.assertEqual(self.pm.load_chunks(), after)

    def test_a_whole_new_script_can_be_asked_for_while_lines_have_failed(self):
        for name in ("untouched", "edited", "damaged lines"):
            with self.subTest(name):
                self.partial_script()
                if name == "edited":
                    self.pm.update_chunk(uid_at(self.pm, 1), {"text": "Two!"})
                    self.assertEqual(self.retry_lines(), (0, 1))
                    self.assertIn("1 failed line(s)", self.refused_retry())
                elif name == "damaged lines":
                    with open(self.app.CHUNKS_PATH, "w") as f:
                        f.write("{broken")
                    self.assertEqual((self.status()["lines"], self.retry_lines()), (None, (None, None)))
                    with self.assertRaisesRegex(utils.ProjectFileError, "chunks.json"):
                        asyncio.run(self.app.generate_script(self.app.BackgroundTasks(), self.script_request(True)))
                    self.assertIsNone(self.app._project_busy())
                reply, arguments, logs = self.generate_voices(False)
                self.assertEqual((reply["retry_lines"], arguments, logs),
                                 (0, [], ["Task script completed successfully."]))
                [row] = self.pm.load_chunks()
                self.assertEqual((row["speaker"], row["text"]), ("BOB", "One. Two."))

    def test_the_failed_lines_are_unknown_only_when_the_damaged_file_hides_them(self):
        def damage(name):
            with open(os.path.join(self.root, name), "w") as f:
                f.write("{broken")
            self.assertRegex(self.status()["error"], f"^{name} is unreadable")
        damage("chunks.json")
        self.assertEqual(self.retry_lines(), (0, 0))    # no script is there whose lines a retry could ask for
        for name, hidden in (("chunks.json", True), ("annotated_script.json", True), ("config.json", True),
                             ("character_guide.json", True), ("text_check.json", False), ("voice_config.json", False)):
            with self.subTest(name):
                self.partial_script()
                if name == "character_guide.json":
                    utils.atomic_json_write({"generation": {"character_guide_section_chars": 1000}}, self.config)
                damage(name)
                self.assertEqual(self.retry_lines(), (None, None) if hidden else (1, 0))
                if hidden:
                    with self.assertRaisesRegex(utils.ProjectFileError, name):
                        asyncio.run(self.app.generate_script(self.app.BackgroundTasks(), self.script_request(True)))
                    self.assertIsNone(self.app._project_busy())
                os.remove(os.path.join(self.root, name))

    def test_the_request_says_whether_it_is_a_retry(self):
        for body in ({}, {"single_speaker": True}, {"single_speaker": True, "only_failed": True}):
            with self.subTest(body), self.assertRaisesRegex(ValueError, "only_failed"):
                self.app.GenerateScriptRequest(source_id=self.source_id, **body)

    def test_answers_that_wait_are_put_in_before_anything_replaces_the_lines(self):
        for name in ("startup", "generate", "generate for another line", "review", "contextual review"):
            with self.subTest(name):
                rows = self.partial_script()
                locked = mock.Mock(side_effect=PermissionError(13, "in use"))
                _, _, logs = self.generate_voices(True, put=locked)
                self.assertRegex(logs[-1], "^Error: The answers of the last script retry wait.*in use")
                self.assertRegex(self.status()["waiting_answers"], "The answers of the last script retry wait.*in use")
                self.assertEqual((self.status()["error"], self.retry_lines()), (None, (1, 0)))
                reviews = [lambda tasks: self.app.review_script(tasks),
                           lambda tasks: self.app.review_script_contextual(self.app.ContextualReviewRequest(), tasks)]
                with mock.patch.object(self.pm, "put_retried_parts", locked):
                    self.assertRegex(self.refused_retry(), "answers of the last script retry wait.*in use")
                    for review in reviews:
                        self.assertIn("in use", self.refused(409, lambda: asyncio.run(review(self.tasks))))
                self.assertEqual((self.pm.load_chunks(), self.tasks.tasks), (rows, []))
                tasks = self.app.BackgroundTasks()
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    if name == "startup":
                        self.app._resume_lines("Startup")
                        self.assertIn("Startup: 1 line(s) without their speakers were replaced by 1 line(s)", out.getvalue())
                    elif name == "generate":
                        self.assertIn("are in the lines now", self.refused_retry())
                    elif name == "generate for another line":
                        self.pm.save_chunks([{**row, "fallback": True, "speaker": "NARRATOR"} for row in rows])
                        script = json.loads(self.read("annotated_script.json"))
                        script[0].update(fallback=True, speaker="NARRATOR")
                        checkpoint = json.loads(self.read("script_progress.json"))
                        checkpoint["script"] = failed_parts.digest(script)
                        utils.atomic_json_write(script, self.app.SCRIPT_PATH)
                        utils.atomic_json_write(checkpoint, os.path.join(self.root, "script_progress.json"))
                        reply = asyncio.run(self.app.generate_script(tasks, self.script_request(True)))
                        self.assertEqual((reply["retry_lines"], command_of(tasks.tasks[0])[-1]), (1, "--only-failed"))
                    else:
                        asyncio.run(reviews[name != "review"](tasks))
                self.end_jobs()
                self.assertIsNone(self.status()["waiting_answers"])
                first = "NARRATOR" if name == "generate for another line" else "EDITED"
                self.assertEqual([row["speaker"] for row in self.pm.load_chunks()], [first, "BOB"])
                self.assertEqual(self.pm.load_chunks()[0]["audio_path"], "voicelines/one.wav")
                self.assertEqual([e["speaker"] for e in json.loads(self.read("annotated_script.json"))],
                                 ["NARRATOR" if first == "NARRATOR" else "BOB", "BOB"])

    def test_answers_that_cannot_be_put_in_do_not_block_a_new_script(self):
        self.partial_script()
        locked = mock.Mock(side_effect=PermissionError(13, "in use"))
        self.generate_voices(True, put=locked)
        with mock.patch.object(self.pm, "put_retried_parts", locked):
            self.assertEqual(self.generate()["status"], "started")
        self.end_jobs()
        self.assertEqual(self.generate_voices(False)[1:], ([], ["Task script completed successfully."]))
        self.assertEqual((self.status()["waiting_answers"], self.retry_lines()), (None, (0, 0)))

    def test_answers_do_not_wait_while_the_retry_collects_them(self):
        self.partial_script()
        self.generate_voices(True, put=mock.Mock(side_effect=PermissionError(13, "in use")))
        self.assertTrue(self.status()["waiting_answers"])
        self.pm.jobs.adopt("script")
        self.assertIsNone(self.status()["waiting_answers"])

    def test_a_line_that_was_edited_before_the_answer_came_fails_the_task(self):
        self.partial_script()
        real = self.pm.put_retried_parts

        def edited_first():
            self.pm.update_chunk(uid_at(self.pm, 1), {"text": "Two!"})
            return real()
        _, _, logs = self.generate_voices(True, put=edited_first)
        self.assertIn("line 2 («Two!») was edited since the LLM was asked for it and stays as it is.", logs)
        self.assertRegex(logs[-1], "^Error: 1 part")
        self.assertEqual([row["text"] for row in self.pm.load_chunks()], ["One.", "Two!"])

    def test_an_export_is_of_the_lines_that_were_checked(self):
        tasks = self.app.BackgroundTasks()
        self.renders(tasks)["batch"]()
        self.run_tasks(tasks)
        logs = {"merge": ("audio", "Merge failed: ", "cloned_audiobook.mp3"),
                "audacity": ("audacity_export", "Export failed: ", "audacity_export.zip"),
                "m4b": ("m4b_export", "Export failed: ", "audiobook.m4b")}
        for allow_partial in (False, True):
            for name, (task, failed, output) in logs.items():
                with self.subTest(name, allow_partial=allow_partial):
                    tasks = self.app.BackgroundTasks()
                    self.assertEqual(self.exports(allow_partial, tasks)[name]()["status"], "started")
                    reply = asyncio.run(self.app.delete_chunk(uid_at(self.pm, 1)))
                    self.run_tasks(tasks)
                    asyncio.run(self.app.restore_chunk(self.app.ChunkRestoreRequest(
                        chunk=reply["deleted"], after_uid=reply["after_uid"])))
                    self.assertIn(failed + "The lines changed while the export was starting: start it again.",
                                  self.logs(task))
                    self.assertFalse(os.path.exists(os.path.join(self.root, output)))
        for name, (task, _, output) in logs.items():
            with self.subTest(name, unchanged=True):
                tasks = self.app.BackgroundTasks()
                self.exports(False, tasks)[name]()
                self.run_tasks(tasks)
                self.assertTrue(os.path.exists(os.path.join(self.root, output)), self.logs(task))
        for path in (self.app.CHUNKS_PATH, self.app.SCRIPT_PATH):
            os.remove(path)
        tasks = self.app.BackgroundTasks()
        self.exports(False, tasks)["m4b"]()
        self.run_tasks(tasks)
        self.assertEqual(self.logs("m4b_export")[-1], "Export failed: The script has no lines")

    def test_a_line_without_a_usable_voice_is_neither_rendered_nor_exported(self):
        unusable = {"unassigned": None, "preset without a name": {"type": "custom"}, "no type": {"voice": "Ryan"},
                    "unknown type": {"type": "robot", "voice": "Ryan"}, "unresolved alias": {"alias_of": "GHOST"},
                    "clone without a reference": {"type": "clone"}}
        outputs = {"merge": ("audio", "cloned_audiobook.mp3"), "audacity": ("audacity_export", "audacity_export.zip"),
                   "m4b": ("m4b_export", "audiobook.m4b")}
        self.assertEqual(set(outputs), set(self.exports(False)))
        for case, voice in unusable.items():
            voices = _custom_voices("A") if voice is None else {**_custom_voices("A"), "B": voice}
            utils.atomic_json_write(voices, self.app.VOICE_CONFIG_PATH)
            self.pm.refresh_stale()     # B's clip is of its old voice
            before = self.read("chunks.json")
            self.assertEqual(self.pm.load_chunks()[1]["status"], "pending")
            with mock.patch.object(self.pm, "engine_and_settings", side_effect=AssertionError("the engine was used")):
                for name, call in self.renders().items():
                    with self.subTest(case, render=name):
                        self.assertEqual(list(self.refused_reply(call)["route_errors"]), ["B"])
                        self.assertEqual((self.tasks.tasks, self.app._project_busy(), self.read("chunks.json")),
                                         ([], None, before))
            for name, (task, output) in outputs.items():
                with self.subTest(case, export=name):
                    path = os.path.join(self.root, output)
                    if os.path.exists(path):
                        os.remove(path)
                    tasks = self.app.BackgroundTasks()
                    self.exports(False, tasks)[name]()
                    self.run_tasks(tasks)
                    self.assertEqual(self.pm.jobs.latest(task).state, "failed")
                    self.assertFalse(os.path.exists(path))

    def test_a_preset_that_was_chosen_renders(self):
        utils.atomic_json_write({name: {"type": "custom", "voice": "Ryan"} for name in "AB"}, self.app.VOICE_CONFIG_PATH)
        for name in self.renders():
            with self.subTest(name):
                self.pm.engine = _Engine()
                change_lines(self.pm, {c["uid"]: {"status": "pending"} for c in self.pm.load_chunks()})
                tasks = self.app.BackgroundTasks()
                self.renders(tasks)[name]()
                self.run_tasks(tasks)
                self.assertEqual(self.pm.load_chunks()[1]["status"], "done")

    def test_a_direction_that_leaves_no_room_for_the_text_is_refused(self):
        _write_tone(os.path.join(self.root, "ref.wav"))
        utils.atomic_json_write({**_custom_voices("A"), "B": {"type": "clone", "ref_audio": "ref.wav", "ref_text": "Ref."}},
                                self.app.VOICE_CONFIG_PATH)
        one, two = uids_at(self.pm, [0, 1])
        for uid in (one, two):      # that of a preset voice has no limit
            self.pm.update_chunk(uid, {"instruct": "x" * 305})
        before = self.read("chunks.json")
        with mock.patch.object(self.pm, "engine_and_settings", side_effect=AssertionError("the engine was used")):
            for name, call in self.renders().items():
                with self.subTest(name):
                    reply = self.refused_reply(call)
                    self.assertEqual(list(reply["direction_errors"]), [two])
                    self.assertIn("at least 48 characters", reply["direction_errors"][two])
                    self.assertIn(f"#2 (B): {reply['direction_errors'][two]}", reply["detail"])
                    self.assertNotIn("#1", reply["detail"])
        self.assertEqual((self.tasks.tasks, self.app._project_busy(), self.read("chunks.json")), ([], None, before))
        self.pm.update_chunk(two, {"instruct": "x" * 257})
        self.assertEqual({asyncio.run(self.app.generate_batch_endpoint(self.batch([0, 1]), self.tasks))["status"]}, {"started"})

    def test_lines_without_a_route_are_not_rendered(self):
        app = self.app
        utils.atomic_json_write({**_custom_voices("A"), "B": {"type": "lora", "adapter_path": "x"}}, app.VOICE_CONFIG_PATH)
        before = self.read("chunks.json")
        with mock.patch.object(self.pm, "engine_and_settings", side_effect=AssertionError("the engine was used")):
            for name, call in self.renders().items():
                with self.subTest(name):
                    reply = self.refused_reply(call)
                    self.assertEqual(list(reply["route_errors"]), ["B"])
                    self.assertIn("lora", reply["route_errors"]["B"])
                    self.assertIn(f"B: {reply['route_errors']['B']}", reply["detail"])
        self.assertEqual((self.tasks.tasks, app._project_busy(), self.read("chunks.json")), ([], None, before))
        # The text gate comes first: a line that will be edited needs no voice yet.
        self.pm.update_chunk(uid_at(self.pm, 1), {"text": "Three."})
        for name, call in self.renders().items():
            with self.subTest(name, text="changed"):
                self.assertIn("discrepancies", self.refused_reply(call))
        self.pm.update_chunk(uid_at(self.pm, 1), {"text": "Two."})
        # Only the lines that are asked for need one.
        batch = self.batch([0])
        for start in (lambda: app.generate_chunk_endpoint(uid_at(self.pm, 0), self.render_request(), self.tasks),
                      lambda: app.generate_batch_endpoint(batch, self.tasks)):
            self.assertEqual(asyncio.run(start())["status"], "started")

    def test_render_with_a_stale_voice_revision_is_refused(self):
        app, before = self.app, self.read("chunks.json")
        old = self.revision()
        self.assertEqual(self.save_voices({"B": {"type": "custom", "voice": "Aiden"}}).status_code, 200)
        uid = uid_at(self.pm, 1)
        lines = {"uids": [uid], "chunks_version": self.lines_version()}
        requests = {"line": (f"/api/chunks/{uid}/generate", {}), "batch": ("/api/generate_batch", lines),
                    "fast batch": ("/api/generate_batch_fast", lines)}
        with mock.patch.object(app, "_start_job") as start:
            for name, (url, body) in requests.items():
                with self.subTest(name):
                    reply = self.request("POST", url, {**body, "voice_revision": old})
                    self.assertEqual((reply.status_code, reply.json()), (409, {
                        "detail": "The voices changed: wait for the save and try again.", "voices_changed": True}))
                    self.assertEqual(self.request("POST", url, body).status_code, 422)
        start.assert_not_called()
        self.assertEqual((self.read("chunks.json"), app._project_busy()), (before, None))
        # The answer does not depend on the text, which is checked after it.
        self.pm.update_chunk(uid, {"text": "Three."})
        current = self.revision()
        for name in requests:
            with mock.patch.object(self, "revision", return_value=old):
                self.assertIn("voices changed", self.refused(409, self.renders()[name]))
        self.pm.update_chunk(uid, {"text": "Two."})
        self.assertEqual((self.revision(), self.renders()["line"]()["status"]), (current, "started"))

    def test_a_save_with_a_stale_revision_changes_nothing(self):
        reply = self.request("GET", "/api/voices")
        old = reply.headers["X-Voices-Revision"]
        self.assertEqual(old, self.revision())
        saved = self.save_voices({" A ": {"type": "custom", "voice": "Aiden", "alias_of": None}}).json()
        self.assertEqual(saved, {"status": "saved", "revision": self.revision(),
                                 "voices": {"A": {"type": "custom", "voice": "Aiden"}}})
        self.assertNotEqual(saved["revision"], old)
        before = self.read("voice_config.json")
        reply = self.request("POST", "/api/save_voice_config", {"revision": old, "voices": {"A": {"voice": "Ryan"}}})
        self.assertEqual((reply.status_code, reply.json()["voices_changed"]), (409, True))
        self.assertIn("nothing was saved", reply.json()["detail"])
        self.assertEqual(self.request("POST", "/api/save_voice_config", {"voices": {}}).status_code, 422)
        self.assertEqual(self.read("voice_config.json"), before)
        # The content counts, not the file: the same voices written again are the same revision.
        utils.atomic_json_write(dict(reversed(self.voices().items())), self.app.VOICE_CONFIG_PATH)
        self.assertEqual(self.revision(), saved["revision"])

    def test_reading_the_voices_writes_nothing(self):
        for voices in ({}, {"A": {"type": "custom"}, "B": {"type": "lora", "adapter_id": "x"}}, None):
            with self.subTest(voices):
                if voices is None:
                    os.remove(self.app.VOICE_CONFIG_PATH)
                else:
                    utils.atomic_json_write(voices, self.app.VOICE_CONFIG_PATH)
                before = project_files_of(self.root)
                self.assertEqual(self.request("GET", "/api/voices").headers["X-Voices-Revision"], self.revision())
                self.assertEqual(project_files_of(self.root), before)

    def test_a_save_and_a_persona_run_lose_nothing_of_each_other(self):
        """The run stores the voice of B while the app checks and writes that of A, and the other way round."""
        path = self.app.VOICE_CONFIG_PATH
        saver = generate_personas.VoiceConfigSaver(path)
        voices = saver.load()
        voices["B"] = {"type": "custom", "voice": "Serena"}
        run = threading.Thread(target=saver.save, args=(voices,))
        real = self.app._change_voices

        def change(*args):
            run.start()
            run.join(.3)
            self.assertTrue(run.is_alive())     # it waits for the end of the save
            return real(*args)
        with mock.patch.object(self.app, "_change_voices", change):
            self.assertEqual(self.save_voices({"A": {"type": "custom", "voice": "Aiden"}}).status_code, 200)
        run.join()
        self.assertEqual({s: v["voice"] for s, v in self.voices().items()}, {"A": "Aiden", "B": "Serena"})

        old, replies = self.revision(), []
        voices["B"] = {"type": "custom", "voice": "Dylan"}
        save = threading.Thread(target=lambda: replies.append(self.request("POST", "/api/save_voice_config", {
            "revision": old, "voices": {"A": {"voice": "Eric"}}})))
        write = generate_personas._atomic_json_write

        def write_late(*args):
            save.start()
            save.join(.3)
            write(*args)
        with mock.patch.object(generate_personas, "_atomic_json_write", write_late):
            saver.save(voices)
        save.join()
        self.assertEqual(replies[0].status_code, 409)
        self.assertEqual({s: v["voice"] for s, v in self.voices().items()}, {"A": "Aiden", "B": "Dylan"})

    def test_a_save_that_cannot_have_the_voices_says_so_soon(self):
        before = self.read("voice_config.json")
        with utils.file_lock(self.app.VOICE_CONFIG_PATH):
            start = time.monotonic()
            reply = self.save_voices({"A": {"type": "custom", "voice": "Aiden"}})
            waited = time.monotonic() - start
        self.assertEqual(reply.status_code, 409, reply.text)
        self.assertIn("try again", reply.json()["detail"])
        self.assertNotIn("voices_changed", reply.json())
        self.assertLess(waited, 4)
        self.assertEqual(self.read("voice_config.json"), before)
        self.assertEqual(self.save_voices({"A": {"type": "custom", "voice": "Aiden"}}).status_code, 200)

    def test_a_save_changes_only_the_fields_that_it_names(self):
        voice = {"type": "custom", "voice": "Ryan", "seed": 7, "character_style": "Old.", "note": "mine"}
        utils.atomic_json_write({"A": voice}, self.app.VOICE_CONFIG_PATH)
        self.assertEqual(self.save_voices({"A": {"voice": "Aiden"}}).status_code, 200)
        self.assertEqual(self.voices()["A"], {**voice, "voice": "Aiden"})

    def test_an_empty_line_needs_no_voice(self):
        self.pm.insert_chunk(uid_at(self.pm, 1))
        self.pm.update_chunk(uid_at(self.pm, 2), {"speaker": "NOBODY"})
        batch = self.batch([0, 1, 2])
        self.assertEqual(asyncio.run(self.app.generate_batch_endpoint(batch, self.tasks))["status"], "started")

    def test_routes_of_the_speakers(self):
        app = self.app
        utils.atomic_json_write({"A": {"alias_of": "B"}, "B": {"type": "custom", "voice": "Ryan"}, "OTHER": {}},
                                app.VOICE_CONFIG_PATH)
        custom = {"engine": "qwen_custom", "provider": "local", "language": "Russian", "max_input_chars": None,
                  "check": "ending", "model_id": "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice", "max_ref_seconds": None,
                  "sends_direction": True, "sends_traits": True, "default_direction": "neutral", "one_seed_per_call": True}
        in_the_cards = lambda: {v["name"]: v["route"] for v in self.request("GET", "/api/voices").json()}
        self.assertEqual(asyncio.run(app.get_routes()), {"A": custom, "B": custom})
        self.assertEqual(in_the_cards(), {"A": custom, "B": custom})
        utils.atomic_json_write({"B": {"type": "lora"}}, app.VOICE_CONFIG_PATH)
        routes = asyncio.run(app.get_routes())
        self.assertEqual(in_the_cards(), {"A": None, "B": None})
        self.assertEqual([list(route) for route in routes.values()], [["error"]] * 2)
        self.assertIn("no voice", routes["A"]["error"])
        self.assertIn("lora", routes["B"]["error"])
        for path in (app.CHUNKS_PATH, app.SCRIPT_PATH):
            os.remove(path)
        self.assertEqual(asyncio.run(app.get_routes()), {})

    def put_labels(self, *labels):
        """Give the rows on disk these labels, as they are."""
        lines = json.loads(self.read("chunks.json"))
        for line, label in zip(lines, labels):
            line["speaker"] = label
        utils.atomic_json_write(lines, self.app.CHUNKS_PATH)

    def errors(self, impact=False):
        """{speaker: reason} of GET /api/routes or of the impact of a save."""
        if impact:
            return asyncio.run(self.app.config_impact({}))["route_errors"]
        return {s: route["error"] for s, route in asyncio.run(self.app.get_routes()).items() if "error" in route}

    def test_a_label_with_outer_spaces_is_its_speaker_everywhere(self):
        app = self.app
        for labels in (("A", "B "), (" A", " B")):
            for n, name in enumerate(self.renders()):
                with self.subTest(name, labels=labels):
                    self.put_labels(*labels)
                    self.assertEqual(list(asyncio.run(app.get_routes())), ["A", "B"])
                    self.assertEqual((self.errors(), self.errors(impact=True)), ({}, {}))
                    tasks = app.BackgroundTasks()
                    self.assertEqual(self.renders(tasks)[name]()["status"], "started")
                    self.run_tasks(tasks)
                    self.assertEqual([(c["speaker"], c["status"]) for c in self.pm.refresh_stale()][-1], ("B", "done"))
        self.put_labels("A", "B ")
        utils.atomic_json_write(_custom_voices("A"), app.VOICE_CONFIG_PATH)
        errors = self.errors()
        self.assertEqual((list(errors), self.errors(impact=True)), (["B"], errors))
        for name, call in self.renders().items():
            with self.subTest(name, voice=None):
                self.assertEqual(self.refused_reply(call)["route_errors"], errors)
        relabelled = app.relabel_speaker(app.RelabelRequest(old="B", new="A"))
        self.assertEqual(asyncio.run(relabelled)["changed"], 1)
        self.assertEqual((list(asyncio.run(app.get_routes())), self.errors()), (["A"], {}))

    def test_voices_are_saved_under_the_label_of_their_speaker(self):
        voice = self.app.VoiceConfigItem(type="custom", voice="Aiden")
        asyncio.run(self.voices_request({" B ": voice}))
        voices = json.loads(self.read("voice_config.json"))
        self.assertEqual((sorted(voices), voices["B"]["voice"]), (["A", "B"], "Aiden"))

    def test_a_line_without_a_speaker_is_named_everywhere(self):
        self.put_labels("A", " ")
        errors = self.errors()
        self.assertEqual((list(errors), self.errors(impact=True)), (["(no speaker)"], errors))
        self.assertIn("give it one in the Editor", errors["(no speaker)"])
        for name, call in self.renders().items():
            with self.subTest(name):
                reply = self.refused_reply(call)
                self.assertEqual(reply["route_errors"], errors)
                self.assertIn(f"(no speaker): {errors['(no speaker)']}", reply["detail"])
        # A scene break of the script has no speaker and needs none.
        os.remove(self.app.CHUNKS_PATH)
        utils.atomic_json_write([*json.loads(self.read("annotated_script.json")), structure_entry(SCENE_BREAK)],
                                self.app.SCRIPT_PATH)
        self.assertEqual((list(asyncio.run(self.app.get_routes())), self.errors()), (["A", "B"], {}))

    def test_impact_names_the_speakers_that_lose_their_route(self):
        """The question before a save is about what the save changes."""
        def resolve(speaker, voice_config, config, resolve=routing.resolve):
            if speaker == "B" and config["language"] == "English":
                raise routing.RouteError(speaker, "its reference clip is Russian")
            return resolve(speaker, voice_config, config)
        utils.atomic_json_write({**_custom_voices("B"), "A": {"type": "lora"}}, self.app.VOICE_CONFIG_PATH)
        with mock.patch.object(routing, "resolve", resolve):
            for saved in ({"language": "Russian"}, {"language": "French"}):   # the second is invalid
                utils.atomic_json_write(saved, self.config)
                for language, lost in (("Russian", []), ("English", ["B"])):
                    with self.subTest(saved=saved, language=language):
                        impact = asyncio.run(self.app.config_impact({"language": language}))
                        self.assertEqual((impact["stale_lines"], impact["loses_route"], list(impact["route_errors"])),
                                         (0, lost, ["A", *lost]))
            for name in (self.app.CHUNKS_PATH, self.app.VOICE_CONFIG_PATH):
                os.remove(name)
            self.assertEqual(asyncio.run(self.app.config_impact({"language": "English"}))["loses_route"], [])

    def test_impact_names_the_voices_without_a_route(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1]), 2)
        none = {"rendered_lines": 2, "stale_lines": 0, "route_errors": {}, "loses_route": []}
        self.assertEqual(asyncio.run(self.app.config_impact({"tts": {"check_clips": True}})), none)
        utils.atomic_json_write({**_custom_voices("A"), "B": {"type": "lora"}}, self.app.VOICE_CONFIG_PATH)
        impact = asyncio.run(self.app.config_impact({"language": "English"}))
        self.assertEqual(list(impact["route_errors"]), ["B"])
        self.assertIn("lora is not available in this release", impact["route_errors"]["B"])
        with self.assertRaises(config_store.InvalidSettings):
            asyncio.run(self.app.config_impact({"tts": {"mode": "external"}}))

    def test_every_deferred_endpoint_is_closed(self):
        """Each answers 404 without reading the request, so nothing of it can run."""
        closed = [route for route in self.app.app.routes
                  if route.path.startswith(("/api/lora/", "/api/dataset_builder/", "/api/preparer/"))]
        self.assertEqual(len(closed), 26)
        for route in closed:
            with self.subTest(route=route.path, methods=route.methods):
                self.assertEqual(route.dependant.path_params + route.dependant.body_params, [])
                self.assertRegex(self.refused(404, lambda: asyncio.run(route.endpoint())),
                                 r"^(The )?[\w ]+ is not available in this release\.$")
        self.assertNotIn("/api/features", [route.path for route in self.app.app.routes])

    def test_the_scripts_of_deferred_features_do_not_run(self):
        for script, feature in (("train_lora.py", "LoRA training"), ("alexandria_preparer.py", "The dataset preparer")):
            with self.subTest(script):
                run = subprocess.run([sys.executable, "-B", script, "--help"], cwd=paths.APP_DIR, capture_output=True,
                                     text=True, timeout=120)
                self.assertEqual((run.returncode, run.stdout, run.stderr.strip()),
                                 (1, "", f"{feature} is not available in this release."))

    def test_what_is_taken_off_the_list_is_gone_everywhere(self):
        app = self.app
        for capability, value, stored, setting in (
                ("languages", "English", {"language": "English"}, "language"),
                ("languages", "Russian", {"language": "Russian"}, "language"),
                ("clone_engines", "qwen", {"tts": {"clone_engine": "qwen"}}, "tts.clone_engine")):
            left = [v for v in config_store.CAPABILITIES[capability] if v != value]
            with self.subTest(value), mock.patch.dict(config_store.CAPABILITIES, {capability: left}):
                utils.atomic_json_write(stored, self.config)
                self.assertEqual(asyncio.run(app.get_capabilities())[capability], left)
                problem = f"{setting}: {value} is not available in this release"
                reply = asyncio.run(app.get_config())
                self.assertEqual((reply.status_code, json.loads(reply.body)["problems"]), (409, [problem]))
                self.assertIn(problem, asyncio.run(app.get_project_status())["error"])
                with self.assertRaises(config_store.InvalidSettings) as caught:
                    asyncio.run(app.save_config(stored))
                self.assertEqual(asyncio.run(app.invalid_settings(None, caught.exception)).status_code, 422)
                self.assertEqual(json.loads(self.read("config.json")), stored)
        for capability, value, setting, other in (
                ("languages", "Russian", "language", {"language": "English"}),
                ("clone_engines", "drama3", "tts.clone_engine", {"tts": {"clone_engine": "qwen"}}),
                ("tts_modes", "local", "tts.mode", {"tts": {"mode": "remote"}})):
            left = ["remote"] if value == "local" else [v for v in config_store.CAPABILITIES[capability] if v != value]
            problem = f"{setting}: {value} is not available in this release"
            for stored in (None, {}, {"generation": {"top_k": 7}}, {"tts": {"check_threads": 3}}):
                with self.subTest(default=value, stored=stored), \
                        mock.patch.dict(config_store.CAPABILITIES, {capability: left}):
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(self.config)
                    if stored is not None:
                        utils.atomic_json_write(stored, self.config)
                    reply = asyncio.run(app.get_config())
                    shown = json.loads(reply.body)
                    self.assertEqual((reply.status_code, shown["problems"]), (409, [problem]))
                    # The form shows the other settings; no save goes through until this one is chosen.
                    self.assertEqual(shown["config"]["tts"]["check_threads"], (stored or {}).get("tts", {}).get("check_threads", 0))
                    with self.assertRaises(config_store.InvalidSettings) as caught:
                        asyncio.run(app.save_config({"tts": {"check_clips": False}}))
                    self.assertEqual(caught.exception.problems, [problem])
                    self.assertEqual(os.path.exists(self.config), stored is not None)
                    asyncio.run(app.save_config(other))
                    self.assertEqual(config_store.effective(self.config)["tts"]["check_threads"],
                                     shown["config"]["tts"]["check_threads"])
        with mock.patch.dict(config_store.CAPABILITIES, languages=["English"]):
            utils.atomic_json_write({"language": "French", "tts": {"check_threads": 99}}, self.config)
            self.assertEqual(json.loads(asyncio.run(app.get_config()).body)["problems"],
                             ["language: French is not available in this release",
                              "tts.check_threads: Input should be less than or equal to 64 (value: 99)"])
        with mock.patch.dict(config_store.CAPABILITIES, voice_types=["custom"]):
            with self.assertRaisesRegex(ValueError, "clone is not available in this release"):
                app.VoiceConfigItem(type="clone")
        app.VoiceConfigItem(type="clone")
        with self.assertRaisesRegex(ValueError, "Auto is not available in this release"):
            app.VoiceDesignPreviewRequest(description="x", sample_text="x", language="Auto")

    def test_design_voice_type_is_refused(self):
        """The save, the card, the route and the render say the same."""
        reason = "Design a reference and save it as a clone voice."
        old = {"type": "design", "description": "Low.", "seed": -1}
        stored = {**_custom_voices("A"), "B": old}
        utils.atomic_json_write(stored, self.app.VOICE_CONFIG_PATH)
        reply = self.save_voices({"A": {"type": "custom", "voice": "Serena"}, "B": {"type": "design", "description": "High."}})
        self.assertEqual(reply.status_code, 422)
        self.assertEqual([(e["loc"], e["msg"]) for e in reply.json()["detail"]], [(["body", "voices", "B", "type"], reason)])
        self.assertEqual(self.voices(), stored)
        self.assertEqual({v["name"]: v["type_refused"] for v in self.request("GET", "/api/voices").json()},
                         {"A": None, "B": reason})
        self.assertEqual(self.request("GET", "/api/routes").json()["B"], {"error": reason})
        for indices in ([1], [0, 1]):
            reply = self.request("POST", "/api/generate_batch", self.batch(indices).model_dump())
            self.assertEqual((reply.status_code, reply.json()["route_errors"]), (409, {"B": reason}))
        # The card saves only what the user changes; an alias gives the lines a voice.
        self.assertEqual(self.save_voices({"B": {"alias_of": "A"}}).status_code, 200)
        self.assertEqual(self.voices(), {**stored, "B": {**old, "alias_of": "A"}})
        self.assertEqual(self.request("GET", "/api/routes").json()["B"]["engine"], "qwen_custom")

    def test_a_deferred_voice_stays_as_it_is(self):
        app = self.app
        lora = {"type": "lora", "adapter_id": "b1", "adapter_path": "lora_models/b1", "character_style": "low"}
        utils.atomic_json_write({**_custom_voices("A"), "B": lora}, app.VOICE_CONFIG_PATH)
        # What the Voices tab sends for all its cards: no type for a voice whose type it cannot offer.
        both = {"A": app.VoiceConfigItem(type="custom", voice="Serena", alias_of=None), "B": app.VoiceConfigItem(alias_of=None)}
        asyncio.run(self.voices_request(both))
        self.assertEqual(json.loads(self.read("voice_config.json")), {"A": {"type": "custom", "voice": "Serena"}, "B": lora})
        asyncio.run(self.voices_request({"B": app.VoiceConfigItem(alias_of="A")}))
        self.assertEqual(json.loads(self.read("voice_config.json"))["B"], {**lora, "alias_of": "A"})
        self.assertEqual(asyncio.run(app.get_routes())["B"]["engine"], "qwen_custom")

    def test_a_new_alias_must_lead_to_a_voice(self):
        app, item = self.app, self.app.VoiceConfigItem
        stored = {**_custom_voices("A"), "B": {"type": "custom"}, "C": {"alias_of": "A"}, "D": {"alias_of": "C"},
                  "LOST": {"alias_of": "GONE"}, "ONE": {"alias_of": "TWO"}, "TWO": {"alias_of": "ONE"}}
        utils.atomic_json_write(stored, app.VOICE_CONFIG_PATH)

        def save(aliases, **voices):
            asyncio.run(self.voices_request({**{s: item(alias_of=alias) for s, alias in aliases.items()}, **voices}))
        for aliases, speaker, reason in (
                ({"C": "NOBODY"}, "C", "no speaker NOBODY"), ({"D": "LOST"}, "D", "no speaker GONE"),
                ({"C": "D"}, "C", "circle: C -> D -> C"), ({"A": "D"}, "A", "circle: A -> D -> C -> A"),
                ({"C": "ONE"}, "C", "circle"), ({"C": "B"}, "C", "B has no voice"),
                ({"NEW": "a"}, "NEW", "no speaker a"), ({"C": "A", "D": "B"}, "D", "B has no voice")):
            with self.subTest(aliases):
                detail = self.refused(422, save, aliases)
                self.assertTrue(detail.startswith(f"{speaker}: ") and reason in detail, detail)
                self.assertEqual(json.loads(self.read("voice_config.json")), stored)
        # What the Voices tab sends for all its cards: the aliases that were broken before stop no save.
        same = {speaker: voice["alias_of"] for speaker, voice in stored.items() if "alias_of" in voice}
        save(same, A=item(type="custom", voice="Serena"))
        self.assertEqual(json.loads(self.read("voice_config.json")), {**stored, "A": {"type": "custom", "voice": "Serena"}})
        # The voice may come with the same save, and an alias can be taken off.
        save({"C": "B", "ONE": None, "LOST": " A "}, B=item(type="custom", voice="Ryan"))
        voices = json.loads(self.read("voice_config.json"))
        self.assertEqual((voices["C"]["alias_of"], "alias_of" in voices["ONE"]), ("B", False))
        self.assertEqual({s: routing.canonical_speaker(s, voices) for s in ("D", "TWO", "LOST")},
                         {"D": "B", "TWO": "ONE", "LOST": "A"})
        # A voice that is taken away later leaves the alias; the route says so.
        save({}, B=item(type="custom", voice=None))
        with self.assertRaisesRegex(routing.RouteError, "alias of B, which has none"):
            routing.resolve("D", json.loads(self.read("voice_config.json")), config_store.effective(self.config))

    def test_the_voices_tab_lists_the_speakers_with_similar_names(self):
        app = self.app
        names = ["HOLMES", "MR. HOLMES", "MRS. HOLMES", "ОРЛОВ", "СЕРГЕЙ ОРЛОВ", "Я"]
        utils.atomic_json_write([{"speaker": s, "text": "One.", "instruct": ""} for s in names], app.CHUNKS_PATH)

        def similar():
            return {v["name"]: v["similar"] for v in asyncio.run(app.get_voices(self.app.Response())) if v["similar"]}
        utils.atomic_json_write({}, app.VOICE_CONFIG_PATH)
        self.assertEqual(similar(), {"HOLMES": ["MR. HOLMES", "MRS. HOLMES"], "ОРЛОВ": ["СЕРГЕЙ ОРЛОВ"]})
        # A speaker with an alias is decided, and is no candidate for others.
        utils.atomic_json_write({"MRS. HOLMES": {"alias_of": "Я"}, "ОРЛОВ": {"alias_of": "СЕРГЕЙ ОРЛОВ"}}, app.VOICE_CONFIG_PATH)
        self.assertEqual(similar(), {"HOLMES": ["MR. HOLMES"]})

    def test_the_voices_tab_knows_which_speakers_have_a_voice(self):
        app = self.app
        voices = {"RYAN": {"type": "custom", "voice": "Ryan"}, "EMPTY": {"type": "custom"}, "NONE": {},
                  "ALIAS": {"alias_of": "RYAN"}, "TO NONE": {"alias_of": "EMPTY"}, "ONE": {"alias_of": "TWO"},
                  "TWO": {"alias_of": "ONE"}, "LOST": {"alias_of": "GONE"},
                  "CLONE": {"type": "clone", "ref_audio": "a.wav", "ref_text": "A."}}
        utils.atomic_json_write([{"speaker": s, "text": "One.", "instruct": ""} for s in [*voices, "NEW"]], app.CHUNKS_PATH)
        utils.atomic_json_write(voices, app.VOICE_CONFIG_PATH)
        self.assertEqual({v["name"] for v in asyncio.run(app.get_voices(self.app.Response())) if v["has_voice"]}, {"RYAN", "ALIAS", "CLONE"})

    def test_a_project_with_deferred_voices_and_settings_opens(self):
        app = self.app
        voices = {"A": {"type": "builtin_lora", "adapter_id": "x"}, "B": {"type": "external", "voice": "Ryan"}}
        config = {"language": "Auto", "tts": {"mode": "external", "check_clips": False}}
        lines = [c["text"] for c in self.pm.load_chunks()]
        utils.atomic_json_write(voices, app.VOICE_CONFIG_PATH)
        utils.atomic_json_write(config, self.config)
        self.save()
        utils.atomic_json_write(_custom_voices("A", "B"), app.VOICE_CONFIG_PATH)
        utils.atomic_json_write({}, self.config)
        with contextlib.redirect_stdout(io.StringIO()):
            self.open()
        self.assertEqual({v["name"]: v["config"] for v in asyncio.run(app.get_voices(self.app.Response()))}, voices)
        self.assertEqual(json.loads(self.read("config.json")), config)
        self.assertEqual(json.loads(asyncio.run(app.get_config()).body)["problems"],
                         ["language: Auto is not available in this release", "tts.mode: external is not available in this release"])
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(app.save_config({"language": "English"}))
        self.assertEqual([c["text"] for c in self.pm.refresh_stale()], lines)
        self.assertEqual(json.loads(self.read("voice_config.json")), voices)
        self.assertEqual({speaker: list(route) for speaker, route in asyncio.run(app.get_routes()).items()},
                         {"A": ["error"], "B": ["error"]})

    def test_speaker_ok_or_relabel_clears_a_fallback(self):
        for name, clear in (("speaker ok", lambda: self.app.set_chunk_speaker_ok(
                                uid_at(self.pm, 1), self.app.SpeakerOkRequest())),
                            ("relabel", lambda: self.app.relabel_speaker(
                                self.app.RelabelRequest(old="NARRATOR", new="B")))):
            with self.subTest(name):
                uid = self.fallback_root()
                self.assertEqual(self.pm.text_check()["fallback_rows"], [uid])
                utils.atomic_json_write(_custom_voices("A", "B", "NARRATOR"), self.app.VOICE_CONFIG_PATH)
                asyncio.run(clear())
                self.assertEqual(self.pm.text_check()["fallback_rows"], [])
                tasks = self.app.BackgroundTasks()
                self.assertEqual(self.renders(tasks)["batch"]()["skipped_fallback"], [])
                self.run_tasks(tasks)
                self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["done", "done"])
                tasks = self.app.BackgroundTasks()
                self.assertEqual(self.exports(False, tasks)["merge"]()["status"], "started")
                self.run_tasks(tasks)
                self.assertIn("Merge complete: cloned_audiobook.mp3", self.logs("audio"))

    def test_at_most_five_fallback_rows_are_named(self):
        uids = [str(n) for n in range(7)]
        with mock.patch.object(self.pm, "fallback_rows", return_value=uids):
            reply = self.refused_reply(self.exports(False)["m4b"])
        self.assertTrue(reply["detail"].startswith("7 lines lost their speakers"))
        self.assertEqual(reply["fallback_rows"], uids[:5])

    def test_work_does_not_start_with_damaged_settings(self):
        app, tasks = self.app, self.tasks
        batch = self.batch([0])
        starts = {"script": self.generate, "personas": self.personas,
                  "compile": lambda: self.personas(advanced=True, compile_only=True),
                  **{name: lambda call=call: asyncio.run(call()) for name, call in {
                      "review": lambda: app.review_script(tasks),
                      "contextual review": lambda: app.review_script_contextual(app.ContextualReviewRequest(), tasks),
                      "line": lambda: app.generate_chunk_endpoint(uid_at(self.pm, 0), self.render_request(), tasks),
                      "batch": lambda: app.generate_batch_endpoint(batch, tasks),
                      "fast batch": lambda: app.generate_batch_fast_endpoint(batch, tasks),
                      "check clips": lambda: app.check_clips_endpoint(app.CheckClipsRequest(), tasks)}.items()}}
        before = self.read("chunks.json")
        readers = {**self.renders(), **self.exports(True), "text check": lambda: asyncio.run(app.get_text_check()),
                   "approval": lambda: asyncio.run(app.approve_text_discrepancies(
                       app.TextApprovalRequest(ids=["x"], note="x")))}
        for name, calls in (("config.json", starts), ("voice_config.json", starts), ("text_check.json", readers)):
            repair = self.damage(name)
            for what, start in calls.items():
                with self.subTest(file=name, start=what), \
                        self.assertRaisesRegex(utils.ProjectFileError, f"{name} is unreadable"):
                    start()
            repair()
        self.assertEqual((self.revisions(), self.tasks.tasks, app._project_busy()), ([], [], None))
        self.assertEqual(self.read("chunks.json"), before)
        self.assertIsNotNone(self.pm.engine)

    def test_open_is_the_way_out_of_damaged_settings(self):
        utils.atomic_json_write({"A": {"type": "custom", "voice": "Ryan"}}, self.app.VOICE_CONFIG_PATH)
        asyncio.run(self.app.get_text_check())
        self.save()
        good = {name: self.read(name) for name in ("config.json", "voice_config.json", "chunks.json", "text_check.json")}
        for name in ("config.json", "voice_config.json", "text_check.json"):
            with self.subTest(name):
                self.damage(name)
                result = self.open()
                self.assertEqual((result["status"], result["config_damaged"]), ("opened", False))
                self.assertEqual({rel: self.read(rel) for rel in good}, good)
                self.assertEqual(len(asyncio.run(self.app.get_voices(self.app.Response()))), 2)

    def test_upload_with_a_damaged_text_check_keeps_the_lines(self):
        before = self.read("chunks.json")
        self.damage("text_check.json")
        uploaded = self.upload()
        self.assertIn(uploaded["backup"], self.revisions())
        self.assertEqual((self.read("chunks.json"), self.read("text_check.json")), (before, b"{broken"))
        self.assertIn(self.generate(uploaded["source_id"])["backup"], self.revisions())
        self.assertEqual(self.read("text_check.json"), b"{broken")

    def test_a_backup_of_a_damaged_text_check_opens(self):
        asyncio.run(self.app.get_text_check())
        good = self.read("text_check.json")
        self.save()
        self.damage("text_check.json")
        self.save("b")
        backup = self.open()["backup"]      # the project that opens has a text check
        self.assertEqual(self.read("text_check.json"), good)
        for name in ("b", backup):
            with self.subTest(name):
                self.assertEqual(self.open(name)["status"], "opened")
                self.assertFalse(os.path.exists(os.path.join(self.root, "text_check.json")))
                self.assertEqual(asyncio.run(self.app.get_text_check())["unresolved"], 0)

    def test_startup_with_a_damaged_config_leaves_no_busy_lines(self):
        self.save()
        uids = [c["uid"] for c in self.pm.load_chunks()]
        change_lines(self.pm, {uids[0]: {"status": "checking"}, uids[1]: {"status": "generating"}})
        self.damage("config.json")
        run = subprocess.run([sys.executable, "-c", "import app; app._put_right_at_startup(); print('busy:', app._project_busy())"],
                             cwd=paths.APP_DIR, env=paths.child_env(), capture_output=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr.decode("utf-8", "replace"))
        output = run.stdout.decode("utf-8")
        self.assertIn("Startup: config.json is unreadable", output)
        self.assertIn("busy: None", output)
        self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["checking", "pending"])
        self.assertEqual(self.open()["status"], "opened")
        self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["pending", "pending"])

    def test_open_puts_right_the_lines_a_backup_holds_unfinished(self):
        clip = "voicelines/x.wav"
        sf.write(os.path.join(self.root, clip), np.full(2400, 1000, dtype=np.int16), 24000)
        uids = [c["uid"] for c in self.pm.load_chunks()]
        change_lines(self.pm, {uids[0]: {"status": "checking", "audio_path": clip},
                                       uids[1]: {"status": "generating"}})
        backup = project_store.save_auto_revision(self.root, self.config, "x")
        change_lines(self.pm, {uid: {"status": "pending"} for uid in uids})
        with contextlib.redirect_stdout(io.StringIO()):
            self.open(backup)
        # The checks are off in this config, so a clip that was never checked counts as done.
        self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["done", "pending"])

    def test_backup_with_a_damaged_config_opens_without_the_settings(self):
        damaged = b"{broken"
        self.save("good")
        self.pm.update_chunk(uid_at(self.pm, 0), {"text": "Good work."})
        repair = self.damage("config.json", damaged.decode())
        backup = self.open("good")["backup"]
        repair()
        config = self.read("config.json")
        result = self.open(backup)
        self.assertEqual((result["status"], result["config_damaged"]), ("opened", True))
        self.assertEqual(self.pm.load_chunks()[0]["text"], "Good work.")
        self.assertEqual(self.read("config.json"), config)
        # Opened while the working file is damaged too, the project still has its lines.
        self.damage("config.json")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(self.open(backup)["config_damaged"])
        self.assertEqual(self.read("config.json"), damaged)
        self.assertEqual(self.pm.load_chunks()[0]["text"], "Good work.")

    def line_changes(self):
        """{name: call} of every endpoint that changes lines or clips."""
        app, tasks, uid = self.app, self.tasks, uid_at(self.pm, 0)
        batch = self.batch([0])
        return {name: lambda call=call: asyncio.run(call()) for name, call in {
            "edit": lambda: app.update_chunk(uid, app.ChunkUpdate(text="Edited.")),
            "insert": lambda: app.insert_chunk(uid),
            "delete": lambda: app.delete_chunk(uid),
            "restore": lambda: app.restore_chunk(app.ChunkRestoreRequest(chunk={"text": "x"}, after_uid=uid)),
            "accept": lambda: app.accept_chunk_clip(uid),
            "speaker ok": lambda: app.set_chunk_speaker_ok(uid, app.SpeakerOkRequest()),
            "relabel": lambda: app.relabel_speaker(app.RelabelRequest(old="A", new="B")),
            "approve": lambda: app.approve_text_discrepancies(app.TextApprovalRequest(ids=["x"], note="fine")),
            "render": lambda: app.generate_chunk_endpoint(uid, self.render_request(), tasks),
            "batch": lambda: app.generate_batch_endpoint(batch, tasks),
            "fast batch": lambda: app.generate_batch_fast_endpoint(batch, tasks),
            "check clips": lambda: app.check_clips_endpoint(app.CheckClipsRequest(), tasks)}.items()}

    def line_requests(self, uid):
        """{name: (method, path, body)} of every request about one line."""
        line = f"/api/chunks/{uid}"
        return {"edit": ("POST", line, {"text": "Edited."}), "delete": ("DELETE", line, None),
                "insert": ("POST", f"{line}/insert", None), "render": ("POST", f"{line}/generate", {"voice_revision": self.revision()}),
                "check review": ("GET", f"{line}/check_review", None), "accept": ("POST", f"{line}/accept", {}),
                "speaker ok": ("POST", f"{line}/speaker_ok", {"ok": True}),
                "restore": ("POST", "/api/chunks/restore", {"chunk": {"text": "Back."}, "after_uid": uid})}

    def test_a_request_about_a_line_that_is_gone_changes_nothing(self):
        gone = uid_at(self.pm, 1)
        self.pm.delete_chunk(gone)
        self.pm.insert_chunk(uid_at(self.pm, 0))    # another line has its position now
        before, details = self.read("chunks.json"), set()
        for name, request in self.line_requests(gone).items():
            with self.subTest(name):
                reply = self.request(*request)
                self.assertEqual((reply.status_code, reply.json().get("line_gone")), (409, True), reply.text)
                details.add(reply.json()["detail"])
                self.assertEqual(self.read("chunks.json"), before)
                self.assertIsNone(self.app._project_busy())
        self.assertEqual(len(details), 1)
        self.assertRegex(details.pop(), "no longer in the script.*nothing was changed.*[Ll]oad the lines again")
        os.remove(self.app.CHUNKS_PATH)     # a new script has no rows yet
        first = ("POST", "/api/chunks/restore", {"chunk": {"text": "Back."}, "after_uid": None})
        for name, request in {**self.line_requests(gone), "restore the first line": first}.items():
            with self.subTest(name, rows=None):
                reply = self.request(*request)
                self.assertEqual((reply.status_code, reply.json().get("line_gone")), (409, True), reply.text)
                self.assertFalse(os.path.exists(self.app.CHUNKS_PATH))

    def test_a_request_changes_its_line_when_a_line_was_inserted_above(self):
        rows = self.pm.load_chunks()
        rows[1].update(status="error", audio_path="voicelines/two.wav", check={"ok": False, "heard": "Two"})
        uid = rows[1]["uid"]
        changes = {"edit": {"text": "Edited."}, "render": {"status": "done"}, "accept": {"status": "done"},
                   "speaker ok": {"speaker_ok": True}, "check review": {}}

        def contents(lines):
            return [{k: v for k, v in line.items() if k != "id"} for line in lines]
        for name, request in self.line_requests(uid).items():
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                clip = os.path.join(self.root, "voicelines", "two.wav")
                _write_tone(clip)
                rows[1]["clip_bytes"] = os.path.getsize(clip)
                self.pm.save_chunks(rows)
                self.pm.insert_chunk(rows[0]["uid"])
                before = self.pm.load_chunks()
                self.assertEqual(before[2]["uid"], uid)
                reply = self.request(*request)
                self.assertEqual(reply.status_code, 200, reply.text)
                after = self.pm.load_chunks()
                self.assertEqual([line["id"] for line in after], list(range(len(after))))
                self.assertEqual(contents(after[:2]), contents(before[:2]))
                if name in changes:
                    self.assertEqual(len(after), 3)
                    self.assertEqual({k: after[2].get(k) for k in changes[name]}, changes[name])
                    if name == "check review":
                        self.assertEqual((reply.json()["id"], after), (2, before))
                elif name == "delete":
                    self.assertEqual((len(after), reply.json()["after_uid"]), (2, before[1]["uid"]))
                else:
                    self.assertEqual(contents(after[2:3]), contents(before[2:]))
                    self.assertEqual([line["text"] for line in after[3:]], ["" if name == "insert" else "Back."])

    def test_a_deleted_line_comes_back_to_its_place(self):
        self.pm.insert_chunk(uid_at(self.pm, 1))
        before = self.pm.load_chunks()
        for index in range(3):
            with self.subTest(index):
                reply = self.request("DELETE", f"/api/chunks/{before[index]['uid']}").json()
                self.assertEqual(reply["after_uid"], before[index - 1]["uid"] if index else None)
                body = {"chunk": reply["deleted"], "after_uid": reply["after_uid"]}
                self.assertEqual(self.request("POST", "/api/chunks/restore", body).json(), {"status": "ok", "total": 3})
                self.assertEqual(self.pm.load_chunks(), before)

    def test_the_last_line_is_not_deleted(self):
        self.pm.delete_chunk(uid_at(self.pm, 1))
        before = self.read("chunks.json")
        reply = self.request("DELETE", f"/api/chunks/{uid_at(self.pm, 0)}")
        self.assertEqual((reply.status_code, self.read("chunks.json")), (400, before), reply.text)

    def test_rows_that_change_before_a_line_render_starts(self):
        one, two = (line["uid"] for line in self.pm.load_chunks())
        with mock.patch.object(self.pm.engine, "generate_voice", wraps=self.pm.engine.generate_voice) as render:
            asyncio.run(self.app.generate_chunk_endpoint(two, self.render_request(), self.tasks))
            self.pm.insert_chunk(one)
            with contextlib.redirect_stdout(io.StringIO()):
                asyncio.run(self.tasks())
            self.assertEqual([call.args[0].text for call in render.call_args_list], ["Two."])
            self.assertEqual([line["status"] for line in self.pm.load_chunks()], ["pending", "pending", "done"])

            tasks, clips = self.app.BackgroundTasks(), os.listdir(self.pm.voicelines_dir)
            asyncio.run(self.app.generate_chunk_endpoint(two, self.render_request(), tasks))
            self.pm.delete_chunk(two)
            before = self.read("chunks.json")
            with contextlib.redirect_stdout(io.StringIO()) as log:
                asyncio.run(tasks())
            self.assertEqual(render.call_count, 1)
        self.assertRegex(log.getvalue(), f"{two} is not rendered: {project.LINE_DELETED}")
        self.assertEqual((self.read("chunks.json"), os.listdir(self.pm.voicelines_dir)), (before, clips))
        self.assertIsNone(self.app._project_busy())

    def test_an_edit_keeps_what_a_render_stores_meanwhile(self):
        one, two = (line["uid"] for line in self.pm.load_chunks())
        render = threading.Thread(target=change_lines, args=(self.pm, {one: {"status": "done"}}))

        def status(chunk):
            render.start()
            render.join(.2)
            return "pending"
        with mock.patch.object(self.pm, "_status_after_edit", status):
            self.pm.update_chunk(two, {"text": "Edited."})
        render.join()
        self.assertEqual([(line["text"], line["status"]) for line in self.pm.load_chunks()],
                         [("One.", "done"), ("Edited.", "pending")])

    def voice_changes(self):
        app = self.app
        return {"voices": lambda: asyncio.run(self.voices_request({"A": app.VoiceConfigItem(type="clone")})),
                "ref check": lambda: asyncio.run(app.resolve_voice_ref_check(
                    "A", app.RefCheckChoice(use="script", ref_audio="a.wav")))}

    def test_lines_do_not_change_while_a_run_will_replace_them(self):
        before = self.pm.load_chunks()
        for task, description in (("script", "script generation"), ("review", "script review")):
            self.pm.jobs.adopt("render" if task == "audio" else task)
            for name, call in self.line_changes().items():
                with self.subTest(task=task, call=name):
                    self.assertEqual(self.refused(409, call), f"{description} is running and will replace the lines: "
                                                              "wait until it has finished.")
            self.assertEqual(len(asyncio.run(self.app.get_voices(self.app.Response()))), 2)
            self.end_jobs()
        self.assertEqual((self.pm.load_chunks(), self.tasks.tasks), (before, []))

    def test_voices_can_be_changed_during_a_script_run(self):
        utils.atomic_json_write({"A": {"type": "clone"}}, self.app.VOICE_CONFIG_PATH)
        self.pm.jobs.adopt("script")
        self.assertEqual(self.voice_changes()["voices"]()["status"], "saved")

    def test_nothing_changes_while_an_open_is_interrupted(self):
        utils.atomic_json_write({"A": {"type": "clone"}}, self.app.VOICE_CONFIG_PATH)
        before = self.pm.load_chunks()
        utils.atomic_json_write({"revision": "r", "backup": "b", "started_at": "x"},
                                os.path.join(self.root, project_store.OPEN_JOURNAL))
        for name, call in {**self.line_changes(), **self.voice_changes()}.items():
            with self.subTest(name):
                self.assertEqual(self.refused(409, call), "Opening project r was interrupted: open it again, "
                                                          "or open the backup b.")
        self.assertEqual((self.pm.load_chunks(), self.tasks.tasks), (before, []))

    def personas(self, **fields):
        return asyncio.run(self.app.generate_personas(self.tasks, self.app.GeneratePersonasRequest(**fields)))

    def test_personas_of_speakers_without_a_voice(self):
        for fields in ({}, {"advanced": True}, {"advanced": True, "compile_only": True}):
            for new_only in (False, True):
                with self.subTest(fields, new_only=new_only):
                    self.tasks.tasks.clear()
                    self.end_jobs()
                    self.assertEqual(self.personas(**fields, new_only=new_only)["new_only"], new_only)
                    [task] = self.tasks.tasks
                    self.assertEqual("--new-only" in command_of(task), new_only)

    def test_personas_that_design_voices_back_up_the_old_ones(self):
        clip = os.path.join(self.root, "designed_voices", "A.wav")
        os.makedirs(os.path.dirname(clip))
        sf.write(clip, np.full(2400, 1000, dtype=np.int16), 24000)
        utils.atomic_json_write({"A": {"type": "clone", "ref_audio": "designed_voices/A.wav"}},
                                self.app.VOICE_CONFIG_PATH)
        saved = {}
        for fields in ({}, {"advanced": True}, {"speakers": ["A"]}):
            with self.subTest(fields=fields):
                backup = self.personas(**fields)["backup"]
                saved[backup] = True
                self.assertEqual(project_store.list_revisions(self.root)[0]["reason"], "before generating personas")
                files = os.path.join(self.root, "projects", backup, "files")
                self.assertTrue(os.path.isfile(os.path.join(files, "designed_voices", "A.wav")))
                self.assertTrue(os.path.isfile(os.path.join(files, "voice_config.json")))
                self.end_jobs()
        self.assertEqual(sorted(saved), sorted(self.revisions()))
        for partial in ("discovery_only", "compile_only"):
            self.assertIsNone(self.personas(advanced=True, **{partial: True})["backup"])
            self.end_jobs()
        self.assertEqual((len(self.revisions()), len(self.tasks.tasks)), (3, 5))

    def test_refused_personas_change_nothing(self):
        for task in ("persona", "audio", "review"):
            self.pm.jobs.adopt("render" if task == "audio" else task)
            self.assertIn("wait until it has finished", self.refused(409, self.personas))
            self.end_jobs()
        self.assertIn("nobody", self.refused(400, lambda: self.personas(speakers=["nobody"])))
        self.refused(400, lambda: self.personas(discovery_only=True))
        with mock.patch.object(project_store, "save_auto_revision", side_effect=OSError(errno.ENOSPC, "No space")), \
                self.assertRaisesRegex(project_store.RevisionError, "could not be backed up"):
            self.personas()
        self.assertIsNotNone(self.pm.engine)
        self.assertEqual((self.revisions(), self.tasks.tasks, self.app._project_busy()), ([], [], None))

    def narration(self):
        return asyncio.run(self.app.get_project_status())["narration"]

    def convert(self):
        return asyncio.run(self.app.set_narration(self.app.NarrationRequest(mode="multi")))

    def multi_voice_work(self):
        return {"review": lambda: asyncio.run(self.app.review_script(self.tasks)),
                "contextual review": lambda: asyncio.run(self.app.review_script_contextual(
                    self.app.ContextualReviewRequest(), self.tasks)),
                "personas": self.personas, "discovery": lambda: self.personas(advanced=True, discovery_only=True),
                "conversion": self.convert}

    def test_one_narrator_refuses_the_work_of_a_multi_voice_book(self):
        self.assertEqual(self.narration(), {"mode": "multi", "narrator": "NARRATOR"})
        utils.save_narration(self.root, "single", "narrator")
        before = {name: self.read(name) for name in ("state.json", "chunks.json", "annotated_script.json")}
        work = self.multi_voice_work()
        del work["conversion"]
        for name, start in work.items():
            with self.subTest(name):
                self.assertEqual(self.refused(409, start),
                                 "This book has one narrator: convert it to a multi-voice book first.")
        self.assertEqual((self.revisions(), self.tasks.tasks, self.app._project_busy()), ([], [], None))
        self.assertIsNotNone(self.pm.engine)
        self.assertEqual({name: self.read(name) for name in before}, before)

    def test_conversion_changes_only_the_mode(self):
        utils.atomic_json_write({**self.app._read_state(), "other": 1}, os.path.join(self.root, "state.json"))
        utils.save_narration(self.root, "single", "Ольга")
        before = project_files_of(self.root)
        state = json.loads(before.pop("state.json"))
        with mock.patch.object(project_store, "save_auto_revision", side_effect=OSError(errno.ENOSPC, "No space")), \
                self.assertRaisesRegex(project_store.RevisionError, "could not be backed up"):
            self.convert()
        self.pm.jobs.adopt("render")
        self.assertIn("wait until it has finished", self.refused(409, self.convert))
        self.end_jobs()
        self.assertEqual((self.narration()["mode"], self.revisions()), ("single", []))

        result = self.convert()
        self.assertEqual(result, {"narration": {"mode": "multi", "narrator": "Ольга", "unreviewed": True},
                                  "backup": self.revisions()[0], "voice_revision": self.revision()})
        after = project_files_of(self.root)
        self.assertEqual(json.loads(after.pop("state.json")), {**state, "narration": result["narration"]})
        self.assertEqual(after, before)
        self.assertEqual(self.convert(), {**result, "backup": None})    # nothing left to convert
        for name, start in self.multi_voice_work().items():
            with self.subTest(name):
                start()
                self.end_jobs()

        self.open(result["backup"])
        self.assertEqual(self.narration(), {"mode": "single", "narrator": "Ольга"})

    def test_the_narrators_voice_becomes_the_voice_of_the_narration(self):
        ryan, clone = {"type": "custom", "voice": "Ryan"}, {
            "type": "clone", "ref_audio": "clone_voices/a.wav", "ref_text": "Один.", "character_style": "warm"}
        for name, voices, narration in (
                ("a copy", {"A": clone}, clone),
                ("the voice behind an alias", {"A": {"alias_of": "C", **ryan}, "C": clone}, clone),
                ("a voice without a route", {"A": {"type": "lora", "adapter_id": "x"}}, {"type": "lora", "adapter_id": "x"}),
                ("no voice chosen for the narration", {"A": clone, "NARRATOR": {"type": "clone", "ref_audio": ""}}, clone),
                ("the narration has a voice", {"A": clone, "NARRATOR": ryan}, ryan),
                ("the narration has the voice of an alias", {"A": clone, "NARRATOR": {"alias_of": "B"}, "B": ryan},
                 {"alias_of": "B"}),
                ("the narrator has no voice", {"A": {"type": "custom", "voice": ""}}, None),
                ("aliases in a circle", {"A": {"alias_of": "C"}, "C": {"alias_of": "A"}}, None),
                ("no voices", {}, None)):
            with self.subTest(name):
                utils.atomic_json_write(voices, self.pm.voice_config_path)
                utils.save_narration(self.root, "single", "A")
                self.convert()
                self.assertEqual(json.loads(self.read("voice_config.json")),
                                 {**voices, "NARRATOR": narration} if narration else voices)

    def test_a_narrator_relabelled_in_the_editor_gives_the_voice(self):
        utils.save_narration(self.root, "single", "A")
        self.pm.relabel_speaker("A", "C")
        utils.atomic_json_write({"A": {"type": "custom", "voice": "Serena"}, "C": {"type": "custom", "voice": "Ryan"}},
                                self.pm.voice_config_path)
        self.assertEqual(self.convert()["narration"],
                         {"mode": "multi", "narrator": "A", "relabelled": "C", "unreviewed": True})
        self.assertEqual(json.loads(self.read("voice_config.json"))["NARRATOR"], {"type": "custom", "voice": "Ryan"})

    def test_a_conversion_keeps_the_clips(self):
        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1]), 2)
        utils.save_narration(self.root, "single", "A")
        before = self.pm.refresh_stale()
        self.assertEqual([c["status"] for c in before], ["done", "done"])
        self.convert()
        self.assertEqual(self.pm.refresh_stale(), before)

    def test_a_stop_in_a_conversion_leaves_a_book_with_one_narrator(self):
        utils.save_narration(self.root, "single", "A")
        with mock.patch.object(self.app, "save_narration", side_effect=OSError(errno.ENOSPC, "No space")), \
                self.assertRaises(OSError):
            self.convert()
        self.assertEqual((self.narration()["mode"], len(self.revisions())), ("single", 1))
        self.assertEqual(self.convert()["narration"]["mode"], "multi")
        self.assertEqual(json.loads(self.read("voice_config.json")), _custom_voices("A", "B", "NARRATOR"))

    def test_the_narration_mode_belongs_to_the_project(self):
        self.save("cast")
        same = self.upload(b"One narrator.")["source_id"]
        self.save("other_cast")
        utils.save_narration(self.root, "single", "Ольга")
        self.save("solo")
        single, multi = {"mode": "single", "narrator": "Ольга"}, {"mode": "multi", "narrator": "NARRATOR"}
        for name, narration in (("cast", multi), ("solo", single), ("other_cast", multi), ("solo", single)):
            with self.subTest(name):
                self.open(name)
                self.assertEqual(self.narration(), narration)
        self.refused(400, self.upload, b"not a zip", "broken.epub")
        for gone in (False, True):
            with self.subTest("the same book", gone=gone):
                if gone:
                    os.remove(self.app._current_source()[0])
                self.assertEqual(self.upload(b"One narrator.", "again.txt")["source_id"], same)
                self.assertEqual(self.narration(), single)
        self.upload(b"Another book.")
        self.assertEqual(self.narration(), multi)

    def voices(self):
        return json.loads(self.read("voice_config.json"))

    ALIASED = {"B": {"type": "clone", "ref_audio": "b.wav", "ref_text": "Two."}, "NARRATOR": {"alias_of": "B"},
               "A": {"type": "custom", "voice": "Ryan", "alias_of": "B", "alias_source": "guide"},
               "C": {"alias_of": "B", "alias_source": "spelling"}, "D": {"alias_of": "B", "seed": -1},
               "E": {"type": "custom", "character_style": "", "seed": -1, "alias_of": "B", "alias_source": "guide"},
               "F": {"type": "design", "description": "Old.", "alias_source": "guide"},
               "G": {"type": "custom", "character_style": "Calm.", "alias_of": "B"}}

    def test_another_book_has_no_voices_of_the_book_before(self):
        utils.atomic_json_write(self.ALIASED, self.pm.voice_config_path)
        for gone in (False, True):
            with self.subTest("the same book", gone=gone):
                self.assertIsNone(self.upload(b"One. Two.", "again.txt")["voice_revision"])
                self.assertEqual(self.voices(), self.ALIASED)
                os.remove(self.app._current_source()[0])
        for failure in (project_store.RevisionError("no room"), OSError(28, "no room")):
            with mock.patch.object(project_store, "save_auto_revision", side_effect=failure), \
                    self.assertRaisesRegex(project_store.RevisionError, "nothing was changed"):
                self.upload()
            self.assertEqual(self.voices(), self.ALIASED)
        reply = self.upload()
        self.assertEqual((self.voices(), reply["voice_revision"]), ({}, self.revision()))
        self.assertEqual(self.errors().keys(), {"A", "B"})
        self.open(reply["backup"])
        self.assertEqual(self.voices(), self.ALIASED)

    def test_an_upload_without_voices_makes_no_voice_file(self):
        os.remove(self.pm.voice_config_path)
        self.upload()
        self.assertFalse(os.path.exists(self.pm.voice_config_path))

    def test_a_stop_in_an_upload_never_leaves_the_new_book_with_the_old_voices(self):
        real = self.app.atomic_json_write
        for name in ("voice_config.json", "state.json"):
            with self.subTest(name):
                utils.atomic_json_write(self.ALIASED, self.pm.voice_config_path)
                before = self.app._current_source()

                def write(data, path, *args, **kwargs):
                    if os.path.basename(path) == name:
                        raise PermissionError(13, "in use")
                    return real(data, path, *args, **kwargs)
                content = f"A book for {name}.".encode()
                with mock.patch.object(self.app, "atomic_json_write", write), self.assertRaises(PermissionError):
                    self.upload(content)
                self.assertEqual(self.app._current_source(), before)
                self.assertEqual(self.upload(content)["source_id"], self.app._current_source()[1])
                self.assertEqual(self.voices(), {})

    def test_damaged_voices_refuse_another_book_and_stay(self):
        self.damage("voice_config.json")
        before = project_files_of(self.root)
        with self.assertRaisesRegex(utils.ProjectFileError, "^voice_config.json is unreadable"):
            self.upload()
        self.assertEqual((project_files_of(self.root), self.revisions()), (before, []))
        self.assertEqual(os.listdir(os.path.join(self.root, "uploads", ".incoming")), [])
        self.assertIsNone(self.upload(b"One. Two.", "again.txt")["backup"])     # the same book needs no voices
        self.assertEqual(self.read("voice_config.json"), before["voice_config.json"])

    def test_a_refused_upload_changes_nothing(self):
        before = project_files_of(self.root)
        incomplete = _epub({"OEBPS/ch1.xhtml": _page("One.")}, [("a", "ch1.xhtml", XHTML), ("b", "ch2.xhtml", XHTML)],
                           ["a", "b"])
        names = [("x" * 300 + ".txt", "it is too long"), ("x" * 300 + ".epub", "it is too long"), ("a\0b.txt", "null")]
        if os.name == "nt":
            names += [("a?.txt", "Invalid argument"), ("a.t?t", "Invalid argument"), ("a?.epub", "Invalid argument"),
                      ("NUL", "would not keep it"), ("book:1.txt", "would not keep it"), ("book.txt.", "would not keep it")]
        for content, name, reason in ((incomplete, "book.epub", "Failed to process EPUB: the EPUB is incomplete. "
                                                                "Missing or unreadable: OEBPS/ch2.xhtml"),
                                      *((b"New.", *named) for named in names)):
            with self.subTest(name):
                self.assertIn(reason, self.refused(400, self.upload, content, name))
                self.assertEqual((project_files_of(self.root), self.revisions()), (before, []))
                self.assertEqual(os.listdir(os.path.join(self.root, "projects")), [])

    def test_every_accepted_name_can_be_backed_up(self):
        for length in range(251, 0, -1):
            name = "x" * length + ".txt"
            try:
                self.upload(b"Another book.", name)
            except self.app.HTTPException as e:
                self.assertEqual((e.status_code, e.detail),
                                 (400, f'The file name "{name}" cannot be used: it is too long. Rename the file.'))
                continue
            break
        backup = self.upload(b"The next book.")["backup"]
        self.assertEqual(self.open(backup)["name"], backup)
        self.assertEqual(os.path.basename(self.app._current_source()[0]), name)

    def test_a_damaged_state_starts_no_work_for_many_voices(self):
        for content in ("{broken", '{"narration": "single"}', '{"narration": {"mode": "solo"}}'):
            repair = self.damage("state.json", content)
            for name, start in self.multi_voice_work().items():
                with self.subTest(name, content=content), \
                        self.assertRaisesRegex(utils.ProjectFileError, "^state.json is unreadable .*fix the file\\.$"):
                    start()
            self.assertEqual(self.read("state.json"), content.encode())
            repair()
        self.assertEqual((self.revisions(), self.tasks.tasks), ([], []))
        self.damage("state.json")
        self.upload()       # the other way out
        self.assertEqual(self.narration()["mode"], "multi")

    def test_work_started_during_an_upload_refuses_it(self):
        upload = self.app.UploadFile(io.BytesIO(b"Another book."), filename="new.txt")

        async def read():
            self.pm.jobs.adopt("render")
            return b"Another book."

        with mock.patch.object(upload, "read", read):
            self.refused(409, lambda: asyncio.run(self.app.upload_file(upload)))
        self.assertEqual(self.app._current_source()[1], self.source_id)
        self.assertEqual((self.revisions(), os.listdir(os.path.join(self.root, "uploads", ".incoming"))), ([], []))

    def test_refused_requests_save_no_backup(self):
        self.refused(409, self.generate, "0" * 16)
        self.refused(404, self.open, "unknown")
        self.refused(400, self.upload, b"not a zip", "broken.epub")
        os.remove(self.app.SCRIPT_PATH)
        self.refused(400, lambda: asyncio.run(self.app.review_script(self.tasks)))
        self.refused(400, lambda: asyncio.run(self.app.review_script_contextual(
            self.app.ContextualReviewRequest(), self.tasks)))
        self.assertEqual((self.revisions(), self.tasks.tasks), ([], []))

    def test_failed_backup_stops_the_work(self):
        self.save()
        before = self.pm.load_chunks()
        for error in (OSError(errno.ENOSPC, "No space left on device"), project_store.RevisionError("clip missing")):
            with mock.patch.object(project_store, "save_auto_revision", side_effect=error):
                for call in (self.generate, self.upload, self.open,
                             lambda: asyncio.run(self.app.review_script(self.tasks))):
                    with self.assertRaises(project_store.RevisionError) as caught:
                        call()
                    self.assertIn("could not be backed up, so nothing was changed", str(caught.exception))
                    self.assertIn(str(error), str(caught.exception))
        self.assertEqual((self.tasks.tasks, self.app._project_busy(), self.pm.load_chunks()), ([], None, before))
        self.assertEqual(self.app._current_source()[1], self.source_id)
        self.assertEqual(os.listdir(os.path.join(self.root, "uploads", ".incoming")), [])

    def test_backup_of_an_edited_book_is_taken_before_its_file_is_replaced(self):
        first = self.upload(b"The book.", "book.txt")
        with open(first["path"], "w", encoding="utf-8") as f:
            f.write("The book, corrected.")
        backup = self.upload(b"The book.", "book.txt")["backup"]
        saved = os.path.join(self.root, "projects", backup, "files", os.path.relpath(first["path"], self.root))
        with open(saved, encoding="utf-8") as f:
            self.assertEqual(f.read(), "The book, corrected.")

    def test_saved_projects_hold_the_check_results(self):
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump({"tts": {"mode": "local", "check_clips": True}}, f)
        for save in (lambda: self.save()["name"], lambda: self.generate()["backup"]):
            with mock.patch.object(clip_check, "needs_check", lambda text: True):
                line = self.pm.load_chunks()[0]
                fields, _ = self.pm._clip_fields("One.", "voicelines/x.wav", self.pm.render_signature(
                    line, self.pm._load_voice_config(), self.pm._load_config()), _request("One."), _settings())
            uid = line["uid"]
            change_lines(self.pm, {uid: fields})
            job = {"uid": uid, **{k: fields[k] for k in ("audio_path", "render_sig", "clip_version")}}
            self.pm._apply_check_result(job, True, "one", None)
            self.assertEqual([c["status"] for c in self.saved_chunks(save())], ["done", "pending"])
            self.assertIsNone(self.pm._save_timer)

    def test_unsaved_check_results_do_not_stop_the_recovery_from_unreadable_chunks(self):
        self.save()
        self.pm._apply_check_result({"uid": "u", "clip_version": "v"}, True, "one", None)
        with open(self.pm.chunks_path, "w", encoding="utf-8") as f:
            f.write("{broken")
        with contextlib.redirect_stdout(io.StringIO()):
            result = self.open()
        self.assertEqual((result["status"], result["name"]), ("opened", "a"))
        self.assertEqual(len(self.pm.load_chunks()), 2)

    def test_open_answers_with_what_it_could_not_restore(self):
        self.save()
        result = self.open()
        self.assertEqual(result, {"status": "opened", "name": "a", "backup": result["backup"],
                                  "skipped_outputs": [], "left_files": [], "config_damaged": False, "changed_clips": 0,
                                  "voice_revision": self.revision()})
        with mock.patch.object(project_store, "open_revision", return_value={
                "skipped_outputs": ["audiobook.m4b"], "left_files": ["voicelines/x.wav"], "config_damaged": True, "changed_clips": 0}):
            result = self.open()
        self.assertEqual((result["skipped_outputs"], result["left_files"], result["config_damaged"]),
                         (["audiobook.m4b"], ["voicelines/x.wav"], True))

    def test_a_clip_that_was_edited_in_place_makes_its_line_pending(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1]), 2)
        self.pm.clip_checker.wait()
        self.save()
        with open(os.path.join(self.root, self.pm.load_chunks()[1]["audio_path"]), "r+b") as f:
            f.truncate(60)
        reply = self.request("POST", "/api/projects/a/open")
        self.assertEqual((reply.status_code, reply.json()["changed_clips"]), (200, 1), reply.text)
        self.assertEqual([c["status"] for c in self.request("GET", "/api/chunks").json()], ["done", "pending"])

    def test_backup_before_open_protects_the_opened_revision(self):
        self.save()
        with mock.patch.object(project_store, "save_auto_revision", return_value="auto-x") as backup, \
                mock.patch.object(project_store, "open_revision", wraps=project_store.open_revision) as opened:
            self.open()
        self.assertEqual((backup.call_args.args[2], backup.call_args.kwargs), ("before opening a", {"protect": "a"}))
        self.assertEqual(opened.call_args.kwargs, {"backup": "auto-x"})

    def test_open_stopped_by_a_file_in_use_can_be_repeated(self):
        self.save()
        with mock.patch.object(project_store.utils, "atomic_copy", side_effect=PermissionError(13, "in use", "x.json")):
            self.assertIn("x.json", self.refused(500, self.open))
        self.assertIsNone(self.pm.engine)
        self.assertIn("Opening project a was interrupted: open it again, or open the backup auto-",
                      self.refused(409, self.generate))
        self.assertEqual(self.open()["status"], "opened")
        self.assertIsNone(project_store.interrupted_open(self.root))

    def test_unknown_state_of_the_last_open_blocks_work(self):
        self.save()
        journal = os.path.join(self.root, project_store.OPEN_JOURNAL)
        with open(journal, "w", encoding="utf-8") as f:
            f.write("{broken")
        self.assertEqual(self.refused(409, self.generate), "Opening a project was interrupted: open a saved project.")
        self.refused(409, lambda: asyncio.run(self.app.delete_project("a")))
        with mock.patch.object(project_store, "interrupted_open", side_effect=PermissionError(13, "in use")):
            self.assertIn(project_store.OPEN_JOURNAL, self.refused(409, self.generate))
            self.assertIn(project_store.OPEN_JOURNAL,
                          self.refused(409, lambda: asyncio.run(self.app.delete_project("a"))))
            status = asyncio.run(self.app.get_project_status())
        self.assertEqual(status["interrupted_open"], {"revision": None, "backup": None, "started_at": None})
        self.assertEqual(status["lines"], 2)
        self.assertIn(project_store.OPEN_JOURNAL, status["error"])
        self.assertEqual(self.revisions(), ["a"])

    def test_script_export_without_editor_lines(self):
        os.remove(self.pm.chunks_path)
        utils.atomic_json_write([{"speaker": "A", "text": "Да.", "instruct": "calm", "src": 0},
                                 structure_entry(HEADING, "Глава 1")], self.app.SCRIPT_PATH)
        utils.atomic_json_write({"input_file_path": "uploads/x/Книга.txt"}, os.path.join(self.root, "state.json"))
        response = asyncio.run(self.app.export_script())
        self.assertEqual(json.loads(response.body), [
            {"speaker": "A", "text": "Да.", "instruct": "calm"}, structure_entry(HEADING, "Глава 1")])
        self.assertEqual(response.headers["content-disposition"],
                         "attachment; filename*=utf-8''%D0%9A%D0%BD%D0%B8%D0%B3%D0%B0_script.json")
        self.assertFalse(os.path.exists(self.pm.chunks_path))
        os.remove(self.app.SCRIPT_PATH)
        self.refused(404, lambda: asyncio.run(self.app.export_script()))

    def test_no_endpoint_runs_beside_an_open(self):
        """Open runs in the event loop without a pause; an endpoint declared with `def` runs in a thread."""
        for route in self.app.app.routes:
            endpoint = getattr(route, "endpoint", None)
            if endpoint is not None and route.path.startswith("/api/"):
                self.assertTrue(asyncio.iscoroutinefunction(endpoint), route.path)

    def test_speaker_checks_read_the_project_in_the_event_loop(self):
        readers = []

        def seen(function):
            def wrapper(*args):
                readers.append(threading.get_ident())
                return function(*args)
            return wrapper

        with mock.patch.object(speaker_checks, "load_inputs", seen(speaker_checks.load_inputs)), \
                mock.patch.object(self.pm, "load_chunks", seen(self.pm.load_chunks)):
            result = asyncio.run(self.app.get_speaker_checks())
        self.assertEqual(result["available"], True)
        self.assertEqual(readers, [threading.get_ident()] * 2)

    def test_startup_brings_back_a_project_moved_aside(self):
        self.save()
        projects = os.path.join(self.root, "projects")
        os.rename(os.path.join(projects, "a"), os.path.join(projects, ".old-01234567-a"))
        run = subprocess.run([sys.executable, "-c", "import app; app._put_right_at_startup()"], cwd=paths.APP_DIR, env=paths.child_env(),
                             capture_output=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr.decode("utf-8", "replace"))
        self.assertRegex(run.stdout.decode("utf-8"), r"Startup: .*\ba\b")
        self.assertEqual(self.revisions(), ["a"])


class _TakeEngine(_Engine):
    """Every take is a WAV of its own. `takes` {level of the WAV: the render signature of what it was made from};
    `during` {text: called while a line with this text renders, once}."""

    def __init__(self):
        super().__init__()
        self.takes, self.during, self.texts = {}, {}, []
        self.lock = threading.Lock()

    def generate_voice(self, request, speaker, voice_config, output_path):
        text = request.text
        with self.lock:
            level = 100 + len(self.takes)
            lines = project._LineRoutes(json.loads(json.dumps(voice_config)), self.config)
            line = {"text": text, "instruct": "", "speaker": speaker}
            self.takes[level] = lines.signature({**line, "instruct": request.direction.removeprefix(
                lines.voice(line)[1].default_direction)})
            self.texts.append(text)
            happens = self.during.pop(text, None)
        if happens:
            happens()
        sf.write(output_path, np.full(2400, level, dtype=np.int16), 24000)
        return True


class RenderByUidTests(ProjectAppCase):
    """The lines may change while they are rendered: a result belongs to the line that it was made from."""
    TEXTS = ("One.", "Two.", "Three.")
    PATHS = ("line", "parallel", "batch", "line by line")

    def setUp(self):
        super().setUp()
        self.engine = self.pm.engine = _TakeEngine()
        self.voices = {"A": {"type": "custom", "voice": "Ryan"}, "A2": {"alias_of": "A"},
                       "B": {"type": "custom", "voice": "Serena"}}
        self.new_lines()

    def new_lines(self, texts=TEXTS):
        """These lines, u0 u1 ..., all of speaker A and none rendered, and the book with their words."""
        for clip in self.clips():
            os.remove(os.path.join(self.root, clip))
        utils.atomic_json_write(self.voices, self.app.VOICE_CONFIG_PATH)
        self.pm.save_chunks([{"id": n, "uid": f"u{n}", "speaker": "A", "text": text, "instruct": "", "status": "pending",
                              "audio_path": None} for n, text in enumerate(texts)])
        with open(os.path.join(self.root, "uploads", "x", "book.txt"), "w", encoding="utf-8") as f:
            f.write(" ".join(texts))
        self.engine.texts.clear()

    def render(self, path, uids=("u0", "u1", "u2")):
        """Render these lines one after the other: "completed", "failed" and "invalidated" of the result."""
        with contextlib.redirect_stdout(io.StringIO()):
            if path == "line":
                results = {"completed": [], "failed": [], "invalidated": {}}
                for uid in uids:
                    outcome, detail = self.pm.generate_chunk_audio(uid)
                    if outcome == project.RENDERED:
                        results["completed"].append(uid)
                    elif outcome == project.FAILED:
                        results["failed"].append((uid, detail))
                    else:
                        results["invalidated"][uid] = detail
                return results
            if path == "parallel":
                return self.pm.generate_chunks_parallel(list(uids), 1)
            self.engine.line_by_line = path == "line by line"
            return self.pm.generate_chunks_batch(list(uids), 1)

    def rows(self):
        return {c["uid"]: c for c in self.pm.refresh_stale()}

    def clips(self):
        """The clip files in voicelines/."""
        return sorted(f"voicelines/{name}" for name in os.listdir(self.pm.voicelines_dir))

    def level(self, clip):
        return int(sf.read(os.path.join(self.root, clip), dtype="int16")[0][0])

    def assert_clips_belong_to_their_rows(self, leftovers=()):
        """The clip that each row names is the one that its render_sig describes, and no other file is there."""
        named = []
        for row in json.loads(self.read("chunks.json")):
            if row.get("audio_path"):
                named.append(row["audio_path"])
                self.assertEqual(self.engine.takes[self.level(row["audio_path"])], row["render_sig"], row)
        self.assertEqual(self.clips(), sorted([*named, *leftovers]))
        self.assertEqual([n for n in os.listdir(self.root) if n.startswith(("temp_batch_", "temp_chunk_"))], [])

    def test_a_new_clip_that_is_in_use_for_a_moment(self):
        """A virus scanner looks at the file that the engine has just written."""
        for path in self.PATHS:
            with self.subTest(path), _files_in_use_once(".wav"):
                self.new_lines()
                results = self.render(path)
                self.assertEqual((sorted(results["completed"]), results["failed"]), (["u0", "u1", "u2"], []))
                self.assert_clips_belong_to_their_rows()

    def test_insert_during_queue_commits_by_uid(self):
        for path in self.PATHS:
            with self.subTest(path):
                self.new_lines()

                def insert():
                    self.pm.insert_chunk("u0")
                    self.pm.restore_chunk(None, {"uid": "first", "speaker": "A", "text": "New.", "status": "pending"})
                self.engine.during["One."] = insert
                results = self.render(path)
                self.assertEqual(self.engine.texts, list(self.TEXTS))
                self.assertEqual((results["completed"], results["failed"]), (["u0", "u1", "u2"], []))
                self.assertEqual([(c["text"], c["status"]) for c in self.pm.load_chunks()], [
                    ("New.", "pending"), ("One.", "done"), ("", "pending"), ("Two.", "done"), ("Three.", "done")])
                self.assert_clips_belong_to_their_rows()

    def test_text_change_during_render_discards_the_result(self):
        for path in self.PATHS:
            with self.subTest(path):
                self.new_lines()
                self.render("line", ["u1"])
                old = self.rows()["u1"]
                self.engine.texts.clear()
                self.engine.during["Two."] = lambda: self.pm.update_chunk("u1", {"text": "Two!"})
                results = self.render(path)
                self.assertEqual(self.engine.texts, list(self.TEXTS))
                self.assertEqual((sorted(results["completed"]), results["failed"], results["invalidated"]),
                                 (["u0", "u2"], [], {"u1": project.LINE_EDITED}))
                row = self.rows()["u1"]
                self.assertEqual({k: row.get(k) for k in ("text", "status", "audio_path", "render_sig", "clip_version")},
                                 {**{k: old[k] for k in ("audio_path", "render_sig", "clip_version")},
                                  "text": "Two!", "status": "pending"})
                self.assert_clips_belong_to_their_rows()
                self.pm.update_chunk("u1", {"text": "Two."})    # undone: the clip that it still has is current
                self.assertEqual(self.rows()["u1"]["status"], "done")

    def test_an_edit_that_is_undone_before_the_end_keeps_the_result(self):
        for path in self.PATHS:
            with self.subTest(path):
                self.new_lines()

                def edit():
                    self.pm.update_chunk("u1", {"text": "Two!"})
                    self.pm.update_chunk("u1", {"text": "Two."})
                self.engine.during["Two."] = edit
                self.assertEqual(self.render(path)["invalidated"], {})
                self.assertEqual({c["status"] for c in self.pm.load_chunks()}, {"done"})
                self.assert_clips_belong_to_their_rows()

    def test_delete_and_relabel_during_queue(self):
        """While the first line renders, the second is deleted and the last relabelled."""
        for label, status, reason in (("A2", "done", None), ("B", "pending", project.LINE_EDITED)):
            for path in self.PATHS:
                with self.subTest(path, label=label):
                    self.new_lines([*self.TEXTS, "Four."])

                    def change():
                        self.pm.delete_chunk("u1")
                        self.pm.update_chunk("u3", {"speaker": label})
                    self.engine.during["One."] = change
                    results = self.render(path, ["u0", "u1", "u2", "u3"])
                    if path == "line":      # it takes the line as it is when its turn comes
                        self.assertEqual(results["invalidated"], {"u1": project.LINE_DELETED})
                        continue
                    left = {"u1": project.LINE_DELETED, **({"u3": reason} if reason else {})}
                    self.assertEqual((results["invalidated"], results["failed"]), (left, []))
                    self.assertEqual(self.engine.texts, ["One.", "Three.", *([] if reason else ["Four."])])
                    self.assertEqual([(c["uid"], c["status"]) for c in self.pm.load_chunks()],
                                     [("u0", "done"), ("u2", "done"), ("u3", status)])
                    self.assert_clips_belong_to_their_rows()

    def test_a_line_that_is_deleted_while_it_renders(self):
        for path in self.PATHS:
            for back in (False, True):
                with self.subTest(path, back=back):
                    self.new_lines()
                    self.render("line", ["u1"])
                    old = self.rows()["u1"]["audio_path"]
                    deleted = []

                    def delete():
                        deleted.extend(self.pm.delete_chunk("u1"))
                        if back:
                            self.pm.restore_chunk("u0", deleted[0])
                    self.engine.during["Two."] = delete
                    results = self.render(path)
                    self.assertEqual(results["invalidated"], {} if back else {"u1": project.LINE_DELETED})
                    if back:
                        self.assertEqual(self.rows()["u1"]["status"], "done")
                        self.assert_clips_belong_to_their_rows()
                    else:
                        self.assert_clips_belong_to_their_rows([old])       # for Undo
                        self.pm.restore_chunk("u0", deleted[0])
                        self.assert_clips_belong_to_their_rows()

    def test_a_voice_change_leaves_out_the_rest_of_its_lines(self):
        for path in ("parallel", "batch", "line by line"):
            for name in ("voice", "settings", "voice removed"):
                with self.subTest(path, change=name):
                    self.new_lines([*self.TEXTS, "Four."])
                    self.pm.update_chunk("u3", {"speaker": "B"})
                    utils.atomic_json_write({"language": "English", "tts": {"check_clips": False}}, self.config)
                    if name == "settings":
                        change = lambda: utils.atomic_json_write(
                            {"language": "Russian", "tts": {"check_clips": False}}, self.config)
                    else:
                        voices = {**self.voices, "A": {"type": "custom", "voice": "Aiden"} if name == "voice" else {}}
                        change = lambda: utils.atomic_json_write(voices, self.app.VOICE_CONFIG_PATH)
                    self.engine.during["Two."] = change
                    results = self.render(path, ["u0", "u1", "u2", "u3"])
                    left = ["u1", "u2"] + (["u3"] if name == "settings" else [])
                    self.assertEqual((results["invalidated"], results["failed"]),
                                     (dict.fromkeys(left, project.VOICE_CHANGED), []))
                    self.assertEqual(self.engine.texts, ["One.", "Two."] + ([] if name == "settings" else ["Four."]))
                    chunks = self.pm.refresh_stale()
                    self.assertEqual([c["status"] for c in chunks],
                                     ["pending"] * 3 + ["pending" if name == "settings" else "done"])
                    self.assertFalse([c for c in chunks if c.get("error")])
                    self.assert_clips_belong_to_their_rows()

    def test_a_failure_of_a_line_that_was_edited_marks_nothing(self):
        for path in self.PATHS:
            with self.subTest(path):
                self.new_lines()

                def edit_and_fail():
                    self.pm.update_chunk("u1", {"text": "Two!"})
                    raise RuntimeError("no sound")
                self.engine.during["Two."] = edit_and_fail
                generate = _Engine.generate_batch

                def generate_batch(chunks, *args, **kwargs):
                    try:
                        return generate(self.engine, chunks, *args, **kwargs)
                    except RuntimeError as e:
                        return {"completed": [], "failed": [(c["uid"], str(e)) for c in chunks]}
                with mock.patch.object(self.engine, "generate_batch", generate_batch):
                    results = self.render(path)
                self.assertEqual((results["failed"], results["invalidated"]), ([], {"u1": project.LINE_EDITED}))
                row = self.rows()["u1"]
                self.assertEqual((row["status"], row.get("error"), row["audio_path"]), ("pending", None, None))

    def test_an_older_result_never_replaces_a_newer_clip(self):
        """The line is rendered again, on its own, while it renders: the take that began last stays."""
        for path in self.PATHS:
            for edited in (False, True):
                with self.subTest(path, edited=edited):
                    self.new_lines()
                    newer = []

                    def again():
                        if edited:
                            self.pm.update_chunk("u1", {"text": "Two!"})
                        self.pm.generate_chunk_audio("u1")
                        newer.append(self.pm.load_chunks()[1])
                        self.assertEqual(newer[0]["status"], "done")
                    self.engine.during["Two."] = again
                    results = self.render(path)
                    self.assertEqual(results["invalidated"],
                                     {"u1": project.LINE_EDITED if edited else project.NEWER_CLIP})
                    self.assertEqual(self.pm.load_chunks()[1], newer[0])
                    self.assert_clips_belong_to_their_rows()

    def test_the_take_that_began_last_wins_also_when_it_ends_last(self):
        """A batch takes a line while a render of its own still works on it."""
        started, finish = threading.Event(), threading.Event()
        self.engine.during["Two."] = lambda: (started.set(), finish.wait(10))
        single = []
        with contextlib.redirect_stdout(io.StringIO()):
            thread = threading.Thread(target=lambda: single.append(self.pm.generate_chunk_audio("u1")))
            thread.start()
            self.assertTrue(started.wait(10))
            self.render("batch")
            batch_clip = self.pm.load_chunks()[1]
            finish.set()
            thread.join(10)
        self.assertEqual(single, [(project.INVALIDATED, project.NEWER_CLIP)])
        self.assertEqual((batch_clip["status"], self.pm.load_chunks()[1]), ("done", batch_clip))
        self.assert_clips_belong_to_their_rows()

    def test_a_queued_line_that_got_a_clip_meanwhile_is_not_rendered_again(self):
        for path in ("parallel", "batch", "line by line"):
            with self.subTest(path):
                self.new_lines()
                self.engine.during["One."] = lambda: self.pm.generate_chunk_audio("u2")
                results = self.render(path)
                self.assertEqual(self.engine.texts, ["One.", "Three.", "Two."])
                self.assertEqual((results["completed"], results["invalidated"]), (["u0", "u1"], {"u2": project.NEWER_CLIP}))
                self.assertEqual({c["status"] for c in self.pm.load_chunks()}, {"done"})
                self.assert_clips_belong_to_their_rows()

    def test_a_clip_that_ends_while_the_lines_are_locked(self):
        """The file names the old clip, with its sound, until the new one can be recorded."""
        for path in self.PATHS:
            for edited in (False, True):
                with self.subTest(path, edited=edited):
                    self.new_lines()
                    self.render("line", ["u1"])
                    old = self.level(self.rows()["u1"]["audio_path"])
                    unlock = []
                    self.engine.during["Two."] = lambda: unlock.append(self.locked())
                    self.render(path, ["u1"])
                    in_file = json.loads(self.read("chunks.json"))[1]
                    self.assertEqual((in_file["status"], self.level(in_file["audio_path"])), ("generating", old))
                    self.assertEqual(self.engine.takes[old], in_file["render_sig"])
                    shown = self.pm.load_chunks()[1]
                    self.assertEqual((shown["status"], self.level(shown["audio_path"]) > old), ("done", True))
                    unlock[0]()
                    if edited:      # it is written with this edit
                        self.pm.update_chunk("u1", {"text": "Two!"})
                        self.assertEqual(self.rows()["u1"]["status"], "pending")
                        self.pm.update_chunk("u1", {"text": "Two."})
                    self.pm.save_check_results()
                    row = self.rows()["u1"]
                    self.assertEqual((row["status"], row["audio_path"]), ("done", shown["audio_path"]))
                    self.assert_clips_belong_to_their_rows()

    def right_after_the_failed_write(self, other):
        """The write that records the next end fails, and another thread, which waits for the lines, does other()
        as soon as it gets them. Call it while the line renders."""
        real, threads = project.atomic_json_write, []

        def write(data, path, *args, **kwargs):
            if path == self.pm.chunks_path and not threads:
                threads.append(threading.Thread(target=other))
                threads[0].start()
                raise PermissionError(13, "in use")
            return real(data, path, *args, **kwargs)

        def say(text="", *args, **kwargs):
            if threads and str(text).startswith("The ends of"):
                threads[0].join(20)
        for patcher in (mock.patch.object(project, "atomic_json_write", write),
                        mock.patch.object(project, "print", say, create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_an_edit_that_waits_for_a_failed_write_finds_the_end(self):
        """The line was edited while it rendered, and the undo comes when the end could not be written."""
        for path in self.PATHS:
            for rendered in (False, True):
                with self.subTest(path, rendered=rendered):
                    self.new_lines()
                    if rendered:
                        self.render("line", ["u1"])
                    old = self.rows()["u1"]["audio_path"]

                    def edit():
                        self.pm.update_chunk("u1", {"text": "Two!"})
                        self.right_after_the_failed_write(lambda: self.pm.update_chunk("u1", {"text": "Two."}))
                    self.engine.during["Two."] = edit
                    results = self.render(path, ["u1"])
                    for saved in (False, True):
                        row = self.rows()["u1"]
                        self.assertEqual((row["status"], row["audio_path"]), ("done" if rendered else "pending", old))
                        self.pm.save_check_results()
                    self.assert_clips_belong_to_their_rows()
                    self.assertEqual((results["completed"], results["invalidated"]), ([], {"u1": project.LINE_EDITED}))

    def test_a_check_that_ends_when_the_end_could_not_be_written(self):
        self.whisper(lambda text: (heard.wait(20), (True, text, ""))[1])
        heard = threading.Event()

        def other():
            heard.set()
            self.pm.clip_checker.wait()
            self.pm.set_speaker_ok("u2", True)      # a write
        self.engine.line_by_line = True
        self.engine.after_item = lambda uid: self.right_after_the_failed_write(other)
        with contextlib.redirect_stdout(io.StringIO()):
            self.pm.generate_chunks_batch(["u1"], 1)
            self.pm.clip_checker.wait()
        self.pm.save_check_results()
        row = json.loads(self.read("chunks.json"))[1]
        self.assertEqual((row["status"], (row["check"] or {}).get("ok")), ("done", True))
        self.assert_clips_belong_to_their_rows()

    def test_an_edited_line_counts_as_such_when_its_end_cannot_be_written(self):
        for path in self.PATHS:
            with self.subTest(path):
                self.new_lines()
                unlock = []

                def edit():
                    self.pm.update_chunk("u1", {"text": "Two!"})
                    unlock.append(self.locked())
                self.engine.during["Two."] = edit
                results = self.render(path, ["u1"])
                self.assertEqual((results["completed"], results["invalidated"]), ([], {"u1": project.LINE_EDITED}))
                unlock[0]()
                self.pm.save_check_results()
                self.assert_clips_belong_to_their_rows()

    def test_clips_of_lines_that_cannot_be_read_stay(self):
        """chunks.json is moved away while the end of a render waits, and put back: it names the clip of before."""
        self.render("batch")
        old, unlock = self.rows()["u1"]["audio_path"], []
        self.engine.during["Two."] = lambda: unlock.append(self.locked())
        self.render("batch", ["u1"])
        self.pm.load_chunks()       # a poll applies the end that waits
        unlock[0]()
        away = lambda: os.rename(self.pm.chunks_path, self.pm.chunks_path + ".away")
        away()
        self.pm.save_check_results()
        os.rename(self.pm.chunks_path + ".away", self.pm.chunks_path)
        self.assertIn(old, self.clips())
        # The same for a render that ends without the file, while the old clip waits to be deleted.
        self.engine.during["Two."] = lambda: (self.pm._dropped_clips.add(old), away())
        self.render("batch", ["u1"])
        os.rename(self.pm.chunks_path + ".away", self.pm.chunks_path)
        self.assertIn(old, self.clips())
        self.assertEqual(json.loads(self.read("chunks.json"))[1]["audio_path"], old)
        self.assertEqual(len(self.clips()), 3)      # the clip that no line will have is gone

    def test_the_cleanup_asks_only_for_files_that_no_line_names(self):
        self.render("batch")
        self.pm._dropped_clips.add("voicelines/voiceline_u1_a_old.wav")
        with open(os.path.join(self.pm.voicelines_dir, "voiceline_u1_a_old.wav"), "wb") as f:
            f.write(b"x")
        with mock.patch.object(project.os.path, "realpath", wraps=os.path.realpath) as realpath:
            self.assertEqual(self.pm.remove_render_leftovers(), 1)
        self.assertEqual([os.path.basename(call.args[0]) for call in realpath.call_args_list if "voicelines" in call.args[0]],
                         ["voicelines", "voiceline_u1_a_old.wav"])
        self.assertEqual(len(self.clips()), 3)

    def test_the_cleanup_waits_for_the_ends_that_are_not_in_the_file(self):
        """The settings are saved, or the app is killed and starts again, while the end of a render waits."""
        for locked in (False, True):
            with self.subTest(locked=locked), contextlib.redirect_stdout(io.StringIO()):
                self.new_lines()
                self.render("line", ["u1"])
                unlock = []
                self.engine.during["Two."] = lambda: unlock.append(self.locked())
                self.render("line", ["u1"])
                if not locked:
                    unlock[0]()
                self.app._resume_lines("Settings saved")
                in_file = json.loads(self.read("chunks.json"))[1]
                self.assertIn(in_file["audio_path"], self.clips())
                if locked:
                    unlock[0]()
                again = project.ProjectManager(self.root)       # what was in memory is lost
                with mock.patch.object(self.app, "project_manager", again):
                    self.app._resume_lines("Startup")
                self.assertEqual(again.load_chunks()[1]["audio_path"], in_file["audio_path"])
                self.assert_clips_belong_to_their_rows()

    def test_the_clip_of_an_end_whose_lines_are_gone_is_deleted(self):
        unlock = []
        self.engine.during["Two."] = lambda: unlock.append(self.locked())
        self.render("line", ["u1"])
        unlock[0]()
        self.assertEqual(len(self.clips()), 1)
        os.remove(self.pm.chunks_path)
        self.pm.save_check_results()
        self.assertEqual(self.clips(), [])

    def test_a_render_deletes_only_clips(self):
        """A line can come from a request or a file that names any path as its clip."""
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        os.makedirs(os.path.join(self.root, "voicelines", "mine"))
        paths_of_files = [os.path.join(outside, "thesis.docx"), "uploads/x/book.txt", "voicelines/../state.json",
                          "voicelines/mine/a.wav"]
        for path in paths_of_files:
            if not os.path.exists(os.path.join(self.root, path)):
                with open(os.path.join(self.root, path), "w") as f:
                    f.write("x")
        self.addCleanup(shutil.rmtree, os.path.join(self.root, "voicelines", "mine"), ignore_errors=True)
        for path in [*paths_of_files, "voicelines/mine", "voicelines", "voicelines/a\0b.wav", "voicelines/b.wav"]:
            with self.subTest(path):
                deleted, after, _ = self.pm.delete_chunk("u1")
                if path == "voicelines/b.wav":
                    _write_tone(os.path.join(self.root, path))
                reply = self.request("POST", "/api/chunks/restore",
                                     {"chunk": {**deleted, "audio_path": path}, "after_uid": after})
                self.assertEqual(reply.status_code, 200)
                self.assertEqual(self.render("line", ["u1"])["completed"], ["u1"])
                found = "\0" not in path and os.path.exists(os.path.join(self.root, path))
                self.assertEqual(found, path not in ("voicelines/b.wav", "voicelines/a\0b.wav"))

    def test_an_end_that_waits_is_judged_when_it_is_recorded(self):
        """Another process changes the voice while chunks.json is locked."""
        self.render("line", ["u1"])
        old, unlock = self.rows()["u1"], []
        self.engine.during["Two."] = lambda: unlock.append(self.locked())
        self.render("batch", ["u1"])
        utils.atomic_json_write({**self.voices, "A": {"type": "custom", "voice": "Aiden"}}, self.app.VOICE_CONFIG_PATH)
        unlock[0]()
        self.pm.save_check_results()
        row = json.loads(self.read("chunks.json"))[1]
        self.assertEqual((row["status"], row["audio_path"]), ("pending", old["audio_path"]))
        self.assert_clips_belong_to_their_rows()

    def test_a_player_that_holds_the_old_clip_blocks_nothing(self):
        self.render("line", ["u1"])
        old = self.rows()["u1"]["audio_path"]
        with open(os.path.join(self.root, old), "rb") as player:
            started = time.monotonic()
            self.render("line", ["u1"])
            self.assertLess(time.monotonic() - started, 3)
            self.assertEqual(len(player.read()), 4844)
            self.assertNotEqual(self.rows()["u1"]["audio_path"], old)
        self.pm.set_speaker_ok("u0", True)      # the next write
        self.assert_clips_belong_to_their_rows()

    def test_an_app_that_was_killed_between_a_clip_and_its_record(self):
        self.render("line", ["u0", "u1"])
        rows = self.read("chunks.json")
        self.pm.delete_chunk("u2")
        _write_tone(os.path.join(self.pm.voicelines_dir, "voiceline_u1_A_0123456789ab.wav"))
        kept = [_write_tone(os.path.join(self.pm.voicelines_dir, name)) for name in (
            "voiceline_u2_A_0123456789ab.wav", "voiceline_u0_A_reference.wav", "mine.wav")]    # deleted line, voice, user
        utils.atomic_json_write({**self.voices, "C": {
            "type": "clone", "ref_audio": "voicelines/voiceline_u0_A_reference.wav", "ref_text": "x"}}, self.app.VOICE_CONFIG_PATH)
        for name in ("temp_batch_u1.wav", "temp_chunk_0123.wav"):
            _write_tone(os.path.join(self.root, name))
        for reads in (False, True):     # nobody can tell what the voices name while they cannot be read
            with contextlib.redirect_stdout(io.StringIO()), contextlib.nullcontext() if reads else mock.patch.object(
                    voice_assets, "references", side_effect=utils.ProjectFileError(self.app.VOICE_CONFIG_PATH, "x")):
                self.app._resume_lines("Startup")
            self.assertEqual("voicelines/voiceline_u1_A_0123456789ab.wav" in self.clips(), not reads)
        self.assertEqual(json.loads(self.read("chunks.json")), json.loads(rows)[:2])
        self.assert_clips_belong_to_their_rows([f"voicelines/{os.path.basename(path)}" for path in kept])

    def test_the_clips_of_an_interrupted_open_stay(self):
        self.render("line", ["u0"])
        left = _write_tone(os.path.join(self.pm.voicelines_dir, "voiceline_u0_A_0123456789ab.wav"))
        utils.atomic_json_write({"revision": "r", "backup": None, "started_at": "x"},
                                os.path.join(self.root, project_store.OPEN_JOURNAL))
        with contextlib.redirect_stdout(io.StringIO()):
            self.app._resume_lines("Startup")
        self.assertTrue(os.path.exists(left))

    def test_a_saved_project_keeps_its_clips_when_the_lines_are_rendered_again(self):
        self.render("line")
        self.save()
        files = os.path.join(self.root, "projects", "a", "files")
        before = project_files_of(files)
        self.assertEqual(len([name for name in before if "voiceline_" in str(name)]), 3)
        self.render("batch")
        self.assert_clips_belong_to_their_rows()
        self.assertEqual(project_files_of(files), before)
        rows = self.saved_chunks("a")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.open()["status"], "opened")
        self.assertEqual(self.pm.load_chunks(), rows)
        self.assert_clips_belong_to_their_rows()

    def whisper(self, check):
        """Clips are checked by check(text)."""
        utils.atomic_json_write({"tts": {"check_clips": True, "parallel_workers": 1}}, self.config)
        self.new_lines([f"This is line number {n}." for n in range(3)])
        self.pm.clip_checker = clip_check.ClipChecker(
            self.pm._apply_check_result, check_fn=lambda path, text, language, whole: check(text))

    def test_a_check_result_of_an_outdated_clip_is_not_stored(self):
        for name, change in {
                "voice": lambda: utils.atomic_json_write({**self.voices, "A": {"type": "custom", "voice": "Aiden"}},
                                                         self.app.VOICE_CONFIG_PATH),
                "text": lambda: self.pm.update_chunk("u0", {"text": "Something else than this."})}.items():
            for ok in (True, False):
                with self.subTest(name, ok=ok), contextlib.redirect_stdout(io.StringIO()):
                    self.whisper(lambda text: (change(), (ok, "Something.", ""))[1])
                    self.pm.generate_chunk_audio("u0")
                    self.pm.clip_checker.wait()
                    row = self.pm.load_chunks()[0]
                    self.assertEqual((row["status"], row["check"]), ("pending", None))

    def test_a_line_that_gets_a_newer_clip_beside_its_batch_is_checked(self):
        """The batch has rendered the line and goes on; the check of the newer clip ends before the batch does."""
        self.whisper(lambda text: (True, text, ""))

        def again(uid):
            if uid == "u0":
                self.pm.generate_chunk_audio("u0")
                self.pm.clip_checker.wait()
        self.engine.line_by_line, self.engine.after_item = True, again
        with contextlib.redirect_stdout(io.StringIO()):
            results = self.pm.generate_chunks_batch(["u0", "u1"], 2)
            self.pm.clip_checker.wait()
        self.assertEqual((results["completed"], results["invalidated"]), (["u1"], {"u0": project.NEWER_CLIP}))
        self.assertEqual([(c["status"], c["check"]["ok"]) for c in self.pm.load_chunks()[:2]], [("done", True)] * 2)
        self.pm.save_check_results()
        self.assert_clips_belong_to_their_rows()

    def test_a_retry_leaves_a_line_that_was_changed(self):
        """Every take of the second line fails its check, and the line is changed before the first retry, while a
        retry renders it, or while the retry in halves does."""
        text = "This is line number 1."
        edit = lambda: self.pm.update_chunk("u1", {"instruct": "Louder."})
        for name, during, reason, checked, texts in (
                ("before", None, project.VOICE_CHANGED, 1, [text]),
                ("retry", text, project.LINE_EDITED, 1, [text] * 2),
                ("halves", "number 1.", project.LINE_EDITED, 2, [text, text, "This is line", "number 1."])):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                heard, logs = [], []

                def check(spoken):
                    if spoken != text:
                        if name == "before" and spoken.endswith("2."):
                            self.pm.save_check_results()        # that of the second line
                            utils.atomic_json_write({**self.voices, "B": {"type": "custom", "voice": "Aiden"}},
                                                    self.app.VOICE_CONFIG_PATH)
                        return True, spoken, ""
                    heard.append(spoken)
                    if during:
                        self.engine.during[during] = edit
                    return False, f"heard {len(heard)}", "ends early"
                self.whisper(check)
                self.pm.update_chunk("u1", {"speaker": "B"})
                utils.atomic_json_write({"tts": {"check_clips": True, "check_retry_passes": 2}}, self.config)
                results = self.pm.render_with_checks(
                    ["u0", "u1", "u2"], lambda uids: self.pm.generate_chunks_batch(uids, 3), 3, log=logs.append)
                self.assertEqual((sorted(results["completed"]), results["invalidated"], results["check_failed"]),
                                 (["u0", "u2"], {"u1": reason}, []), logs)
                self.assertEqual((len(heard), [t for t in self.engine.texts if not t.endswith(("0.", "2."))]), (checked, texts))
                row = self.pm.load_chunks()[1]
                self.assertEqual((row["status"], row.get("error"), row["instruct"]),
                                 ("pending", None, "Louder.") if during else ("error", None, ""))
                self.pm.save_check_results()
                self.assert_clips_belong_to_their_rows()

    def test_a_line_that_is_emptied_after_the_request_counts_as_edited(self):
        text = "This is line number 1."
        for name in ("batch", "fast", "line", "retry"):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                empty = lambda: self.pm.update_chunk("u1", {"text": " "})
                if name == "retry":
                    self.whisper(lambda spoken: (spoken != text, spoken, "ends early"))
                    real, passes = self.pm.generate_chunks_batch, []

                    def render(*args, **kwargs):
                        passes.append(1)
                        if len(passes) == 2:
                            empty()
                        return real(*args, **kwargs)
                    with mock.patch.object(self.pm, "generate_chunks_batch", render):
                        results = self.pm.render_with_checks(["u0", "u1"], lambda uids: render(uids, 2), 2, log=print)
                    self.assertEqual((results["completed"], results["invalidated"]), (["u0"], {"u1": project.LINE_EDITED}))
                    self.assertEqual(self.engine.texts.count(text), 1)
                    continue
                self.new_lines()
                tasks = self.app.BackgroundTasks()
                asyncio.run(self.app.generate_chunk_endpoint("u1", self.render_request(), tasks) if name == "line" else
                            {"batch": self.app.generate_batch_endpoint, "fast": self.app.generate_batch_fast_endpoint}[name](
                                self.batch([0, 1, 2]), tasks))
                empty()
                asyncio.run(tasks())
                job = self.pm.jobs.latest("line" if name == "line" else "audio")
                self.assertEqual((job.state, job.outputs), ("succeeded", {"invalidated": 1}), job.logs)
                self.assertIn(project.LINE_EDITED, " ".join(job.logs))
                self.assertEqual(self.engine.texts, [] if name == "line" else ["One.", "Three."])
                self.assertEqual(self.rows()["u1"]["status"], "pending")

    def test_lines_without_text_are_named_in_the_reply(self):
        for url in ("/api/generate_batch", "/api/generate_batch_fast"):
            with self.subTest(url), contextlib.redirect_stdout(io.StringIO()):
                self.new_lines()
                empty = self.pm.insert_chunk("u0")[1]["uid"]
                reply = self.request("POST", url, self.body(["u0", empty, "u2"])).json()
                self.assertEqual((reply["total_chunks"], reply["skipped_empty"], reply["skipped_fallback"]), (2, [empty], []))
                job = self.pm.jobs.latest("audio")
                self.assertEqual((job.state, job.outputs), ("succeeded", {"invalidated": 0}))
                self.assertIn("1 line(s) are not rendered, because they have no text (#2)", " ".join(job.logs))
                self.assertEqual(self.engine.texts, ["One.", "Three."])

    def test_a_cancel_before_the_first_line_of_a_retry_cancels_the_render(self):
        self.whisper(lambda text: (False, "x", "ends early"))
        cancelled, passes, real = threading.Event(), [], self.pm.generate_chunks_batch

        def render(*args, **kwargs):
            passes.append(1)
            if len(passes) == 2:
                cancelled.set()
            return real(*args, **kwargs)
        with mock.patch.object(self.pm, "generate_chunks_batch", render), contextlib.redirect_stdout(io.StringIO()):
            results = self.pm.render_with_checks(
                ["u0", "u1"], lambda uids: render(uids, 2, cancel_check=cancelled.is_set), 2,
                cancel_check=cancelled.is_set, log=print)
        self.assertEqual((len(passes), results["stopped"]), (2, True))

    def test_the_log_of_many_different_failures_reads_the_lines_once(self):
        counts = []
        for texts in (["A."], [f"{n}." for n in range(20)]):
            self.new_lines(texts)
            uids = [f"u{n}" for n in range(len(texts))]
            results = {**self.pm._new_results(), "failed": [(uid, f"no sound for {uid}") for uid in uids]}
            job = jobs.Job("render")
            with mock.patch.object(self.pm, "load_chunks", side_effect=self.pm.load_chunks) as read, \
                    mock.patch.object(self.pm, "render_with_checks",
                                      return_value={**results, "check_failed": [], "stopped": False}), \
                    self.assertRaises(jobs.JobFailed):
                self.app._render_batch(job, "", uids, [], [], 1, None)
            counts.append(read.call_count)
            self.assertIn(f"  1 line(s) failed (#{len(texts)}): no sound for {uids[-1]}", job.logs)
        self.assertEqual(counts, [1, 1])

    def test_a_job_whose_lines_were_all_changed_succeeds_and_says_so(self):
        for name, start in {"batch": self.app.generate_batch_endpoint, "fast": self.app.generate_batch_fast_endpoint}.items():
            with self.subTest(name):
                self.new_lines()
                utils.atomic_json_write({"tts": {"check_clips": False, "parallel_workers": 1}}, self.config)

                def change():
                    self.pm.delete_chunk("u1")
                    for uid in ("u0", "u2"):
                        self.pm.update_chunk(uid, {"text": "Edited."})
                self.engine.during["One."] = change
                tasks = self.app.BackgroundTasks()
                job = self.pm.jobs.get(asyncio.run(start(self.batch([0, 1, 2]), tasks))["job_id"])
                with contextlib.redirect_stdout(io.StringIO()):
                    asyncio.run(tasks())
                self.assertEqual((job.state, job.error, job.outputs), ("succeeded", None, {"invalidated": 3}), job.logs)
                said = [line for line in job.logs if "no clip from this render" in line]
                self.assertEqual(said, [
                    f"2 line(s) got no clip from this render, because meanwhile {project.LINE_EDITED} (#1, #2)",
                    f"1 line(s) got no clip from this render, because meanwhile {project.LINE_DELETED}"])

    def test_the_job_of_one_line_says_that_its_clip_was_not_kept(self):
        for name, change, outputs in (("same", lambda: None, 0), ("edited", lambda: self.pm.update_chunk("u0", {"text": "x"}), 1)):
            with self.subTest(name):
                self.new_lines()
                self.engine.during["One."] = change
                tasks = self.app.BackgroundTasks()
                asyncio.run(self.app.generate_chunk_endpoint("u0", self.render_request(), tasks))
                with contextlib.redirect_stdout(io.StringIO()):
                    asyncio.run(tasks())
                job = self.pm.jobs.latest("line")
                self.assertEqual((job.state, job.outputs), ("succeeded", {"invalidated": outputs}))
                self.assertEqual([project.LINE_EDITED in line for line in job.logs], [True] * outputs)

    def refusals(self, body_of):
        """{endpoint: its reply to body_of(whether it takes the versions)} for the endpoints that take uids."""
        return {url: self.request("POST", url, body_of(url != "/api/check_clips")) for url in (
            "/api/generate_batch", "/api/generate_batch_fast", "/api/check_clips")}

    def body(self, uids, **changed):
        return {"uids": uids, "voice_revision": self.revision(), "chunks_version": self.lines_version(), **changed}

    def test_stale_chunks_version_409(self):
        known = self.lines_version()
        for url in ("/api/generate_batch", "/api/generate_batch_fast"):
            before = self.read("chunks.json")
            for version in ("0123", ""):
                with self.subTest(url, version=version):
                    reply = self.request("POST", url, self.body(["u0"], chunks_version=version))
                    self.assertEqual((reply.status_code, reply.json().get("lines_changed")), (409, True), reply.text)
            without = {k: v for k, v in self.body(["u0"]).items() if k != "chunks_version"}
            self.assertEqual(self.request("POST", url, without).status_code, 422)
            self.assertEqual((self.read("chunks.json"), self.pm.jobs.latest("audio")), (before, None))
        self.pm.update_chunk("u2", {"pause_after": 5})      # the page did not ask since: its list is still known
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.request("POST", "/api/generate_batch", self.body(["u0"], chunks_version=known)).status_code, 200)
            for n in range(project.CHUNK_LISTS_KEPT):
                self.pm.update_chunk("u2", {"pause_after": 6 + n})
                self.lines_version()
        reply = self.request("POST", "/api/generate_batch", self.body(["u0"], chunks_version=known))
        self.assertEqual((reply.status_code, reply.json().get("lines_changed")), (409, True))

    def test_requests_name_their_lines_by_uid(self):
        before = self.read("chunks.json")
        for name, uids, extra, status, named in (
                ("positions", None, {"indices": [0]}, 422, None), ("both", ["u0"], {"indices": [0]}, 422, None),
                ("twice", ["u0", "u1", "u0"], {}, 422, None), ("unknown", ["u0", "gone"], {}, 409, "line_gone")):
            def body(render):
                sent = {**(self.body(uids) if render else {"uids": uids}), **extra}
                return sent if uids else {k: v for k, v in sent.items() if k != "uids"}
            for url, reply in self.refusals(body).items():
                with self.subTest(name, url=url):
                    self.assertEqual(reply.status_code, status, reply.text)
                    if named:
                        self.assertIs(reply.json()[named], True)
                    self.assertEqual((self.read("chunks.json"), self.pm.jobs.latest("audio")), (before, None))

    def test_lines_are_rendered_in_the_order_of_the_request(self):
        for url in ("/api/generate_batch", "/api/generate_batch_fast"):
            with self.subTest(url):
                self.new_lines()
                utils.atomic_json_write({"tts": {"check_clips": False, "parallel_workers": 1}}, self.config)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(self.request("POST", url, self.body(["u2", "u0"])).status_code, 200)
                self.assertEqual(self.engine.texts, ["Three.", "One."])
                self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["done", "pending", "done"])

    def test_any_interleaving_leaves_each_line_with_its_own_clip(self):
        """Batches, single renders, edits, relabels, voice changes and a locked chunks.json in random order."""
        chance = random.Random(7)
        texts = [f"Line {n}." for n in range(6)]
        for round_ in range(4):
            self.new_lines(texts)
            uids = [f"u{n}" for n in range(6)]
            stop, errors = threading.Event(), []
            real = project.atomic_json_write

            def sometimes_locked(data, path, *args, **kwargs):
                if path == self.pm.chunks_path and threading.current_thread() is not threading.main_thread() \
                        and chance.random() < .15:
                    raise PermissionError(13, "in use")
                return real(data, path, *args, **kwargs)

            def work(call):
                while not stop.is_set():
                    try:
                        call()
                    except PermissionError:
                        pass
                    except Exception as e:
                        errors.append(e)
                        return
            with contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.object(project, "atomic_json_write", sometimes_locked):
                threads = [threading.Thread(target=work, args=(call,)) for call in (
                    lambda: self.pm.generate_chunks_batch(uids, 2), lambda: self.pm.generate_chunk_audio(chance.choice(uids)),
                    lambda: self.pm.generate_chunk_audio(chance.choice(uids)))]
                for thread in threads:
                    thread.start()
                for _ in range(40):
                    n = chance.randrange(6)
                    action = chance.randrange(4)
                    if action == 0:
                        self.pm.update_chunk(f"u{n}", {"text": chance.choice([texts[n], "Other."])})
                    elif action == 1:
                        self.pm.update_chunk(f"u{n}", {"speaker": chance.choice(["A", "A2", "B"])})
                    elif action == 2:
                        utils.atomic_json_write({**self.voices, "A": {"type": "custom", "voice": chance.choice(["Ryan", "Aiden"])}},
                                                self.app.VOICE_CONFIG_PATH)
                    else:
                        chunk, after, _ = self.pm.delete_chunk(f"u{n}")
                        self.pm.restore_chunk(after, chunk)
                    time.sleep(.003)
                stop.set()
                for thread in threads:
                    thread.join(30)
            with self.subTest(round=round_):
                self.assertEqual(errors, [])
                self.pm.save_check_results()
                self.pm.set_speaker_ok("u0", True)
                self.assertNotIn("generating", {c["status"] for c in self.pm.load_chunks()})
                self.assert_clips_belong_to_their_rows()


class VoiceAssetTests(ProjectAppCase):
    """The files of the voices: who uses them, when they are deleted, and the two voice libraries."""

    def path(self, rel):
        return os.path.join(self.root, *rel.split("/"))

    def content(self, rel):
        with open(self.path(rel), "rb") as f:
            return f.read()

    def clip(self, rel, level=1000):
        _write_tone(self.path(rel), level)
        return rel

    def take(self, level):
        """The WAV of a new take, as voice design leaves it."""
        return _write_tone(self.path(f"designed_voices/previews/take{level}.wav"), level)

    def library(self, folder="designed_voices"):
        return voice_assets.read_library(self.root, folder)

    def set_library(self, *entries, folder="designed_voices"):
        os.makedirs(self.path(folder), exist_ok=True)
        utils.atomic_json_write(list(entries), self.path(f"{folder}/manifest.json"))

    def set_voices(self, voices):
        utils.atomic_json_write(voices, self.app.VOICE_CONFIG_PATH)
        return voices

    def voices(self):
        return utils.read_json_object(self.app.VOICE_CONFIG_PATH)

    @staticmethod
    def clone(clip, text="Hello."):
        return {"type": "clone", "ref_audio": clip, "ref_text": text}

    def damaged(self, *files):
        """Damage each of these files in every way, one at a time, for the body of a loop; it must stay as it is."""
        for rel in files:
            path = self.path(rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            before = self.content(rel) if os.path.exists(path) else None
            for content in (b'[{"id": "a", ', b'{"a": 1}' if rel.endswith("manifest.json") else b"[1]", b'[{"id": "a"}]'):
                with open(path, "wb") as f:
                    f.write(content)
                yield rel
                self.assertEqual(self.content(rel), content)
            os.remove(path)
            if before is not None:
                with open(path, "wb") as f:
                    f.write(before)

    def test_every_user_of_a_file_is_known(self):
        outside = os.path.join(tempfile.gettempdir(), "elsewhere.wav")
        self.set_voices({
            "JACK": {**self.clone("designed_voices\\Jack.wav"), "persona_ref": "persona_refs\\Jack.json", "ref_check": {
                "ref_audio": "designed_voices/Jack.wav", "takes": [{"audio": "designed_voices/takes/t1.wav"},
                                                                    {"audio": "designed_voices/takes/t2.wav"}]}},
            "JILL": self.clone(self.path("designed_voices/Jack.wav")),
            "CUSTOM": {"type": "custom", "voice": "Ryan", "ref_audio": "clone_voices/./up.wav"},
            "JOHN": {"alias_of": "JACKIE"}, "JACKIE": {"alias_of": "JACK"},
            "X": {"alias_of": "Y"}, "Y": {**self.clone(outside), "alias_of": "X"}, "NOBODY": None, "EMPTY": {"ref_audio": ""}})
        self.set_library({"id": "d1", "name": "Jack", "filename": "Jack.wav"})
        self.set_library({"id": "u1", "name": "up", "filename": "up.wav"}, folder="clone_voices")
        users = {path: sorted(names) for path, names in voice_assets.references(self.root).items()}
        expected = {
            "designed_voices/Jack.wav": ["alias:JACKIE", "alias:JOHN", "designer:d1", "ref_check:JACK", "voice:JACK",
                                         "voice:JILL"],
            "designed_voices/takes/t1.wav": ["ref_check:JACK"], "designed_voices/takes/t2.wav": ["ref_check:JACK"],
            "persona_refs/Jack.json": ["voice:JACK"], "clone_voices/up.wav": ["clone:u1", "voice:CUSTOM"],
            outside: ["voice:Y"]}
        self.assertEqual(users, {voice_assets.clip_key(self.root, path): names for path, names in expected.items()})

    def test_only_unused_files_of_the_voices_are_deleted(self):
        used = self.clip("designed_voices/Used.wav")
        self.set_voices({"A": self.clone(used.replace("/", "\\"))})
        self.set_library()
        kept = [used, self.path(used), "designed_voices/takes/../Used.wav", "designed_voices/manifest.json",
                "voice_config.json", "designed_voices/../state.json", "designed_voices", "../x.wav",
                self.clip("voicelines/line.wav"), "clone_voices/gone.wav"]
        if os.name == "nt":
            kept.append("Designed_Voices\\USED.WAV")
        try:
            os.link(self.path(used), self.path("designed_voices/link.wav"))
            kept.append("designed_voices/link.wav")     # another name of the same file
        except OSError:
            pass
        before = project_files_of(self.root)
        for rel in kept:
            with self.subTest(rel):
                self.assertFalse(voice_assets.delete_if_unused(self.root, rel))
        self.assertEqual(project_files_of(self.root), before)
        for rel in ("designed_voices/free.wav", "designed_voices/takes/free.wav", "clone_voices/free.wav",
                    "persona_refs/free.json"):
            self.assertTrue(voice_assets.delete_if_unused(self.root, self.clip(rel) if rel.endswith("wav") else
                                                          (os.makedirs(self.path("persona_refs")),
                                                           utils.atomic_json_write({}, self.path(rel)), rel)[2]))
            self.assertFalse(os.path.exists(self.path(rel)))

    def test_a_backup_has_the_files_that_are_not_deleted(self):
        """The same rule says which files a voice has, also one whose text check is damaged."""
        used = [self.clip(f"designed_voices/{name}.wav") for name in ("clip", "checked", "takes/t1")]
        unused = self.clip("designed_voices/unused.wav")
        self.set_voices({"A": {**self.clone(used[0]), "ref_check": {
                             "ref_audio": used[1], "takes": [None, "x", {"audio": 5}, {}, {"audio": used[2]}]}},
                         "B": {"type": "custom", "voice": "Ryan", "ref_check": "x"}, "C": {"ref_check": {"takes": 5}}})
        self.save("a")
        for clip in (*used, unused):
            with self.subTest(clip):
                saved = os.path.exists(self.path(f"projects/a/files/{clip}"))
                self.assertEqual((saved, voice_assets.delete_if_unused(self.root, clip)),
                                 (clip != unused, clip == unused))

    def test_nothing_is_deleted_while_the_users_are_unknown(self):
        self.set_library()
        self.set_library(folder="clone_voices")
        free = self.clip("designed_voices/free.wav")
        for _ in self.damaged("voice_config.json", "designed_voices/manifest.json", "clone_voices/manifest.json"):
            self.assertFalse(voice_assets.delete_if_unused(self.root, free))
            self.assertTrue(os.path.exists(self.path(free)))
        self.assertTrue(voice_assets.delete_if_unused(self.root, free))

    def test_shared_reference_survives_every_delete(self):
        voices = self.set_voices({"JACK": None, "JILL": None})
        self.assertTrue(_design_persona(self.root, voices, "JACK", self.take(1), save=lambda: self.set_voices(voices)))
        shared = voices["JACK"]["ref_audio"]
        voices["JILL"] = dict(voices["JACK"])
        self.set_voices(voices)
        entry, sound = self.library()[0], self.content(shared)
        for step, change in (
                ("a new voice", lambda: _design_persona(self.root, voices, "JACK", self.take(2))),
                ("a failed one", lambda: _design_persona(self.root, voices, "JACK", self.path("missing.wav"))),
                ("the entry deleted", lambda: self.request("DELETE", f"/api/voice_design/{entry['id']}"))):
            with self.subTest(step):
                change()
                self.assertEqual((self.voices()["JILL"]["ref_audio"], self.content(shared)), (shared, sound))
        self.assertNotIn(entry, self.library())
        self.assertNotEqual(self.content(self.voices()["JACK"]["ref_audio"]), sound)
        # Without a voice and an entry the clip goes with the next voice of its last user.
        self.assertTrue(_design_persona(self.root, voices, "JILL", self.take(3)))
        self.assertFalse(os.path.exists(self.path(shared)))

    def test_failed_regeneration_keeps_the_old_reference(self):
        voices = self.set_voices({"JACK": None})
        check = lambda level: {"takes": [{"path": self.take(level), "match": 0.5, "heard": "Hm.", "text": "Hello."}]}
        self.assertTrue(_design_persona(self.root, voices, "JACK", self.take(1), check=check(1)))
        shutil.rmtree(self.path("designed_voices/previews"))
        before = project_files_of(self.root)
        # The takes cannot be moved after the clip was copied.
        broken = {"takes": [{**check(2)["takes"][0], "path": self.path("missing.wav")}]}
        self.assertFalse(_design_persona(self.root, voices, "JACK", self.take(2), check=broken))
        shutil.rmtree(self.path("designed_voices/previews"))
        self.assertEqual(project_files_of(self.root), before)
        self.assertEqual(voices, self.voices())

        def full():
            raise OSError(errno.ENOSPC, "No space")
        with self.assertRaises(OSError):
            _design_persona(self.root, voices, "JACK", self.take(3), save=full)
        after = project_files_of(self.root)
        self.assertEqual({rel: after.get(rel) for rel in before}, before)

    def test_revision_keeps_its_copy(self):
        voices = self.set_voices({"A": None})
        self.assertTrue(_design_persona(self.root, voices, "A", self.take(1)))
        clip, voice_id = voices["A"]["ref_audio"], self.library()[0]["id"]
        sound = self.content(clip)
        self.save("a")
        self.set_voices(_custom_voices("A"))
        self.assertNotIn(voice_assets.clip_key(self.root, "projects/a/files/" + clip), voice_assets.references(self.root))
        self.assertEqual(self.request("DELETE", f"/api/voice_design/{voice_id}").status_code, 200)
        self.assertFalse(os.path.exists(self.path(clip)))
        self.open("a")
        self.assertEqual((self.voices()["A"]["ref_audio"], self.content(clip)), (clip, sound))

    def test_a_new_persona_replaces_only_the_entry_of_the_old_one(self):
        mine = self.clip("designed_voices/mine.wav", 7)
        self.set_library({"id": "mine", "name": "JACK", "filename": "mine.wav"})
        voices = self.set_voices({"JACK": self.clone(mine)})
        for level in (1, 2):
            self.assertTrue(_design_persona(self.root, voices, "JACK", self.take(level)))
            entries = self.library()
            self.assertEqual([(e["id"], e.get("persona")) for e in entries], [("mine", None), (entries[1]["id"], "JACK")])
            clip = entries[1]["filename"]
            self.assertEqual(voices["JACK"]["ref_audio"], f"designed_voices/{clip}")
            self.assertRegex(clip, r"^jack_[0-9a-f]{8}\.wav$")
            self.assertEqual(sorted(name for name in os.listdir(self.path("designed_voices")) if name.endswith(".wav")),
                             sorted(["mine.wav", clip]))

    def test_a_new_persona_deletes_no_recording_of_the_user(self):
        """Also one that was put into clone_voices/ by hand and that no library entry names."""
        for spelling in ("clone_voices/mine.wav", "clone_voices\\mine.wav", self.path("clone_voices/mine.wav")):
            with self.subTest(spelling):
                self.clip("clone_voices/mine.wav", 7)
                voices = self.set_voices({"JACK": self.clone(spelling)})
                self.assertTrue(_design_persona(self.root, voices, "JACK", self.take(1)))
                persona = voices["JACK"]["ref_audio"]
                self.assertTrue(_design_persona(self.root, voices, "JACK", self.take(2)))
                self.assertEqual([os.path.exists(self.path(rel)) for rel in ("clone_voices/mine.wav", persona)],
                                 [True, False])

    def test_a_clip_that_was_picked_for_another_voice_during_the_run_stays(self):
        clip = self.clip("designed_voices/old.wav", 7)
        self.set_library({"id": "old", "name": "JACK", "filename": "old.wav", "persona": "JACK", "source_id": self.source_id})
        self.set_voices({"JACK": self.clone(clip)})
        saver = generate_personas.VoiceConfigSaver(self.app.VOICE_CONFIG_PATH)
        voices = saver.load()
        self.set_voices({**self.voices(), "BOB": self.clone(clip)})
        self.assertTrue(_design_persona(self.root, voices, "JACK", self.take(1), save=lambda: saver.save(voices)))
        self.assertNotEqual(self.voices()["JACK"]["ref_audio"], clip)
        self.assertEqual((self.voices()["BOB"]["ref_audio"], os.path.exists(self.path(clip))), (clip, True))
        self.assertIn("old", [e["id"] for e in self.library()])

    def test_a_voice_is_saved_without_a_usable_library(self):
        """The library was damaged during the run: the persona counts, and the list stays for a repair."""
        voices = self.set_voices({"JACK": None})
        for _ in self.damaged("designed_voices/manifest.json"):
            self.assertTrue(_design_persona(self.root, voices, "JACK", self.take(1)))
            self.assertTrue(os.path.isfile(self.path(self.voices()["JACK"]["ref_audio"])))

    def test_a_library_delete_keeps_the_clip_of_a_voice(self):
        for folder, url in (("designed_voices", "/api/voice_design/v"), ("clone_voices", "/api/clone_voices/v")):
            clip = self.clip(f"{folder}/v.wav")
            for voices, stays in (({"A": self.clone(clip.replace("/", "\\"))}, True), ({"A": None}, False)):
                with self.subTest(folder, used=stays):
                    self.set_library({"id": "v", "name": "v", "filename": "v.wav"}, {"id": "w", "filename": "w.wav"},
                                     folder=folder)
                    self.set_voices(voices)
                    self.assertEqual(self.request("DELETE", url).status_code, 200)
                    self.assertEqual([e["id"] for e in self.library(folder)], ["w"])
                    self.assertEqual(os.path.exists(self.path(clip)), stays)
                    self.assertEqual(self.request("DELETE", url).status_code, 404)

    def library_changes(self):
        """{name: request that changes the clip or the entry of a library voice "v"}"""
        return {"fix": lambda: self.fix("designed_voices/v.wav"),
                "update": lambda: self.update_design("v", os.path.basename(self.path("designed_voices/previews/new.wav"))),
                "designed": lambda: self.request("DELETE", "/api/voice_design/v"),
                "uploaded": lambda: self.request("DELETE", "/api/clone_voices/v")}

    def fix(self, ref_audio, take=0):
        return self.request("POST", "/api/voices/A/ref_check", {"take": take, "use": "heard", "ref_audio": ref_audio})

    def test_a_fix_is_for_the_check_that_the_window_shows(self):
        self.voice_with_a_check()
        shown = "designed_voices/v.wav"
        new = {"audio": self.clip("designed_voices/takes/n1.wav", 6), "match": 0.4, "heard": "New.", "text": "New text."}
        voice = {**self.clone(self.clip("designed_voices/new.wav", 8)), "ref_check": {
            "ref_audio": "designed_voices/new.wav", "takes": [new, {**new, "audio": self.clip("designed_voices/takes/n2.wav", 7)}]}}
        old = self.voices()
        self.set_voices({"A": voice})       # a persona run that ended while the window was open
        before = project_files_of(self.root)
        for body in ({"take": 0, "use": "heard"}, {"take": 0, "use": "heard", "ref_audio": None}):
            self.assertEqual(self.request("POST", "/api/voices/A/ref_check", body).status_code, 422)
        reply = self.fix(shown, take=1)
        self.assertEqual((reply.status_code, reply.json().get("voices_changed")), (409, True), reply.text)
        self.assertIn("A has another voice now", reply.json()["detail"])
        self.assertEqual(project_files_of(self.root), before)
        # The voice of another speaker does not matter.
        self.set_voices({**old, "B": {"type": "custom", "voice": "Ryan"}})
        self.assertEqual(self.fix(shown).status_code, 200)

    def voice_with_a_check(self):
        self.clip("designed_voices/previews/new.wav", 9)
        for folder in ("designed_voices", "clone_voices"):
            self.clip(f"{folder}/v.wav")
            self.set_library({"id": "v", "name": "v", "description": "Calm.", "sample_text": "Hello.",
                              "filename": "v.wav"}, folder=folder)
        self.set_voices({"A": {**self.clone("designed_voices/v.wav"), "ref_check": {
            "ref_audio": "designed_voices/v.wav", "takes": [
                {"audio": self.clip("designed_voices/takes/t1.wav", 5), "match": 0.5, "heard": "Hm.", "text": "Hello."}]}}})

    def test_the_files_of_the_voices_stay_while_work_uses_them(self):
        self.voice_with_a_check()
        before = project_files_of(self.root)
        for task in ("audio", "persona"):
            self.pm.jobs.adopt("render" if task == "audio" else task)
            for name, change in self.library_changes().items():
                with self.subTest(name, task=task):
                    reply = change()
                    self.assertEqual(reply.status_code, 409, reply.text)
                    self.assertIn("wait until it has finished", reply.json()["detail"])
            self.end_jobs()
        self.assertEqual(project_files_of(self.root), before)
        for name, change in self.library_changes().items():
            self.assertEqual(change().status_code, 200, name)

    def test_a_damaged_library_is_an_error_and_stays(self):
        self.voice_with_a_check()
        changes = self.library_changes()
        for rel in self.damaged("designed_voices/manifest.json", "clone_voices/manifest.json", "voice_config.json"):
            names = {"designed_voices/manifest.json": ("designed", "fix", "update"), "clone_voices/manifest.json": ("uploaded",),
                     "voice_config.json": changes}[rel]
            before = project_files_of(self.root)
            for name in names:
                reply = changes[name]()
                self.assertEqual((reply.status_code, reply.json().get("file")), (409, os.path.basename(rel)), reply.text)
            self.assertEqual(project_files_of(self.root), before)

    def upload_clip(self, content, name="a.wav"):
        """The library entry of an uploaded clip."""
        reply = asyncio.run(self.app.clone_voices_upload(self.app.UploadFile(io.BytesIO(content), filename=name)))
        entry = next(e for e in self.library("clone_voices") if e["id"] == reply["voice_id"])
        self.assertEqual(entry["filename"], reply["filename"])
        return entry

    def save_design(self, preview_file, name="Aunt May", **fields):
        return self.request("POST", "/api/voice_design/save", {
            "name": name, "description": "Calm.", "sample_text": "Hello.", "preview_file": preview_file, **fields})

    def update_design(self, voice_id, preview_file=None, name="Aunt May", description="Bright.", text="Good day.", **fields):
        return self.request("PUT", f"/api/voice_design/{voice_id}", {
            "name": name, "description": description, "text": text, "preview_file": preview_file, **fields})

    def test_an_edit_without_new_audio_changes_only_the_entry(self):
        clip = self.clip("designed_voices/v.wav")
        entry = {"id": "v", "name": "May", "description": "Calm.", "sample_text": "Hello.", "language": "English",
                 "filename": "v.wav", "persona": "MAY"}
        other = {"id": "w", "name": "W", "filename": "w.wav"}
        self.set_library(entry, other)
        self.set_voices({"A": {**self.clone(clip), "description": "Calm."}})
        before = project_files_of(self.root)
        reply = self.update_design("v")
        self.assertEqual((reply.status_code, reply.json()),
                         (200, {"status": "updated", "voice_id": "v", "moved": [], "backup": None,
                                "voice_revision": self.revision()}))
        self.assertEqual(self.library(), [{**entry, "name": "Aunt May", "description": "Bright.",
                                           "sample_text": "Good day."}, other])
        after = project_files_of(self.root)
        self.assertEqual([rel for rel in before if after[rel] != before[rel]], ["designed_voices/manifest.json"])
        self.assertEqual((set(after), self.revisions()), (set(before), []))

    def test_new_audio_moves_the_voices_that_have_the_clip(self):
        old = self.clip("designed_voices/v.wav")
        take = self.clip("designed_voices/takes/t1.wav", 5)
        entry = {"id": "v", "name": "May", "description": "Calm.", "sample_text": "Hello.", "language": "Russian",
                 "filename": "v.wav", "persona": "MAY"}
        self.set_library(entry)
        voices = self.set_voices({
            "A": {**self.clone(old), "description": "Calm.", "character_style": "Warm.", "ref_language": "Russian", "ref_check": {
                "ref_audio": old, "takes": [{"audio": take, "match": 0.5, "heard": "Hm.", "text": "Hello."}]}},
            "NARRATOR": {**self.clone(old.replace("/", "\\")), "description": "Of the user."},
            "B": {**self.clone(self.clip("clone_voices/b.wav")), "description": "Calm."}, "C": {"alias_of": "A"}, "D": None})
        self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1]), 2)
        self.assertEqual([c["status"] for c in self.pm.refresh_stale()], ["done", "done"])
        preview = os.path.basename(self.take(9))
        sound = self.content(f"designed_voices/previews/{preview}")

        reply = self.update_design("v", preview, language="English")
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual((reply.json()["moved"], [reply.json()["backup"]]), (["A", "NARRATOR"], self.revisions()))
        updated, = self.library()
        clip = f"designed_voices/{updated['filename']}"
        self.assertEqual(updated, {**entry, "name": "Aunt May", "description": "Bright.", "sample_text": "Good day.",
                                   "language": "English", "filename": updated["filename"]})
        self.assertRegex(clip, r"^designed_voices/aunt_may_[0-9a-f]{8}\.wav$")
        moved = {"type": "clone", "ref_audio": clip, "ref_text": "Good day.", "ref_language": "English"}
        self.assertEqual(self.voices(), {**voices, "A": {**moved, "description": "Bright.", "character_style": "Warm."},
                                         "NARRATOR": {**moved, "description": "Of the user."}})
        self.assertEqual(self.content(clip), sound)
        self.assertEqual([os.path.exists(self.path(rel)) for rel in (old, take)], [False, False])
        self.assertEqual([c["status"] for c in self.pm.refresh_stale()], ["pending", "done"])

        self.open(reply.json()["backup"])
        self.assertEqual(self.voices(), voices)
        self.assertEqual([c["status"] for c in self.pm.refresh_stale()], ["done", "done"])

    def test_new_audio_for_a_clip_that_no_clone_voice_has(self):
        """A preset voice with a clip from before keeps it: its rendered lines are signed with that file."""
        for voices, stays in (({"A": {**_custom_voices("A")["A"], "ref_audio": "designed_voices/v.wav"}}, True), ({}, False)):
            with self.subTest(stays=stays):
                self.clip("designed_voices/v.wav")
                self.set_library({"id": "v", "name": "May", "description": "Calm.", "sample_text": "Hello.",
                                  "filename": "v.wav"})
                self.set_voices(voices)
                reply = self.update_design("v", os.path.basename(self.take(9)))
                self.assertEqual((reply.json()["moved"], reply.json()["backup"]), ([], None))
                self.assertEqual((self.voices(), self.revisions()), (voices, []))
                self.assertEqual(os.path.exists(self.path("designed_voices/v.wav")), stays)
                self.assertTrue(os.path.isfile(self.path(f"designed_voices/{self.library()[0]['filename']}")))

    def test_a_refused_or_failed_update_changes_nothing(self):
        self.voice_with_a_check()
        before = project_files_of(self.root)
        for status, fields in ((404, {"voice_id": "x"}), (400, {"voice_id": "v", "name": "?!"}),
                               (400, {"voice_id": "v", "preview_file": "../v.wav"}),
                               (404, {"voice_id": "v", "preview_file": "gone.wav"}),
                               (422, {"voice_id": "v", "preview_file": "new.wav", "language": "Ukrainian"})):
            self.assertEqual(self.update_design(**fields).status_code, status, fields)
        self.assertEqual((project_files_of(self.root), self.revisions()), (before, []))
        with mock.patch.object(project_store, "save_auto_revision", side_effect=OSError(errno.ENOSPC, "No space")):
            self.assertEqual(self.update_design("v", "new.wav").status_code, 422)
        self.assertEqual(project_files_of(self.root), before)
        with mock.patch.object(self.app, "atomic_json_write", side_effect=OSError(errno.ENOSPC, "No space")):
            self.assertEqual(self.update_design("v", "new.wav").status_code, 500)
        self.assertEqual(project_files_of(self.root), before)
        # The voices were saved with the new clip, the list was not: both clips stay.
        with mock.patch.object(voice_assets, "atomic_json_write", side_effect=OSError(errno.ENOSPC, "No space")):
            self.assertEqual(self.update_design("v", "new.wav").status_code, 500)
        self.assertTrue(os.path.isfile(self.path(self.voices()["A"]["ref_audio"])))
        self.assertTrue(os.path.isfile(self.path("designed_voices/v.wav")))

    def test_save_as_copies_the_voice_without_a_new_preview(self):
        clip = self.clip("designed_voices/v.wav", 3)
        entry = {"id": "v", "name": "May", "description": "Calm.", "sample_text": "Hello.", "language": "Russian",
                 "filename": "v.wav", "persona": "MAY"}
        self.set_library(entry)
        reply = self.save_design(None, copy_of="v")
        self.assertEqual(reply.status_code, 200, reply.text)
        listed, copied = self.library()
        self.assertEqual(listed, entry)
        self.assertEqual(copied, {"id": reply.json()["voice_id"], "name": "Aunt May", "description": "Calm.",
                                  "sample_text": "Hello.", "language": "Russian", "filename": copied["filename"]})
        self.assertNotEqual(copied["filename"], "v.wav")
        self.assertEqual(self.content(f"designed_voices/{copied['filename']}"), self.content(clip))
        self.assertEqual(self.save_design(None, copy_of="x").status_code, 404)
        for fields in ({}, {"preview_file": "a.wav", "copy_of": "v"}):
            self.assertEqual(self.save_design(**{"preview_file": None, **fields}).status_code, 422, fields)
        os.remove(self.path(clip))
        self.assertEqual(self.save_design(None, copy_of="v").status_code, 404)
        self.assertEqual(len(self.library()), 2)

    def test_same_name_uploads_keep_their_bytes(self):
        with mock.patch.object(self.app.time, "time", return_value=1e9):
            entries = [self.upload_clip(_tone_bytes(level)) for level in (1, 2)]
        self.assertEqual([(e["name"], self.content(f"clone_voices/{e['filename']}")) for e in entries],
                         [("a", _tone_bytes(1)), ("a", _tone_bytes(2))])
        self.assertEqual(self.library("clone_voices"), entries)
        self.assertRegex(self.upload_clip(_tone_bytes(), f"{'Long name ' * 20}.MP3")["filename"], r"^long_name.{0,31}_[0-9a-f]{8}\.mp3$")

    def test_a_failed_upload_leaves_nothing(self):
        self.upload_clip(_tone_bytes(1))
        before = project_files_of(self.root)

        async def broken():
            raise OSError(errno.EIO, "the connection broke")
        for name, failure in (("read", broken), ("atomic_json_write", mock.Mock(side_effect=OSError(errno.ENOSPC, "No space")))):
            upload = self.app.UploadFile(io.BytesIO(_tone_bytes(2)), filename="a.wav")
            with mock.patch.object(upload if name == "read" else voice_assets, name, failure), self.assertRaises(OSError):
                asyncio.run(self.app.clone_voices_upload(upload))
            self.assertEqual(project_files_of(self.root), before)

    def test_a_design_is_saved_from_a_preview_only(self):
        preview = os.path.basename(self.take(1))
        self.clip("designed_voices/other.wav")
        for name in ("../other.wav", "..\\other.wav", self.path("designed_voices/other.wav"), "previews/" + preview):
            self.assertEqual(self.save_design(name).status_code, 400, name)
        for name in ("other.wav", "..", ""):
            self.assertEqual(self.save_design(name).status_code, 404, name)
        self.assertEqual(self.save_design(preview, name="?!").status_code, 400)
        self.assertEqual(self.library(), [])
        ids = [self.save_design(preview).json()["voice_id"] for _ in range(2)]
        self.assertEqual([(e["id"], e["name"], self.content(f"designed_voices/{e['filename']}")) for e in self.library()],
                         [(voice_id, "Aunt May", self.content(f"designed_voices/previews/{preview}")) for voice_id in ids])
        self.assertEqual(len(set(ids)), 2)

    def test_a_design_is_not_saved_while_a_persona_run_writes_the_library(self):
        preview = os.path.basename(self.take(1))
        for task, status in (("persona", 409), ("audio", 200)):
            self.pm.jobs.adopt("render" if task == "audio" else task)
            self.assertEqual(self.save_design(preview).status_code, status, task)
            self.end_jobs()
        self.assertEqual(len(self.library()), 1)

    def test_a_damaged_library_is_never_read_as_an_empty_one(self):
        preview = os.path.basename(self.take(1))
        for rel in self.damaged("designed_voices/manifest.json", "clone_voices/manifest.json"):
            folder = os.path.dirname(rel)
            before = project_files_of(self.root)
            if folder == "clone_voices":
                with self.assertRaises(voice_assets.LibraryError):
                    self.upload_clip(b"two")
                replies = [self.request("GET", "/api/clone_voices/list")]
            else:
                replies = [self.save_design(preview), self.request("GET", "/api/voice_design/list")]
            replies.append(self.save_voices({"A": self.clone(f"{folder}/v.wav")}))
            for reply in replies:
                self.assertEqual(reply.status_code, 409, reply.text)
                self.assertIn(f"{rel} is unreadable", reply.json()["detail"])
            self.assertEqual(project_files_of(self.root), before)
            # A clip of no library has no language on record, so the list does not matter.
            self.clip("mine.wav")
            self.assertEqual(self.save_voices({"A": self.clone("mine.wav")}).status_code, 200)

    def test_a_new_persona_replaces_only_those_of_its_own_book(self):
        """The library is shared by all projects. After an upload and after an open of another book the persona of
        an equal name leaves the entry and the clip of the other one; that of the same book replaces its own."""
        def new_narrator(level):
            voices = self.voices()
            self.assertTrue(_design_persona(self.root, voices, "NARRATOR", self.take(level)))
            return voices["NARRATOR"]["ref_audio"]

        def library():
            return {f"designed_voices/{e['filename']}": e.get("source_id") for e in self.library()}
        books = [self.source_id]
        self.set_voices({})
        clips = [new_narrator(1)]
        self.save("a")
        books.append(self.upload()["source_id"])
        self.assertEqual((self.voices(), library()), ({}, {clips[0]: books[0]}))
        clips.append(new_narrator(2))
        self.assertEqual(library(), dict(zip(clips, books)))
        self.open("a")
        self.assertEqual(self.voices()["NARRATOR"]["ref_audio"], clips[0])
        clips.append(new_narrator(3))
        self.assertEqual(library(), {clips[1]: books[1], clips[2]: books[0]})
        self.assertEqual([os.path.exists(self.path(clip)) for clip in clips], [False, True, True])

    def test_a_persona_entry_without_a_book_is_the_users(self):
        for book in (True, False):
            with self.subTest(book=book):
                clip = self.clip("designed_voices/old.wav", 7)
                self.set_library({"id": "old", "name": "JACK", "filename": "old.wav", "persona": "JACK"})
                voices = self.set_voices({"JACK": self.clone(clip)})
                if not book:
                    os.remove(self.path("state.json"))
                for level in (1, 2):
                    self.assertTrue(_design_persona(self.root, voices, "JACK", self.take(level)))
                self.assertEqual((self.library()[0]["id"], len(self.library()), os.path.exists(self.path(clip))),
                                 ("old", 2 if book else 3, True))

    def test_every_change_of_the_voices_names_the_new_ones(self):
        self.set_voices({"Olga": {"type": "custom", "voice": "Ryan"}})
        utils.save_narration(self.root, "single", "Olga")
        self.save("saved")
        before = self.revision()
        reply = self.request("POST", "/api/project/narration", {"mode": "multi"}).json()
        self.assertEqual(reply["voice_revision"], self.revision())
        self.assertNotEqual(reply["voice_revision"], before)
        self.assertEqual(self.request("POST", "/api/projects/saved/open").json()["voice_revision"], before)
        for change in ("fix", "update"):
            with self.subTest(change):
                self.voice_with_a_check()
                before = self.revision()
                revision = self.library_changes()[change]().json()["voice_revision"]
                self.assertEqual((revision == before, revision), (False, self.revision()))

    def test_simultaneous_previews_do_not_collide(self):
        """Two renders of design voices start in the same millisecond; one of them fails."""
        utils.atomic_json_write({"language": "English"}, self.config)
        both, texts = threading.Barrier(3, timeout=10), ("one", "two", "fails")

        class Server:
            def design(self, description, text, language, seed, output_path):
                with open(output_path, "wb"):
                    both.wait()
                if text == "fails":
                    raise audiocpp_design.DesignError("no voice")
                _write_tone(output_path, len(text) * 100 + ord(text[0]))

        engine, made = tts.TTSEngine(config_store.effective(self.config)), {}

        def preview(text):
            try:
                made[text] = engine.generate_voice_design("Calm.", text)[0]
            except audiocpp_design.DesignError as e:
                made[text] = str(e)
        threads = [threading.Thread(target=preview, args=(text,)) for text in texts]
        with mock.patch.object(engine, "_voice_design_client", Server), mock.patch("time.time", return_value=1e9), \
                contextlib.redirect_stdout(io.StringIO()):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(made.pop("fails"), "no voice")
        previews = self.path("designed_voices/previews")
        self.assertEqual(sorted(os.listdir(previews)), sorted(os.path.basename(path) for path in made.values()))
        for text, path in made.items():
            self.assertRegex(os.path.basename(path), r"^[0-9a-f]{32}\.wav$")
            self.assertEqual(sf.read(path, dtype="int16")[0][0], 1000 + len(text) * 100 + ord(text[0]))

    def test_a_damaged_library_refuses_personas_before_any_work(self):
        for rel in self.damaged("designed_voices/manifest.json"):
            with self.assertRaisesRegex(voice_assets.LibraryError, "designed_voices/manifest.json is unreadable"):
                asyncio.run(self.app.generate_personas(self.tasks))
            run = subprocess.run([sys.executable, "generate_personas.py"], cwd=paths.APP_DIR, env=paths.child_env(),
                                 capture_output=True, timeout=120)
            self.assertEqual(run.returncode, 1, run.stderr.decode("utf-8", "replace"))
            self.assertIn("designed_voices/manifest.json is unreadable", run.stdout.decode("utf-8"))
        self.assertEqual((self.revisions(), self.tasks.tasks), ([], []))


class ReferenceCheckTests(ProjectAppCase):
    """ref_check.reference_problems and all that ask it: a clip that the engine cannot use gets to no voice, and
    the lines of a voice that has one are not rendered."""
    LINES = [("A", "One."), ("B", "Two."), ("A", "Three."), ("C", "Four.")]

    def setUp(self):
        super().setUp()
        self.server = _FakeDrama3Server()
        self.addCleanup(self.server.close)
        self.settings("drama3")
        utils.atomic_json_write([{"uid": f"u{i}", "speaker": s, "text": t, "instruct": "", "status": "pending",
                                  "audio_path": None} for i, (s, t) in enumerate(self.LINES)], self.app.CHUNKS_PATH)

    def settings(self, clone_engine):
        utils.atomic_json_write({"language": "English", "tts": {
            "clone_engine": clone_engine, "drama3_url": self.server.url, "check_clips": False}}, self.app.CONFIG_PATH)

    def path(self, name):
        return os.path.join(self.root, name)

    def clip(self, name, seconds=1.0, **kwargs):
        return _write_tone(self.path(name), seconds=seconds, **kwargs)

    def bad_clips(self):
        """{name of a file that no engine can use: what is said about it}."""
        sf.write(self.path("silent.wav"), np.full(24000, 20, dtype=np.int16), 24000)
        sf.write(self.path("empty.wav"), np.zeros(0, dtype=np.int16), 24000)
        with open(self.path("text.wav"), "wb") as f:
            f.write(b"no audio")
        return {"silent.wav": "no speech: it is silent", "empty.wav": "no speech: it is silent",
                "text.wav": "cannot be read as audio"}

    def voices(self, **clips):
        """Voices with these clips, as they were saved before."""
        utils.atomic_json_write({s: {"type": "clone", "ref_audio": clip, "ref_text": "Ref."} for s, clip in clips.items()},
                                self.app.VOICE_CONFIG_PATH)

    def refused(self, reply, *reasons):
        self.assertEqual(reply.status_code, 422, reply.text)
        for reason in reasons:
            self.assertIn(reason, reply.json()["detail"])

    def test_duration_limit_follows_the_route(self):
        for clone_engine, limited in (("drama3", True), ("qwen", False)):
            route = routing.clone_route(_settings(clone_engine=clone_engine))
            for seconds, over in ((30.0, False), (30.05, True)):
                with self.subTest(clone_engine, seconds=seconds):
                    problems = ref_check.reference_problems(self.clip("long.wav", seconds), "Ref.", route)
                    self.assertEqual(problems, [
                        "the reference clip is 30.05 s long, and the engine of clone voices takes at most 30 s"]
                        if limited and over else [])

    def test_silent_missing_transcript_and_invalid_wav_are_refused(self):
        route = routing.clone_route(_settings())
        clips = {**self.bad_clips(), "gone.wav": "the reference clip is missing"}
        before = project_files_of(self.root)
        for name, reason in clips.items():
            [problem] = ref_check.reference_problems(self.path(name), "Ref.", route)
            self.assertIn(reason, problem)
        self.assertEqual(project_files_of(self.root), before)
        good = self.clip("good.wav")
        self.assertEqual(ref_check.reference_problems(good, "Ref.", route), [])
        self.assertEqual(ref_check.reference_problems(good, None, route), [])
        for text in ("", " \n"):
            [problem] = ref_check.reference_problems(good, text, route)
            self.assertIn("has no transcript", problem)
        # The answer is that of the file as it is now.
        shutil.copy(self.path("text.wav"), good)
        self.assertEqual(len(ref_check.reference_problems(good, "Ref.", route)), 1)

    def test_uploads(self):
        def upload(name):
            with open(self.path(name), "rb") as f:
                return self.request("POST", "/api/clone_voices/upload", files={"file": (name, f.read())})
        folder = self.path(voice_assets.UPLOADED)
        self.clip("long.wav", 31)
        for name, reason in {**self.bad_clips(), "long.wav": "31.00 s long"}.items():
            with self.subTest(name):
                self.refused(upload(name), "The reference clip", reason)
                self.assertEqual([f for f in os.listdir(folder) if f != "manifest.json"], [])
        for name in ("a.wav", "a.flac", "a.ogg", "a.mp3"):
            with self.subTest(name):
                sf.write(self.path(name), np.sin(np.arange(24000) / 20) / 2, 24000)
                self.assertEqual(upload(name).status_code, 200)

    def test_saves_of_the_designer(self):
        for name, reason in self.bad_clips().items():
            os.makedirs(self.path("designed_voices/previews"), exist_ok=True)
            shutil.move(self.path(name), self.path(f"designed_voices/previews/{name}"))
            with self.subTest(name):
                self.refused(self.save_design("X", name), reason)
        _write_tone(self.path("designed_voices/previews/good.wav"))
        self.refused(self.save_design("X", "good.wav", " "), "has no transcript")
        saved = self.save_design("X", "good.wav")
        self.assertEqual(saved.status_code, 200)
        library = voice_assets.read_library(self.root, voice_assets.DESIGNED)
        self.refused(self.request("PUT", f"/api/voice_design/{saved.json()['voice_id']}", {
            "name": "X", "description": "Calm.", "text": "Hi.", "preview_file": "text.wav"}), "cannot be read as audio")
        self.assertEqual(voice_assets.read_library(self.root, voice_assets.DESIGNED), library)

    def save_design(self, name, preview, text="Hi."):
        return self.request("POST", "/api/voice_design/save", {
            "name": name, "description": "Calm.", "sample_text": text, "preview_file": preview})

    def test_a_preview_names_what_is_wrong_with_it(self):
        def preview(seconds):
            engine = types.SimpleNamespace(generate_voice_design=lambda **kwargs: (self.clip(
                "designed_voices/previews/p.wav", seconds), 24000))
            with mock.patch.object(self.pm, "get_engine", lambda: engine):
                return self.request("POST", "/api/voice_design/preview",
                                    {"description": "Calm.", "sample_text": "Hi."}).json()
        self.assertNotIn("warning", preview(30))
        self.assertIn("cannot be saved as a voice: the reference clip is 31.00 s long", preview(31)["warning"])
        self.settings("qwen")
        self.assertNotIn("warning", preview(31))

    def test_a_card_names_the_other_language_of_its_clip(self):
        self.clip("good.wav")
        clone = {"type": "clone", "ref_audio": "good.wav", "ref_text": "Ref."}

        def problems(**voices):
            utils.atomic_json_write(voices, self.app.VOICE_CONFIG_PATH)
            return {v["name"]: v["problems"] for v in self.request("GET", "/api/voices").json()}
        shown = problems(A={**clone, "ref_language": "Russian"}, B={**clone, "ref_language": "English"},
                         C={"alias_of": "A"})
        self.assertEqual((len(shown["A"]), shown["B"], shown["C"]), (1, [], []))
        self.assertRegex(shown["A"][0], "Russian.*English")
        # No voice, a type with a text of its own on the card, and a voice without a clip.
        self.assertEqual(problems(B={"type": "design", "description": "Low."}, C={"type": "custom", "voice": "Ryan"}),
                         {"A": [], "B": [], "C": []})

    def test_a_save_refuses_only_the_clips_it_changes(self):
        """The Voices tab sends all its cards."""
        self.bad_clips()
        self.clip("good.wav")
        self.voices(A="silent.wav", B="good.wav")

        def save(**voices):
            return self.save_voices(voices)

        def clone(audio, text="Ref."):
            return {"type": "clone", "ref_audio": audio, "ref_text": text, "seed": -1, "alias_of": None}
        card = {v["name"]: v["problems"] for v in self.request("GET", "/api/voices").json()}
        self.assertEqual((len(card["A"]), card["B"], card["C"]), (1, [], []))
        old = clone("silent.wav")
        self.assertEqual(save(A=old, B=clone("good.wav", "Other.")).status_code, 200)
        before = project_files_of(self.root)
        for name, voice, reason in (("text", clone("text.wav"), "cannot be read"), ("gone", clone("gone.wav"), "missing"),
                                    ("transcript", clone("good.wav", ""), "no transcript")):
            with self.subTest(name):
                self.refused(save(A=old, B=voice), "B: the reference clip", reason)
                self.refused(save(A=old, C=voice), "C: the reference clip", reason)
        self.assertEqual(project_files_of(self.root), before)
        self.refused(save(A=clone("silent.wav", "Other.")), "A: the reference clip")
        # A clone voice without a clip yet, and another voice instead of one with a problem.
        self.assertEqual(save(A={"type": "custom", "voice": "Ryan"}, C=clone("", "")).status_code, 200)
        self.refused(save(A={"type": "clone"}), "A: the reference clip")

    def render(self, how):
        run = {"batch": lambda uids: self.pm.generate_chunks_batch(uids, 2),
               "parallel": lambda uids: self.pm.generate_chunks_parallel(uids, 2),
               "lines": lambda uids: [self.pm.generate_chunk_audio(uid) for uid in uids]}[how]
        self.pm.engine = None       # not the fake one: one made from the settings
        with contextlib.redirect_stdout(io.StringIO()):
            run([f"u{n}" for n in range(len(self.LINES))])
        return [(c["status"], c.get("error") or "") for c in self.pm.load_chunks()]

    def test_unreadable_reference_for_the_server_fails_before_rendering(self):
        for name in "abc":
            self.clip(f"{name}.wav")
        self.voices(A="a.wav", B="b.wav", C="c.wav")
        refused = os.path.normcase(self.path("b.wav"))
        self.server.refuse = lambda body: os.path.normcase(os.path.abspath(body["voice_ref"])) == refused
        for how in ("batch", "parallel", "lines"):
            with self.subTest(how):
                drama3_tts._read_references.clear()
                self.server.bodies.clear()
                rendered = self.render(how)
                self.assertEqual([status for status, _ in rendered], ["done", "error", "done", "done"])
                self.assertEqual(rendered[1][1], "B: a test request with its reference clip failed: Drama 3 server "
                                                 "returned HTTP 400: cannot read the reference")
                texts = [body["input"] for body in self.server.bodies]
                self.assertEqual(sorted(texts), ["Four.", "OK.", "OK.", "OK.", "One.", "Three."])
                if how != "lines":      # before the first line of any voice
                    self.assertEqual(texts[:3], ["OK."] * 3)
        # The next render asks only for the clip that the server could not read.
        self.server.bodies.clear()
        self.render("batch")
        self.assertEqual([b["input"] for b in self.server.bodies].count("OK."), 1)

    def test_a_clip_with_a_problem_fails_its_lines_before_any_request(self):
        self.bad_clips()
        self.clip("good.wav")
        self.voices(A="silent.wav", B="good.wav", C="good.wav")
        for how in ("batch", "parallel", "lines"):
            with self.subTest(how):
                self.server.bodies.clear()
                rendered = self.render(how)
                self.assertEqual([status for status, _ in rendered], ["error", "done", "error", "done"])
                self.assertEqual(rendered[0][1], "A: the reference clip has no speech: it is silent")
                self.assertFalse([b for b in self.server.bodies if b["voice_ref"].endswith("silent.wav")])

    def test_a_failed_test_request_costs_one_line_at_most(self):
        """An error of the server says nothing about the clip."""
        self.clip("a.wav")
        self.voices(A="a.wav", B="a.wav", C="a.wav")
        for how in ("batch", "parallel", "lines"):
            with self.subTest(how):
                drama3_tts._read_references.clear()
                self.server.status, first = 500, threading.Event()

                def recovers(body):
                    self.server.status = 500 if not first.is_set() else 200
                    first.set()
                    return False
                self.server.refuse = recovers
                rendered = self.render(how)
                self.assertTrue(first.is_set())
                failed = [error for status, error in rendered if status != "done"]
                self.assertLessEqual(len(failed), 1, rendered)
                self.assertFalse([error for error in failed if "reference clip" in error])

    def test_a_server_that_is_down_gives_its_own_error(self):
        for name in "ab":
            self.clip(f"{name}.wav")
        self.voices(A="a.wav", B="b.wav", C="a.wav")
        self.server.status, self.server.reply = 503, b"busy"
        for how in ("batch", "parallel", "lines"):
            with self.subTest(how):
                self.assertEqual(set(self.render(how)), {("error", "Drama 3 server returned HTTP 503: busy")})


class PersonaStageTests(ProjectAppCase):
    """The stages of a persona run (discovery, compilation, voice design): what each one does again. Every run is
    a process of its own for the code: nothing but the files of the project goes from one to the next."""
    LINES = [("NARRATOR", "It was late."), ("NARRATOR", "She came in."), ("ANNA", "Good evening, everyone."),
             ("BORIS", "You are late again.")]
    ADVANCED = "--advanced"

    def setUp(self):
        super().setUp()
        os.remove(self.app.CHUNKS_PATH)
        self.write("annotated_script.json", [{"speaker": s, "text": t, "instruct": ""} for s, t in self.LINES])
        self.write("voice_config.json", {})
        self.settings()

    def path(self, name):
        return os.path.join(self.root, name)

    def write(self, name, data):
        utils.atomic_json_write(data, self.path(name))

    def read(self, name):
        return utils.read_json_object(self.path(name))

    def settings(self, language="English", model="m", prompts=None, tts=None, **generation):
        self.write("config.json", {
            "language": language, "llm": {"model_name": model}, "tts": {"check_clips": False, **(tts or {})},
            "prompts": prompts or {},
            "generation": {"character_guide_section_chars": 0, "persona_voice_takes": 1, **generation}})

    # What the LLM says of a speaker's voice.
    descriptions = {}

    def run_personas(self, *arguments, llm=True, design=lambda description: None, at_start=lambda: None):
        """A run of generate_personas.py: `code`, `output`, `llm` (what it asked the LLM: "discover" or the
        speaker whose persona it compiled) and `designs` (the description of each take). Without `llm` that server
        is down; design(description) can raise. at_start() is called when the run has read the voices."""
        run = types.SimpleNamespace(code=0, output="", llm=[], designs=[], checks=0)
        said = []

        def reply(messages):
            prompt = messages[1]["content"]
            if not llm:
                run.llm.append("no answer")
                raise openai.APIError("server is down", httpx.Request("POST", "http://llm"), body=None)
            if "Script batch:" in prompt:
                run.llm.append("discover")
                return json.dumps({speaker: {"features": ["calm"]} for speaker, _ in self.LINES}), "stop"
            run.llm.append(next(filter(None, re.search(
                r'"name": "([^"]+)"|by character \'([^\']+)\'|SPEAKER: (\S+)', prompt).groups())))
            description = self.descriptions.get(run.llm[-1], f"The voice of {run.llm[-1]}.")
            return json.dumps({"description": description, "ref_choice": 1,
                               "voice_traits": "Calm."}), "stop"

        def take(engine, description, sample_text, **kwargs):
            run.designs.append(description)
            design(description)
            said.append(sample_text)
            return _write_tone(self.path(f"designed_voices/previews/{len(said)}.wav"), 1000 + len(said)), 24000

        def server(engine):
            run.checks += 1
            at_start()
        out = io.StringIO()
        with mock.patch.multiple(tts.TTSEngine, generate_voice_design=take, check_voice_design=server), \
                mock.patch.object(generate_personas, "OpenAI", lambda **kw: FakeClient(reply)), \
                mock.patch.object(ref_check, "transcribe", lambda *args, **kwargs: said[-1]), \
                mock.patch.object(sys, "argv", ["generate_personas.py", *arguments]), \
                mock.patch("time.sleep"), contextlib.redirect_stdout(out):
            try:
                generate_personas.main()
            except SystemExit as e:
                run.code = e.code
        run.output = out.getvalue()
        return run

    def status(self):
        return asyncio.run(self.app.get_personas_status())

    def edit_line(self, speaker, text):
        line = next(c for c in self.pm.load_chunks() if c["speaker"] == speaker)
        self.pm.update_chunk(line["uid"], {"text": text})

    def test_compile_then_design_makes_no_llm_call(self):
        self.assertEqual(self.status(), {"stage": "none", "speakers": [], "lines_current": False,
                                         "compile_current": False})
        speakers = ["NARRATOR", "ANNA", "BORIS"]
        for stage, flag in (("discovered", "--discovery-only"), ("compiled", "--compile-only")):
            run = self.run_personas(self.ADVANCED, flag)
            self.assertEqual((run.code, run.designs, run.checks), (0, [], 0), run.output)
            self.assertEqual(self.status(), {"stage": stage, "speakers": speakers, "lines_current": True,
                                             "compile_current": stage == "compiled"})
        # The two lines of the narrator are one line of the Editor, which is opened only now.
        self.assertEqual([line["text"] for line in self.read("persona_lines.json")["lines"]],
                         ["It was late. She came in.", "Good evening, everyone.", "You are late again."])
        self.assertFalse(os.path.exists(self.app.CHUNKS_PATH))
        self.assertEqual(len(self.pm.load_chunks()), 3)
        self.assertTrue(self.status()["compile_current"])
        for flags in ((), ("--design-only",)):
            with self.subTest(flags):
                before = project_files_of(self.root)
                run = self.run_personas(self.ADVANCED, *flags, llm=False)
                self.assertEqual((run.code, len(run.designs), run.checks), (0, 3, 1), run.output)
                self.assertEqual(sorted(self.read("voice_config.json")), sorted(speakers))
                self.assertEqual(self.status()["stage"], "designed")
                for name in os.listdir(self.root):
                    if os.path.isfile(self.path(name)) and name not in before:
                        os.remove(self.path(name))
                for name, data in before.items():
                    with open(self.path(name), "wb") as f:
                        f.write(data)

    def test_edited_line_makes_compilation_stale(self):
        for change, reason in (
                (lambda: None, None),
                (lambda: self.edit_line("ANNA", "Good night."), "the lines changed since"),
                (lambda: self.pm.relabel_speaker("BORIS", "ANNA"), "the lines changed since"),
                (lambda: self.settings("Russian"), "the settings or the character guide changed since"),
                (lambda: os.remove(self.path("persona_progress.json")), "no persona is compiled")):
            with self.subTest(reason):
                self.settings()
                self.write("annotated_script.json", [{"speaker": s, "text": t, "instruct": ""} for s, t in self.LINES])
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.app.CHUNKS_PATH)
                self.assertEqual(self.run_personas(self.ADVANCED, "--compile-only").code, 0)
                self.pm.load_chunks()
                change()
                self.assertEqual(self.status()["compile_current"], reason is None)
                self.assertEqual(self.status()["lines_current"], reason != "the lines changed since")
                before = project_files_of(self.root)
                run = self.run_personas(self.ADVANCED, "--design-only")
                if reason:
                    self.assertEqual((run.code, run.checks, run.llm, run.designs), (1, 0, [], []))
                    self.assertIn(f"Error: the compiled personas are stale ({reason}): compile again.\n", run.output)
                    self.assertEqual(project_files_of(self.root), before)
                else:
                    self.assertEqual((run.code, run.llm, len(run.designs)), (0, [], 3), run.output)

    SPEAKERS = ["NARRATOR", "ANNA", "BORIS"]

    def voice_of(self, *speakers):
        """What a run would save for these speakers."""
        return [f"The voice of {speaker}." for speaker in speakers]

    def clips(self):
        return {s: v.get("ref_audio") for s, v in self.read("voice_config.json").items()}

    def test_changed_description_redesigns_only_that_reference(self):
        for mode in ((), (self.ADVANCED,)):
            with self.subTest(mode):
                self.write("voice_config.json", {})
                self.settings()
                self.assertEqual(self.run_personas(*mode).designs, self.voice_of(*self.SPEAKERS))
                before = self.read("voice_config.json")
                self.assertEqual(before["ANNA"]["ref_designer"],
                                 {"provider": "audiocpp:http://127.0.0.1:8036", "model_id": "qwen3-tts-voicedesign"})
                again = self.run_personas(*mode)
                self.assertEqual((again.code, again.llm, again.designs), (0, [], []), again.output)
                self.assertEqual(self.read("voice_config.json"), before)
                # The LLM is asked again, and it describes one voice differently.
                self.settings(model="other")
                with mock.patch.object(self, "descriptions", {"ANNA": "Another voice."}):
                    run = self.run_personas(*mode)
                self.assertEqual((sorted(set(run.llm) - {"discover"}), run.designs), (sorted(self.SPEAKERS), ["Another voice."]))
                after = self.read("voice_config.json")
                self.assertNotEqual(after.pop("ANNA"), before.pop("ANNA"))
                self.assertEqual(after, before)

    def test_each_input_change_redoes_only_its_stage(self):
        own = {"type": "clone", "ref_audio": "clone_voices/mine.wav", "ref_text": "Mine.", "ref_language": "English"}
        _write_tone(self.path("clone_voices/mine.wav"))
        prompts = {"persona_advanced_prompt": "SPEAKER: ANNA {character_ref}{ref_candidates}"}
        everything, compiles, designs = ["discover", "ANNA"], ["ANNA"], self.voice_of("ANNA")
        for name, change, llm, designed in (
                ("nothing", {}, [], []),
                ("model", {"model": "other"}, everything, []),
                ("max tokens", {"max_tokens": 999}, everything, []),
                ("prompt", {"prompts": prompts}, compiles, []),
                ("prompt of the other mode", {"prompts": {"persona_user_prompt": "x"}}, [], []),
                ("language", {"language": "Russian"}, compiles, designs),
                ("designer", {"tts": {"voice_design_model": "other"}}, [], designs),
                ("designer in the app", {"tts": {"voice_design_engine": "pytorch"}}, [], designs),
                ("address of the designer", {"tts": {"voice_design_url": "http://127.0.0.1:1"}}, [], []),
                ("takes", {"persona_voice_takes": 2}, [], designs),
                ("limit of the clip", {"tts": {"clone_engine": "qwen"}}, [], designs),
                ("line", None, everything, [])):
            with self.subTest(name):
                self.settings()
                self.write("voice_config.json", {"BORIS": own, "NARRATOR": {"type": "custom", "voice": "Ryan"}})
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.path("persona_progress.json"))
                self.write("annotated_script.json", [{"speaker": s, "text": t, "instruct": ""} for s, t in self.LINES])
                first = self.run_personas(self.ADVANCED)
                self.assertEqual((first.code, first.llm, first.designs), (0, everything, designs), first.output)
                before = self.read("voice_config.json")
                if change is None:
                    self.write("annotated_script.json", [{"speaker": s, "text": t.replace("late again", "early"),
                                                          "instruct": ""} for s, t in self.LINES])
                else:
                    self.settings(**change)
                run = self.run_personas(self.ADVANCED)
                self.assertEqual((run.code, run.llm, run.designs), (0, llm, designed), run.output)
                after = self.read("voice_config.json")
                self.assertEqual((after["BORIS"], after["NARRATOR"]), (before["BORIS"], before["NARRATOR"]))
                self.assertEqual(after["ANNA"] != before["ANNA"], bool(designed))
                self.assertEqual("Check: the voice of BORIS is your choice and stays, but nothing can render its lines: the "
                                 "reference clip of its voice is English" in run.output, name == "language")
                self.assertTrue(os.path.exists(self.path("clone_voices/mine.wav")))

    def test_failed_design_is_retried_by_new_only(self):
        lora = {"type": "lora", "adapter_id": "x"}

        def fails(description):
            if "ANNA" in description:
                raise RuntimeError("no voice")
        for mode in ((), (self.ADVANCED,)):
            with self.subTest(mode):
                self.write("voice_config.json", {"ANNA": lora})
                self.settings(max_tokens=1000 + len(mode))
                run = self.run_personas(*mode, design=fails)
                self.assertEqual((run.code, len(run.designs)), (1, 3))
                self.assertRegex(run.output, r"Error: 1 speaker\(s\) did not get a generated voice: ANNA\..*Run Generate Personas again")
                before = self.read("voice_config.json")
                self.assertEqual(before["ANNA"], lora)
                self.assertEqual(self.status()["stage"], "compiled")
                run = self.run_personas(*mode, "--new-only")
                self.assertEqual((run.code, run.llm, run.designs), (0, [], self.voice_of("ANNA")), run.output)
                after = self.read("voice_config.json")
                self.assertEqual((after.pop("ANNA")["type"], before.pop("ANNA")["type"]), ("clone", "lora"))
                self.assertEqual(after, before)
                run = self.run_personas(*mode, "--new-only")
                self.assertEqual((run.code, run.checks, run.llm, run.designs), (0, 0, [], []))

    def test_new_only_takes_every_speaker_without_a_usable_voice(self):
        _write_tone(self.path("ref.wav"))
        clone = {"type": "clone", "ref_audio": "ref.wav", "ref_text": "Ref."}
        for name, voices, designed in (
                ("nothing", {}, True), ("cleared card", {"ANNA": {"type": "custom", "voice": None}}, True),
                ("only a reference file", {"ANNA": {"persona_ref": "persona_refs/a.json"}}, True),
                ("preset", {"ANNA": {"type": "custom", "voice": "Ryan"}}, False),
                ("a type that is not available", {"ANNA": {"type": "design", "description": "Low."}}, True),
                ("clip", {"ANNA": clone}, False), ("clip is gone", {"ANNA": {**clone, "ref_audio": "gone.wav"}}, True),
                ("own clip without a transcript", {"ANNA": {**clone, "ref_text": ""}}, False),
                ("designed clip without a transcript", {"ANNA": {**clone, "ref_text": "", "ref_designer": {
                    "provider": "local", "model_id": "m"}}}, True),
                ("designed clip of another language", {"ANNA": {**clone, "ref_language": "Russian", "ref_designer": {
                    "provider": "local", "model_id": "m"}}}, True),
                ("alias", {"ANNA": {"alias_of": "X"}, "X": clone}, False)):
            with self.subTest(name):
                self.write("voice_config.json", voices)
                run = self.run_personas("--new-only")
                self.assertEqual("The voice of ANNA." in run.designs, designed, run.output)

    def designed_clips(self):
        return {f"designed_voices/{name}" for name in os.listdir(self.path("designed_voices")) if name.endswith(".wav")}

    def test_a_voice_that_the_user_changes_during_the_run_stays(self):
        """Before the run comes to the speaker, and while it designs the voice; also of a speaker the user named."""
        preset, alias = {"type": "custom", "voice": "Ryan"}, {"alias_of": "NARRATOR"}
        for arguments, had_voice in (((), False), ((self.ADVANCED,), False), (("--speakers", "NARRATOR,ANNA,BORIS"), True)):
            for changed_at, designs in (("ANNA", self.voice_of("NARRATOR", "ANNA")), ("BORIS", self.voice_of(*self.SPEAKERS))):
                for choice in (preset, alias):
                    with self.subTest(arguments=arguments, changed_at=changed_at, choice=choice):
                        shutil.rmtree(self.path("designed_voices"), ignore_errors=True)
                        with contextlib.suppress(FileNotFoundError):
                            os.remove(self.path("persona_progress.json"))
                        self.write("voice_config.json", {})
                        if had_voice:
                            self.assertEqual(self.run_personas().code, 0)
                        old = self.read("voice_config.json").get("BORIS", {})

                        def change(description):
                            if description == f"The voice of {changed_at}.":
                                reply = self.save_voices({"BORIS": choice})
                                self.assertEqual(reply.status_code, 200, reply.text)
                                self.chosen = self.read("voice_config.json")["BORIS"]
                        run = self.run_personas(*arguments, design=change)
                        self.assertEqual((run.code, run.designs), (0, designs), run.output)
                        voices = self.read("voice_config.json")
                        self.assertEqual(voices["BORIS"], self.chosen)
                        self.assertEqual({**old, **choice}, {k: v for k, v in self.chosen.items() if k in {**old, **choice}})
                        self.assertEqual(run.output.count("The voice of BORIS was changed during this run and stays"), 1, run.output)
                        self.assertEqual({s: voices[s]["type"] for s in ("NARRATOR", "ANNA")}, {"NARRATOR": "clone", "ANNA": "clone"})
                        # No file and no library entry of the voice that was not used.
                        used = {v["ref_audio"] for v in voices.values() if v.get("ref_audio")}
                        self.assertEqual(self.designed_clips(), used)
                        entries = voice_assets.read_library(self.root, "designed_voices")
                        self.assertEqual({f"designed_voices/{e['filename']}" for e in entries}, used)
                        self.assertEqual(self.status()["stage"], "designed")
                        again = self.run_personas()
                        self.assertEqual((again.code, again.designs), (0, []), again.output)
                        self.assertEqual(self.read("voice_config.json"), voices)

    def test_an_alias_of_the_run_replaces_no_voice_chosen_meanwhile(self):
        self.write("annotated_script.json", [{"speaker": s, "text": t, "instruct": ""} for s, t in
                                             [*self.LINES, ("Anna", "Hello."), ("Boris", "Hello.")]])
        run = self.run_personas(at_start=lambda: self.save_voices({"ANNA": {"type": "custom", "voice": "Ryan"}}))
        voices = self.read("voice_config.json")
        self.assertEqual((run.code, voices["ANNA"].get("alias_of"), voices["ANNA"].get("voice")), (0, None, "Ryan"), run.output)
        self.assertEqual(voices["BORIS"]["alias_of"], "Boris")
        self.assertIn("The voice of ANNA was changed during this run and stays", run.output)
        self.assertNotIn("The voice of BORIS was changed", run.output)

    def test_a_voice_that_cannot_be_saved_leaves_its_clip(self):
        def locked(description):
            if "ANNA" in description:
                patcher.start()
        patcher = mock.patch.object(generate_personas, "file_lock", side_effect=TimeoutError("in use"))
        try:
            with self.assertRaises(TimeoutError):
                self.run_personas(design=locked)
        finally:
            patcher.stop()
        self.assertEqual(sorted(self.read("voice_config.json")), ["NARRATOR"])
        self.assertEqual(sorted(clip.split("/")[1].rsplit("_", 1)[0] for clip in self.designed_clips()), ["anna", "narrator"])
        run = self.run_personas()
        self.assertEqual((run.code, run.designs), (0, self.voice_of("ANNA", "BORIS")), run.output)

    def test_the_log_names_a_replaced_voice_of_a_type_that_is_not_available(self):
        self.write("voice_config.json", {"ANNA": {"type": "design", "description": "Low."}, "BORIS": {"type": "lora"}})

        def fails(description):
            if "BORIS" in description:
                raise RuntimeError("no voice")
        run = self.run_personas(design=fails)
        text = "{} had a voice of the type {}, which is not available in this release: the new voice replaces it"
        self.assertIn(text.format("ANNA", "design"), run.output)
        self.assertNotIn("BORIS had", run.output)
        self.assertIn(text.format("BORIS", "lora"), self.run_personas().output)

    def test_narrator_override_matches_case_and_single_name(self):
        lines = [("Narrator", "It was late."), ("Vera", "She came in."), ("ANNA", "Good evening."), ("Olga", "Hi.")]
        self.write("annotated_script.json", [{"speaker": s, "text": t, "instruct": ""} for s, t in lines])
        for narration, single in (({}, None), ({"narrator": "VERA"}, "Vera"),
                                  ({"narrator": "Vera", "relabelled": "Olga"}, "Olga")):
            for mode in ((), (self.ADVANCED,)):
                with self.subTest(single, mode=mode):
                    self.write("voice_config.json", {})
                    utils.save_narration(self.root, "multi", **{"narrator": "NARRATOR", **narration})
                    self.settings(narrator_voice_description=" Deep and calm. ")
                    run = self.run_personas(*mode)
                    described = [s for s in ("Vera", "ANNA", "Olga") if s != single]
                    self.assertEqual(sorted(set(run.llm) - {"discover"}), sorted(described))
                    voices = {s: v["description"] for s, v in self.read("voice_config.json").items()}
                    self.assertEqual(voices, {"Narrator": "Deep and calm.", **{s: f"The voice of {s}." for s in described},
                                              **({single: "Deep and calm."} if single else {})})
                    self.assertEqual(self.status()["stage"], "designed")
                    # Another description makes the narrator's voice again, without the LLM.
                    self.settings(narrator_voice_description="High.")
                    run = self.run_personas(*mode, llm=False)
                    self.assertEqual((run.code, run.designs), (0, ["High."] * (2 if single else 1)), run.output)

    def test_a_named_speaker_gets_a_new_voice(self):
        """Generate Selected: also instead of a voice of the user. A run that was stopped goes on with the rest."""
        _write_tone(self.path("mine.wav"))
        self.write("voice_config.json", {"ANNA": {"type": "clone", "ref_audio": "mine.wav", "ref_text": "Mine."}})
        self.run_personas()
        before = self.clips()
        self.assertEqual(before["ANNA"], "mine.wav")

        def fails(description):
            if "BORIS" in description:
                raise RuntimeError("no voice")
        named = ("--speakers", "BORIS,ANNA")
        run = self.run_personas(*named, design=fails)
        self.assertEqual((run.code, run.llm, run.designs), (1, ["ANNA", "BORIS"], self.voice_of("ANNA", "BORIS")))
        # Generate Personas would leave out BORIS, who has a voice, with "Only speakers without a voice".
        self.assertRegex(run.output, r"did not get a generated voice: BORIS\..*Use Generate Selected again")
        after = self.clips()
        self.assertEqual([s for s in before if before[s] != after[s]], ["ANNA"])
        run = self.run_personas(*named)
        self.assertEqual((run.code, run.llm, run.designs), (0, [], self.voice_of("BORIS")), run.output)
        # Both have voices of these personas now: the LLM describes them anew.
        with mock.patch.object(self, "descriptions", {"ANNA": "Another voice."}):
            run = self.run_personas(*named)
        self.assertEqual((run.llm, run.designs), (["ANNA", "BORIS"], ["Another voice.", *self.voice_of("BORIS")]))
        self.assertEqual(self.run_personas().designs, [])
        # One of them is an alias and gets no voice: that is no reason to skip the other the next time.
        self.write("voice_config.json", {**self.read("voice_config.json"),
                                         "BORIS": {"alias_of": "ANNA", "alias_source": "spelling"}})
        for _ in range(2):
            self.assertEqual(self.run_personas(*named).designs, self.voice_of("ANNA"))
        self.assertIn("; use Generate Selected again to resume", self.run_personas(*named, llm=False).output)

    def test_a_named_speaker_gets_the_persona_that_no_voice_has(self):
        self.run_personas(self.ADVANCED, "--compile-only")
        run = self.run_personas(self.ADVANCED, "--speakers", "ANNA", llm=False)
        self.assertEqual((run.code, run.llm, run.designs), (0, [], self.voice_of("ANNA")), run.output)
        before = project_files_of(self.root)
        run = self.run_personas(self.ADVANCED, "--speakers", "ANNA", "--design-only", llm=False)
        self.assertEqual((run.code, run.llm, run.designs), (1, [], []))
        self.assertIn("stale (there is none for ANNA): compile again", run.output)
        self.assertEqual(project_files_of(self.root), before)
        run = self.run_personas(self.ADVANCED, "--speakers", "ANNA", "--compile-only")
        self.assertEqual((run.code, run.llm), (0, ["ANNA"]))
        self.assertTrue(self.status()["compile_current"])
        run = self.run_personas(self.ADVANCED, "--speakers", "ANNA", "--design-only", llm=False)
        self.assertEqual((run.code, run.llm, run.designs), (0, [], self.voice_of("ANNA")), run.output)

    def test_a_voice_chosen_after_generate_selected_stays(self):
        """The run for the named speakers left ANNA without a new voice, then the user chose one."""
        _write_tone(self.path("mine.wav"))
        _write_tone(self.path("other.wav"))
        mine = {"type": "clone", "ref_audio": "mine.wav", "ref_text": "Mine."}

        def fails(description):
            raise RuntimeError("no voice")
        for stop in ({"design": fails}, {"flag": "--compile-only"}):
            for name, choice in (("nothing", None), ("saved again", {**mine, "seed": -1}),
                                 ("preset", {"type": "custom", "voice": "Ryan"}),
                                 ("clip", {**mine, "ref_audio": "other.wav"}), ("alias", {**mine, "alias_of": "BORIS"})):
                with self.subTest(stop, choice=name):
                    self.settings()
                    self.write("voice_config.json", {"ANNA": mine})
                    self.assertEqual(self.run_personas(self.ADVANCED).code, 0)
                    self.run_personas(self.ADVANCED, "--speakers", "ANNA", *filter(None, [stop.get("flag")]),
                                      design=stop.get("design", lambda description: None))
                    self.assertEqual(self.clips()["ANNA"], "mine.wav")
                    voices = self.read("voice_config.json")
                    self.write("voice_config.json", {**voices, "ANNA": choice or mine})
                    self.assertTrue(self.status()["compile_current"])
                    run = self.run_personas(self.ADVANCED, "--design-only", llm=False)
                    kept = name in ("preset", "clip", "alias")
                    self.assertEqual((run.code, run.llm, run.designs), (0, [], [] if kept else self.voice_of("ANNA")), run.output)
                    if kept:
                        self.assertEqual(self.read("voice_config.json")["ANNA"], choice)
                        # Named again, it gets a voice all the same, except an alias.
                        run = self.run_personas(self.ADVANCED, "--speakers", "ANNA")
                        self.assertEqual(len(run.designs), 0 if name == "alias" else 1, run.output)

    def test_an_alias_whose_voice_cannot_be_used_is_left_alone(self):
        """The user's alias: what is missing is the voice of the other speaker."""
        gone = {"type": "clone", "ref_audio": "gone.wav", "ref_text": "Gone."}
        for name, voices, reason in (
                ("not in the lines", {"ANNA": {"alias_of": "X"}, "X": gone}, "Check: ANNA uses the voice of X, and "),
                ("in no list", {"ANNA": {"alias_of": "X"}}, "Check: ANNA uses the voice of X, and "),
                ("a circle", {"ANNA": {"alias_of": "X"}, "X": {"alias_of": "ANNA"}}, "in a circle"),
                ("gets one now", {"ANNA": {"alias_of": "BORIS"}}, None)):
            for flags in ((), ("--speakers", "ANNA,BORIS"), ("--new-only",)):
                with self.subTest(name, flags=flags):
                    self.settings()
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(self.path("persona_progress.json"))
                    self.write("voice_config.json", voices)
                    run = self.run_personas(*flags)
                    self.assertEqual(run.code, 0)
                    self.assertNotIn("ANNA", run.llm)
                    self.assertIn("The voice of BORIS.", run.designs)
                    self.assertEqual(self.read("voice_config.json")["ANNA"], voices["ANNA"])
                    self.assertEqual([line for line in run.output.splitlines() if "ANNA" in line and "Check:" in line] != [],
                                     reason is not None, run.output)
                    self.assertIn(reason or "", run.output)

    def test_the_compiled_personas_stay_until_the_llm_answers(self):
        def other_model():
            self.settings(model="mistyped", **described)

        def edited():
            self.write("annotated_script.json", [{"speaker": s, "text": t.replace("late again", "early"), "instruct": ""}
                                                 for s, t in self.LINES])

        def state():
            return {name: data for name, data in project_files_of(self.root).items()
                    if name.startswith("persona_")}
        for described in ({}, {"narrator_voice_description": "Deep."}):
            for mode in ((), (self.ADVANCED,), (self.ADVANCED, "--discovery-only")):
                for change in (other_model, edited):
                    with self.subTest(described, mode=mode, change=change.__name__):
                        self.write("voice_config.json", {})
                        for name in ("persona_progress.json", "persona_lines.json"):
                            with contextlib.suppress(FileNotFoundError):
                                os.remove(self.path(name))
                        self.write("annotated_script.json", [{"speaker": s, "text": t, "instruct": ""} for s, t in self.LINES])
                        self.settings(**described)

                        def fails(description):
                            raise RuntimeError("no voice")
                        # The personas are there, the voices are not.
                        self.assertEqual(self.run_personas(*mode[:1], design=fails).code, 1)
                        before = state()
                        self.assertIn("persona_progress.json", before)
                        change()
                        run = self.run_personas(*mode, llm=False)
                        self.assertEqual(run.code, 1)
                        self.assertIn("no answer", run.llm)
                        self.assertEqual(state(), before)
                        self.assertIn("The personas of the last run are kept", run.output)
                        self.write("annotated_script.json", [{"speaker": s, "text": t, "instruct": ""} for s, t in self.LINES])
                        self.settings(**described)
                        run = self.run_personas(*mode[:1], llm=False)
                        self.assertEqual((run.code, run.llm), (0, []), run.output)
                        self.assertEqual(sorted(self.read("voice_config.json")), sorted(self.SPEAKERS))
                        # An answer of the LLM is the first of the new run: from there on a stop goes on with that one.
                        change()
                        self.assertEqual(self.run_personas(*mode).code, 0)
                        self.assertNotEqual(state(), before)
                        run = self.run_personas(*mode, llm=False)
                        self.assertEqual((run.code, run.llm), (0, []), run.output)

    def test_a_stop_loses_no_voice(self):
        """Stopped at every write of a run: the next one makes what is missing, and no voice twice. The files of an
        earlier run with another model go together."""
        def made(names=("persona_progress.json", "persona_refs/")):
            return {name: data for name, data in project_files_of(self.root).items() if name.startswith(names)}
        for mode, earlier in (((), False), ((self.ADVANCED,), False), ((), True), ((self.ADVANCED,), True)):
            stops = 0
            while True:
                for name in ("persona_progress.json", "persona_lines.json"):
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(self.path(name))
                self.write("voice_config.json", {})
                if earlier:
                    self.settings(model="earlier")
                    self.run_personas(self.ADVANCED, "--compile-only")
                    self.settings()
                before = made()
                write, left = utils.atomic_json_write, [stops]

                def stopped(data, path, *args, **kwargs):
                    if left[0] == 0:
                        raise KeyboardInterrupt
                    left[0] -= 1
                    return write(data, path, *args, **kwargs)
                try:
                    with mock.patch.object(generate_personas, "_atomic_json_write", stopped):
                        self.run_personas(*mode)
                    break
                except KeyboardInterrupt:
                    pass
                if earlier and made("persona_progress.json").items() <= before.items():
                    self.assertEqual(made(), before)
                kept = {s: v["ref_audio"] for s, v in self.read("voice_config.json").items()}
                run = self.run_personas(*mode)
                self.assertEqual((run.code, len(run.designs)), (0, 3 - len(kept)), run.output)
                self.assertEqual({s: self.clips()[s] for s in kept}, kept)
                self.assertEqual(self.status()["stage"], "designed")
                stops += 1
            self.assertGreater(stops, 8)

    def test_a_reply_without_a_description_is_asked_for_again(self):
        with mock.patch.object(self, "descriptions", {"ANNA": ""}):
            run = self.run_personas(self.ADVANCED, "--compile-only")
        self.assertIn("did not return a description for ANNA", run.output)
        self.assertTrue(self.status()["compile_current"])
        self.assertEqual(self.run_personas(self.ADVANCED, "--design-only", llm=False).code, 0)
        # It is good for one voice.
        self.assertFalse(self.status()["compile_current"])
        run = self.run_personas(self.ADVANCED, "--design-only", llm=False)
        self.assertEqual((run.code, run.llm, run.designs), (1, [], []))
        run = self.run_personas(self.ADVANCED)
        self.assertEqual((run.llm, run.designs), (["ANNA"], self.voice_of("ANNA")))

    def test_discovery_goes_on_where_it_stopped(self):
        discoveries = []
        real = generate_personas._chat

        def stops_after_two(client, *args, **kwargs):
            discoveries.append(kwargs["messages"][1]["content"])
            if len(discoveries) == 3:
                raise generate_personas.LLMUnavailableError("down")
            return real(client, *args, **kwargs)
        with mock.patch.object(generate_personas, "_chat", stops_after_two):
            self.assertEqual(self.run_personas(self.ADVANCED, "--batch-size", "1").code, 1)
        run = self.run_personas(self.ADVANCED, "--batch-size", "1", "--discovery-only")
        self.assertEqual(run.llm, ["discover"] * 1)      # 3 lines in the Editor's grouping
        # A speaker that is not in it gets a discovery of its own, the others keep theirs.
        self.write("persona_progress.json", {**(progress := self.read("persona_progress.json")), "discovery": {
            **progress["discovery"], "done": ["NARRATOR", "ANNA"]}})
        reference = generate_personas._load_character_ref(self.path("persona_refs"), "ANNA")
        self.assertEqual(self.run_personas(self.ADVANCED, "--discovery-only").llm, ["discover"])
        self.assertEqual(generate_personas._load_character_ref(self.path("persona_refs"), "ANNA"), reference)
        self.assertEqual(self.status()["stage"], "discovered")

    def test_a_clip_that_the_user_gives_a_voice_is_the_users(self):
        self.run_personas()
        _write_tone(self.path("mine.wav"))
        voice = self.read("voice_config.json")["ANNA"]
        card = {"type": "clone", "ref_text": voice["ref_text"], "seed": -1, "alias_of": None}
        self.assertEqual(self.save_voices({"ANNA": {**card, "ref_audio": voice["ref_audio"]}}).status_code, 200)
        self.assertEqual(self.read("voice_config.json")["ANNA"]["ref_design"], voice["ref_design"])
        self.assertEqual(self.save_voices({"ANNA": {**card, "ref_audio": "mine.wav"}}).status_code, 200)
        self.assertFalse({"ref_design", "ref_designer"} & set(self.read("voice_config.json")["ANNA"]))
        self.settings(tts={"voice_design_model": "other"})
        self.assertEqual(self.run_personas().designs, self.voice_of("NARRATOR", "BORIS"))
        self.assertEqual(self.clips()["ANNA"], "mine.wav")

    def test_a_design_only_run_names_the_speakers_without_a_persona(self):
        self.run_personas(self.ADVANCED, "--compile-only", "--speakers", "ANNA")
        self.assertFalse(self.status()["compile_current"])
        run = self.run_personas(self.ADVANCED, "--design-only")
        self.assertIn("stale (there is none for NARRATOR, BORIS): compile again", run.output)
        self.assertEqual(self.run_personas(self.ADVANCED, "--design-only", "--speakers", "ANNA").designs,
                         ["The voice of ANNA."])

    def test_a_partial_run_leaves_the_voices_alone(self):
        """It has no backup. The aliases it found are set when the voices are made."""
        self.write("annotated_script.json", [{"speaker": s, "text": t, "instruct": ""} for s, t in
                                             [*self.LINES, ("Anna.", "Sit down.")]])
        self.write("voice_config.json", _custom_voices("X"))
        for flag in ("--discovery-only", "--compile-only"):
            self.assertEqual(self.run_personas(self.ADVANCED, flag).code, 0)
            self.assertEqual(self.read("voice_config.json"), _custom_voices("X"))
            self.assertNotIn("ANNA", self.read("persona_progress.json")["speakers"])
        self.assertTrue(self.status()["compile_current"])
        # Only for a speaker that got no voice since.
        self.write("voice_config.json", _custom_voices("X", "ANNA"))
        with self.subTest("a voice since"):
            run = self.run_personas(self.ADVANCED, "--design-only", llm=False)
            self.assertEqual(run.code, 0, run.output)
            self.assertEqual(self.read("voice_config.json")["ANNA"], _custom_voices("ANNA")["ANNA"])
        self.write("voice_config.json", _custom_voices("X"))
        run = self.run_personas(self.ADVANCED, "--design-only")
        self.assertEqual((run.code, run.llm), (0, []), run.output)
        voices = self.read("voice_config.json")
        self.assertEqual(voices["ANNA"], {"alias_of": "Anna.", "alias_source": "spelling"})
        self.assertEqual(sorted(voices), ["ANNA", "Anna.", "BORIS", "NARRATOR", "X"])

    def test_files_of_the_stages_that_cannot_be_used(self):
        self.run_personas(self.ADVANCED, "--compile-only")
        for name in ("persona_lines.json", "persona_progress.json"):
            good = self.read(name)
            for content in ("{broken", "[1]"):
                with self.subTest(name, content=content):
                    with open(self.path(name), "w", encoding="utf-8") as f:
                        f.write(content)
                    reply = self.request("GET", "/api/personas/status")
                    self.assertEqual((reply.status_code, reply.json()["file"]), (409, name))
                    self.assertIn("or delete the file (deleting it loses only the compiled personas",
                                  reply.json()["detail"])
                    run = self.run_personas(self.ADVANCED)
                    self.assertEqual((run.code, run.llm, run.checks), (1, [], 0))
                    self.assertIn(f"Error: {name} is unreadable", run.output)
                    # A backup is made without it.
                    self.save("damaged", overwrite=True)
                    self.open("damaged")
                    self.assertFalse(os.path.exists(self.path(name)))
                    self.write(name, good)
        self.save("whole")
        for name in ("persona_lines.json", "persona_progress.json"):
            os.remove(self.path(name))
        self.open("whole")
        self.assertTrue(self.status()["compile_current"])

    def test_the_lines_digest_does_not_know_the_grouping(self):
        def digest(*lines):
            return persona_stages.lines_digest([{"speaker": s, "text": t} for s, t in lines])
        whole = digest(("A", "One two. Three."), ("B", "Four."))
        self.assertEqual(digest(("A", "One two."), ("", ""), ("A", "Three."), ("B", " Four. ")), whole)
        for other in ([("A", "One two. Three."), ("B", "Five.")], [("A", "One two."), ("B", "Three. Four.")],
                      [("A", "One two. Three."), ("C", "Four.")], [("B", "Four."), ("A", "One two. Three.")]):
            self.assertNotEqual(digest(*other), whole)


class ProjectRevisionTests(unittest.TestCase):
    CLIP = "voicelines/voiceline_u1_ВАЛЬДОР.wav"

    def setUp(self):
        self.root = self._temp_dir()
        self.config = os.path.join(self._temp_dir(), "config.json")
        self._write_json(self.config, {"language": "Russian"})
        incoming = os.path.join(self.root, "book")
        with open(incoming, "w", encoding="utf-8") as f:
            f.write("– Пора, – сказал Вальдор.\n")
        self.book = self._path(f"uploads/{utils.source_id(incoming)}/Книга.txt")
        os.makedirs(os.path.dirname(self.book))
        os.replace(incoming, self.book)
        self._write_json("state.json", {"input_file_path": self.book, "other": 1})
        self._write_json("annotated_script.json", [{"speaker": "ВАЛЬДОР", "text": "– Пора,", "instruct": ""},
                                                   {"speaker": "NARRATOR", "text": "– сказал Вальдор.", "instruct": ""}])
        self._write_json("chunks.json", [
            {"uid": "u1", "id": 0, "speaker": "ВАЛЬДОР", "text": "– Пора,", "instruct": "", "status": "done",
             "audio_path": self.CLIP, "pause_after": 0},
            {"uid": "u2", "id": 1, "speaker": "NARRATOR", "text": "– сказал Вальдор.", "instruct": "",
             "status": "pending", "audio_path": None}])
        self._write_json("voice_config.json", {"ВАЛЬДОР": {"type": "clone", "ref_audio": "clone_voices\\a.wav"},
                                               "ALIAS": {"type": "clone", "ref_audio": "clone_voices/a.wav"}})
        self._write_json("persona_refs/a.json", {"facts": ["a"]})
        self._write_json("script_progress.json", {"done": 1})
        self._write_json("text_check.json", {"source_id": "x", "discrepancies": []})
        self._write("cloned_audiobook.mp3", b"merged")
        self._write_wav(self.CLIP, 1000)
        self._write_wav("clone_voices/a.wav", 500)

    def _temp_dir(self):
        path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, path)
        return path

    def _path(self, rel):
        return os.path.join(self.root, *rel.split("/"))

    def _write(self, rel, data):
        """Replace a working file, as the app's writers do."""
        path = self._path(rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".new", "wb") as f:
            f.write(data)
        os.replace(path + ".new", path)

    def _write_wav(self, rel, level):
        buffer = io.BytesIO()
        sf.write(buffer, np.full(2400, level, dtype=np.int16), 24000, format="WAV")
        self._write(rel, buffer.getvalue())

    def _write_json(self, path, data):
        path = path if os.path.isabs(path) else self._path(path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        utils.atomic_json_write(data, path)

    def _read(self, path):
        with open(path if os.path.isabs(path) else self._path(path), "rb") as f:
            return f.read()

    def _snapshot(self):
        """{path: bytes} of every working file and the config."""
        files = {"config": self._read(self.config)}
        for folder, dirs, names in os.walk(self.root):
            if folder == self.root and project_store.REVISIONS_DIR in dirs:
                dirs.remove(project_store.REVISIONS_DIR)
            for name in names:
                path = os.path.join(folder, name)
                files[os.path.relpath(path, self.root).replace(os.sep, "/")] = self._read(path)
        return files

    def _saved(self, name, rel):
        return os.path.join(self.root, "projects", name, "files", *rel.split("/"))

    def _save(self, name="a", **kwargs):
        return project_store.save_revision(self.root, self.config, name, **kwargs)

    def _open(self, name="a", **kwargs):
        return project_store.open_revision(self.root, self.config, name, **kwargs)

    def _change_everything(self):
        chunks = json.loads(self._read("chunks.json"))
        chunks[0]["text"] = "Другой текст"
        self._write_json("chunks.json", chunks)
        self._write_json("voice_config.json", {})
        self._write_json(self.config, {"language": "English"})
        self._write("uploads/zzz/other.txt", b"other")
        self._write_json("state.json", {"input_file_path": self._path("uploads/zzz/other.txt")})
        self._write_wav(self.CLIP, 2000)
        self._write_wav("voicelines/voiceline_n_B.wav", 3000)
        os.remove(self._path("script_progress.json"))
        self._write_json("review_progress.json", {"done": 2})
        self._write_json("text_check.json", {"source_id": "y", "discrepancies": []})
        self._write_json("persona_refs/b.json", {})
        self._write("cloned_audiobook.mp3", b"merged again")
        self._write("audiobook.m4b", b"new output")

    def _project(self):
        """_snapshot without the other book, which Open leaves in uploads/."""
        return {rel: data for rel, data in self._snapshot().items() if not rel.startswith("uploads/zzz/")}

    def test_open_restores_every_project_file(self):
        before = self._snapshot()
        ref_mtime = os.stat(self._path("clone_voices/a.wav")).st_mtime_ns
        self._save()
        self._change_everything()
        self._write_wav("clone_voices/a.wav", 700)
        manifest = self._open()
        self.assertEqual(self._project(), before)
        self.assertEqual(os.stat(self._path("clone_voices/a.wav")).st_mtime_ns, ref_mtime)
        self.assertIsNone(project_store.interrupted_open(self.root))
        self.assertEqual([rel for rel in manifest["files"] if rel.endswith("a.wav")], ["clone_voices/a.wav"])
        self.assertEqual((manifest["left_files"], manifest["skipped_outputs"]), ([], []))
        self.assertEqual(self._read("uploads/zzz/other.txt"), b"other")

    def test_manifest_describes_the_project(self):
        self._write_json("chunks.json", json.loads(self._read("chunks.json")) + [
            {"uid": "u3", "id": 2, "speaker": "A", "text": "x", "audio_path": "voicelines/gone.wav"}])
        manifest = self._save("Моя Книга", reason="why")
        rel = os.path.relpath(self.book, self.root).replace(os.sep, "/")
        self.assertEqual({k: v for k, v in manifest.items() if k not in ("files", "saved_at")}, {
            "format": 1, "name": "моя_книга", "kind": "manual", "reason": "why",
            "state": {"input_file_path": rel, "other": 1},
            "source": {"name": "Книга.txt", "source_id": utils.source_id(self.book), "path": rel},
            "lines": 3, "clips": 1, "missing_clips": ["voicelines/gone.wav"], "outside": [],
            "damaged": [], "config": True})
        self.assertEqual(manifest["files"][self.CLIP], {"size": os.path.getsize(self._path(self.CLIP)), "link": True})
        self.assertEqual(manifest["files"]["chunks.json"], {
            "size": os.path.getsize(self._path("chunks.json")), "link": False,
            "sha256": utils.file_sha256(self._path("chunks.json"))})
        self.assertEqual(project_store.validate_revision(self.root, "моя_книга"), manifest)
        self.assertEqual(project_store.list_revisions(self.root), [
            {"name": "моя_книга", "kind": "manual", "reason": "why", "saved_at": manifest["saved_at"],
             "source_name": "Книга.txt", "lines": 3, "clips": 1}])

    def test_a_saved_state_file_the_app_does_not_have_is_ignored(self):
        self._save()
        manifest = json.loads(self._read("projects/a/manifest.json"))
        manifest["files"]["other.json"] = {"size": 2, "link": False, "sha256": hashlib.sha256(b"{}").hexdigest()}
        self._write_json("projects/a/manifest.json", manifest)
        self._write("other.json", b'{"mine": 1}')
        before = self._snapshot()
        for saved in (b"{}", b"damaged", None):
            with self.subTest(saved=saved):
                if saved is None:
                    os.remove(self._saved("a", "other.json"))
                else:
                    self._write("projects/a/files/other.json", saved)
                self._change_everything()
                self._open(backup=project_store.save_auto_revision(self.root, self.config, "x", protect="a"))
                self.assertEqual(self._project(), before)

    def test_a_saved_file_counts_in_any_case_of_its_name(self):
        """Windows opens chunks.json by the name Chunks.json."""
        self._save()
        manifest = json.loads(self._read("projects/a/manifest.json"))
        good = json.loads(json.dumps(manifest))
        for name in ("chunks.json", "voice_config.json", "text_check.json"):
            manifest["files"][name.title()] = manifest["files"].pop(name)
        self._write_json("projects/a/manifest.json", manifest)
        self.assertEqual(project_store.validate_revision(self.root, "a")["files"], good["files"])
        before = self._snapshot()
        self._change_everything()
        self._open()
        self.assertEqual(self._project(), before)
        # Such a file is checked like the others.
        self._write("projects/a/files/chunks.json", b"damaged")
        with self.assertRaises(project_store.RevisionError):
            self._open()

    def test_open_without_a_saved_file_removes_the_working_one(self):
        for rel in ("state.json", "chunks.json", "cloned_audiobook.mp3"):
            os.remove(self._path(rel))
        before = self._snapshot()
        self._save()
        self._write_json("state.json", {"input_file_path": self.book})
        self._write_json("chunks.json", [])
        self._write("cloned_audiobook.mp3", b"other")
        self._open()
        # No line names the clip, so it was not saved.
        del before[self.CLIP]
        self.assertEqual(self._snapshot(), before)

    def test_saved_clips_are_links_that_survive_a_re_render(self):
        self._save()
        old = self._read(self.CLIP)
        self.assertTrue(os.path.samefile(self._saved("a", self.CLIP), self._path(self.CLIP)))
        self._write_wav(self.CLIP, 2000)
        self.assertEqual(self._read(self._saved("a", self.CLIP)), old)

    def test_only_clips_and_outputs_are_links(self):
        # Reference clips can be rewritten in place, so a line's audio or a voice's clip
        # that is one of them is a copy.
        chunks = json.loads(self._read("chunks.json"))
        chunks[1]["audio_path"] = "designed_voices/x.wav"
        self._write_json("chunks.json", chunks)
        self._write_wav("designed_voices/x.wav", 10)
        self._write_wav("voicelines/ref.wav", 20)
        self._write_json("voice_config.json", {"A": {"ref_audio": "voicelines/ref.wav"}})
        files = self._save()["files"]
        self.assertEqual({rel for rel, entry in files.items() if entry["link"]}, {self.CLIP, "cloned_audiobook.mp3"})
        self.assertFalse(files["designed_voices/x.wav"]["link"] or files["voicelines/ref.wav"]["link"])
        before = self._snapshot()
        self._write_wav("voicelines/ref.wav", 30)
        self._open()
        self.assertEqual(self._snapshot(), before)

    def test_clip_named_in_another_case_is_kept(self):
        other_case = self.CLIP.replace("voiceline_u1_ВАЛЬДОР", "VOICELINE_u1_вальдор")
        if not os.path.exists(self._path(other_case)):
            self.skipTest("the file system tells upper and lower case apart")
        chunks = json.loads(self._read("chunks.json"))
        chunks[0]["audio_path"] = other_case
        self._write_json("chunks.json", chunks)
        before = self._snapshot()
        self.assertEqual(self._save()["clips"], 1)
        self.assertEqual(self._open()["left_files"], [])
        self.assertEqual(self._snapshot(), before)

    def test_text_check_takes_are_saved(self):
        self._write_wav("designed_voices/v.wav", 10)
        self._write_wav("designed_voices/takes/v_take1.wav", 20)
        self._write_json("voice_config.json", {"A": {"ref_audio": "designed_voices/v.wav", "ref_check": {
            "ref_audio": "designed_voices/v.wav",
            "takes": [{"audio": "designed_voices/takes/v_take1.wav"}, {"audio": "designed_voices/takes/gone.wav"}]}}})
        before = self._snapshot()
        self._save()
        shutil.rmtree(self._path("designed_voices"))
        self._open()
        self.assertEqual(self._snapshot(), before)

    def test_damaged_revision_changes_nothing(self):
        self._save()
        with open(self._saved("a", "chunks.json"), "wb") as f:
            f.write(b"[")
        os.remove(self._saved("a", self.CLIP))
        self._change_everything()
        before = self._snapshot()
        with self.assertRaises(project_store.RevisionError) as caught:
            self._open()
        self.assertEqual(sorted(caught.exception.problems), ["chunks.json: size differs", f"{self.CLIP}: missing"])
        self.assertEqual(self._snapshot(), before)
        self.assertIsNone(project_store.interrupted_open(self.root))

    def test_a_clip_that_was_edited_in_place_does_not_stop_the_open(self):
        """Another program wrote into the working clip, which the revision has a hard link to."""
        for how in (lambda f: f.truncate(50), lambda f: (f.seek(0, 2), f.write(b"more"))):
            self._save()
            with open(self._path(self.CLIP), "r+b") as f:
                how(f)
            opened = self._open()
            self.assertEqual((opened["changed_clips"], opened["left_files"], opened["skipped_outputs"]), (1, [], []))
            self.assertEqual(json.loads(self._read("chunks.json"))[0]["audio_path"], self.CLIP)
            self._write_wav(self.CLIP, 1000)
            project_store.delete_revision(self.root, "a")
        self._save()
        self.assertEqual(self._open()["changed_clips"], 0)
        os.remove(self._saved("a", self.CLIP))
        with self.assertRaises(project_store.RevisionError):
            self._open()

    def test_a_changed_clip_in_a_revision_without_lines(self):
        """A backup after Generate Script has the clips, and no chunks.json yet."""
        os.remove(self._path("chunks.json"))
        self._save(allow_damaged=True)
        with open(self._path(self.CLIP), "ab") as f:
            f.write(b"more")
        opened = self._open()
        self.assertEqual(opened["changed_clips"], 0)
        self.assertIsNone(project_store.interrupted_open(self.root))
        self.assertFalse(os.path.exists(self._path("chunks.json")))

    def test_the_lines_of_changed_clips_are_counted_before_anything_is_replaced(self):
        self._save()
        with open(self._path(self.CLIP), "ab") as f:
            f.write(b"more")
        self._write_json("voice_config.json", {"new": {}})
        with mock.patch.object(project_store, "_lines_with", side_effect=PermissionError(13, "in use")), \
                self.assertRaises(PermissionError):
            self._open()
        self.assertIsNone(project_store.interrupted_open(self.root))
        self.assertEqual(json.loads(self._read("voice_config.json")), {"new": {}})

    def test_every_kind_of_damage_is_named(self):
        self._save()
        manifest_path = os.path.join(self.root, "projects", "a", "manifest.json")
        saved = json.loads(self._read(manifest_path))
        text = self._read(self._saved("a", "voice_config.json"))
        with open(self._saved("a", "voice_config.json"), "wb") as f:
            f.write(b"x" * len(text))
        os.remove(os.path.join(self.root, "projects", "a", "config.json"))
        with self.assertRaises(project_store.RevisionError) as caught:
            project_store.validate_revision(self.root, "a")
        self.assertEqual(sorted(caught.exception.problems),
                         ["config.json: missing", "voice_config.json: content differs"])
        # A file that matches its manifest entry must still be usable.
        with open(self._saved("a", "voice_config.json"), "wb") as f:
            f.write(b"[]")
        saved["files"]["voice_config.json"].update(
            size=2, sha256=utils.file_sha256(self._saved("a", "voice_config.json")))
        self._write_json(manifest_path, saved)
        with self.assertRaises(project_store.RevisionError) as caught:
            project_store.validate_revision(self.root, "a")
        self.assertIn("voice_config.json: not valid JSON", caught.exception.problems)

    def test_interrupted_open_is_reported_and_open_again_succeeds(self):
        self._save()
        saved_chunks = self._read("chunks.json")
        chunks = json.loads(saved_chunks)
        chunks[0]["text"] = "Другой текст"
        self._write_json("chunks.json", chunks)
        self._write_wav(self.CLIP, 2000)
        with mock.patch.object(project_store, "_link_into_place", side_effect=PermissionError(13, "in use")), \
                self.assertRaises(PermissionError):
            self._open(backup="auto-x")
        journal = project_store.interrupted_open(self.root)
        self.assertEqual((journal["revision"], journal["backup"]), ("a", "auto-x"))
        self._open()
        self.assertIsNone(project_store.interrupted_open(self.root))
        self.assertEqual(self._read("chunks.json"), saved_chunks)

    def test_open_interrupted_at_any_step_can_be_repeated(self):
        """Fails the first, second, ... change an open makes, then opens again."""
        before = self._snapshot()
        self._save()
        steps = [(utils, "atomic_copy"), (utils, "atomic_json_write"), (project_store, "_link_into_place"),
                 (os, "remove")]
        remove = os.remove
        for failing in range(100):
            self._change_everything()
            count = 0

            def step(real):
                def call(*args, **kwargs):
                    nonlocal count
                    if real is remove and not os.path.exists(args[0]):
                        return real(*args, **kwargs)  # changes nothing
                    count += 1
                    if count == failing + 1:
                        raise PermissionError(13, "in use")
                    return real(*args, **kwargs)
                return call

            with contextlib.ExitStack() as patches:
                for owner, name in steps:
                    patches.enter_context(mock.patch.object(owner, name, step(getattr(owner, name))))
                try:
                    left = self._open(backup="auto-x")["left_files"]
                    interrupted = False
                except PermissionError:
                    interrupted = True
            with self.subTest(failing=failing):
                # Only the first change, writing the journal, may fail without leaving one.
                self.assertEqual(project_store.interrupted_open(self.root) is not None, interrupted and failing > 0)
                if count > failing and not interrupted:
                    self.assertEqual(len(left), 1)
                self.assertEqual(self._open()["left_files"], [])
                self.assertEqual(self._project(), before)
                self.assertIsNone(project_store.interrupted_open(self.root))
            if count <= failing:
                break
        self.assertGreater(failing, 15)

    def test_repeated_open_keeps_the_backup_of_the_complete_project(self):
        self._save()
        self._save("b")
        backup = project_store.save_auto_revision(self.root, self.config, "before opening a")
        self._write_wav(self.CLIP, 2000)
        for name in ("a", "b"):
            with mock.patch.object(project_store, "_link_into_place", side_effect=PermissionError(13, "in use")), \
                    self.assertRaises(PermissionError):
                self._open(name, backup=backup if name == "a" else "auto-of-a-half-opened-project")
            journal = project_store.interrupted_open(self.root)
            self.assertEqual((journal["revision"], journal["backup"]), (name, backup))
        for _ in range(project_store.AUTO_KEPT + 2):
            project_store.save_auto_revision(self.root, self.config, "x")
        self.assertIn(backup, [r["name"] for r in project_store.list_revisions(self.root)])

    def test_journal_with_invalid_content_still_lets_a_revision_open(self):
        self._save()
        for n in range(project_store.AUTO_KEPT + 1):
            os.makedirs(self._path(f"projects/auto-20000101-000000-{n:06d}"))
        saved = set(os.listdir(self._path("projects")))
        before = self._snapshot()
        for content in (b"{", b"[]", b'{"revision": ["a"], "backup": 5}', b'{"revision": "a", "backup": 5}'):
            with self.subTest(content=content):
                self._write(project_store.OPEN_JOURNAL, content)
                self.assertEqual(project_store.interrupted_open(self.root),
                                 {"revision": None, "backup": None, "started_at": None})
                # Which backups that open needs is unknown, so none is deleted.
                self.assertEqual(project_store.prune_auto_revisions(self.root), [])
                self._open(backup=project_store.save_auto_revision(self.root, self.config, "x"))
                self.assertLessEqual(saved, set(os.listdir(self._path("projects"))))
                self.assertEqual(self._snapshot(), before)

    def _journal_in_use(self, times):
        """Reading the journal fails `times` times, as while another process holds it."""
        left = [times]

        def opener(path, *args, **kwargs):
            if os.path.basename(path) == project_store.OPEN_JOURNAL and left[0]:
                left[0] -= 1
                raise PermissionError(13, "in use")
            return open(path, *args, **kwargs)

        patches = contextlib.ExitStack()
        patches.enter_context(mock.patch.object(utils, "open", opener, create=True))
        patches.enter_context(mock.patch("time.sleep"))
        return patches

    def test_journal_in_use_for_a_moment_keeps_its_backup(self):
        self._save()
        self._write_json(project_store.OPEN_JOURNAL, {"revision": "a", "backup": "first", "started_at": "x"})
        with self._journal_in_use(2):
            self.assertEqual(project_store.interrupted_open(self.root)["backup"], "first")
        with self._journal_in_use(2), \
                mock.patch.object(project_store, "_link_into_place", side_effect=PermissionError(13, "in use")):
            self._write_wav(self.CLIP, 2000)
            with self.assertRaises(PermissionError):
                self._open(backup="later")
        self.assertEqual(project_store.interrupted_open(self.root)["backup"], "first")

    def test_journal_that_stays_in_use_stops_an_open_and_the_pruning(self):
        self._save()
        for n in range(project_store.AUTO_KEPT + 1):
            os.makedirs(self._path(f"projects/auto-20000101-000000-{n:06d}"))
        self._write_json(project_store.OPEN_JOURNAL, {"revision": "a", "started_at": "x",
                                                      "backup": "auto-20000101-000000-000000"})
        self._change_everything()
        before = self._snapshot()
        with self._journal_in_use(10 ** 6):
            with self.assertRaises(PermissionError):
                project_store.interrupted_open(self.root)
            with self.assertRaises(PermissionError):
                self._open()
            project_store.save_auto_revision(self.root, self.config, "x")
        self.assertEqual(self._snapshot(), before)
        self.assertTrue(os.path.isdir(self._path("projects/auto-20000101-000000-000000")))

    def _open_after_a_backup(self, name):
        """Open `name` as the app does; returns (the backup's name, the files that Open
        deleted, those it overwrote) after checking that the backup holds them all."""
        before = self._snapshot()
        backup = project_store.save_auto_revision(self.root, self.config, "x", protect=name)
        self._open(name, backup=backup)
        after = self._snapshot()
        deleted = set(before) - set(after)
        overwritten = {rel for rel in set(before) & set(after) if after[rel] != before[rel]}
        # The manifest holds state.json, and config.json is beside it.
        for rel in (deleted | overwritten) - {"state.json", "config"}:
            self.assertEqual(self._read(self._saved(backup, rel)), before[rel], rel)
        return backup, deleted, overwritten

    def test_backup_holds_every_file_open_can_delete_or_overwrite(self):
        complete = {rel: self._read(rel) for rel in ("chunks.json", "voice_config.json", "state.json")}
        # Another book's project. The working project has files of these names too, which it does not name.
        shared = ["clone_voices/lib.wav", "designed_voices/line.wav", "voicelines/intro.mp3", "uploads/old/book.txt"]
        for rel in shared + ["clone_voices/same.wav"]:
            self._write(rel, b"theirs")
        self._write_json("voice_config.json", {"A": {"ref_audio": "clone_voices/lib.wav"},
                                               "B": {"ref_audio": "clone_voices/same.wav"}})
        self._write_json("state.json", {"input_file_path": self._path("uploads/old/book.txt")})
        self._write_json("chunks.json", [{"uid": str(n), "text": "x", "audio_path": rel}
                                         for n, rel in enumerate(shared[1:3])])
        self._save("other book")
        for rel in [*project_store.COPIED_FILES, "persona_refs/a.json", "cloned_audiobook.mp3", self.CLIP]:
            if rel != "annotated_script.json" and os.path.exists(self._path(rel)):
                os.remove(self._path(rel))
        os.remove(self._path("state.json"))
        self._save("almost empty")

        named = json.loads(complete["chunks.json"])
        other = [dict(named[0], audio_path="voicelines/other.wav"), named[1]]
        dotted = [dict(named[0], audio_path="voicelines/../" + self.CLIP), named[1]]
        for case, chunks, clips in (("intact", complete["chunks.json"], 1), ("absent", None, 0),
                                    ("damaged", b"{broken", 0), ("other clips", json.dumps(other).encode(), 0),
                                    ("dotted path", json.dumps(dotted).encode(), 0)):
            for name in ("almost_empty", "other_book"):
                with self.subTest(case, opened=name):
                    for rel in project_store.COPIED_FILES:
                        if not rel.endswith(".json"):
                            self._write(rel, b"cover")
                        elif rel != "annotated_script.json":
                            self._write_json(rel, {})
                    for rel, data in complete.items():
                        self._write(rel, data)
                    for rel in project_store.LINKED_OUTPUTS:
                        self._write(rel, rel.encode())
                    for rel in shared:
                        self._write(rel, b"mine")
                    self._write_json("persona_refs/a.json", {})
                    self._write_wav(self.CLIP, 1000)
                    self._write_wav("voicelines/voiceline_n_B.WAV", 2000)
                    if chunks is None:
                        os.remove(self._path("chunks.json"))
                    else:
                        self._write("chunks.json", chunks)
                    before = self._snapshot()

                    backup, deleted, overwritten = self._open_after_a_backup(name)
                    if name == "almost_empty":
                        self.assertGreaterEqual(len(deleted), len(project_store.COPIED_FILES) + 4)
                    else:
                        self.assertLessEqual(set(shared), overwritten)
                    with open(self._path(f"projects/{backup}/manifest.json"), encoding="utf-8") as f:
                        manifest = json.load(f)
                    self.assertEqual(manifest["clips"], clips)
                    self.assertNotIn("clone_voices/same.wav", manifest["files"])
                    if case == "damaged":
                        continue  # its bytes are kept, but it cannot be opened
                    self._open(backup)
                    self.assertEqual(self._snapshot(), before)

    def test_backup_does_not_need_a_usable_revision_to_protect(self):
        self._save()
        self._write("projects/x/manifest.json", b"{")
        os.remove(self._saved("a", "clone_voices/a.wav"))
        # Nothing outside the data root may be read into the backup either.
        outside = os.path.join(self._temp_dir(), "secret.txt")
        with open(outside, "wb") as f:
            f.write(b"secret")
        manifest = json.loads(self._read("projects/a/manifest.json"))
        manifest["files"][os.path.relpath(outside, self.root).replace(os.sep, "/")] = {"size": 1, "link": False}
        manifest["files"]["state.json"] = {"size": 1, "link": False}
        self._write_json("projects/a/manifest.json", manifest)
        self._write_json("voice_config.json", {})
        for name, holds in (("a", True), ("x", False), ("unknown", False), ("../uploads", False)):
            with self.subTest(name=name):
                backup = project_store.save_auto_revision(self.root, self.config, "x", protect=name)
                files = project_store.validate_revision(self.root, backup)["files"]
                self.assertEqual("clone_voices/a.wav" in files, holds)
                self.assertFalse([rel for rel in files if "secret" in rel or rel == "state.json"])

    def test_file_in_use_does_not_cost_the_overwrite_protection(self):
        self._save()
        self._write("clone_voices/a.wav", b"another clip")
        self._write_json("voice_config.json", {})
        for folder, _, names in list(os.walk(self._path("projects/a"))):
            for locked in (os.path.join(folder, name) for name in names):
                left = [1]

                def opener(path, *args, **kwargs):
                    if os.path.abspath(path) == locked and left[0]:
                        left[0] -= 1
                        raise PermissionError(13, "in use")
                    return open(path, *args, **kwargs)

                with self.subTest(locked=os.path.basename(locked)), mock.patch("time.sleep"), \
                        mock.patch.object(project_store, "open", opener, create=True), \
                        mock.patch.object(utils, "open", opener, create=True):
                    backup = project_store.save_auto_revision(self.root, self.config, "x", protect="a")
                    self.assertEqual(self._read(self._saved(backup, "clone_voices/a.wav")), b"another clip")

    def test_changed_or_missing_output_does_not_refuse_the_revision(self):
        self._write("audiobook.m4b", b"m4b")
        self._save()
        backup = project_store.save_auto_revision(self.root, self.config, "x")
        with open(self._path("cloned_audiobook.mp3"), "ab") as f:
            f.write(b"ID3")   # in place, so every revision that links the file changes too
        os.remove(self._saved("a", "audiobook.m4b"))
        before = self._snapshot()
        for name, skipped in (("a", ["cloned_audiobook.mp3", "audiobook.m4b"]), (backup, ["cloned_audiobook.mp3"])):
            with self.subTest(name=name):
                self._write("cloned_audiobook.mp3", b"another project's")
                self._write("audiobook.m4b", b"another project's")
                project_store.validate_revision(self.root, name)
                manifest = self._open(name)
                self.assertEqual((manifest["skipped_outputs"], manifest["left_files"]), (skipped, []))
                self.assertEqual(self._snapshot(), {
                    rel: data for rel, data in before.items() if rel not in skipped})
        os.remove(self._saved("a", self.CLIP))
        with self.assertRaises(project_store.RevisionError):
            self._open()

    def test_file_in_use_that_the_revision_lacks_is_left_and_listed(self):
        self._save()
        extra = "voicelines/voiceline_n_B.wav"
        self._write_wav(extra, 3000)
        real = os.remove

        def remove(path, *args, **kwargs):
            if os.path.basename(path) == os.path.basename(extra):
                raise PermissionError(13, "in use")
            real(path, *args, **kwargs)

        with mock.patch.object(project_store.os, "remove", remove):
            self.assertEqual(self._open()["left_files"], [extra])
        self.assertIsNone(project_store.interrupted_open(self.root))
        self.assertTrue(os.path.exists(self._path(extra)))

    def test_output_in_use_does_not_stop_an_open(self):
        self._write("audiobook.m4b", b"m4b")
        before = self._project()
        self._save()
        self._change_everything()
        self._write("cloned_audiobook.mp3", b"another book")
        self._write("audacity_export.zip", b"another book")
        held = [self._path(rel) for rel in ("cloned_audiobook.mp3", "audacity_export.zip")]
        link, remove = project_store._link_into_place, os.remove

        def refuse_held(real):
            def call(*args, **kwargs):
                if args[-1] in held:
                    raise PermissionError(13, "in use")
                return real(*args, **kwargs)
            return call

        with mock.patch.object(project_store, "_link_into_place", refuse_held(link)), \
                mock.patch.object(project_store.os, "remove", refuse_held(remove)):
            self.assertEqual(sorted(self._open()["left_files"]), ["audacity_export.zip", "cloned_audiobook.mp3"])
        self.assertIsNone(project_store.interrupted_open(self.root))
        self.assertEqual(self._project(), {**before, "cloned_audiobook.mp3": b"another book",
                                            "audacity_export.zip": b"another book"})
        self.assertEqual(self._open()["left_files"], [])
        self.assertEqual(self._project(), before)

    def test_failed_save_leaves_no_revision(self):
        with mock.patch.object(project_store.os, "link", side_effect=OSError(1, "not supported")), \
                self.assertRaises(project_store.RevisionError):
            self._save()
        folder = self._path("projects")
        self.assertEqual(os.listdir(folder) if os.path.isdir(folder) else [], [])

    def test_existing_name_needs_overwrite(self):
        self._save()
        with self.assertRaises(FileExistsError):
            self._save()
        self._write_json("chunks.json", json.loads(self._read("chunks.json"))[:1])
        self._save(overwrite=True)
        project_store.validate_revision(self.root, "a")
        self.assertEqual(self._read(self._saved("a", "chunks.json")), self._read("chunks.json"))
        self.assertEqual(os.listdir(self._path("projects")), ["a"])

    def test_failed_overwrite_keeps_the_saved_revision(self):
        self._save()
        saved = self._read("chunks.json")
        self._write_json("chunks.json", [])
        real = utils.replace_with_retries

        def replace(src, dest, max_retries):
            if os.path.basename(src).startswith(".tmp-"):
                raise PermissionError(13, "in use")
            real(src, dest, max_retries)

        with mock.patch.object(utils, "replace_with_retries", replace), self.assertRaises(PermissionError):
            self._save(overwrite=True)
        project_store.validate_revision(self.root, "a")
        self.assertEqual(self._read(self._saved("a", "chunks.json")), saved)
        self.assertEqual(os.listdir(self._path("projects")), ["a"])

    def _killed_overwrite(self, name):
        """Overwrite a revision in a process that dies between the two renames."""
        real, renames = utils.replace_with_retries, []

        def replace(src, dest, max_retries):
            if os.path.dirname(dest) == self._path("projects"):
                renames.append(dest)
                if len(renames) > 1:
                    raise SystemExit  # and no cleanup runs
            real(src, dest, max_retries)

        with mock.patch.object(utils, "replace_with_retries", replace), \
                mock.patch.object(project_store.shutil, "rmtree"), self.assertRaises(SystemExit):
            self._save(name, overwrite=True)

    def test_overwrite_killed_between_its_renames_is_undone_at_startup(self):
        self._save()
        saved = self._read("chunks.json")
        self._write_json("chunks.json", [])
        self._killed_overwrite("a")
        self.assertEqual(sorted(name[:5] for name in os.listdir(self._path("projects"))), [".old-", ".tmp-"])

        self.assertEqual(project_store.recover_interrupted_saves(self.root), ["a"])
        self.assertEqual(os.listdir(self._path("projects")), ["a"])
        project_store.validate_revision(self.root, "a")
        self.assertEqual(self._read(self._saved("a", "chunks.json")), saved)

    def test_killed_overwrite_of_a_folder_renamed_by_hand_is_undone(self):
        self._save()
        saved = self._read("chunks.json")
        os.rename(self._path("projects/a"), self._path("projects/b"))
        self._write_json("chunks.json", [])
        self._save()
        self._killed_overwrite("b")
        self.assertEqual(project_store.recover_interrupted_saves(self.root), ["b"])
        self.assertEqual(sorted(os.listdir(self._path("projects"))), ["a", "b"])
        self.assertEqual(self._read(self._saved("b", "chunks.json")), saved)
        self.assertEqual(self._read(self._saved("a", "chunks.json")), self._read("chunks.json"))

    def _replaced(self, name, ids):
        """Make projects/.old-<id>-<name> for each id, saved in this order; the text of the
        only line in each is its id."""
        for id_ in ids:
            self._write_json("chunks.json", [{"uid": "u", "text": id_}])
            self._save("work")
            os.rename(self._path("projects/work"), self._path(f"projects/.old-{id_}-{name}"))

    def _saved_text(self, name):
        return json.loads(self._read(self._saved(name, "chunks.json")))[0]["text"]

    def test_newest_of_several_replaced_revisions_is_brought_back(self):
        for ids in (["00000000", "ffffffff"], ["ffffffff", "00000000"]):
            with self.subTest(ids=ids):
                self._replaced("a", ids)
                self.assertEqual(project_store.recover_interrupted_saves(self.root), ["a"])
                self.assertEqual(os.listdir(self._path("projects")), ["a"])
                self.assertEqual(self._saved_text("a"), ids[-1])
                project_store.delete_revision(self.root, "a")

    def test_replaced_revision_is_removed_only_for_a_newer_one(self):
        # The newer of two could not be brought back at the last startup, and the older one was.
        self._replaced("a", ["00000000", "ffffffff"])
        os.rename(self._path("projects/.old-00000000-a"), self._path("projects/a"))
        restored = project_store.recover_interrupted_saves(self.root)
        self.assertEqual(sorted(os.listdir(self._path("projects"))), ["a", *restored])
        self.assertRegex(restored[0], r"^recovered-[0-9a-f]{8}$")
        self.assertEqual([self._saved_text(name) for name in ("a", *restored)], ["00000000", "ffffffff"])

    def test_leftovers_of_killed_work_are_removed_only_at_startup(self):
        self._save()
        self._save("b")
        copies = [f"projects/{name}" for name in (".old-00000000-a", f".tmp-{'1' * 32}", f".tmp-{'2' * 32}___",
                                                  ".deleted-33333333")]
        for rel in copies:
            shutil.copytree(self._path("projects/a"), self._path(rel))
        os.remove(self._path(copies[1] + "/manifest.json"))
        temps = [f"{rel}.tmp-{'4' * 32}" for rel in (self.CLIP, "cloned_audiobook.mp3")]
        others = ["voicelines/notes.tmp-1", f"notes.txt.tmp-{'4' * 32}"]
        for rel in temps + others:
            self._write(rel, b"x")
        before = self._snapshot()

        self._save("c")
        project_store.list_revisions(self.root)
        self._open("c")
        self.assertTrue(all(os.path.exists(self._path(rel)) for rel in copies + temps))

        self.assertEqual(project_store.recover_interrupted_saves(self.root), [])
        self.assertEqual(sorted(os.listdir(self._path("projects"))), ["a", "b", "c"])
        for name in "abc":
            project_store.validate_revision(self.root, name)
        self.assertEqual(self._snapshot(), {rel: data for rel, data in before.items() if rel not in temps})
        self.assertEqual(project_store.recover_interrupted_saves(self._temp_dir()), [])

    def test_replaced_revision_that_cannot_be_judged_is_brought_back(self):
        self._save()
        for old, damage, name in ((".old-00000000-free", b"{", "free"), (".old-00000000-gone", None, "gone"),
                                  (".old-00000000-a", b"{", "recovered-"), (".old-1", b"", "recovered-"),
                                  (".old-00000000-.hidden", b"", "recovered-")):
            with self.subTest(old=old):
                shutil.copytree(self._path("projects/a"), self._path(f"projects/{old}"))
                if damage is None:
                    os.remove(self._path(f"projects/{old}/manifest.json"))
                elif damage:
                    self._write(f"projects/{old}/manifest.json", damage)
                restored = project_store.recover_interrupted_saves(self.root)
                self.assertEqual(len(restored), 1)
                self.assertTrue(restored[0].startswith(name))
                self.assertTrue(os.path.isfile(self._saved(restored[0], self.CLIP)))
        project_store.validate_revision(self.root, "a")
        self.assertTrue(os.path.exists(self.book))

    def test_auto_revisions_keep_the_newest(self):
        self._save("keep")
        os.makedirs(self._path("projects/auto-renamed by hand"))
        names = [project_store.save_auto_revision(self.root, self.config, "x") for _ in range(12)]
        self.assertEqual(sorted(set(names)), names)
        listed = project_store.list_revisions(self.root)
        self.assertEqual([r["name"] for r in listed], names[:1:-1] + ["keep", "auto-renamed by hand"])
        self.assertEqual({r.get("kind") for r in listed[:10]}, {"auto"})

    def test_backup_before_opening_the_oldest_backup_keeps_it(self):
        saved = self._read("chunks.json")
        oldest = project_store.save_auto_revision(self.root, self.config, "x")
        self._write_json("chunks.json", [])
        for _ in range(project_store.AUTO_KEPT - 1):
            project_store.save_auto_revision(self.root, self.config, "x")
        backup = project_store.save_auto_revision(self.root, self.config, "before opening", protect=oldest)
        self._open(oldest, backup=backup)
        self.assertEqual(self._read("chunks.json"), saved)
        # It is protected only for that call.
        project_store.save_auto_revision(self.root, self.config, "x")
        self.assertNotIn(oldest, [r["name"] for r in project_store.list_revisions(self.root)])

    def test_new_auto_revision_is_kept_when_the_clock_went_back(self):
        for n in range(10):
            os.makedirs(self._path(f"projects/auto-29991231-00000{n}-000000"))
        name = project_store.save_auto_revision(self.root, self.config, "x")
        project_store.validate_revision(self.root, name)

    def test_manual_name_rules(self):
        self.assertEqual(project_store.sanitize_name("Повелитель Человечества"), "повелитель_человечества")
        self.assertEqual(project_store.sanitize_name("../x"), "x")
        for name in ("auto-x", "!!"):
            with self.subTest(name=name), self.assertRaises(project_store.RevisionError):
                self._save(name)

    def test_empty_data_root_has_nothing_to_save(self):
        root = self._temp_dir()
        self.assertFalse(project_store.has_work(root))
        self.assertTrue(project_store.has_work(self.root))
        with self.assertRaises(project_store.RevisionError):
            project_store.save_revision(root, self.config, "a")
        self.assertEqual(os.listdir(root), [])
        self.assertEqual(project_store.list_revisions(root), [])

    def test_any_file_open_would_delete_is_work(self):
        for rel in ("voice_config.json", "voicelines/x.wav", "voicelines/X.WAV", *project_store.LINKED_OUTPUTS,
                    "state.json", "persona_refs/a.json"):
            with self.subTest(rel):
                self.root = self._temp_dir()
                os.makedirs(self._path("voicelines"))
                self._write("uploads/x/book.txt", b"book")
                self.assertFalse(project_store.has_work(self.root))
                self._write(rel, b"{}")
                self.assertTrue(project_store.has_work(self.root))
                before = self._snapshot()
                self._open(project_store.save_auto_revision(self.root, self.config, "x"))
                self.assertEqual(self._snapshot(), before)

    def test_reference_outside_the_data_root_is_refused(self):
        outside = os.path.join(self._temp_dir(), "other.wav")
        with open(outside, "wb") as f:
            f.write(b"x")
        voices = self._read("voice_config.json")
        for path in (outside, "../other.wav", "clone_voices/../../other.wav"):
            with self.subTest(voice=path):
                self._write_json("voice_config.json", {"СТРАЖ": {"ref_audio": path}})
                with self.assertRaisesRegex(project_store.RevisionError, "СТРАЖ"):
                    self._save()
        self._write("voice_config.json", voices)
        with self.subTest("book"):
            self._write_json("state.json", {"input_file_path": outside})
            with self.assertRaisesRegex(project_store.RevisionError, "other.wav"):
                self._save()
        self.assertEqual(os.listdir(self._path("projects")), [])

    def test_backup_leaves_files_outside_the_data_root_alone(self):
        folder = self._temp_dir()
        outside = {name: os.path.join(folder, name) for name in ("ref.wav", "Книга.txt", "clip.wav")}
        for path in outside.values():
            with open(path, "wb") as f:
                f.write(b"old")
        self._write_json("voice_config.json", {"СТРАЖ": {"ref_audio": outside["ref.wav"]},
                                               "A": {"ref_audio": outside["ref.wav"]},
                                               "B": {"ref_audio": "../other.wav"},
                                               "ВАЛЬДОР": {"ref_audio": "clone_voices/a.wav"}})
        self._write_json("state.json", {"input_file_path": outside["Книга.txt"], "other": 1})
        chunks = json.loads(self._read("chunks.json"))
        chunks[1]["audio_path"] = outside["clip.wav"]
        self._write_json("chunks.json", chunks)
        before = self._snapshot()

        name = project_store.save_auto_revision(self.root, self.config, "x")
        manifest = project_store.validate_revision(self.root, name)
        self.assertEqual(sorted(manifest["outside"]), sorted([*outside.values(), "../other.wav"]))
        self.assertEqual((manifest["source"], manifest["damaged"], manifest["missing_clips"], manifest["clips"]),
                         (None, [], [], 1))
        self.assertIn("clone_voices/a.wav", manifest["files"])
        self.assertNotIn(b"old", [self._read(os.path.join(at, file)) for at, _, files in
                                  os.walk(self._path("projects")) for file in files])

        self._change_everything()
        for path in outside.values():
            with open(path, "wb") as f:
                f.write(b"new")
        os.remove(outside["clip.wav"])
        self._open(name)
        self.assertEqual(self._project(), before)  # with state.json and voice_config.json as they were
        self.assertEqual(sorted(os.listdir(folder)), ["ref.wav", "Книга.txt"])
        self.assertEqual({self._read(os.path.join(folder, file)) for file in os.listdir(folder)}, {b"new"})

    def test_backup_of_a_damaged_project_keeps_its_bytes(self):
        self._write("chunks.json", b"{broken")
        with self.assertRaisesRegex(project_store.RevisionError, "chunks.json"):
            self._save()
        name = project_store.save_auto_revision(self.root, self.config, "x")
        self.assertEqual(self._read(self._saved(name, "chunks.json")), b"{broken")
        self.assertTrue(os.path.samefile(self._saved(name, self.CLIP), self._path(self.CLIP)))
        with self.assertRaises(project_store.RevisionError) as caught:
            project_store.validate_revision(self.root, name)
        self.assertEqual(caught.exception.problems, ["chunks.json: saved damaged"])

    def test_a_revision_leaves_a_damaged_text_check_out(self):
        self._save()
        for content in (b"{broken", b"[]"):
            for save in (lambda: self._save("b", overwrite=True)["name"],
                         lambda: project_store.save_auto_revision(self.root, self.config, "x"),
                         # Opening "a" would replace the damaged file.
                         lambda: project_store.save_auto_revision(self.root, self.config, "x", protect="a")):
                with self.subTest(content=content):
                    self._write("text_check.json", content)
                    before = self._snapshot()
                    name = save()
                    manifest = self._open(name)
                    self.assertEqual(manifest["damaged"], [])
                    self.assertEqual(self._snapshot(), {rel: data for rel, data in before.items()
                                                        if rel != "text_check.json"})

    def test_damaged_config_is_kept_but_does_not_lock_the_backup(self):
        for content in (b"{broken", b'{"tts": []}'):
            with self.subTest(content=content):
                with open(self.config, "wb") as f:
                    f.write(content)
                with self.assertRaisesRegex(project_store.RevisionError, "config.json is unreadable.*or fix the file"):
                    self._save()
                self.assertEqual([r for r in project_store.list_revisions(self.root) if r["kind"] == "manual"], [])
                name = project_store.save_auto_revision(self.root, self.config, "x")
                copy = os.path.join(self.root, "projects", name, "config.json")
                self.assertEqual(self._read(copy), content)
                self.assertEqual(project_store.validate_revision(self.root, name)["damaged"], ["config.json"])
                before = self._project()
                self._change_everything()
                opened = self._open(name)
                self.assertIs(opened["config_damaged"], True)
                after = self._project()
                self.assertEqual(json.loads(after.pop("config")), {"language": "English"})
                del before["config"]
                self.assertEqual(after, before)

    def test_saved_config_that_was_damaged_later_refuses_the_revision(self):
        self._save()
        copy = os.path.join(self.root, "projects", "a", "config.json")
        for content in (b"{broken", b"[]"):
            with open(copy, "wb") as f:
                f.write(content)
            with self.assertRaises(project_store.RevisionError) as caught:
                self._open()
            self.assertEqual(caught.exception.problems, ["config.json: not valid JSON"])

    def test_damaged_state_is_kept_as_it_is(self):
        self._write("state.json", b"{broken")
        manifest = self._save("a", allow_damaged=True)
        self.assertEqual((manifest["state"], manifest["source"], manifest["damaged"]), (None, None, ["state.json"]))
        self.assertEqual(self._read(self._saved("a", "state.json")), b"{broken")

    def test_damaged_revision_is_listed(self):
        self._write("projects/x/manifest.json", b"{")
        self._write("projects/y/manifest.json", b'{"format": 1, "saved_at": 5}')
        self._write("projects/.tmp-1/manifest.json", b"{")
        self._save()
        listed = project_store.list_revisions(self.root)
        self.assertEqual(listed[0]["name"], "a")
        self.assertEqual([(r["name"], sorted(r)) for r in listed[1:]],
                         [("y", ["damaged", "name"]), ("x", ["damaged", "name"])])
        with self.assertRaises(project_store.RevisionError):
            self._open("x")

    def test_names_cannot_leave_the_projects_folder(self):
        self._save()
        before = self._snapshot()
        for name in ("", ".", "..", "../uploads", "a/..", "a/../../uploads", "a\\..\\..\\uploads", "a/files", "a ", "a.",
                     self._path("uploads"), ".tmp-1", "unknown"):
            for action in (self._open, lambda n: project_store.delete_revision(self.root, n),
                           lambda n: project_store.validate_revision(self.root, n)):
                with self.subTest(name=name), self.assertRaises(FileNotFoundError):
                    action(name)
        self.assertEqual(self._snapshot(), before)
        project_store.validate_revision(self.root, "a")

    def test_manifest_paths_cannot_leave_the_data_root(self):
        self._save("b")
        self._save()
        manifest_path = os.path.join(self.root, "projects", "a", "manifest.json")
        good = json.loads(self._read(manifest_path))
        outside = os.path.join(self._temp_dir(), "victim.txt")
        with open(outside, "wb") as f:
            f.write(b"x")
        entry = good["files"]["voice_config.json"]
        cases = [{"files": {**good["files"], rel: entry}} for rel in (
            "../victim.txt", "voicelines/../../victim.txt", outside, outside.replace("\\", "/"), "/victim.txt", "",
            ".", "persona_refs/..", "persona_refs\\x.json", "projects/b/manifest.json", project_store.OPEN_JOURNAL)]
        cases += [{"state": {"input_file_path": path}} for path in ("../victim.txt", outside)]
        cases.append({"files": {**good["files"], "voice_config.json": {**entry, "link": True}}})
        self._change_everything()
        before = self._snapshot()
        for case in cases:
            with self.subTest(case=str(case)[-80:]):
                self._write_json(manifest_path, {**good, **case})
                with self.assertRaises(project_store.RevisionError) as caught:
                    self._open()
                self.assertEqual(len(caught.exception.problems), 1)
                self.assertEqual(self._snapshot(), before)
                with open(outside, "rb") as f:
                    self.assertEqual(f.read(), b"x")
        project_store.validate_revision(self.root, "b")

    def test_delete_removes_only_the_revision(self):
        self._save()
        self._save("b")
        before = self._snapshot()
        project_store.delete_revision(self.root, "a")
        self.assertEqual(os.listdir(self._path("projects")), ["b"])
        self.assertEqual(self._snapshot(), before)
        project_store.validate_revision(self.root, "b")
        with self.assertRaises(FileNotFoundError):
            project_store.delete_revision(self.root, "a")


class ClipCheckRenderTests(unittest.TestCase):
    """Render bookkeeping of clip checks, with a fake speech recognizer."""
    LINES = ["The first line is fine.", "Second line ends early. It loses this sentence.",
             "The third line is fine."]

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.cfg = os.path.join(self.root, "config.json")
        self._config(check_clips=True)
        env = mock.patch.dict(os.environ, {"ALEXANDRIA_CONFIG_PATH": self.cfg, "ALEXANDRIA_DATA_DIR": self.root})
        env.start()
        self.addCleanup(env.stop)
        utils.atomic_json_write(_custom_voices(*"ABC"), os.path.join(self.root, "voice_config.json"))
        with open(os.path.join(self.root, "annotated_script.json"), "w", encoding="utf-8") as f:
            json.dump([{"speaker": s, "text": t, "instruct": ""} for s, t in zip("ABC", self.LINES)], f)
        self.pm = project.ProjectManager(self.root)
        self.pm.engine = _RecordingEngine()
        self.bad_checks_left = 0   # checks of line 2 that fail before it passes
        self.same_heard = False    # every failed check of line 2 hears the same words
        self.wholes = []           # the `whole` flag of every check
        self.pm.clip_checker = clip_check.ClipChecker(self.pm._apply_check_result, check_fn=self._check)
        self.pm.load_chunks()

    def _config(self, language="English", **tts):
        with open(self.cfg, "w", encoding="utf-8") as f:
            json.dump({"language": language, "tts": tts}, f)

    def _check(self, path, text, language, whole):
        self.wholes.append(whole)
        if text == self.LINES[1] and self.bad_checks_left:
            self.bad_checks_left -= 1
            # Each take of a line is heard differently, unless same_heard is set.
            heard = "Second line ends early." if self.same_heard else f"Second line ends {'early ' * len(self.wholes)}"
            return False, heard, "ends early"
        return True, text, ""

    def _render(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.pm.render_with_checks(uids_at(self.pm, [0, 1, 2]), lambda idx: self.pm.generate_chunks_batch(idx, 3), 3, log=lambda msg: None)

    def test_line_by_line_engine_gets_each_line_checked_while_its_batch_renders(self):
        checked_before_next = []

        def after_item(index):
            deadline = time.time() + 2
            while len(self.wholes) <= len(checked_before_next) and time.time() < deadline:
                time.sleep(0.01)
            checked_before_next.append(len(self.wholes))
        self.pm.engine.line_by_line = True
        self.pm.engine.after_item = after_item
        self.bad_checks_left = 1
        result = self._render()
        self.assertEqual(checked_before_next[:3], [1, 2, 3])
        self.assertEqual(result["check_failed"], [])
        chunks = self.pm.load_chunks()
        self.assertEqual([(c["status"], c["check"]["ok"]) for c in chunks], [("done", True)] * 3)
        self.assertEqual(self.pm._unsaved_clips, {})

    def test_line_that_ends_early_is_rendered_again_after_the_others(self):
        self.bad_checks_left = 2
        result = self._render()
        self.assertEqual(result["check_failed"], [])
        self.assertEqual([texts for texts, _ in self.pm.engine.calls],
                         [self.LINES, [self.LINES[1]], [self.LINES[1]]])
        self.assertEqual([seeds for _, seeds in self.pm.engine.calls[1:]], [{"retry"}] * (len(self.pm.engine.calls) - 1))
        chunks = self.pm.load_chunks()
        self.assertEqual([c["status"] for c in chunks], ["done"] * 3)
        self.assertEqual(len({c["clip_version"] for c in chunks}), 3)

    def test_retries_leave_a_line_whose_voice_has_no_route_any_more(self):
        for case, voice in {"unassigned": None, "unknown type": {"type": "robot"},
                            "unresolved alias": {"alias_of": "GHOST"}}.items():
            with self.subTest(case):
                utils.atomic_json_write(_custom_voices(*"ABC"), self.pm.voice_config_path)
                change_lines(self.pm, {c["uid"]: {"status": "pending"} for c in self.pm.load_chunks()})
                self.pm.engine = _RecordingEngine()
                self.bad_checks_left = 9

                def check(*args):
                    ok = self._check(*args)
                    if not ok[0]:
                        utils.atomic_json_write({**_custom_voices("A", "C"), **({"B": voice} if voice else {})},
                                                self.pm.voice_config_path)
                    return ok
                self.pm.clip_checker = clip_check.ClipChecker(self.pm._apply_check_result, check_fn=check)
                self._render()
                self.assertEqual([t for texts, _ in self.pm.engine.calls for t in texts], self.LINES)
                row = self.pm.refresh_stale()[1]
                self.assertEqual((row["status"], row["error"]), ("pending", None))

    def test_retries_batch_the_lines_as_the_settings_say(self):
        _write_tone(os.path.join(self.root, "ref.wav"))
        utils.atomic_json_write({**_custom_voices("A", "C"), "B": {"type": "clone", "ref_audio": "ref.wav", "ref_text": "B."}},
                                self.pm.voice_config_path)
        first, second, third = self.LINES
        for grouped, order in ((True, [first, third, second]), (False, [first, second, third])):
            with self.subTest(grouped=grouped):
                self._config(batch_group_by_type=grouped)
                self.pm.engine = _RecordingEngine()
                results = iter([(False, "Something else.", "ends early")] * 3 + [(True, "", "")] * 3)
                self.pm.clip_checker = clip_check.ClipChecker(
                    self.pm._apply_check_result, check_fn=lambda path, text, language, whole: next(results))
                self._render()
                self.assertEqual([texts for texts, _ in self.pm.engine.calls], [order, order])

    def test_check_results_reach_readers_at_once_and_the_file_in_one_write(self):
        release = threading.Event()

        def check(path, text, language, whole):
            release.wait(5)
            return True, text, ""

        self.pm.clip_checker = clip_check.ClipChecker(self.pm._apply_check_result, check_fn=check)
        with contextlib.redirect_stdout(io.StringIO()):
            self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
            self.assertEqual(self.pm.clip_checker.pending(), 3)
            tag = self.pm.chunks_tag()
            with mock.patch.object(project, "atomic_json_write", wraps=project.atomic_json_write) as write:
                release.set()
                self.pm.clip_checker.wait()
            self.assertEqual(self.pm.clip_checker.pending(), 0)
            self.assertEqual(write.call_count, 0)
            # Not in the file yet, but in every read and in the Editor's tag.
            with open(self.pm.chunks_path, encoding="utf-8") as f:
                self.assertEqual([c["status"] for c in json.load(f)], ["checking"] * 3)
            self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["done"] * 3)
            self.assertNotEqual(self.pm.chunks_tag(), tag)
            with mock.patch.object(project, "atomic_json_write", wraps=project.atomic_json_write) as write:
                self.pm.save_check_results()
            self.assertEqual(write.call_count, 1)
        with open(self.pm.chunks_path, encoding="utf-8") as f:
            self.assertEqual([c["status"] for c in json.load(f)], ["done"] * 3)
        self.assertEqual((self.pm._unsaved_checks, self.pm._save_timer), ({}, None))

    def test_checks_run_on_the_configured_cpu_threads(self):
        for threads, expected in ((0, []), (2, [2, 2, 2])):
            self._config(check_clips=True, check_threads=threads)
            self.pm.load_chunks()
            with mock.patch.object(ref_check, "set_cpu_threads") as set_threads:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.pm.generate_chunks_batch(uids_at(self.pm, [0, 1, 2]), 3)
                    self.pm.clip_checker.wait()
            self.assertEqual([c.args[0] for c in set_threads.call_args_list], expected)

    def test_line_heard_the_same_way_twice_is_not_rendered_again(self):
        self.bad_checks_left, self.same_heard = 4, True
        logs = []
        with contextlib.redirect_stdout(io.StringIO()):
            result = self.pm.render_with_checks(uids_at(self.pm, [0, 1, 2]), lambda idx: self.pm.generate_chunks_batch(idx, 3), 3, log=logs.append)
        # The first retry heard what the first take did: no second retry, no halves.
        self.assertEqual([texts for texts, _ in self.pm.engine.calls], [self.LINES, [self.LINES[1]]])
        self.assertEqual(result["check_failed"], uids_at(self.pm, [1]))
        self.assertTrue(any("failed twice with the same transcript" in line and "#2" in line for line in logs))

    def test_line_that_a_retry_could_not_render_is_told_apart(self):
        """The server stops before the retry: the reason is that, not what was heard."""
        self.bad_checks_left, self.same_heard = 99, True
        render, logs = self.pm.engine.generate_batch, []

        def generate_batch(chunks, *args, **kwargs):
            if not self.pm.engine.calls:
                return render(chunks, *args, **kwargs)
            self.pm.engine.calls.append(([c["request"].text for c in chunks], {"retry"}))
            return {"completed": [], "failed": [(c["uid"], "Drama 3 is not reachable: start it") for c in chunks]}
        with mock.patch.object(self.pm.engine, "generate_batch", generate_batch), \
                contextlib.redirect_stdout(io.StringIO()):
            result = self.pm.render_with_checks(uids_at(self.pm, [0, 1, 2]), lambda idx: self.pm.generate_chunks_batch(idx, 3), 3, log=logs.append)
        self.assertEqual([texts for texts, _ in self.pm.engine.calls], [self.LINES, [self.LINES[1]]])
        self.assertEqual(result["check_failed"], uids_at(self.pm, [1]))   # it still has the clip that failed the check
        self.assertFalse([line for line in logs if "same transcript" in line])
        self.assertEqual(len([line for line in logs if "start it" in line and "#2" in line]), 1, logs)

    def test_retry_follows_the_line_when_a_row_is_deleted_during_the_render(self):
        self.bad_checks_left = 1

        def first_pass(idx):
            result = self.pm.generate_chunks_batch(idx, 3)
            self.pm.delete_chunk(uid_at(self.pm, 0))   # the Editor deletes a row above while the render runs
            return result

        with contextlib.redirect_stdout(io.StringIO()):
            result = self.pm.render_with_checks(uids_at(self.pm, [1, 2]), first_pass, 3, log=lambda msg: None)
        self.assertEqual([texts for texts, _ in self.pm.engine.calls],
                         [self.LINES[1:], [self.LINES[1]]])
        self.assertEqual(result["check_failed"], [])

    def test_rerendered_clip_gets_a_new_version(self):
        self._render()
        before = self.pm.load_chunks()[0]
        with contextlib.redirect_stdout(io.StringIO()):
            self.pm.generate_chunks_batch(uids_at(self.pm, [0]), 1)
        after = self.pm.load_chunks()[0]
        self.assertNotEqual(after["clip_version"], before["clip_version"])
        self.assertEqual([os.path.exists(os.path.join(self.root, c["audio_path"])) for c in (before, after)], [False, True])

    def test_result_for_a_replaced_clip_is_not_stored_on_the_new_one(self):
        started, release = threading.Event(), threading.Event()
        verdicts = iter([(False, "Second line ends early.", "ends early"), (True, self.LINES[1], "")])

        def check(path, text, language, whole):
            verdict = next(verdicts)
            if not verdict[0]:   # the first clip is still being heard when the line is rendered again
                started.set()
                release.wait(5)
            return verdict

        self.pm.clip_checker = clip_check.ClipChecker(self.pm._apply_check_result, check_fn=check)
        with contextlib.redirect_stdout(io.StringIO()):
            self.pm.generate_chunk_audio(uid_at(self.pm, 1))
            self.assertTrue(started.wait(5))
            self.pm.generate_chunk_audio(uid_at(self.pm, 1))   # the Editor renders the line again
            release.set()
            self.pm.clip_checker.wait()
        chunk = self.pm.load_chunks()[1]
        self.assertEqual((chunk["status"], chunk["check"]["ok"]), ("done", True))

    def test_line_that_always_ends_early_blocks_export_until_accepted(self):
        self.bad_checks_left = 99
        result = self._render()
        self.assertEqual(result["check_failed"], uids_at(self.pm, [1]))
        self.assertEqual(self.pm.engine.calls[-1][0], ["Second line ends early.", "It loses this sentence."])
        self.assertEqual(len(self.pm.engine.calls), 4)   # first pass + 3 retries, the last in halves
        self.assertEqual([why for _, why in self.pm.export_plan()[1]], ["ends early"])
        version = self.pm.load_chunks()[1]["clip_version"]
        review, error = self.pm.clip_review(uid_at(self.pm, 1))
        self.assertIsNone(error)
        self.assertTrue(review["can_accept"])
        self.assertEqual([s for _, s in review["line"]], ["same"] * 4 + ["missing"] * 4)
        chunk, error = self.pm.accept_clip(uid_at(self.pm, 1))
        self.assertIsNone(error)
        self.assertEqual((chunk["status"], chunk["check"]["accepted"]), ("done", True))
        self.assertEqual(chunk["clip_version"], version)   # same clip: the Editor keeps its player
        self.assertFalse(self.pm.clip_review(uid_at(self.pm, 1))[0]["can_accept"])
        self.assertEqual(self.pm.export_plan()[1], [])
        self.assertIsNotNone(self.pm.accept_clip(uid_at(self.pm, 0))[1])   # nothing to accept on a line that passed

    def _drama3_voices(self):
        """Give every speaker a clone voice."""
        with open(os.path.join(self.root, "ref.wav"), "wb") as f:
            f.write(b"x")
        utils.atomic_json_write({s: {"type": "clone", "ref_audio": "ref.wav", "ref_text": "Ref."} for s in "ABC"},
                                self.pm.voice_config_path)

    def test_drama3_clips_get_the_whole_line_check(self):
        self._config(check_clips=True, clone_engine="drama3")
        self._drama3_voices()
        self.bad_checks_left = 99
        self._render()
        self.assertTrue(self.wholes)
        self.assertTrue(all(self.wholes))
        self.assertEqual([why for _, why in self.pm.export_plan()[1]], ["ends early"])

    def test_reason_of_a_failed_check_is_kept(self):
        def check(path, text, language, whole):
            return (False, text, "repeats words") if text == self.LINES[1] else (True, text, "")

        self.pm.clip_checker = clip_check.ClipChecker(self.pm._apply_check_result, check_fn=check)
        self._render()
        self.assertEqual(self.pm.load_chunks()[1]["check"]["reason"], "repeats words")
        self.assertEqual([why for _, why in self.pm.export_plan()[1]], ["repeats words"])

    def test_drama3_clips_are_not_checked_when_the_switch_is_off(self):
        self._config(check_clips=False, clone_engine="drama3")
        self._drama3_voices()
        self._render()
        self.assertEqual(self.wholes, [])
        self.assertTrue(all(c["status"] == "done" for c in self.pm.load_chunks()))

    def test_existing_clips_are_checked_once(self):
        self._config(check_clips=False)
        self._render()
        self.assertEqual([c.get("check") for c in self.pm.load_chunks()], [None] * 3)
        self._config(check_clips=True)
        self.bad_checks_left = 1
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.pm.check_existing_clips(), {"checked": 3, "failed": uids_at(self.pm, [1]), "stopped": False})
            self.assertEqual(self.pm.check_existing_clips(), {"checked": 0, "failed": [], "stopped": False})
        self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["done", "error", "done"])

    def _damage(self, name):
        """Damage config.json or voice_config.json now; returns a function that repairs it."""
        path = os.path.join(self.root, name)
        with open(path, "rb") as f:
            good = f.read()
        with open(path, "w", encoding="utf-8") as f:
            f.write("{broken")

        def repair():
            with open(path, "wb") as f:
                f.write(good)
        return repair

    def _assert_all_done(self, pm=None):
        """Every line keeps the clip that was rendered, checked, and is current with the repaired settings."""
        chunks = (pm or self.pm).refresh_stale()
        self.assertEqual([(c["status"], c["check"]["ok"]) for c in chunks], [("done", True)] * 3)
        self.assertTrue(all(os.path.exists(os.path.join(self.root, c["audio_path"])) for c in chunks))

    def test_settings_damaged_during_a_render_lose_nothing(self):
        real = _Engine.generate_voice
        fast = lambda idx: self.pm.generate_chunks_batch(idx, 1)
        for name in ("config.json", "voice_config.json"):
            for how in ("batch", "line by line", "one batch"):
                self.pm.engine.line_by_line = how == "line by line"
                repairs = []

                def generate_voice(engine, *args):
                    if not repairs:   # while the first line renders
                        repairs.append(self._damage(name))
                    return real(engine, *args)

                render = (lambda idx: self.pm.generate_chunks_batch(idx, 3)) if how != "batch" else fast
                with self.subTest(file=name, how=how), mock.patch.object(_Engine, "generate_voice", generate_voice), \
                        contextlib.redirect_stdout(io.StringIO()):
                    result = self.pm.render_with_checks(uids_at(self.pm, [0, 1, 2]), render, 3, log=lambda msg: None)
                    self.assertEqual((len(result["completed"]), result["failed"], result["check_failed"]), (3, [], []))
                    self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["done"] * 3)
                    repairs[0]()
                    self._assert_all_done()

    def test_settings_damaged_while_a_single_line_renders(self):
        real = _Engine.generate_voice
        for name in ("config.json", "voice_config.json"):
            repairs = []

            def generate_voice(engine, *args):
                repairs.append(self._damage(name))
                return real(engine, *args)

            for index in range(3):
                with self.subTest(file=name, index=index), \
                        mock.patch.object(_Engine, "generate_voice", generate_voice), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(self.pm.generate_chunk_audio(uid_at(self.pm, index))[0], project.RENDERED)
                    self.pm.clip_checker.wait()
                    repairs.pop()()
            self._assert_all_done()

    def test_failed_batch_leaves_the_line_that_another_render_works_on(self):
        rendering, finish, real = threading.Event(), threading.Event(), _Engine.generate_voice

        def generate_voice(engine, *args):
            rendering.set()
            finish.wait(5)
            return real(engine, *args)

        def failing_batch(uids):
            with mock.patch.object(self.pm.engine, "generate_batch", side_effect=MemoryError("in use")):
                self.pm.generate_chunks_batch(uids, 1)

        self._config(check_clips=False)
        with mock.patch.object(_Engine, "generate_voice", generate_voice), \
                contextlib.redirect_stdout(io.StringIO()):
            single = threading.Thread(target=self.pm.generate_chunk_audio, args=(uid_at(self.pm, 1),))
            single.start()
            self.assertTrue(rendering.wait(5))
            with self.assertRaises(MemoryError):
                self.pm.render_with_checks(uids_at(self.pm, [0, 1, 2]), failing_batch, 3, log=lambda msg: None)
            during = [c["status"] for c in self.pm.load_chunks()]
            finish.set()
            single.join()
            self.assertEqual(during, ["pending", "generating", "pending"])
            self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["pending", "done", "pending"])
            # Once that render has ended, the line is free again.
            with self.assertRaises(MemoryError):
                self.pm.render_with_checks(uids_at(self.pm, [0, 1, 2]), failing_batch, 3, log=lambda msg: None)
        self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["pending"] * 3)

    def test_settings_damaged_before_a_retry_end_the_render(self):
        self.bad_checks_left = 99

        def first_pass(idx):
            result = self.pm.generate_chunks_batch(idx, 3)
            self.pm.clip_checker.wait()
            self._damage("config.json")
            return result

        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(utils.ProjectFileError):
            self.pm.render_with_checks(uids_at(self.pm, [0, 1, 2]), first_pass, 3, log=lambda msg: None)
        self.assertEqual([c["status"] for c in self.pm.load_chunks()], ["done", "error", "done"])
        self.assertEqual(self.pm.clip_checker.pending(), 0)

    def test_settings_damaged_while_existing_clips_are_checked(self):
        self._config(check_clips=False)
        self._render()
        self._config(check_clips=True)
        real, repairs = project.atomic_json_write, []

        def write(data, path, *args, **kwargs):
            real(data, path, *args, **kwargs)
            if not repairs and any(c["status"] == "checking" for c in data):   # right after the lines are marked
                repairs.append(self._damage("config.json"))

        with mock.patch.object(project, "atomic_json_write", write), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.pm.check_existing_clips(), {"checked": 3, "failed": [], "stopped": False})
        repairs[0]()
        self._assert_all_done()

    def test_line_comes_back_only_when_the_settings_can_be_read(self):
        pm = self._restart_with_unfinished_checks([0])
        deleted, after, before = pm.delete_chunk(uid_at(pm, 0))
        repair = self._damage("config.json")
        self.assertRaises(utils.ProjectFileError, pm.restore_chunk, after, deleted)
        self.assertEqual(pm.load_chunks(), before)
        repair()
        pm.restore_chunk(after, deleted)
        pm.clip_checker.wait()
        self._assert_all_done(pm)

    def _restart_with_unfinished_checks(self, rows):
        """Leave `rows` "checking" as a stopped app does, then start a new ProjectManager
        (a new app session with an empty check queue) and return it."""
        self._render()
        chunks = self.pm.load_chunks()
        change_lines(self.pm, {chunks[i]["uid"]: {"status": "checking", "check": None} for i in rows})
        self.wholes.clear()
        pm = project.ProjectManager(self.root)
        pm.clip_checker = clip_check.ClipChecker(pm._apply_check_result, check_fn=self._check)
        return pm

    def test_checks_left_by_an_earlier_session_are_queued_again(self):
        pm = self._restart_with_unfinished_checks([0, 1])
        self.bad_checks_left = 1
        self.assertEqual(pm.resume_interrupted_checks(), 2)
        pm.clip_checker.wait()
        self.assertEqual([c["status"] for c in pm.load_chunks()], ["done", "error", "done"])
        self.assertEqual(len(self.wholes), 2)

    def test_unfinished_checks_wait_for_damaged_voice_settings(self):
        """With Drama 3 the voice decides what a check hears; the lines wait until it is known."""
        pm = self._restart_with_unfinished_checks([0, 1, 2])
        repair = self._damage("voice_config.json")
        with contextlib.redirect_stdout(io.StringIO()) as log:
            self.assertEqual(pm.resume_interrupted_checks(), 0)
        self.assertIn("voice_config.json", log.getvalue())
        self.assertEqual([c["status"] for c in pm.load_chunks()], ["checking"] * 3)
        self.assertRaises(utils.ProjectFileError, pm.refresh_stale)
        pm.update_chunk(uid_at(pm, 2), {"pause_after": 5})   # still waits
        deleted, after, _ = pm.delete_chunk(uid_at(pm, 0))
        with contextlib.redirect_stdout(io.StringIO()):
            pm.restore_chunk(after, deleted)
        self.assertEqual((pm.load_chunks()[0]["status"], pm.clip_checker.pending(), self.wholes), ("checking", 0, []))
        repair()
        # A new clip of the line is not the one that waits.
        change_lines(pm, {pm.load_chunks()[2]["uid"]: {"clip_version": "new"}})
        for _ in range(2):
            pm.refresh_stale()
            pm.clip_checker.wait()
            self.assertEqual([c["status"] for c in pm.load_chunks()], ["done", "done", "checking"])
            self.assertEqual(len(self.wholes), 2)

    def test_unfinished_checks_need_no_voices_when_all_are_checked_alike(self):
        pm = self._restart_with_unfinished_checks([0, 1])
        self._config(clone_engine="qwen")
        repair = self._damage("voice_config.json")
        self.assertEqual(pm.resume_interrupted_checks(), 2)
        pm.clip_checker.wait()
        self.assertEqual(self.wholes, [False, False])
        repair()
        self.assertEqual([c["check"]["ok"] for c in pm.load_chunks()], [True] * 3)

    def test_unfinished_checks_wait_for_damaged_settings(self):
        pm = self._restart_with_unfinished_checks([0, 1])
        repair = self._damage("config.json")
        self.assertRaises(utils.ProjectFileError, pm.resume_interrupted_checks)
        repair()
        pm.refresh_stale()
        pm.clip_checker.wait()
        self._assert_all_done(pm)

    def test_line_deleted_while_it_is_checked_is_checked_when_it_comes_back(self):
        for enabled, checks in ((True, 1), (False, 0)):
            with self.subTest(enabled=enabled):
                pm = self._restart_with_unfinished_checks([0])
                self._config(check_clips=enabled)
                deleted, after, _ = pm.delete_chunk(uid_at(pm, 0))
                pm.restore_chunk(after, deleted)
                pm.clip_checker.wait()
                self.assertEqual([c["status"] for c in pm.load_chunks()], ["done"] * 3)
                self.assertEqual(len(self.wholes), checks)

    def test_unfinished_checks_are_dropped_when_checks_are_off(self):
        pm = self._restart_with_unfinished_checks([0])
        self._config(check_clips=False)
        self.assertEqual(pm.resume_interrupted_checks(), 0)
        self.assertEqual([c["status"] for c in pm.load_chunks()], ["done"] * 3)
        self.assertEqual(self.wholes, [])


if __name__ == "__main__":
    unittest.main()
