import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from paperlib import figures  # noqa: E402
from paperlib.deps import available  # noqa: E402

TINY_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10" fill="red"/></svg>'
TINY_PNG = bytes.fromhex(
    '89504e470d0a1a0a0000000d49484452000000010000000108020000009077'
    '53de0000000c4944415408d763f8ffff3f0005fe02fea1e5a9ab0000000049454e44ae426082')


class RasterizeTests(unittest.TestCase):
    def test_svg_rasterizes_to_png_when_pymupdf_available(self):
        data, warning = figures.rasterize(TINY_SVG, 'svg')
        if available('fitz'):
            self.assertIsNotNone(data)
            self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n')
            self.assertIsNone(warning)
        else:
            self.assertIsNone(data)
            self.assertIn('PyMuPDF', warning)

    def test_rasterize_without_pymupdf_warns(self):
        with patch.dict('sys.modules', {'fitz': None, 'pymupdf': None}):
            data, warning = figures.rasterize(TINY_SVG, 'svg')
        self.assertIsNone(data)
        self.assertIn('deps --install', warning)


class SaveAssetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name)
        self.paper_dir = self.vault / 'Papers' / '2024 Test'

    def test_raster_passthrough_has_no_original(self):
        image, original, w, h = figures.save_asset(self.vault, self.paper_dir, 'figure', 1, TINY_PNG, 'png')
        self.assertEqual(image, 'Papers/2024 Test/Figures/Fig 01.png')
        self.assertIsNone(original)
        self.assertEqual((w, h), (1, 1))

    def test_gif_and_webp_pass_through_unchanged_as_image(self):
        # Claude's vision supports jpeg/png/gif/webp directly: these are not "non-raster"
        # assets and must not be routed through rasterization.
        tiny_gif = b'GIF89a' + b'\x00' * 20
        image, original, w, h = figures.save_asset(self.vault, self.paper_dir, 'figure', 5, tiny_gif, 'gif')
        self.assertEqual(image, 'Papers/2024 Test/Figures/Fig 05.gif')
        self.assertIsNone(original)
        tiny_webp = b'RIFF' + b'\x00' * 4 + b'WEBP' + b'\x00' * 10
        image2, original2, w2, h2 = figures.save_asset(self.vault, self.paper_dir, 'figure', 6, tiny_webp, 'webp')
        self.assertEqual(image2, 'Papers/2024 Test/Figures/Fig 06.webp')
        self.assertIsNone(original2)

    def test_svg_with_png_render_sets_both_paths(self):
        image, original, w, h = figures.save_asset(self.vault, self.paper_dir, 'figure', 3, TINY_SVG, 'svg',
                                                     png_bytes=TINY_PNG)
        self.assertEqual(image, 'Papers/2024 Test/Figures/Fig 03.png')
        self.assertEqual(original, 'Papers/2024 Test/Figures/Fig 03.svg')
        self.assertEqual((w, h), (1, 1))
        self.assertTrue((self.paper_dir / 'Figures' / 'Fig 03.svg').is_file())
        self.assertTrue((self.paper_dir / 'Figures' / 'Fig 03.png').is_file())

    def test_svg_without_png_render_leaves_image_null(self):
        # `image` must only ever be a viewable raster format; when rasterization fails or
        # PyMuPDF is missing, it stays null and the original is kept under image_original.
        image, original, w, h = figures.save_asset(self.vault, self.paper_dir, 'figure', 4, TINY_SVG, 'svg',
                                                     png_bytes=None)
        self.assertIsNone(image)
        self.assertEqual(original, 'Papers/2024 Test/Figures/Fig 04.svg')
        self.assertIsNone(w)
        self.assertTrue((self.paper_dir / 'Figures' / 'Fig 04.svg').is_file())

    def test_table_md_path_is_vault_relative(self):
        path = figures.save_table_markdown(self.vault, self.paper_dir, 2, '| a | b |\n| --- | --- |\n| 1 | 2 |\n')
        self.assertEqual(path, 'Papers/2024 Test/.paper/tables/T02.md')
        self.assertFalse(Path(path).is_absolute())
        self.assertTrue((self.vault / path).is_file())


if __name__ == '__main__':
    unittest.main()
