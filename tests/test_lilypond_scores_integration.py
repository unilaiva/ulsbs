# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Real score overlays, original geometry, source freshness, and occurrences."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pikepdf

from test_multikey_metadata import layer_page_dependencies
from test_pdf_transposition_layers import rendered_pages, words_and_geometry
from test_tex_integration import compile_fixture

from ulsbs import lilypond_scores, pipeline
from ulsbs.config import Config
from ulsbs.engine_assets import EngineAssets
from ulsbs.jobs import Job, build_job_basename
from ulsbs.resultlist import OrdinaryReceipt, RunInventory


def score_layer_drawings(pdf, *, generic=False, geometry=False):
    drawings = {}
    for page_index, page in enumerate(pdf.pages):
        stack = []
        ctm, saved = pikepdf.Matrix(), []
        properties = page.Resources.get('/Properties', {})
        xobjects = page.Resources.get('/XObject', {})
        for operands, operator in pikepdf.parse_content_stream(page):
            op = str(operator)
            if geometry and op == 'q':
                saved.append(ctm)
            elif geometry and op == 'Q':
                ctm = saved.pop()
            elif geometry and op == 'cm':
                ctm = pikepdf.Matrix(*map(float, operands)) @ ctm
            elif op in ('BDC', 'BMC'):
                names = []
                if op == 'BDC' and str(operands[0]) == '/OC':
                    prop = properties[str(operands[1])]
                    groups = prop.get('/OCGs', [prop])
                    if not isinstance(groups, (list, pikepdf.Array)):
                        groups = [groups]
                    names = [str(group.get('/Name', '')) for group in groups]
                stack.append(names)
            elif op == 'EMC':
                if not stack:
                    raise AssertionError('unbalanced optional content')
                stack.pop()
            elif op == 'Do':
                graphic = xobjects[str(operands[0])]
                fonts = graphic.get('/Resources', {}).get('/Font', {})
                if generic or any('emmentaler' in str(font.get('/BaseFont', '')).lower()
                                  for _, font in fonts.items()):
                    if geometry:
                        matrix = pikepdf.Matrix(*map(float, graphic.get('/Matrix', (1, 0, 0, 1, 0, 0)))) @ ctm
                        left, bottom, right, top = map(float, graphic['/BBox'])
                        drawing = (page_index, *matrix.transform((left, bottom)),
                                   *matrix.transform((right, top)), matrix.a, matrix.d)
                    else:
                        drawing = hashlib.sha256(graphic.read_bytes()).hexdigest()
                    for name in (name for level in stack for name in level):
                        if name.startswith('ulsbs:transpose:v1:'):
                            drawings.setdefault(name, set()).add(drawing)
        if stack:
            raise AssertionError('unclosed optional content')
    return drawings


class LilyPondScoreIntegrationTests(unittest.TestCase):
    def test_ordinary_selection_replaces_only_visible_rekeyed_scores(self):
        for tool in ('lilypond-book', 'lilypond', 'lualatex', 'convert-ly'):
            if shutil.which(tool) is None:
                self.skipTest(f'{tool} is not installed')
        with tempfile.TemporaryDirectory(prefix='ulsbs-selection-score-') as temporary:
            root = Path(temporary)
            for child in ('content', 'include', 'result', 'texmf-cache', 'job'):
                (root / child).mkdir()
            doc = root / 'book.tex'
            (root / 'include/selection.tex').write_text(r'''
\ulIncludeOnlySongIds{shifted,custom,unchanged}
\ulSelectionSongKey{shifted}{E&dor}
\ulSelectionSongKey{custom}{D}
\ulSelectionSongKey{skipped}{D}
''', encoding='utf-8')
            supported = r'''
\include "ulsbs-include-head.ly"
theMelody = \relative d' { \key d \dorian d4 e f a | \break f4 e d f | }
theChords = \chordmode { d1:m d1:m }
\include "ulsbs-include-tail-notab-nolyrics.ly"
'''
            custom = r"\score { \new Staff { c'4 d' e' c' } \layout {} }"

            def song(song_id, score):
                declared = 'C' if song_id == 'custom' else 'Ddor'
                return (rf'\beginsong{{{song_id}}}[id={{{song_id}}},key={{{declared}}}]' + '\n'
                        + (r'\beginverse\[C]Sample lyrics.\endverse' if song_id == 'custom'
                           else r'\beginverse\[Dm]Sample lyrics.\endverse') + '\n'
                        r'\begin{lilywrap}\begin{lilypond}[]' + '\n' + score + '\n'
                        r'\end{lilypond}\end{lilywrap}\endsong' + '\n')

            def source(selection):
                return (r'\documentclass{ulsbs-songbook}' + '\n' + selection + '\n'
                        r'\begin{document}\begin{ulSongs}{}' + '\n'
                        + song('shifted', supported) + song('custom', custom)
                        + song('unchanged', supported) + song('skipped', supported)
                        + r'\end{ulSongs}\end{document}' + '\n')

            paths = SimpleNamespace(project_root=root, host_project_root=root, result_dir=root / 'result',
                                    content_dir=root / 'content', include_dir=root / 'include')
            cfg = replace(Config(), runtime=SimpleNamespace(project_paths=paths, in_container=False),
                          create_printouts=False, coverimage=False, audiofiles=False, midifiles=False,
                          json=False, clean_temp=False)
            ui = Mock()
            ui.fmt_doc.return_value = '[selection scores]'
            ui.colorize.side_effect = lambda text, color: text
            job = Job(doc, doc.stem, 'default', root / 'job')
            base = job.compile_dir / build_job_basename(job)
            prepare = pipeline.prepare_compile_dir
            lilypond_version = subprocess.check_output(['lilypond', '--version'], text=True)

            def prepare_fixture(*args, **kwargs):
                prepare(*args, **kwargs)
                if '2.24.' not in lilypond_version:
                    tail = job.compile_dir / 'ulsbs-assets/ly/ulsbs-internal-common-tail.ly'
                    subprocess.run(['convert-ly', '-e', '-f', '2.24.4', str(tail)], check=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

            def build():
                inventory = RunInventory(root / 'result', 'selection-score-integration')
                inventory.write_header()
                try:
                    pipeline.compile_one_job(ui, EngineAssets(), cfg, job, inventory)
                except (pipeline.CompileError, SystemExit) as error:
                    logs = '\n'.join(str(p) + '\n' + p.read_text(errors='replace')[-3000:]
                                     for p in sorted(job.compile_dir.glob('*.log')))
                    self.fail(f'{error}\n{logs}')

            with patch.dict(os.environ, {'TEXMFVAR': str(root / 'texmf-cache'),
                                         'TEXMFCACHE': str(root / 'texmf-cache'),
                                         'ULSBS_SCORE_CACHE_DIR': str(root / 'score-cache')}), \
                    patch.object(pipeline, 'prepare_compile_dir', side_effect=prepare_fixture):
                doc.write_text(source(r'\input{include/selection.tex}'), encoding='utf-8')
                build()
                request_path = base.with_suffix('.ulsbs-selection-scores.json')
                self.assertTrue(request_path.is_file(), '\n'.join(
                    p.name + '\n' + p.read_text(errors='replace')[-4000:]
                    for p in (base.with_suffix('.tex'), base.with_suffix('.ulsbs-lilypond-systems.json'),
                              *sorted(job.compile_dir.glob('*_lualatex-pass1.log')))))
                requests = json.loads(request_path.read_text())['requests']
                self.assertEqual({request['song_id'] for request in requests}, {'shifted', 'custom'})
                shifted = [request for request in requests if request['song_id'] == 'shifted']
                self.assertEqual(len(shifted), 2)
                for request in shifted:
                    self.assertEqual(request['key'], {'tonic_fifths': 2, 'declared_mode': 'dorian',
                                                      'signature_fifths': 0})
                    self.assertEqual(request['target'], {'tonic_fifths': -3, 'declared_mode': 'dorian',
                                                         'signature_fifths': -5})
                variants_path = base.with_suffix('.ulsbs-selection-score-variants.tex')
                variants = variants_path.read_text()
                self.assertEqual(variants.count('ULSelectionScore:'), 2)
                for graphic in re.findall(r'\\endcsname\{([^{}]+)\}', variants):
                    self.assertIn(f'{graphic}.pdf', base.with_suffix('.log').read_text())
                report = root / 'result/diagnostics' / (base.name + '_DIAGNOSTICS.json')
                warnings = json.loads(report.read_text())['warnings']
                self.assertTrue(any(item['source'] == 'Scores' and item['category'] == 'fallback'
                                    and 'custom' in item['message'].lower()
                                    for item in warnings), warnings)

                # Warm build of the same book without a selection must not reuse dispatch.
                doc.write_text(source(r'\ulSelectionSongKey{shifted}{E&dor}'), encoding='utf-8')
                build()
                self.assertFalse(request_path.exists())
                self.assertFalse(variants_path.exists())
                self.assertNotIn('ulsbs-score-variants/', base.with_suffix('.log').read_text())

    def test_score_width_limit_preserves_natural_and_alternative_fitting(self):
        for tool in ('lualatex', 'pdftoppm'):
            if shutil.which(tool) is None:
                self.skipTest(f'{tool} is not installed')
        files = {}
        for name, width in (('original', 60), ('wide', 349), ('alternative', 100)):
            with pikepdf.Pdf.new() as graphic:
                page = graphic.add_blank_page(page_size=(width, 30))
                page.Contents = pikepdf.Stream(
                    graphic, f'0.2 0.4 0.6 rg 0 0 {width} 30 re f\n'.encode())
                buffer = io.BytesIO()
                graphic.save(buffer)
                files[name + '-1.pdf'] = buffer.getvalue()
        prefix = 'ulsbs:transpose:v1:id:width-limit'
        files['source-effects.ulsbs-score-variants.tex'] = (
            lilypond_scores._minimum_scale_tex()
            + rf'\expandafter\def\csname ULScoreVariant:{prefix}:cccccc:2-dorian:t01\endcsname'
            + '{alternative}\n').encode()
        snapshots = []
        for multikey in (False, True):
            with self.subTest(multikey=multikey):
                for name, identity, graphic in (('fit', 'aaaaaa', 'original'),
                                                 ('wide', 'bbbbbb', 'wide'),
                                                 ('narrow', 'cccccc', 'original')):
                    inclusion = (rf'\ulScoreSystem{{{identity}}}{{1}}{{{graphic}-1}}'
                                 if multikey else rf'\includegraphics{{{graphic}-1}}')
                    files[name + '-systems.tex'] = (
                        r'\global\advance\ScoreEffects1 ' + inclusion + '%\n').encode()
                source = (rf'\def\ulPdfTranspositionLayers{{{str(multikey).lower()}}}'
                          + rf'\def\ulMultikeyLilypondScores{{{str(multikey).lower()}}}'
                          + r'''
\documentclass[oneside,openany]{ulsbs-songbook}
\ulSongColumns{1}\ulSongPosition{0}
\newcount\ScoreEffects\newbox\ScoreProbe\newbox\NaturalProbe
\ExplSyntaxOn
\cs_if_exist:NT \__ulsbs_score_alternative:nnn
 {\cs_new_eq:NN \OriginalAlternative \__ulsbs_score_alternative:nnn
  \cs_set_protected:Npn \__ulsbs_score_alternative:nnn #1#2#3
   {\OriginalAlternative{#1}{#2}{#3}
    \int_compare:nNnT {#3}={1}
     {\iow_term:x {WIDTH-ALT-SCALE:#1/\fp_to_decimal:N\l__ulsbs_score_scale_fp}}}}
\ExplSyntaxOff
\begin{document}
\begin{ulSongs}{}
\beginsong{Score widths}[id={width-limit},key={Ddor}]
\beginverse*BEFOREMARK\endverse
{\hsize=100pt\linewidth=100pt
 \setbox\NaturalProbe=\hbox{\includegraphics{original-1}}
 \setbox\ScoreProbe=\hbox{\input{fit-systems.tex}}
 \typeout{WIDTH-FIT:\the\wd\ScoreProbe/\the\ht\ScoreProbe/\the\dp\ScoreProbe}
 \typeout{WIDTH-NATURAL:\the\wd\NaturalProbe/\the\ht\NaturalProbe/\the\dp\NaturalProbe}
 \noindent\box\ScoreProbe\par}
{\hsize=349.96893pt\linewidth=349.96893pt
 \setbox\ScoreProbe=\hbox{\input{wide-systems.tex}}
 \typeout{WIDTH-WIDE:\the\wd\ScoreProbe/\the\ht\ScoreProbe/\the\dp\ScoreProbe}
 \noindent\box\ScoreProbe\par}
{\hsize=40pt
 \setbox\ScoreProbe=\hbox{\input{narrow-systems.tex}}
 \typeout{WIDTH-NARROW:\the\wd\ScoreProbe/\the\ht\ScoreProbe/\the\dp\ScoreProbe}
 \noindent\box\ScoreProbe\par
 \setbox\ScoreProbe=\hbox{\includegraphics{wide-1}}
 \typeout{WIDTH-UNRELATED:\the\wd\ScoreProbe}}
\beginverse*AFTERMARK\endverse
\endsong\end{ulSongs}
\typeout{WIDTH-EFFECTS:\the\ScoreEffects}
\end{document}
''')
                files['source-effects.tex'] = source.encode()
                output, contents = compile_fixture('source-effects', files=files, passes=3,
                                                   draft_passes=1, multikey=None)
                self.assertNotIn('Overfull \\hbox', output)
                self.assertNotIn('is too small', output)
                self.assertIn('WIDTH-EFFECTS:3', output)
                metrics = {name: tuple(float(value.removesuffix('pt')) for value in values.split('/'))
                           for name, values in re.findall(r'WIDTH-(FIT|NATURAL|WIDE|NARROW):([\d.pt/]+)', output)}
                self.assertEqual(metrics['FIT'], metrics['NATURAL'])
                self.assertAlmostEqual(metrics['WIDE'][0], 349.96893, places=3)
                self.assertAlmostEqual(metrics['NARROW'][0], 40, places=3)
                self.assertAlmostEqual(metrics['NARROW'][1] / metrics['FIT'][1],
                                       40 / metrics['FIT'][0], places=4)
                self.assertGreater(float(re.search(r'WIDTH-UNRELATED:([\d.]+)pt', output)[1]), 350)
                if multikey:
                    scales = dict(re.findall(r'WIDTH-ALT-SCALE:([a-f0-9]+)/([\d.]+)', output))
                    self.assertAlmostEqual(float(scales['cccccc']), .60, places=6)
                    with pikepdf.open(io.BytesIO(contents)) as pdf:
                        drawings = score_layer_drawings(pdf, generic=True)
                    self.assertNotEqual(drawings[prefix + ':t00'], drawings[prefix + ':t01'])
                snapshots.append((metrics, rendered_pages(contents), words_and_geometry(contents)))
        self.assertEqual(len(snapshots), 2)
        self.assertEqual(snapshots[0], snapshots[1])

    def test_score_file_width_limit_is_scoped_and_preserves_graphics_arguments(self):
        if shutil.which('lualatex') is None:
            self.skipTest('lualatex is not installed')
        with pikepdf.Pdf.new() as graphic:
            page = graphic.add_blank_page(page_size=(80, 30))
            page.Contents = pikepdf.Stream(graphic, b'0.2 0.4 0.6 rg 0 0 80 30 re f\n')
            buffer = io.BytesIO()
            graphic.save(buffer)
            image = buffer.getvalue()
        source = r'''
\documentclass{ulsbs-songbook}
\newcount\ImageEffects\newcount\FileEffects\newbox\ScoreProbe
\let\NativeGraphics\includegraphics
\renewcommand\includegraphics{\global\advance\ImageEffects1\relax\NativeGraphics}
\def\ScoreFile{score-1}
\begin{document}
{\hsize=50pt\linewidth=70pt
 \setbox\ScoreProbe=\hbox{\includegraphics{\ScoreFile}}
 \typeout{ARG-BEFORE:\the\wd\ScoreProbe}
 \input{outer-systems.tex}
 \setbox\ScoreProbe=\hbox{\includegraphics{\ScoreFile}}
 \typeout{ARG-AFTER:\the\wd\ScoreProbe}}
\typeout{ARG-EFFECTS:\the\ImageEffects/\the\FileEffects}
Unrelated text.
\end{document}
'''
        outer = r'''
\global\advance\FileEffects1\relax
\setbox\ScoreProbe=\hbox{\includegraphics{\ScoreFile}}
\typeout{ARG-PLAIN:\the\wd\ScoreProbe}
\setbox\ScoreProbe=\hbox{\includegraphics*[width=40pt]{\ScoreFile}}
\typeout{ARG-OPTIONS:\the\wd\ScoreProbe}
\input{inner-systems.tex}
\setbox\ScoreProbe=\hbox{\includegraphics{\ScoreFile}}
\typeout{ARG-NESTED:\the\wd\ScoreProbe}
'''
        inner = r'''
\global\advance\FileEffects1\relax
\setbox\ScoreProbe=\hbox{\includegraphics[0,0][80,30]{\ScoreFile}}
\typeout{ARG-LEGACY:\the\wd\ScoreProbe}
'''
        files = {'source-effects.tex': source.encode(), 'score-1.pdf': image,
                 'outer-systems.tex': outer.encode(), 'inner-systems.tex': inner.encode()}
        output, _ = compile_fixture('source-effects', files=files, passes=2, multikey=False)
        self.assertNotIn('Overfull \\hbox', output)
        widths = {name: float(value) for name, value in re.findall(r'ARG-([A-Z]+):([\d.]+)pt', output)}
        self.assertEqual(widths['BEFORE'], widths['AFTER'])
        self.assertGreater(widths['BEFORE'], 80)
        for name in ('PLAIN', 'NESTED', 'LEGACY'):
            self.assertAlmostEqual(widths[name], 50, places=3)
        self.assertAlmostEqual(widths['OPTIONS'], 40, places=3)
        self.assertIn('ARG-EFFECTS:6/2', output)

    def test_score_visibility_gates_generated_inclusions_layers_and_geometry(self):
        if shutil.which('lualatex') is None:
            self.skipTest('lualatex is not installed')
        with pikepdf.Pdf.new() as graphic:
            page = graphic.add_blank_page(page_size=(60, 30))
            page.Contents = pikepdf.Stream(graphic, b'0.2 0.4 0.6 rg 0 0 60 30 re f\n')
            buffer = io.BytesIO()
            graphic.save(buffer)
            image = buffer.getvalue()
        metrics = {}
        for multikey in (False, True):
            for permission, request in ((True, True), (True, False), (False, True), (False, False)):
                with self.subTest(multikey=multikey, permission=permission, request=request):
                    visible = permission and request
                    source = (r'\def\ulBuildVariant{lyric}' + '\n'
                              + r'\def\ulMultikeyLilypondScores{true}' + '\n'
                              + rf'\def\ulPdfTranspositionLayers{{{str(multikey).lower()}}}'
                              + r'\documentclass[variants={default,lyric}]{ulsbs-songbook}' + '\n'
                              + rf'\ulShowLilypond{{{str(permission).lower()}}}'
                              + rf'\ulLocalShow{{scores}}{{{str(request).lower()}}}' + r'''
\ulSongColumns{1}\ulSongPosition{0}
\newcount\ScoreEffects\newcount\InlineEffects\newcount\ImageEffects
\newbox\RetainedScore
\def\InlineEffect{\global\advance\InlineEffects1 }
\let\OriginalGraphics\includegraphics
\renewcommand\includegraphics[1]{\global\advance\ImageEffects1 \OriginalGraphics{#1}}
\begin{document}
\begin{ulSongs}{}\beginsong{Score permission}[id={score-policy},key={C}]
\beginverse*
\InlineEffect\[<* E>C]Independent inline music.
\endverse
\ulEndSongVfill{false}
\setbox\RetainedScore=\vbox{\hsize=100pt
\begin{lilywrap}\input{generated-systems.tex}\end{lilywrap}}
\typeout{SCORE-BOX:\the\wd\RetainedScore/\the\ht\RetainedScore/\the\dp\RetainedScore}
\typeout{SCORE-BLOCKS:\arabic{ulsbs@aftersongblocks}}
\ExplSyntaxOn
\typeout{SCORE-FILL:\bool_if:NTF\g__ulsbs_layout_fill_bool{on}{off}}
\ExplSyntaxOff
\box\RetainedScore
{\ulLocalShow{scores}{false}
\begin{lilywrap}
\ulLocalShow{scores}{true}\global\advance\ScoreEffects100
\input{must-not-be-read.tex}\ulScoreSystem{hidden}{1}{missing.pdf}\iftrue
\end{lilywrap}}
\beginverse*After retained score.\endverse
\endsong\end{ulSongs}
\typeout{SCORE-EFFECTS:\the\ScoreEffects;IMAGES:\the\ImageEffects;INLINE:\the\InlineEffects}
\end{document}
''')
                    files = {'source-effects.tex': source.encode(), 'system.pdf': image,
                             'generated-systems.tex': (
                                 r'\global\advance\ScoreEffects1 '
                                 r'\noindent\ulScoreSystem{visible}{1}{system.pdf}\par').encode()}
                    artifacts = {'source-effects.ulsbs-scores.json': None}
                    output, contents = compile_fixture(
                        'source-effects', files=files, multikey=None, passes=3, artifacts=artifacts)
                    self.assertIn(f'SCORE-EFFECTS:{int(visible)};IMAGES:{int(visible)};INLINE:1', output)
                    dimensions = tuple(float(value) for value in re.search(
                        r'SCORE-BOX:([\d.]+)pt/([\d.]+)pt/([\d.]+)pt', output).groups())
                    metrics[multikey, permission, request] = dimensions
                    if visible:
                        self.assertGreater(dimensions[0], 0)
                        self.assertGreater(dimensions[1], 30)
                    else:
                        self.assertEqual(dimensions, (0, 0, 0))
                    self.assertIn(f'SCORE-BLOCKS:{int(visible)}', output)
                    self.assertIn('SCORE-FILL:' + ('on' if visible else 'off'), output)
                    with pikepdf.open(io.BytesIO(contents)) as pdf:
                        drawings = score_layer_drawings(pdf, generic=True)
                    if multikey:
                        requests = json.loads(artifacts['source-effects.ulsbs-scores.json'])['requests']
                        self.assertEqual([row['snippet_id'] for row in requests], ['visible'] if visible else [])
                        self.assertEqual(len(drawings), 12 if visible else 0, drawings)
                    else:
                        self.assertIsNone(artifacts['source-effects.ulsbs-scores.json'])
                        self.assertEqual(drawings, {})
        for permission, request in ((True, True), (True, False), (False, True), (False, False)):
            self.assertEqual(metrics[False, permission, request], metrics[True, permission, request])

    def test_generated_minimum_scale_controls_real_tex_graphic_fallback(self):
        if shutil.which('lualatex') is None:
            self.skipTest('lualatex is not installed')
        files = {}
        sizes = {'original': (60, 30), 'exact': (100, 30), 'larger': (80, 30),
                 'below': (101, 30), 'height-exact': (60, 50),
                 'height-below': (60, 51), 'height-larger': (60, 40)}
        alternatives = {1: 'exact', 2: 'larger', 3: 'below', 4: 'height-exact',
                        5: 'height-below', 6: 'height-larger'}
        for name, (width, height) in sizes.items():
            with pikepdf.Pdf.new() as graphic:
                page = graphic.add_blank_page(page_size=(width, height))
                page.Contents = pikepdf.Stream(
                    graphic, f'0.2 0.4 0.6 rg 0 0 {width} {height} re f\n'.encode())
                buffer = io.BytesIO()
                graphic.save(buffer)
                files[name + '-1.pdf'] = buffer.getvalue()
        prefix = 'ulsbs:transpose:v1:id:scale-policy'
        dispatch = ''.join(
            rf'\expandafter\def\csname ULScoreVariant:{prefix}:abcdef:0-major:t{offset:02d}\endcsname'
            + '{' + name + '}\n'
            for offset, name in alternatives.items()
        )
        for minimum in (0.60, 0.75):
            with self.subTest(minimum=minimum), patch.object(lilypond_scores, 'LILYPOND_SCORE_MIN_SCALE', minimum):
                files['score-minimum-scale.ulsbs-score-variants.tex'] = (
                    lilypond_scores._minimum_scale_tex() + dispatch).encode()
                output, contents = compile_fixture('score-minimum-scale', files=files, passes=3)
                scales = {int(offset): float(value) for offset, value in re.findall(
                    r'ULSBS-TEST-SCALE (\d+) = ([0-9.]+)', output)}
                for offset, name in alternatives.items():
                    width, height = sizes[name]
                    self.assertAlmostEqual(scales[offset], min(1, 60 / width, 30 / height), places=6)
                with pikepdf.open(io.BytesIO(contents)) as pdf:
                    # Generic vectors have no Emmentaler font. Inspect the actual
                    # Do operations inside OCGs, not page text or changing badges.
                    drawings = score_layer_drawings(pdf, generic=True)
                self.assertEqual(set(drawings), {f'{prefix}:t{offset:02d}' for offset in range(12)})
                self.assertTrue(all(len(hashes) == 1 for hashes in drawings.values()))
                original = drawings[prefix + ':t00']
                self.assertEqual(drawings[prefix + ':t03'], original)  # 60/101 < .60
                self.assertEqual(drawings[prefix + ':t05'], original)  # 30/51 < .60
                self.assertNotEqual(drawings[prefix + ':t02'], original)  # 60/80 = .75
                self.assertNotEqual(drawings[prefix + ':t06'], original)  # 30/40 = .75
                if minimum == 0.60:
                    self.assertNotEqual(drawings[prefix + ':t01'], original, scales)  # 60/100 = .60
                    self.assertNotEqual(drawings[prefix + ':t04'], original, scales)  # 30/50 = .60
                    self.assertNotEqual(drawings[prefix + ':t01'], drawings[prefix + ':t02'])
                else:
                    self.assertEqual(drawings[prefix + ':t01'], original)
                    self.assertEqual(drawings[prefix + ':t04'], original)
                self.assertIn('is too small', output)
                for offset in range(7, 12):
                    self.assertEqual(drawings[f'{prefix}:t{offset:02d}'], original)

    def test_alternative_score_scale_is_shared_per_placement_key_and_page(self):
        if shutil.which('lualatex') is None:
            self.skipTest('lualatex is not installed')
        prefix = 'ulsbs:transpose:v1:id:uniform-scale'
        # The keys need different scales on the first page. On the
        # second, the original's ordinary line limit sets the t01 scale via
        # height, and t02 fits at unity. Missing t01-5 falls back to the base.
        dimensions = {'original': [(60, 30)] * 3 + [(80, 30), (60, 30)],
                      'alt-one': [(100, 30), (60, 30), (60, 36), (60, 30)],
                      'alt-two': [(75, 30), (60, 30), (60, 30), (60, 22), (60, 30)]}
        # Use the same snippet ID a second time to mimic LilyPond deduplication.
        # That separate placement on page 1 must not inherit the first scale.
        files = {
            'source-effects.tex': br'''
\def\ulPdfTranspositionLayers{true}
\def\ulMultikeyLilypondScores{true}
\documentclass[oneside,openany]{ulsbs-songbook}
\ulSongColumns{1}\ulSongPosition{0}
\begin{document}\begin{ulSongs}{}
\beginsong{Score scales}[id={uniform-scale},key={C}]
\begin{lilywrap}\input{repeat-systems.tex}\input{long-systems.tex}\end{lilywrap}
\endsong\end{ulSongs}\end{document}
''',
            'repeat-systems.tex': br'\noindent\ulScoreSystem{aaaaaa}{2}{original-2}\par',
            'long-systems.tex': br'''
\noindent\ulScoreSystem{aaaaaa}{1}{original-1}\par
\noindent\ulScoreSystem{aaaaaa}{2}{original-2}\par\forcebrk
\noindent\ulScoreSystem{aaaaaa}{3}{original-3}\par
{\linewidth=60bp \noindent\ulScoreSystem{aaaaaa}{4}{original-4}\par}
\noindent\ulScoreSystem{aaaaaa}{5}{original-5}\par
''',
            'source-effects.ulsbs-score-variants.tex': (lilypond_scores._minimum_scale_tex() + ''.join(
                rf'\expandafter\def\csname ULScoreVariant:{prefix}:aaaaaa:0-major:t{offset:02d}\endcsname'
                + '{' + name + '}\n' for offset, name in enumerate(('alt-one', 'alt-two'), 1)
            )).encode(),
        }
        for name, systems in dimensions.items():
            for index, (width, height) in enumerate(systems, 1):
                with pikepdf.Pdf.new() as graphic:
                    page = graphic.add_blank_page(page_size=(width, height))
                    page.Contents = pikepdf.Stream(graphic, f'0 0 {width} {height} re f\n'.encode())
                    buffer = io.BytesIO()
                    graphic.save(buffer)
                files[f'{name}-{index}.pdf'] = buffer.getvalue()

        output, contents = compile_fixture('source-effects', files=files, passes=3)
        self.assertIn('original notation substituted', ' '.join(output.split()))
        self.assertNotIn('is too small', output)
        self.assertNotIn('Misplaced', output)
        with pikepdf.open(io.BytesIO(contents)) as pdf:
            drawings = score_layer_drawings(pdf, generic=True, geometry=True)

        def by_page_and_top(offset):
            return sorted(drawings[f'{prefix}:t{offset:02d}'], key=lambda row: (row[0], -row[4]))

        original = by_page_and_top(0)
        self.assertEqual([row[0] for row in original], [0, 0, 0, 1, 1, 1])
        for offset, scales in ((1, [1, .60, .60, .75, .75, 1]), (2, [1, .80, .80, 1, 1, 1])):
            alternative = by_page_and_top(offset)
            self.assertEqual(len(alternative), len(original))
            for scale, base, alt in zip(scales, original, alternative, strict=True):
                page, left, bottom, right, top, sx, sy = alt
                self.assertEqual(page, base[0])
                self.assertAlmostEqual(left, base[1], delta=.01)
                self.assertAlmostEqual(top, base[4], delta=.01)
                self.assertLessEqual(right, base[3] + .01)
                self.assertGreaterEqual(bottom, base[2] - .01)
                self.assertAlmostEqual(sx, scale, delta=.001, msg=(offset, base, alt))
                self.assertAlmostEqual(sy, scale, delta=.001, msg=(offset, base, alt))
        for fallback, base in ((by_page_and_top(1)[-1:], original[-1:]),
                               (by_page_and_top(3), original)):
            for fallback_row, base_row in zip(fallback, base, strict=True):
                for actual, expected in zip(fallback_row, base_row, strict=True):
                    self.assertAlmostEqual(actual, expected, places=6)

    def test_nested_imports_warm_edits_dependencies_removals_and_original_failure(self):
        for tool in ('lilypond-book', 'lilypond', 'lualatex', 'pdftoppm'):
            if shutil.which(tool) is None:
                self.skipTest(f'{tool} is not installed')
        with tempfile.TemporaryDirectory(prefix='ulsbs-score-sources-') as temporary:
            root = Path(temporary)
            for child in ('content', 'include', 'job', 'texmf-cache'):
                (root / child).mkdir()
            doc = root / 'book.tex'
            original = (r'\documentclass{article}\usepackage{graphicx}\input{include/layout.tex}' + '\n'
                        r'\begin{document}\input{ulsbs/assets/tex/lookup-probe.tex}' + '\n'
                        r'\input{content/section.tex}' + '\n'
                        r'\input{content/section.tex}\end{document}' + '\n')
            doc.write_text(original, encoding='utf-8')
            section = root / 'content/section.tex'
            section.write_text(r'\input{content/music.tex}' + '\n'
                               r'\input{content/music}\relax' + '\n'
                               r'\lilypondfile{content/external.ly}' + '\n'
                               r'\lilypondfile{include/external.ly}' + '\n', encoding='utf-8')
            external = root / 'content/external.ly'
            external.write_text("\\score { \\new Staff { e'4 f' g' a' } \\layout {} }\n", encoding='utf-8')
            (root / 'include/external.ly').write_text(
                "\\score { \\new Staff { c'4 e' g' c'' } \\layout {} }\n", encoding='utf-8')
            music = root / 'content/music.tex'
            music.write_text('\\begin{lilypond}[]\n\\include "notes.ily"\n'
                             '\\include "ulsbs/src/ulsbs/assets/ly/lookup-probe.ily"\n'
                             '\\score { \\new Staff { \\melody } \\layout {} }\n'
                             '\\end{lilypond}\n', encoding='utf-8')
            dependency = root / 'include/notes.ily'
            dependency.write_text("melody = { c'4 d' e' f' }\n", encoding='utf-8')
            layout = root / 'include/layout.tex'
            layout.write_text(r'\setlength{\textwidth}{200pt}' + '\n', encoding='utf-8')
            paths = SimpleNamespace(project_root=root, host_project_root=root, result_dir=root / 'result',
                                    content_dir=root / 'content', include_dir=root / 'include')
            cfg = replace(Config(), runtime=SimpleNamespace(project_paths=paths, in_container=False))
            job = Job(doc, doc.stem, 'default', root / 'job')
            ui = Mock()
            pipeline.prepare_compile_dir(ui, EngineAssets(), cfg, job)
            (job.compile_dir / 'ulsbs-assets/tex/lookup-probe.tex').write_text('\\relax\n', encoding='utf-8')
            (job.compile_dir / 'ulsbs-assets/ly/lookup-probe.ily').write_text("probe = { c'4 }\n", encoding='utf-8')

            def build():
                sources = {p: p.read_bytes() for p in root.rglob('*')
                           if p.is_file() and not p.is_relative_to(job.compile_dir)
                           and not p.is_relative_to(root / 'texmf-cache')}
                input_tex = pipeline.make_variant_tex(job, cfg)
                env, includes, _ = pipeline.build_include_paths(cfg, job)
                env.update(TEXMFVAR=str(root / 'texmf-cache'), TEXMFCACHE=str(root / 'texmf-cache'))
                try:
                    processed, _, _ = pipeline.step_lilypond_book(ui, job, input_tex, env, includes, 1)
                except pipeline.CompileError as error:
                    raise pipeline.CompileError(f'{error}\n{error.log_path.read_text()}', error.log_path) from error
                self.assertEqual({p: p.read_bytes() for p in root.rglob('*')
                                  if p.is_file() and not p.is_relative_to(job.compile_dir)
                                  and not p.is_relative_to(root / 'texmf-cache')}, sources)
                self.assertTrue((job.compile_dir / 'ulsbs/assets/tex/lookup-probe.tex').is_file())
                # Resolve every generated reference, including external scores,
                # before wrapping the graphics for orchestration-only checks.
                if r'\input{content/section.tex}' in doc.read_text():
                    pipeline.step_lualatex_pass(ui, cfg, job, processed.stem, env, 2, 1, False)
                prepared = lilypond_scores.prepare_scores(job.compile_dir, processed.stem)
                if not prepared:
                    return None
                self.assertEqual(len(prepared), 3)
                self.assertEqual((job.compile_dir / 'content/section.tex').read_text().count(r'\input{content/music'), 2)
                self.assertEqual((job.compile_dir / 'content/music.tex').read_text().count(r'\includegraphics'), 0)
                rasters = {}
                for score in prepared.values():
                    fragment = score.source.with_name(score.source.stem + '-systems.tex')
                    self.assertEqual(fragment.read_text().count(r'\ulScoreSystem'), 1)
                    graphic = job.compile_dir / (score.graphics[0] + '.pdf')
                    source = score.source.read_text()
                    role = ('external' if 'content/external.ly' in source else
                            'other' if 'include/external.ly' in source else 'inline')
                    rasters[role] = subprocess.check_output([
                        'pdftoppm', '-r', '96', '-singlefile', '-png', str(graphic)])
                    if role == 'inline':
                        width = re.search(r'line-width\s*=\s*[^\n]+', source)
                        self.assertIsNotNone(width)
                return rasters, width[0]

            cold = build()
            self.assertIsNotNone(cold)
            self.assertEqual(set(cold[0]), {'inline', 'external', 'other'})
            self.assertNotEqual(cold[0]['external'], cold[0]['other'])
            root.chmod(0o555)
            try:
                self.assertEqual(build(), cold)
            finally:
                root.chmod(0o755)
            layout.write_text(r'\setlength{\textwidth}{300pt}' + '\n', encoding='utf-8')
            changed_layout = build()
            self.assertNotEqual(changed_layout[1], cold[1])
            dependency.write_text("melody = { g'4 a' b' c'' }\n", encoding='utf-8')
            changed_dependency = build()
            self.assertNotEqual(changed_dependency[0]['inline'], changed_layout[0]['inline'])
            music.write_text(music.read_text().replace(r'\melody', r'\transpose c d \melody'), encoding='utf-8')
            changed_inline = build()
            self.assertNotEqual(changed_inline[0]['inline'], changed_dependency[0]['inline'])
            external.write_text("\\score { \\new Staff { c''4 d'' e'' f'' } \\layout {} }\n", encoding='utf-8')
            changed_external = build()
            self.assertNotEqual(changed_external[0]['external'], changed_inline[0]['external'])
            self.assertEqual(changed_external[0]['inline'], changed_inline[0]['inline'])
            self.assertEqual(changed_external[0]['other'], changed_inline[0]['other'])
            self.assertEqual(doc.read_text(), original)
            dependency.unlink()
            with self.assertRaisesRegex(pipeline.CompileError, 'lilypond-book failed'):
                build()
            doc.write_text(r'\documentclass{article}\begin{document}No scores.\end{document}' + '\n',
                           encoding='utf-8')
            self.assertIsNone(build())
            self.assertTrue(list(job.compile_dir.rglob('*-systems.tex')))

    def test_opt_in_pipeline_preserves_default_and_switches_score_graphics(self):
        for tool in ('lilypond-book', 'lilypond', 'lualatex', 'pdftoppm'):
            if shutil.which(tool) is None:
                self.skipTest(f'{tool} is not installed')
        with tempfile.TemporaryDirectory(prefix='ulsbs-score-integration-') as temporary:
            root = Path(temporary)
            for child in ('content', 'include', 'result', 'texmf-cache'):
                (root / child).mkdir()
            doc = root / 'ul-selection_score_A5.tex'
            doc.write_text(
                r'\documentclass[variants={default},maintitle={Score Milestone}]{ulsbs-songbook}' + '\n'
                r'\begin{document}\begin{ulSongs}{}' + '\n'
                r'\input{content/song.tex}' + '\n'
                r'\input{content/song.tex}' + '\n'
                r'\input{content/custom.tex}' + '\n'
                r'\input{content/long.tex}' + '\n'
                r'\end{ulSongs}\end{document}' + '\n',
                encoding='utf-8',
            )
            song = (
                r'\beginsong{Score Song}[id={score-song},key={C}]' + '\n'
                r'\beginverse\[C/E]Surrounding lyrics.\endverse' + '\n'
                r'\begin{lilywrap}\begin{lilypond}[]' + '\n'
                r'\include "ulsbs-include-head.ly"' + '\n'
                r'theMelody = \transpose d c \relative d\prime {'
                r' \key d \major \time 4/4 fis4 g a fis }'.replace(r'd\prime', "d'") + '\n'
                r'theChords = \transpose d c \chordmode { d1/fis }' + '\n'
                r'\include "ulsbs-include-tail.ly"' + '\n'
                r'\end{lilypond}\end{lilywrap}\endsong' + '\n'
            )
            (root / 'content/song.tex').write_text(song, encoding='utf-8')
            (root / 'content/custom.tex').write_text(
                r'\beginsong{Custom Score}[id={custom-score},key={C}]' + '\n'
                r'\beginverse\[C]Original-only fallback.\endverse' + '\n'
                r'\begin{lilywrap}\begin{lilypond}[]' + '\n'
                r'\include "ulsbs-include-head.ly"' + '\n'
                r'\score { \new Staff { \key c \major c\prime4 d\prime e\prime c\prime } \layout {} }'.replace(r'\prime', "'")
                + '\n' + r'\end{lilypond}\end{lilywrap}\endsong' + '\n', encoding='utf-8',
            )
            # Twelve independently breakable systems force a score across pages.
            # The pickup, initial grace and internal grace notes exercise exact
            # musical timing, not bar counts or main-time-only boundary checks.
            (root / 'content/long.tex').write_text(
                r'\beginsong{Long Score}[id={long-score},key={Aael}]' + '\n'
                r'\beginverse\[Am]Before the long score.\endverse' + '\n'
                r'\begin{lilywrap}\begin{lilypond}[]' + '\n'
                r'\include "ulsbs-include-head.ly"' + '\n'
                r'theMelody = { \key a \minor \time 4/4 \partial 4 '
                r'\grace { g\prime8 } e\prime4 '.replace(r'\prime', "'")
                + (r'\grace { g\prime8 } a\prime4 \grace { f\prime16 g\prime } b\prime c\prime\prime d\prime\prime | '
                   r'e\prime\prime4 d\prime\prime c\prime\prime b\prime | \break '.replace(r'\prime', "'")) * 11
                + r'a\prime1 | }'.replace(r'\prime', "'") + '\n'
                r'theChords = \chordmode { \partial 4 a4:m ' + 'a1:m e:7 ' * 11 + 'a1:m }\n'
                r'\include "ulsbs-include-tail.ly"' + '\n'
                r'\end{lilypond}\end{lilywrap}' + '\n'
                r'\beginverse\[Am]After the long score.\endverse\endsong' + '\n', encoding='utf-8')
            paths = SimpleNamespace(project_root=root, host_project_root=root, result_dir=root / 'result',
                                    content_dir=root / 'content', include_dir=root / 'include')
            cfg = replace(Config(), runtime=SimpleNamespace(project_paths=paths, in_container=False),
                          multikey_books=True, create_printouts=False, coverimage=False, audiofiles=False,
                          midifiles=False, json=False, clean_temp=False)
            ui = Mock()
            ui.fmt_doc.return_value = '[score integration]'
            ui.colorize.side_effect = lambda text, color: text
            prepare = pipeline.prepare_compile_dir
            engrave = lilypond_scores.run_cmd

            def engrave_fixture(command, **kwargs):
                source = Path(command[-1])
                text = source.read_text()
                position = text.index('\\include "ulsbs-include-tail.ly"')
                dump = '''#(music-map (lambda (music)
  (let ((pitch (ly:music-property music 'pitch)))
    (when (ly:pitch? pitch)
      (ly:message "ULSBS-TEST-PITCH ~a" (+ 60 (ly:pitch-semitones pitch)))))
  music) theMelody)
'''
                source.write_text(text[:position] + dump + text[position:])
                return engrave(command, **kwargs)

            def prepare_fixture(*args, **kwargs):
                prepare(*args, **kwargs)
                job = kwargs.get('job') or args[3]
                tail = job.compile_dir / 'ulsbs-assets/ly/ulsbs-internal-common-tail.ly'
                # This is a fixture-only compatibility conversion. Production
                # 2.24 uses the assets unchanged; host 2.26 removed set-global-fonts.
                version = subprocess.check_output(['lilypond', '--version'], text=True)
                if '2.24.' not in version:
                    subprocess.run(['convert-ly', '-e', '-f', '2.24.4', str(tail)], check=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

            pdfs = []
            cold_engraving_count = None
            with tempfile.TemporaryDirectory(dir=root) as inventory_dir:
                ordinary_job = None
                for enabled, build in ((False, 'cold'), (True, 'cold'), (True, 'warm')):
                    # A fresh warm job proves that copying sources and deleting
                    # compilation output does not prevent persistent cache hits.
                    job = Job(doc, doc.stem, 'default', root / f'job-{enabled}-{build}', multikey=True)
                    job.compile_dir.mkdir(exist_ok=True)
                    inventory = RunInventory(Path(inventory_dir), f'{enabled}-{build}')
                    inventory.write_header()
                    with patch.dict(os.environ, {'TEXMFVAR': str(root / 'texmf-cache'),
                                                 'TEXMFCACHE': str(root / 'texmf-cache'),
                                                 'ULSBS_SCORE_CACHE_DIR': str(root / 'score-cache')}), \
                            patch.object(pipeline, 'prepare_compile_dir', side_effect=prepare_fixture), \
                            patch.object(lilypond_scores, 'run_cmd', side_effect=engrave_fixture):
                        try:
                            if ordinary_job is None:
                                # Packaging needs the matching ordinary edition;
                                # reuse it across disabled, cold, and warm runs.
                                ordinary_job = Job(doc, doc.stem, 'default', root / 'job-ordinary')
                                ordinary_job.compile_dir.mkdir()
                                pipeline.compile_one_job(ui, EngineAssets(), cfg, ordinary_job, inventory)
                                snapshot = inventory.read()
                                ordinary_records = (*snapshot.artifacts, *snapshot.receipts(OrdinaryReceipt).values())
                            else:
                                inventory.commit_job(ordinary_records)
                            job_cfg = replace(cfg, multikey_lilypond_scores=enabled)
                            compilation = pipeline.compile_one_job(ui, EngineAssets(), job_cfg, job, inventory)
                            staged = []
                            package = pipeline.finish_multikey_job(
                                ui, job_cfg, job, ordinary_job, compilation, inventory, staged,
                            )
                            inventory.commit_job(staged, metadata=package.metadata)
                        except (pipeline.CompileError, SystemExit) as error:
                            logs = '\n'.join(str(p) + '\n' + p.read_text(errors='replace')[-5000:]
                                             for p in job.compile_dir.glob('*.log'))
                            self.fail(f'{error}\n{logs}')
                    basename = build_job_basename(job)
                    self.assertEqual({p.name for p in root.iterdir() if p.is_file() and p.suffix != '.pdf'},
                                     {doc.name})
                    snapshot = root / f'{enabled}-{build}.pdf'
                    shutil.copy2(job.compile_dir / (basename + '.pdf'), snapshot)
                    manifest = json.loads((job.compile_dir / (basename + '.ulsbs-multikey.json')).read_text())
                    self.assertEqual(manifest['multikey_info']['schema_version'], 2)
                    with pikepdf.open(snapshot) as pdf:
                        self.assertEqual(layer_page_dependencies(pdf), {
                            song['layer_prefix']: song['layer_page_indices']
                            for song in manifest['multikey_info']['songs']
                        })
                    pdfs.append(snapshot)
                    processed_song = (job.compile_dir / 'content/song.tex').read_text()
                    self.assertEqual(processed_song.count(r'\beginsong'), 1)
                    for fragment in job.compile_dir.rglob('*-systems.tex'):
                        if 'ulsbs-score-variants' not in fragment.parts:
                            text = fragment.read_text()
                            count = text.count(r'\includegraphics{') + text.count(r'\ulScoreSystem{')
                            self.assertIn(count, (1, 12), f'{build}: {fragment}\n{text}')
                    self.assertEqual(list(job.compile_dir.rglob('*.midi')), [])
                    if enabled:
                        self.assertTrue((job.compile_dir / (basename + '.ulsbs-score-variants.tex'))
                                        .read_text().startswith(lilypond_scores._minimum_scale_tex()))
                        report = json.loads((job.compile_dir / (basename + '.ulsbs-score-results.json')).read_text())
                        self.assertEqual(len(report['scores']), 4)
                        first = report['scores'][0]['offsets'][0]
                        diagnostics = [first]
                        if first['attempts']:
                            diagnostics.append((job.compile_dir / first['attempts'][0]['log']).read_text()[-4000:])
                        else:
                            source = job.compile_dir / report['scores'][0]['source']
                            diagnostics.append(source.with_name(source.stem + '-systems.tex').read_text())
                        self.assertEqual(report['successful_offsets'], 33, report)
                        self.assertEqual(report['fallback_offsets'], 11)
                        if build == 'warm':
                            self.assertEqual(report['cache_hits'], 22)
                            self.assertLess(report['engravings'], cold_engraving_count)
                        else:
                            cold_engraving_count = report['engravings']
                            self.assertEqual(report['cache_hits'], 0)
                        self.assertEqual(report['scores'][0]['offsets'][6]['attempts'][0]['interval'], -5)
                        self.assertEqual(report['scores'][0]['offsets'][6]['attempts'][1]['interval'], 7)
                        for outcome in report['scores'][0]['offsets']:
                            for attempt in outcome['attempts']:
                                pitches = [int(value) for value in re.findall(
                                    r'ULSBS-TEST-PITCH (\d+)',
                                    (job.compile_dir / attempt['log']).read_text())]
                                self.assertEqual(pitches, [pitch + attempt['interval']
                                                            for pitch in (64, 65, 67, 64)])
                        long = report['scores'][3]
                        self.assertEqual(long['key'], {'tonic_fifths': 3, 'declared_mode': 'aeolian',
                                                       'signature_fifths': 0})
                        self.assertEqual([outcome['target']['tonic_fifths'] for outcome in long['offsets']],
                                         [-2, 5, 0, 7, 2, 9, 4, -1, 6, 1, 8])
                        original = lilypond_scores._boundaries(
                            (job.compile_dir / long['source']).with_suffix('.ulsbs-boundaries'))
                        self.assertEqual(len(original), 12)
                        self.assertEqual(str(original[0][1]), '-1/8')
                        self.assertTrue(any(row[3] for row in original[:-1]),
                                        'fixture must exercise internal grace-time breaks')
                        for outcome in long['offsets']:
                            self.assertEqual(outcome['status'], 'transposed', outcome)
                            self.assertEqual(lilypond_scores._boundaries(
                                job.compile_dir / (outcome['graphic'] + '.ulsbs-boundaries')), original)
                    else:
                        self.assertFalse((job.compile_dir / (basename + '.ulsbs-scores.json')).exists())

            with pikepdf.open(pdfs[0]) as before, pikepdf.open(pdfs[1]) as after:
                self.assertEqual(len(before.pages), len(after.pages))
                self.assertGreater(len(after.pages), 1)
                self.assertEqual(len(after.Root.OCProperties.OCGs), 48)
                configuration = after.Root.OCProperties.D
                on = {group.objgen for group in configuration.get('/ON', [])}
                off = {group.objgen for group in configuration.get('/OFF', [])}
                base_on = str(configuration.get('/BaseState', '/ON')) == '/ON'
                visible = [group for group in after.Root.OCProperties.OCGs
                           if group.objgen in on or base_on and group.objgen not in off]
                self.assertEqual(len(visible), 4)
                self.assertTrue(all(str(group.Name).endswith(':t00') for group in visible))
                for group in after.Root.OCProperties.OCGs:
                    self.assertEqual(str(group.Usage.Print.PrintState),
                                     '/ON' if str(group.Name).endswith(':t00') else '/OFF')
                drawings = score_layer_drawings(after)
                with pikepdf.open(pdfs[2]) as warm:
                    self.assertEqual(len(warm.pages), len(after.pages))
                    self.assertEqual(score_layer_drawings(warm), drawings)
                prefix = 'ulsbs:transpose:v1:id:score-song'
                self.assertNotEqual(drawings[prefix + ':t00'], drawings[prefix + ':t01'])
                self.assertEqual(drawings[prefix + ':t01'], drawings[prefix + ':o02:t01'])
                long = 'ulsbs:transpose:v1:id:long-score'
                self.assertNotEqual(drawings[long + ':t00'], drawings[long + ':t01'])
                score_pages = []
                for index, page in enumerate(after.pages):
                    if long + ':t00' in score_layer_drawings(SimpleNamespace(pages=[page])):
                        score_pages.append(index)
                self.assertGreater(len(score_pages), 1, 'long score must cross a page boundary')
                fallback = 'ulsbs:transpose:v1:id:custom-score'
                for offset in range(12):
                    self.assertEqual(drawings[fallback + ':t00'], drawings[f'{fallback}:t{offset:02d}'])
                for page in range(1, len(after.pages) + 1):
                    command = ['pdftoppm', '-r', '96', '-f', str(page), '-singlefile', '-png']
                    self.assertEqual(subprocess.check_output(command + [str(pdfs[0])]),
                                     subprocess.check_output(command + [str(pdfs[1])]))
                    self.assertEqual(subprocess.check_output(command + [str(pdfs[1])]),
                                      subprocess.check_output(command + [str(pdfs[2])]))
            selections = []
            for offset in range(12):
                selected = root / f'selected-{offset:02d}.pdf'
                with pikepdf.open(pdfs[1]) as pdf:
                    groups = pdf.Root.OCProperties.OCGs
                    configuration = pdf.Root.OCProperties.D
                    configuration.BaseState = pikepdf.Name.OFF
                    configuration.ON = pikepdf.Array([
                        group for group in groups if str(group.Name).endswith(f':t{offset:02d}')])
                    configuration.OFF = pikepdf.Array([
                        group for group in groups if not str(group.Name).endswith(f':t{offset:02d}')])
                    pdf.save(selected)
                rendered = subprocess.run(
                    ['pdftoppm', '-r', '72', '-singlefile', '-png', str(selected)],
                    check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.assertNotIn(b'Syntax Error', rendered.stderr)
                selections.append(hashlib.sha256(rendered.stdout).hexdigest())
            self.assertEqual(len(set(selections)), 12, 'all twelve selections must render distinctly')
