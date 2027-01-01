import io
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from paperlib.content import latex as content_latex  # noqa: E402
from paperlib.deps import available  # noqa: E402

TINY_PNG = bytes.fromhex(
    '89504e470d0a1a0a0000000d49484452000000010000000108020000009077'
    '53de0000000c4944415408d763f8ffff3f0005fe02fea1e5a9ab0000000049454e44ae426082')


def make_tar_gz(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def make_tiny_pdf():
    from pypdf import PdfWriter
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


MAIN_TEX = br"""
\documentclass{article}
\begin{document}
\input{parts/intro}
\section{Method}
We describe the method here.
\begin{figure}
\includegraphics[width=\linewidth]{images/fig1}
\caption{A synthetic figure caption.}
\label{fig:one}
\end{figure}
\begin{table}
\caption{A synthetic table caption.}
\label{tab:one}
\end{table}
\subsection{Details}
More details, with a PDF-sourced figure.
\begin{figure}
\includegraphics{images/fig2.pdf}
\caption{A PDF-sourced figure.}
\end{figure}
\appendix
\section{Extra}
Appendix content.
\section{References}
\begin{thebibliography}{9}
\bibitem{vaswani} A. Vaswani et al. Attention is all you need. arXiv:1706.03762, 2017.
\bibitem{doe} J. Doe. Some other work. https://doi.org/10.1234/example.doi, 2020.
\end{thebibliography}
\end{document}
"""

INTRO_TEX = br"""
\section{Introduction}
This is the inlined introduction paragraph.
"""


class LatexArchiveTests(unittest.TestCase):
    def test_tar_gz_extraction_and_main_tex_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = make_tar_gz({'main.tex': MAIN_TEX, 'parts/intro.tex': INTRO_TEX,
                                'images/fig1.png': TINY_PNG})
            files = content_latex.extract_archive(data, Path(tmp) / 'extracted')
            main = content_latex.find_main_tex(files)
            self.assertIsNotNone(main)
            self.assertEqual(main.name, 'main.tex')

    def test_input_inlining(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = make_tar_gz({'main.tex': MAIN_TEX, 'parts/intro.tex': INTRO_TEX})
            files = content_latex.extract_archive(data, Path(tmp) / 'extracted')
            main = content_latex.find_main_tex(files)
            inlined = content_latex.inline_inputs(main)
            self.assertIn('This is the inlined introduction paragraph.', inlined)
            self.assertNotIn('\\input', inlined)

    def test_single_gzip_bare_tex(self):
        import gzip
        with tempfile.TemporaryDirectory() as tmp:
            data = gzip.compress(MAIN_TEX)
            files = content_latex.extract_archive(data, Path(tmp) / 'extracted')
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].name, 'main.tex')
            self.assertIn(b'documentclass', files[0].read_bytes())

    def test_section_figure_table_and_appendix_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = make_tar_gz({'main.tex': MAIN_TEX, 'parts/intro.tex': INTRO_TEX})
            files = content_latex.extract_archive(data, Path(tmp) / 'extracted')
            main = content_latex.find_main_tex(files)
            tex_text = content_latex.inline_inputs(main)
            result = content_latex.extract(tex_text)
            ids = [s['id'] for s in result['sections']]
            self.assertIn('1', ids)  # Introduction
            self.assertIn('2', ids)  # Method
            self.assertIn('2.1', ids)  # Details
            self.assertIn('refs', ids)
            appendix = next(s for s in result['sections'] if s['kind'] == 'appendix')
            self.assertEqual(appendix['id'], 'A')
            self.assertEqual(len(result['figures']), 2)
            self.assertEqual(result['figures'][0]['caption'], 'A synthetic figure caption.')
            self.assertEqual(result['figures'][0]['src'], 'images/fig1')
            self.assertEqual(result['figures'][0]['section'], '2')
            self.assertEqual(len(result['tables']), 1)
            self.assertEqual(result['tables'][0]['caption'], 'A synthetic table caption.')
            bib = result['bibliography']
            self.assertEqual(len(bib), 2)
            self.assertEqual(bib[0]['arxiv_id'], '1706.03762')
            self.assertEqual(bib[1]['doi'], '10.1234/example.doi')

    def test_resolve_asset_path_without_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'images').mkdir()
            (base / 'images' / 'fig1.png').write_bytes(TINY_PNG)
            resolved = content_latex.resolve_asset_path(base, 'images/fig1')
            self.assertEqual(resolved.name, 'fig1.png')

    def test_render_image_asset_png_passthrough(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'fig.png'
            path.write_bytes(TINY_PNG)
            data, ext, warning = content_latex.render_image_asset(path)
            self.assertEqual(data, TINY_PNG)
            self.assertEqual(ext, 'png')
            self.assertIsNone(warning)

    def test_render_image_asset_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'fig.pdf'
            path.write_bytes(make_tiny_pdf())
            data, ext, warning = content_latex.render_image_asset(path)
            if available('fitz'):
                self.assertIsNotNone(data)
                self.assertEqual(ext, 'png')
                self.assertIsNone(warning)
            else:
                self.assertIsNone(data)
                self.assertIn('PyMuPDF', warning)


class ArchiveSafetyTests(unittest.TestCase):
    def test_path_traversal_member_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = make_tar_gz({'../escape.tex': b'\\section{Evil}'})
            files = content_latex.extract_archive(data, Path(tmp) / 'extracted')
            self.assertEqual(files, [])
            self.assertFalse((Path(tmp) / 'escape.tex').exists())

    def test_absolute_path_member_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode='w:gz') as tar:
                info = tarfile.TarInfo(name='/etc/evil.tex')
                data = b'\\section{Evil}'
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            files = content_latex.extract_archive(buf.getvalue(), Path(tmp) / 'extracted')
            self.assertEqual(files, [])

    def test_symlink_member_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode='w:gz') as tar:
                info = tarfile.TarInfo(name='link.tex')
                info.type = tarfile.SYMTYPE
                info.linkname = '/etc/passwd'
                tar.addfile(info)
            files = content_latex.extract_archive(buf.getvalue(), Path(tmp) / 'extracted')
            self.assertEqual(files, [])

    def test_oversized_member_is_skipped_not_fatal(self):
        with tempfile.TemporaryDirectory() as tmp:
            big = b'x' * (content_latex.MAX_MEMBER_BYTES + 1)
            data = make_tar_gz({'main.tex': MAIN_TEX, 'huge.dat': big})
            files = content_latex.extract_archive(data, Path(tmp) / 'extracted')
            names = {f.name for f in files}
            self.assertIn('main.tex', names)
            self.assertNotIn('huge.dat', names)

    def test_too_many_members_raises_extraction_failed(self):
        from paperlib.core import PaperError
        with tempfile.TemporaryDirectory() as tmp:
            files = {f'f{i}.tex': b'x' for i in range(content_latex.MAX_ARCHIVE_MEMBERS + 1)}
            data = make_tar_gz(files)
            with self.assertRaises(PaperError) as cm:
                content_latex.extract_archive(data, Path(tmp) / 'extracted')
            self.assertEqual(cm.exception.code, 'EXTRACTION_FAILED')

    def test_too_many_members_stops_enumerating_early(self):
        # A much larger archive (cap + 50 members): if extraction enumerated the whole archive
        # before checking the cap, _is_safe_member would be called for every one of them.
        from paperlib.core import PaperError
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            files = {f'f{i}.tex': b'x' for i in range(content_latex.MAX_ARCHIVE_MEMBERS + 50)}
            data = make_tar_gz(files)
            with patch('paperlib.content.latex._is_safe_member',
                       wraps=content_latex._is_safe_member) as spy:
                with self.assertRaises(PaperError):
                    content_latex.extract_archive(data, Path(tmp) / 'extracted')
            # only the members up to (and not past) the cap were ever inspected
            self.assertEqual(spy.call_count, content_latex.MAX_ARCHIVE_MEMBERS)

    def test_total_extracted_bytes_cap_raises_extraction_failed(self):
        from paperlib.core import PaperError
        with tempfile.TemporaryDirectory() as tmp:
            chunk = b'x' * (content_latex.MAX_MEMBER_BYTES - 1)
            needed = content_latex.MAX_TOTAL_EXTRACTED_BYTES // len(chunk) + 2
            data = make_tar_gz({f'f{i}.dat': chunk for i in range(needed)})
            with self.assertRaises(PaperError) as cm:
                content_latex.extract_archive(data, Path(tmp) / 'extracted')
            self.assertEqual(cm.exception.code, 'EXTRACTION_FAILED')

    def test_gzip_decompressed_size_cap(self):
        import gzip
        from paperlib.core import PaperError
        with tempfile.TemporaryDirectory() as tmp:
            huge_tex = b'%\n' * (content_latex.MAX_GZIP_DECOMPRESSED_BYTES // 2 + 10)
            data = gzip.compress(huge_tex)
            with self.assertRaises(PaperError) as cm:
                content_latex.extract_archive(data, Path(tmp) / 'extracted')
            self.assertEqual(cm.exception.code, 'EXTRACTION_FAILED')


class PathConfinementTests(unittest.TestCase):
    def test_inline_inputs_rejects_absolute_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main = root / 'main.tex'
            main.write_text('\\documentclass{article}\n\\input{/etc/passwd}\n', encoding='utf-8')
            result = content_latex.inline_inputs(main, root=root)
            self.assertNotIn('root:', result)

    def test_inline_inputs_rejects_parent_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'archive'
            root.mkdir()
            secret = Path(tmp) / 'secret.tex'
            secret.write_text('TOP SECRET CONTENT', encoding='utf-8')
            main = root / 'main.tex'
            main.write_text('\\input{../secret}\n', encoding='utf-8')
            result = content_latex.inline_inputs(main, root=root)
            self.assertNotIn('TOP SECRET', result)

    def test_resolve_asset_path_rejects_absolute_src(self):
        with tempfile.TemporaryDirectory() as tmp:
            resolved = content_latex.resolve_asset_path(Path(tmp), '/etc/passwd')
            self.assertIsNone(resolved)

    def test_resolve_asset_path_rejects_parent_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'archive'
            root.mkdir()
            (Path(tmp) / 'outside.png').write_bytes(TINY_PNG)
            resolved = content_latex.resolve_asset_path(root, '../outside', root=root)
            self.assertIsNone(resolved)


if __name__ == '__main__':
    unittest.main()
