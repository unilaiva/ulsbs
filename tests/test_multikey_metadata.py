# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Public multikey layer identities, finalized sidecar JSON, and physical UI anchors."""

from __future__ import annotations

import io
import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import pikepdf

from ulsbs.songdb import build_song_database

from test_pdf_transposition_layers import (
    PdfStructure, pdf_command,
    rendered_pages, words_and_geometry,
)
from test_tex_integration import compile_fixture


def compile_with_manifest(name: str, **kwargs) -> tuple[str, bytes, dict]:
    """Return PDF and finalized sidecar separately; a missing sidecar is a failure."""
    filename = f"{name}.ulsbs-multikey.json"
    artifacts = {filename: None}
    output, pdf = compile_fixture(name, artifacts=artifacts, **kwargs)
    if artifacts[filename] is None:
        raise AssertionError("Successful multikey compile did not finalize its sidecar")
    return output, pdf, json.loads(artifacts[filename])


def layer_page_dependencies(pdf) -> dict[str, list[int]]:
    """Independent oracle: follow shipped BDCs and invoked forms, not resources."""
    pages = {}

    def record(group, index):
        groups = group.get('/OCGs', [group])
        if not isinstance(groups, (list, pikepdf.Array)):
            groups = [groups]
        for ocg in groups:
            name = str(ocg.get('/Name', ''))
            if name.startswith('ulsbs:transpose:v1:'):
                pages.setdefault(name.rsplit(':t', 1)[0], set()).add(index)

    def visit(stream, resources, index):
        properties = resources.get('/Properties', {})
        for operands, operator in pikepdf.parse_content_stream(stream):
            if str(operator) == 'BDC' and str(operands[0]) == '/OC':
                group = operands[1]
                record(properties[group] if isinstance(group, pikepdf.Name) else group, index)
            elif str(operator) == 'Do':
                graphic = resources['/XObject'][operands[0]]
                if '/OC' in graphic:
                    record(graphic.OC, index)
                if graphic.get('/Subtype') == '/Form':
                    visit(graphic, graphic.get('/Resources', resources), index)

    for index, page in enumerate(pdf.pages):
        visit(page, page.Resources, index)
    return {prefix: sorted(indices) for prefix, indices in pages.items()}


INLINE_KEY_SOURCE = rb"""\providecommand{\ulPdfTranspositionLayers}{%s}
\documentclass{ulsbs-songbook}
\ulIncludeOnlySongIds{modal=D#}
\begin{document}
\begin{ulSongs}{}
\beginsong{Modal}[id={modal},key={Ddor}]
\beginverse
\[Dm/F]Modal
\endverse
\endsong
\end{ulSongs}
\end{document}
"""


@unittest.skipUnless(shutil.which("lualatex"), "LuaLaTeX unavailable")
class StructuredKeyIntegrationTests(unittest.TestCase):
    def test_selection_export_reads_compiled_key_without_changing_options(self) -> None:
        filename = "multikey-metadata.tex"
        psv_name = "multikey-metadata.ulsbs.psv"
        source = INLINE_KEY_SOURCE % b"false"
        artifacts = {psv_name: None}
        compile_fixture("multikey-metadata", multikey=False, passes=2,
                        files={filename: source}, artifacts=artifacts)
        with TemporaryDirectory() as temporary:
            main, psv = Path(temporary) / filename, Path(temporary) / psv_name
            main.write_bytes(source)
            psv.write_bytes(artifacts[psv_name])
            data = build_song_database(main, [], ulsbs_psv_file=psv)
        song, = json.loads(data.to_json())["songs_without_chapter"]
        self.assertEqual(song["options"]["key"], "Ddor")
        self.assertEqual(song["effective_key"], "D\u266fdor")
        self.assertEqual(song["key_info"], dict(declared_mode="dorian", tonic_pc=3,
                                                tonic_fifths=9, signature_fifths=7))

    @unittest.skipUnless(shutil.which("qpdf") and shutil.which("pdftoppm"), "PDF tools unavailable")
    def test_inline_selection_key_sets_the_default_layer_and_offsets(self) -> None:
        name = "multikey-metadata"
        filename = f"{name}.tex"
        source = INLINE_KEY_SOURCE % b"true"
        _, pdf, envelope = compile_with_manifest(
            name, passes=2, files={filename: source})
        song, = envelope["multikey_info"]["songs"]
        self.assertEqual(song["key_labels"][:2], ["D\u266fdor", "Edor"])
        self.assertEqual(song["tonic_fifths_by_offset"][:2], [9, 4])
        authored = (source.replace(b"modal=D#", b"modal").replace(b"key={Ddor}", b"key={D#dor}")
                    .replace(b"[Dm/F]", b"[D#m/F#]"))
        _, baseline = compile_fixture(name, passes=2, files={filename: authored})
        initial = rendered_pages(pdf)
        self.assertEqual(initial, rendered_pages(baseline))
        self.assertNotEqual(initial, rendered_pages(PdfStructure(pdf).selected_pdf(pdf, {1: 1})))


class MultikeyMetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if any(shutil.which(tool) is None for tool in ("lualatex", "qpdf", "pdftotext", "pdftoppm")):
            raise unittest.SkipTest("PDF integration tools unavailable")
        cls.artifacts = {"multikey-metadata.ulsbs-multikey.json": None}
        cls.output, cls.pdf = compile_fixture("multikey-metadata", passes=3, artifacts=cls.artifacts)
        cls.ordinary_artifacts = {"multikey-metadata.ulsbs-multikey.json": None}
        cls.ordinary_output, cls.ordinary = compile_fixture(
            "multikey-metadata", passes=3, multikey=False, artifacts=cls.ordinary_artifacts,
        )
        _, cls.hidden, cls.hidden_envelope = compile_with_manifest(
            "multikey-metadata", passes=3, preamble="\\def\\ulPdfTranspositionLayerUi{hidden}\n",
        )
        cls.envelope = json.loads(cls.artifacts["multikey-metadata.ulsbs-multikey.json"])
        cls.info = cls.envelope["multikey_info"]
        cls.songs = cls.info["songs"]

    def test_manifest_has_explicit_multikey_labels_and_correct_original_keys(self) -> None:
        self.assertEqual(set(self.envelope), {"has_multikey_info", "multikey_info"})
        self.assertIs(self.envelope["has_multikey_info"], True)
        self.assertEqual(self.info["schema_version"], 2)
        self.assertEqual(self.info["layer_protocol"], "ulsbs:transpose:v1")
        self.assertEqual(self.info["coordinate_space"], "pdf-user-space")
        self.assertEqual([song["song_id"] for song in self.songs], [
            "repeat-song", "repeat-song", "no-key", "repeat-song",
        ])
        self.assertEqual([song["original_key"] for song in self.songs], ["Am", "C#m", None, "G&"])
        self.assertEqual(self.songs[0]["key_labels"], [
            "Am", "B♭m", "Bm", "Cm", "C♯m", "Dm", "D♯m", "Em", "Fm", "F♯m", "Gm", "G♯m",
        ])
        self.assertEqual(self.songs[1]["key_labels"][:2], ["C♯m", "Dm"])
        self.assertEqual(self.songs[3]["key_labels"][:2], ["G♭", "G"])
        self.assertIsNone(self.songs[2]["key_labels"])

    def test_manifest_resolves_exact_tonics_and_omits_unknown_key_data(self) -> None:
        self.assertEqual(self.songs[0]["key_info"], dict(declared_mode="minor", tonic_pc=9,
                                                        tonic_fifths=3, signature_fifths=0))
        self.assertEqual(self.songs[0]["tonic_fifths_by_offset"],
                         [3, -2, 5, 0, 7, 2, 9, 4, -1, 6, 1, 8])
        self.assertEqual(self.songs[3]["key_info"], dict(declared_mode="major", tonic_pc=6,
                                                        tonic_fifths=-6, signature_fifths=-6))
        self.assertEqual(self.songs[3]["tonic_fifths_by_offset"][0], -6)
        self.assertNotIn("key_info", self.songs[2])
        self.assertNotIn("tonic_fifths_by_offset", self.songs[2])

    def test_repeated_ids_get_independent_families_without_printed_number_dependence(self) -> None:
        structure = PdfStructure(self.pdf)
        prefixes = [song["layer_prefix"] for song in self.songs]
        self.assertEqual(prefixes[:4], [
            "ulsbs:transpose:v1:id:repeat-song",
            "ulsbs:transpose:v1:id:repeat-song:o02",
            "ulsbs:transpose:v1:id:no-key",
            "ulsbs:transpose:v1:id:repeat-song:o03",
        ])
        self.assertEqual([song["occurrence"] for song in self.songs], [1, 2, 1, 3])
        self.assertEqual(set(structure.names.values()), {
            f"{prefix}:t{offset:02d}" for prefix in prefixes for offset in range(12)
        })
        groups = structure.resolve(structure.config["/RBGroups"])
        self.assertEqual(len(groups), 4)
        self.assertEqual({len(structure.resolve(group)) for group in groups}, {12})
        selected = structure.selected_pdf(self.pdf, {1: 5, 2: 2})
        selected_structure = PdfStructure(selected)
        on = {selected_structure.names[ref] for ref in selected_structure.config["/ON"]}
        self.assertIn(prefixes[0] + ":t05", on)
        self.assertIn(prefixes[1] + ":t02", on)
        self.assertIn(prefixes[3] + ":t00", on)

    def assert_no_embedded_json(self, data: bytes) -> None:
        """Check PDF metadata and attachment channels without scanning graphics."""
        with pikepdf.open(io.BytesIO(data)) as pdf:
            # Inspect metadata channels, not arbitrary font or drawing bytes.
            payloads = [str(value).encode() for _, value in pdf.docinfo.items()]
            for obj in pdf.objects:
                if isinstance(obj, pikepdf.Stream):
                    self.assertNotEqual(obj.get('/Type'), '/EmbeddedFile')
                    if obj.get('/Type') == '/Metadata' or obj.get('/Subtype') == '/XML':
                        payloads.append(obj.read_bytes())
                elif isinstance(obj, pikepdf.Dictionary):
                    self.assertNotIn('/EmbeddedFiles', obj)
                    self.assertNotIn('/AF', obj)
            for payload in payloads:
                for marker in (b'ulsbs:multikey', b'urn:ulsbs:multikey',
                               b'has_multikey_info', b'multikey_info'):
                    self.assertNotIn(marker, payload)
                try:
                    value = json.loads(payload)
                except (ValueError, UnicodeDecodeError):
                    continue
                self.assertNotIsInstance(value, (dict, list))

    def test_json_is_only_in_the_finalized_compile_sidecar(self) -> None:
        for data in (self.pdf, self.ordinary, self.hidden):
            self.assert_no_embedded_json(data)
        self.assertIsNone(self.ordinary_artifacts["multikey-metadata.ulsbs-multikey.json"])

    def test_existing_standard_xmp_and_info_are_preserved(self) -> None:
        """Sidecar finalization leaves standard metadata, even escaped names, intact."""
        xmp = (
            '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:rights>Fixture attribution and rights</dc:rights>'
            '</rdf:Description></rdf:RDF></x:xmpmeta>'
        )
        for name in ('"/Metadata"', '"/Meta" .. string.char(35) .. "64ata"'):
            with self.subTest(catalog_name=name):
                _, data, envelope = compile_with_manifest(
                    'multikey-metadata', passes=3, preamble=(
                        r'\AtBeginDocument{\hypersetup{pdftitle={Preserved title},'
                        r'pdfauthor={Fixture author},pdfsubject={Required attribution},'
                        r'pdfkeywords={Ordinary keywords}}\directlua{'
                        'local object = pdf.immediateobj("stream", '
                        # Avoid TeX parameter tokens inside the hook definition.
                        + '[[' + xmp.replace('#', ']] .. string.char(35) .. [[') + ']], '
                        '"/Type /Metadata /Subtype /XML"); '
                        'pdf.setcatalog((pdf.getcatalog() or "") .. " " .. '
                        + name + ' .. " " .. object .. " 0 R")}}\n'
                    ),
                )
                self.assertEqual(envelope, self.envelope)
                with pikepdf.open(io.BytesIO(data)) as pdf:
                    self.assertEqual(pdf.Root.Metadata.read_bytes(), xmp.encode())
                    for key, value in {
                        '/Title': 'Preserved title', '/Author': 'Fixture author',
                        '/Subject': 'Required attribution', '/Keywords': 'Ordinary keywords',
                    }.items():
                        self.assertEqual(str(pdf.docinfo[key]), value)
                self.assert_no_embedded_json(data)
                pdf_command(data, ["qpdf", "--check", "{pdf}"])

    def test_shipout_anchors_use_physical_pages_and_exist_without_any_tags(self) -> None:
        self.assertEqual([song["page_index"] for song in self.songs], [1, 2, 3, 4])
        words = words_and_geometry(self.pdf)
        pages = {word[0]: (float(word[2]), float(word[3])) for word in words if word[1] == "page"}
        for song in self.songs:
            width, height = pages[song["page_index"]]
            x, y = song["anchor"]["x"], song["anchor"]["y"]
            self.assertTrue(0 < x < width)
            self.assertTrue(0 < y < height)
        # Printed page/song numbers reset at every header. The header-edge anchor
        # remains even without badges; hidden/absent samples no longer run style
        # hooks just to manufacture the same vertical extent as visible badges.
        first = self.songs[0]["anchor"]
        for song in self.songs[1:]:
            self.assertAlmostEqual(song["anchor"]["x"], first["x"], places=3)
        for song in (self.songs[1], self.songs[3]):
            self.assertAlmostEqual(song["anchor"]["y"], first["y"], places=3)
        empty = self.songs[2]["anchor"]
        self.assertTrue(0 < first["y"] - empty["y"] < 10)
        empty_title = next(word for word in words if word[0] == 3 and word[1] == "Empty")
        self.assertLess(abs(empty["y"] - (pages[3][1] - empty_title[3])), 20)
        phase = next(word for word in words if word[0] == 1 and word[1] == "I")
        height = pages[1][1]
        self.assertGreater(first["x"], phase[4])
        self.assertTrue(0 <= first["y"] - (height - phase[3]) < 10)

    def test_visible_content_is_marked_only_for_shipped_annotations(self) -> None:
        self.assertEqual([song["has_transposable_content"] for song in self.songs], [
            True, True, True, True,
        ])
        structure = PdfStructure(self.pdf)
        self.assertEqual(len(structure.layers), 48)
        self.assertNotIn('hidden-song', json.dumps(self.envelope))
        self.assertNotIn("Missing ID", json.dumps(self.envelope))
        self.assertIn("skipping multikey layers", " ".join(self.output.split()))

    def test_layer_pages_match_shipped_pdf_content(self) -> None:
        with pikepdf.open(io.BytesIO(self.pdf)) as pdf:
            self.assertEqual(layer_page_dependencies(pdf), {
                song['layer_prefix']: song['layer_page_indices'] for song in self.songs
            })
        self.assertEqual([song['layer_page_indices'] for song in self.songs], [[1], [2], [3], [4]])

    def test_page_union_includes_hidden_reused_boxes_not_headers_or_page_ranges(self) -> None:
        _, data, envelope = compile_with_manifest('multikey-pages', passes=3)
        self.assert_no_embedded_json(data)
        songs = envelope['multikey_info']['songs']
        self.assertEqual([song['song_id'] for song in songs], ['shared', 'shared'])
        self.assertEqual([song['page_index'] for song in songs], [1, 1])
        self.assertEqual([song['layer_page_indices'] for song in songs], [[1, 3, 4, 5], [1]])
        with pikepdf.open(io.BytesIO(data)) as pdf:
            self.assertEqual(layer_page_dependencies(pdf), {
                song['layer_prefix']: song['layer_page_indices'] for song in songs
            })
        names = set(PdfStructure(data).names.values())
        self.assertFalse(any('lyrics-only' in name for name in names))

    def test_reusable_pdf_forms_fail_instead_of_claiming_exact_page_dependencies(self) -> None:
        # Form serialization executes its late Lua only once, not per placement.
        # Test immediate and deferred forms, including after earlier pages ship.
        for immediate in ('', r'\immediate'):
            with self.subTest(immediate=immediate):
                output, _ = compile_fixture('multikey-pages', expect_success=False, preamble=(
                    r'\AddToHook{enddocument}{'
                    + immediate + r'\saveboxresource\DelayedAlternative'
                    r'\useboxresource\lastsavedboxresourceindex}'))
                self.assertIn('reusablePDFformsareunsupported', ''.join(output.split()))

    def test_leaders_fail_rather_than_suppress_dependency_markers(self) -> None:
        output, _ = compile_fixture('multikey-pages', expect_success=False, preamble=(
            r'\AddToHook{enddocument}{\hbox to 300pt{\leaders\copy\DelayedAlternative\hfill}}'))
        self.assertIn('TeXleadershasunknownpagedependencies', ''.join(output.split()))

    def test_entirely_hidden_notation_has_no_ocgs_or_song_records(self) -> None:
        _, data, envelope = compile_with_manifest('multikey-metadata', passes=2, preamble=(
            r'\AtBeginDocument{\chordsoff\notesoff'
            r'\ulLocalShow{key}{false}\ulLocalShow{goodkeys}{false}}'))
        self.assertEqual(envelope['multikey_info']['songs'], [])
        self.assert_no_embedded_json(data)
        self.assertEqual(PdfStructure(data).layers, {})

    def test_hidden_ui_keeps_the_same_manifest_and_positions(self) -> None:
        self.assertEqual(self.hidden_envelope, self.envelope)
        self.assertEqual(PdfStructure(self.hidden).order_references(), set())

    def test_metadata_and_position_markers_do_not_change_default_layout(self) -> None:
        self.assertNotIn("was incomplete", self.output)
        self.assertNotIn("was incomplete", self.ordinary_output)
        self.assert_no_embedded_json(self.ordinary)
        self.assertEqual(PdfStructure(self.ordinary).layers, {})
        self.assertEqual(words_and_geometry(self.pdf), words_and_geometry(self.ordinary))
        self.assertEqual(rendered_pages(self.pdf), rendered_pages(self.ordinary))
        pdf_command(self.pdf, ["qpdf", "--check", "{pdf}"])

    def test_missing_and_malformed_ids_are_strict_only_in_multikey_pdfs(self) -> None:
        for identifier in ("", "invalid_id", "Uppercase", "has:colon"):
            with self.subTest(identifier=identifier):
                output, _ = compile_fixture(
                    "multikey-metadata", expect_success=False,
                    preamble="\\def\\ulPdfTranspositionRequireSongIds{true}\n"
                             + "\\def\\MetadataSongID{" + identifier + "}\n",
                )
                self.assertIn("Missing or invalid song id", output)
        output, pdf = compile_fixture(
            "multikey-metadata", passes=2, multikey=False,
            preamble="\\def\\ulPdfTranspositionRequireSongIds{true}\n",
        )
        self.assertNotIn("Missing or invalid song id", output)
        self.assert_no_embedded_json(pdf)


if __name__ == "__main__":
    unittest.main()
