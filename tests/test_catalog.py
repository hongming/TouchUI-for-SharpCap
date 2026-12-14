"""Static local catalog query, separation and license tests (CPython)."""
import unittest

from bridge.catalog import (CATALOG_LICENSE, CATALOG_NAME, angular_separation_deg,
                            catalog_counts, query)
from bridge.core import BridgeError


class CatalogTests(unittest.TestCase):
    def test_static_catalog_counts_and_license(self):
        self.assertEqual(catalog_counts(),
                         {'messier': 110, 'deep-sky': 13262, 'star': 118218})
        self.assertEqual(CATALOG_NAME, 'ScopeSidecar static catalog v1')
        self.assertIn('OpenNGC', CATALOG_LICENSE)
        self.assertIn('CC BY-SA 4.0', CATALOG_LICENSE)
        self.assertIn('Hipparcos', CATALOG_LICENSE)

    def test_m42_field_query_returns_static_targets(self):
        result = query({'ra_deg': 83.82, 'dec_deg': -5.39, 'radius_deg': 0.8,
                        'limit': 30})
        ids = [target['id'] for target in result['targets']]
        self.assertIn('M42', ids)
        self.assertIn('M43', ids)
        self.assertEqual(result['catalog'], 'ScopeSidecar static catalog v1')
        self.assertIn('OpenNGC', result['license'])
        self.assertLessEqual(len(result['targets']), 30)
        for target in result['targets']:
            self.assertEqual(target['epoch'], 'J2000')
            self.assertIn('separation_deg', target)
            self.assertIn(target['kind'], ('messier', 'deep-sky', 'star'))
        m42 = next(target for target in result['targets'] if target['id'] == 'M42')
        self.assertEqual(m42['kind'], 'messier')
        self.assertEqual(m42['source'], 'Messier / OpenNGC')

    def test_messier_catalog_is_separate_and_includes_m102(self):
        result = query({'q': 'M102', 'kinds': ['messier'], 'limit': 10})
        self.assertEqual([target['id'] for target in result['targets']], ['M102'])
        target = result['targets'][0]
        self.assertEqual(target['kind'], 'messier')
        self.assertIn('NGC5866', target['aliases'])
        self.assertAlmostEqual(target['ra_deg'], 226.622917, places=4)
        self.assertAlmostEqual(target['dec_deg'], 55.763222, places=4)
        # Messier cross-referenced rows are not duplicated in deep-sky.
        deepsky = query({'q': 'NGC1976', 'kinds': ['deep-sky'], 'limit': 10})
        self.assertEqual(deepsky['targets'], [])
        messier = query({'q': 'NGC 1976', 'kinds': ['messier'], 'limit': 10})
        self.assertEqual([item['id'] for item in messier['targets']], ['M42'])

    def test_text_search_names_and_kind_filters(self):
        result = query({'q': 'orion', 'kinds': ['messier'], 'limit': 20})
        names = ' '.join(target['name'] for target in result['targets'])
        self.assertIn('M42', names)
        stars = query({'q': 'Vega', 'kinds': ['star'], 'limit': 10})
        self.assertEqual([target['id'] for target in stars['targets']], ['Vega'])
        vega = stars['targets'][0]
        self.assertEqual(vega['source'], 'Hipparcos')
        self.assertIn('HIP 91262', vega['aliases'])
        self.assertAlmostEqual(vega['ra_deg'], 279.2347, places=2)
        self.assertAlmostEqual(vega['dec_deg'], 38.7837, places=2)
        hip = query({'q': 'HIP 26221', 'kinds': ['star'], 'limit': 10})
        self.assertIn('Theta1OriC', [target['id'] for target in hip['targets']])
        deepsky = query({'q': 'NGC 7000', 'kinds': ['deep-sky'], 'limit': 10})
        self.assertEqual([target['id'] for target in deepsky['targets']], ['NGC7000'])
        self.assertEqual(deepsky['targets'][0]['source'], 'OpenNGC')

    def test_numeric_search_matches_isolated_designation_numbers(self):
        for query_text, expected in (('42', ['M42']), ('31', ['M31']),
                                     ('47', ['M47'])):
            result = query({'q': query_text, 'kinds': ['messier'], 'limit': 40})
            self.assertEqual([target['id'] for target in result['targets']],
                             expected, query_text)
        deepsky = query({'q': '42', 'kinds': ['deep-sky'], 'limit': 10})
        self.assertEqual({target['id'] for target in deepsky['targets']},
                         {'NGC42', 'IC42'})
        stars = query({'q': '91262', 'kinds': ['star'], 'limit': 5})
        self.assertEqual([target['id'] for target in stars['targets']], ['Vega'])
        alias = query({'q': 'NGC 2422', 'kinds': ['messier'], 'limit': 10})
        self.assertEqual([target['id'] for target in alias['targets']], ['M47'])

    def test_search_normalises_spaces_and_leading_zero_designations(self):
        self.assertEqual(
            [target['id'] for target in query({'q': 'M 42', 'limit': 5})['targets']],
            ['M42'])
        self.assertEqual(
            [target['id'] for target in query({'q': 'ngc0040', 'limit': 5})['targets']],
            ['NGC40'])

    def test_angular_separation_is_stable_near_zero(self):
        self.assertLess(angular_separation_deg(83.82, -5.39, 83.82, -5.39), 1e-9)
        self.assertAlmostEqual(angular_separation_deg(0, 0, 1, 0), 1.0, places=6)

    def test_invalid_queries_are_rejected(self):
        for params, code in (
                ({'q': ''}, 'invalid_params'),
                ({'ra_deg': 10}, 'invalid_params'),
                ({'ra_deg': 10, 'dec_deg': 0, 'radius_deg': 0.001}, 'out_of_range'),
                ({'ra_deg': 10, 'dec_deg': 0, 'radius_deg': 1, 'limit': 0}, 'invalid_params'),
                ({'q': 'M42', 'kinds': ['nebula']}, 'invalid_params'),
                ({'q': 'M42', 'kinds': []}, 'invalid_params'),
                ({'q': 'M42', 'unknown': 1}, 'invalid_params')):
            with self.assertRaises(BridgeError) as raised:
                query(params)
            self.assertEqual(raised.exception.code, code, params)


if __name__ == '__main__':
    unittest.main()
