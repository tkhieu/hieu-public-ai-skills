import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from paperlib import concepts  # noqa: E402
from paperlib.core import PaperError, fold  # noqa: E402


class ConceptsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name)

    def test_fold_strips_diacritics_punctuation_and_plural(self):
        self.assertEqual(fold('Transformers'), 'transformer')
        self.assertEqual(fold('Attention Mechanisms'), 'attention mechanism')
        self.assertEqual(fold('Mạng nơ-ron'), 'mang no ron')
        self.assertEqual(fold('class'), 'class')  # too short a stem after stripping 's' is not stripped

    def test_register_creates_new_concept(self):
        result = concepts.register(self.vault, 'Transformer', 'Concepts/Transformer.md',
                                    aliases=['Transformers'], paper='1706.03762')
        self.assertTrue(result['created'])
        self.assertIsNone(result['merged_into'])
        entry = result['entry']['Transformer']
        self.assertIn('Transformers', entry['aliases'])
        self.assertEqual(entry['papers'], ['1706.03762'])

    def test_lookup_matches_canonical_and_alias(self):
        concepts.register(self.vault, 'Transformer', 'Concepts/Transformer.md', aliases=['Transformers'],
                           paper='1706.03762')
        hit = concepts.lookup(self.vault, 'transformers')
        self.assertTrue(hit['exists'])
        self.assertEqual(hit['canonical'], 'Transformer')
        miss = concepts.lookup(self.vault, 'Unrelated Concept')
        self.assertFalse(miss['exists'])

    def test_register_merges_on_alias_collision_across_two_papers(self):
        concepts.register(self.vault, 'Transformer', 'Concepts/Transformer.md', aliases=['Transformer Model'],
                           paper='paperA')
        result = concepts.register(self.vault, 'Transformer Model', 'Concepts/Transformer.md',
                                    aliases=['Transformers'], paper='paperB')
        self.assertFalse(result['created'])
        self.assertEqual(result['merged_into'], 'Transformer')
        entry = result['entry']['Transformer']
        self.assertCountEqual(entry['papers'], ['paperA', 'paperB'])
        self.assertIn('Transformers', entry['aliases'])
        index = concepts.load_index(self.vault)
        self.assertEqual(len(index['concepts']), 1)

    def test_register_resolves_parent_and_related_through_keys(self):
        concepts.register(self.vault, 'Attention', 'Concepts/Attention.md', paper='p1')
        result = concepts.register(self.vault, 'Self-Attention', 'Concepts/Self-Attention.md',
                                    parent='attention', related=['attention'], paper='p1')
        entry = result['entry']['Self-Attention']
        self.assertEqual(entry['parent'], 'Attention')
        self.assertEqual(entry['related'], ['Attention'])

    def test_vietnamese_diacritics_and_plural_match(self):
        concepts.register(self.vault, 'Mạng nơ-ron', 'Concepts/Mang-no-ron.md', paper='p1')
        hit = concepts.lookup(self.vault, 'mang no ron')
        self.assertTrue(hit['exists'])

    def test_reindex_rebuilds_from_frontmatter(self):
        concepts_dir = self.vault / 'Papers' / 'Concepts'
        concepts_dir.mkdir(parents=True)
        (concepts_dir / 'Transformer.md').write_text(
            '---\ntype: paper-concept\naliases: [Transformers, "Transformer Model"]\n'
            'parent: null\nrelated: ["[[Attention]]"]\ntopics: [nlp]\npapers: [1706.03762]\n---\n# Transformer\n',
            encoding='utf-8')
        (concepts_dir / 'Attention.md').write_text(
            '---\ntype: paper-concept\naliases: []\nparent: null\nrelated: []\ntopics: [nlp]\npapers: [1706.03762]\n---\n# Attention\n',
            encoding='utf-8')
        (concepts_dir / 'Not-A-Concept.md').write_text('---\ntype: paper-overview\n---\nIgnored\n', encoding='utf-8')
        count, conflicts = concepts.reindex(self.vault)
        self.assertEqual(count, 2)
        self.assertEqual(conflicts, [])
        index = concepts.load_index(self.vault)
        self.assertIn('Transformer', index['concepts'])
        self.assertEqual(index['concepts']['Transformer']['related'], ['Attention'])
        self.assertEqual(index['keys'][fold('Transformer Model')], 'Transformer')

    def test_register_rejects_self_parent_after_alias_collision(self):
        concepts.register(self.vault, 'Attention Mechanism', 'Concepts/Attention Mechanism.md',
                           aliases=['Self-Attention'], paper='p1')
        with self.assertRaises(PaperError) as cm:
            concepts.register(self.vault, 'Self-Attention', 'Concepts/Self-Attention.md',
                               parent='Attention Mechanism', paper='p1')
        self.assertEqual(cm.exception.code, 'BAD_ARGS')

    def test_register_rejects_three_node_ancestry_cycle(self):
        concepts.register(self.vault, 'A', 'Concepts/A.md', paper='p1')
        concepts.register(self.vault, 'B', 'Concepts/B.md', parent='A', paper='p1')
        concepts.register(self.vault, 'C', 'Concepts/C.md', parent='B', paper='p1')
        with self.assertRaises(PaperError) as cm:
            concepts.register(self.vault, 'A', 'Concepts/A.md', parent='C', paper='p1')
        self.assertEqual(cm.exception.code, 'BAD_ARGS')
        # the index is unchanged: A still has no parent
        index = concepts.load_index(self.vault)
        self.assertIsNone(index['concepts']['A']['parent'])

    def test_merge_does_not_adopt_a_parent_that_creates_a_cycle(self):
        # X.parent = A, B.parent = X; merging B into A must not let A adopt B's parent (X),
        # since A is already X's ancestor and that would close an A <-> X loop.
        concepts.register(self.vault, 'A', 'Concepts/A.md', paper='p1')
        concepts.register(self.vault, 'X', 'Concepts/X.md', parent='A', paper='p1')
        concepts.register(self.vault, 'B', 'Concepts/B.md', parent='X', paper='p1')
        result = concepts.register(self.vault, 'A', 'Concepts/A.md', aliases=['B'], paper='p2')
        self.assertFalse(result['created'])
        self.assertIn('B', result['merged_from'])
        entry = result['entry']['A']
        self.assertIsNone(entry['parent'])  # did not adopt X: that would create a cycle
        self.assertTrue(result['warnings'])
        self.assertIn('cycle', result['warnings'][0].casefold())
        index = concepts.load_index(self.vault)
        self.assertIsNone(index['concepts']['A']['parent'])
        self.assertEqual(index['concepts']['X']['parent'], 'A')  # X's own parent is untouched

    def test_register_merges_multiple_pre_existing_entries_in_one_call(self):
        concepts.register(self.vault, 'Transformer', 'Concepts/Transformer.md', paper='p1')
        concepts.register(self.vault, 'Transformer Model', 'Concepts/Transformer-Model.md', paper='p2')
        # a third registration names BOTH existing canonicals as aliases, merging all three
        result = concepts.register(self.vault, 'Transformer Network', 'Concepts/New.md',
                                    aliases=['Transformer', 'Transformer Model'], paper='p3')
        self.assertFalse(result['created'])
        self.assertEqual(result['merged_into'], 'Transformer')  # the oldest (first-registered) wins
        self.assertCountEqual(result['merged_from'], ['Transformer Model'])
        entry = result['entry']['Transformer']
        self.assertCountEqual(entry['papers'], ['p1', 'p2', 'p3'])
        self.assertIn('Transformer Model', entry['aliases'])
        self.assertIn('Transformer Network', entry['aliases'])
        index = concepts.load_index(self.vault)
        self.assertEqual(len(index['concepts']), 1)
        self.assertNotIn('Transformer Model', index['concepts'])

    def test_register_never_overwrites_an_established_path(self):
        first = concepts.register(self.vault, 'Attention', 'Concepts/Attention.md', paper='p1')
        self.assertEqual(first['entry']['Attention']['path'], 'Concepts/Attention.md')
        second = concepts.register(self.vault, 'Attention', 'Concepts/SomeoneElse.md', paper='p2')
        # the already-established path wins; the caller gets it back to append to the right note
        self.assertEqual(second['entry']['Attention']['path'], 'Concepts/Attention.md')

    def test_list_filters_by_topic_and_paper(self):
        concepts.register(self.vault, 'A', 'Concepts/A.md', topic='t1', paper='p1')
        concepts.register(self.vault, 'B', 'Concepts/B.md', topic='t2', paper='p2')
        self.assertEqual([c['canonical'] for c in concepts.list_concepts(self.vault, topic='t1')], ['A'])
        self.assertEqual([c['canonical'] for c in concepts.list_concepts(self.vault, paper='p2')], ['B'])


if __name__ == '__main__':
    unittest.main()
