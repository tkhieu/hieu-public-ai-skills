import os
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from paperlib.core import doi_key  # noqa: E402
from paperlib.sources import biorxiv as biorxiv_src  # noqa: E402
from paperlib.sources import crossref as crossref_src  # noqa: E402

os.environ['PAPER_NO_THROTTLE'] = '1'


class DoiKeyTests(unittest.TestCase):
    def test_case_insensitive(self):
        self.assertEqual(doi_key('10.1234/Shared-DOI'), doi_key('10.1234/shared-doi'))

    def test_strips_doi_org_prefix(self):
        self.assertEqual(doi_key('https://doi.org/10.1234/shared-doi'), doi_key('10.1234/shared-doi'))
        self.assertEqual(doi_key('http://dx.doi.org/10.1234/shared-doi'), doi_key('10.1234/shared-doi'))
        self.assertEqual(doi_key('https://www.doi.org/10.1234/shared-doi'), doi_key('10.1234/shared-doi'))

    def test_none_and_empty(self):
        self.assertIsNone(doi_key(None))
        self.assertIsNone(doi_key(''))


class BiorxivLicenseTests(unittest.TestCase):
    def test_known_cc_code_maps_to_url_and_name(self):
        result = biorxiv_src.normalize_license('cc_by_nc')
        self.assertEqual(result, {'url': 'https://creativecommons.org/licenses/by-nc/4.0/', 'name': 'CC BY-NC 4.0'})

    def test_unknown_code_keeps_string_as_name_with_null_url(self):
        result = biorxiv_src.normalize_license('cc_no')
        self.assertEqual(result, {'url': None, 'name': 'cc_no'})

    def test_empty_code_is_none(self):
        self.assertIsNone(biorxiv_src.normalize_license(None))
        self.assertIsNone(biorxiv_src.normalize_license(''))

    def test_details_license_field_is_normalized_shape(self):
        from paperlib import net
        payload = {'collection': [{'doi': '10.1101/2020.01.01.123456', 'title': 'A preprint', 'authors': 'A; B',
                                    'date': '2020-01-01', 'license': 'cc_by', 'version': '1', 'server': 'biorxiv',
                                    'abstract': 'x'}]}
        import json
        transport = net.FixtureTransport(mapping={
            'https://api.biorxiv.org/details/biorxiv/10.1101%2F2020.01.01.123456': json.dumps(payload)})
        result = biorxiv_src.details('10.1101/2020.01.01.123456', transport=transport)
        self.assertEqual(result['license']['name'], 'CC BY 4.0')
        self.assertTrue(result['license']['url'].startswith('https://creativecommons.org/'))


class CrossrefLicenseTests(unittest.TestCase):
    def test_license_extracted_and_normalized(self):
        from paperlib import net
        import json
        payload = {'message': {'DOI': '10.1234/example', 'title': ['A Paper'],
                                'license': [{'URL': 'http://creativecommons.org/licenses/by/4.0/'}]}}
        transport = net.FixtureTransport(mapping={'https://api.crossref.org/works/10.1234%2Fexample':
                                                    json.dumps(payload)})
        result = crossref_src.metadata('10.1234/example', transport=transport)
        self.assertEqual(result['license'], {'url': 'http://creativecommons.org/licenses/by/4.0/', 'name': 'CC BY 4.0'})

    def test_no_license_is_none(self):
        from paperlib import net
        import json
        payload = {'message': {'DOI': '10.1234/example', 'title': ['A Paper']}}
        transport = net.FixtureTransport(mapping={'https://api.crossref.org/works/10.1234%2Fexample':
                                                    json.dumps(payload)})
        result = crossref_src.metadata('10.1234/example', transport=transport)
        self.assertIsNone(result['license'])


class BiorxivSearchApplicabilityTests(unittest.TestCase):
    def test_non_doi_query_is_not_applicable_and_returns_empty_without_a_call(self):
        self.assertFalse(biorxiv_src.is_applicable('attention is all you need'))
        from paperlib import net
        transport = net.FixtureTransport(mapping={})
        self.assertEqual(biorxiv_src.search('attention is all you need', transport=transport), [])
        self.assertEqual(transport.calls, [])  # not applicable: never even tries the network

    def test_doi_query_is_applicable(self):
        self.assertTrue(biorxiv_src.is_applicable('10.1101/2020.01.01.123456'))

    def test_doi_query_failure_propagates_instead_of_being_swallowed(self):
        from paperlib import net
        from paperlib.core import PaperError
        transport = net.FixtureTransport(mapping={})  # no fixture -> NETWORK_ERROR
        with self.assertRaises(PaperError):
            biorxiv_src.search('10.1101/2020.01.01.123456', transport=transport)

    def test_offline_doi_query_raises(self):
        from paperlib.core import PaperError
        with self.assertRaises(PaperError) as cm:
            biorxiv_src.search('10.1101/2020.01.01.123456', offline=True)
        self.assertEqual(cm.exception.code, 'NETWORK_ERROR')


if __name__ == '__main__':
    unittest.main()
