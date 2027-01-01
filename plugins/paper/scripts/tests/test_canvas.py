import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from paperlib import canvas  # noqa: E402


def concept(name, path, parent=None, related=None):
    return {'canonical': name, 'path': path, 'parent': parent, 'related': related or [], 'aliases': [], 'topics': [],
            'papers': []}


def rects_overlap(a, b):
    ax0, ay0, ax1, ay1 = a['x'], a['y'], a['x'] + a['width'], a['y'] + a['height']
    bx0, by0, bx1, by1 = b['x'], b['y'], b['x'] + b['width'], b['y'] + b['height']
    return ax0 < bx1 and bx0 < ax1 and ay0 < by1 and by0 < ay1


class CanvasTests(unittest.TestCase):
    def build_tree(self):
        concepts = [
            concept('Attention', 'Concepts/Attention.md'),
            concept('Self-Attention', 'Concepts/Self-Attention.md', parent='Attention'),
            concept('Cross-Attention', 'Concepts/Cross-Attention.md', parent='Attention'),
            concept('Multi-Head Attention', 'Concepts/Multi-Head Attention.md', parent='Self-Attention'),
            concept('Transformer', 'Concepts/Transformer.md', related=['Attention']),
        ]
        return canvas.build(concepts, 'NLP')

    def test_canvas_is_valid_json_structure(self):
        canvas_json, mermaid, stats = self.build_tree()
        self.assertIn('nodes', canvas_json)
        self.assertIn('edges', canvas_json)
        self.assertEqual(stats['nodes'], 5)
        self.assertEqual(stats['roots'], 2)  # Attention, Transformer

    def test_node_ids_are_unique(self):
        canvas_json, _, _ = self.build_tree()
        ids = [n['id'] for n in canvas_json['nodes']]
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_edge_endpoint_exists(self):
        canvas_json, _, _ = self.build_tree()
        node_ids = {n['id'] for n in canvas_json['nodes']}
        for edge in canvas_json['edges']:
            self.assertIn(edge['fromNode'], node_ids)
            self.assertIn(edge['toNode'], node_ids)

    def test_file_and_text_nodes_do_not_overlap(self):
        canvas_json, _, _ = self.build_tree()
        content_nodes = [n for n in canvas_json['nodes'] if n['type'] in ('file', 'text')]
        for i, a in enumerate(content_nodes):
            for b in content_nodes[i + 1:]:
                self.assertFalse(rects_overlap(a, b), f"{a['id']} overlaps {b['id']}")

    def test_deterministic_across_runs(self):
        first = self.build_tree()
        second = self.build_tree()
        self.assertEqual(first, second)

    def test_file_nodes_point_at_vault_relative_path(self):
        canvas_json, _, _ = self.build_tree()
        files = {n['file'] for n in canvas_json['nodes'] if n['type'] == 'file'}
        self.assertIn('Papers/Concepts/Attention.md', files)

    def test_related_edge_has_dashed_color_and_label(self):
        canvas_json, mermaid, _ = self.build_tree()
        related_edges = [e for e in canvas_json['edges'] if e.get('label') == 'related']
        self.assertEqual(len(related_edges), 1)
        self.assertEqual(related_edges[0]['color'], '4')
        self.assertIn('-.->', mermaid)
        self.assertTrue(mermaid.startswith('graph TD'))

    def test_cyclic_parent_chain_does_not_crash_and_breaks_the_cycle(self):
        concepts = [concept('A', 'Concepts/A.md', parent='B'), concept('B', 'Concepts/B.md', parent='A')]
        canvas_json, mermaid, stats = canvas.build(concepts, 'Cyclic')
        node_ids = {n['id'] for n in canvas_json['nodes'] if n['type'] == 'file'}
        self.assertEqual(len(node_ids), 2)
        for edge in canvas_json['edges']:
            self.assertIn(edge['fromNode'], node_ids)
            self.assertIn(edge['toNode'], node_ids)

    def test_empty_concept_list_produces_empty_canvas(self):
        canvas_json, mermaid, stats = canvas.build([], 'Empty')
        self.assertEqual(stats['nodes'], 0)
        self.assertEqual(stats['roots'], 0)
        self.assertEqual(canvas_json['edges'], [])


if __name__ == '__main__':
    unittest.main()
