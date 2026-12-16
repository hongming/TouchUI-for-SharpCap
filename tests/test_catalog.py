"""Static local catalog query, separation and license tests (CPython)."""
import unittest

from bridge.catalog import (CATALOG_LICENSE, CATALOG_NAME, angular_separation_deg,
                            catalog_counts, query)
from bridge.core import BridgeError


class CatalogTests(unittest.TestCase):
    def test_static_catalog_counts_and_license(self):
        self.assertEqual(catalog_counts(),
                         {'messier': 110, 'deep-sky': 13262, 'star': 9096})
        self.assertEqual(CATALOG_NAME, 'ScopeSidecar static catalog v1')
        self.assertIn('OpenNGC', CATALOG_LICENSE)
        self.assertIn('CC BY-SA 4.0', CATALOG_LICENSE)
        self.assertIn('Bright Star Catalog', CATALOG_LICENSE)
        self.assertIn('public domain', CATALOG_LICENSE.lower())
        self.assertNotIn('Hipparcos', CATALOG_LICENSE)
        self.assertNotIn('CC BY-NC', CATALOG_LICENSE)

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

    def test_messier_list_can_be_loaded_without_search_text(self):
        for params in ({'kinds': ['messier'], 'limit': 200},
                       {'q': '', 'kinds': ['messier'], 'limit': 200}):
            result = query(params)
            self.assertEqual(result['count'], 110)
            self.assertEqual([target['id'] for target in result['targets']],
                             ['M%d' % number for number in range(1, 111)])
            self.assertEqual(len({target['id'] for target in result['targets']}), 110)
            self.assertTrue(all(target['kind'] == 'messier'
                                for target in result['targets']))
        with self.assertRaises(BridgeError) as raised:
            query({'q': '', 'limit': 200})
        self.assertEqual(raised.exception.code, 'invalid_params')
        with self.assertRaises(BridgeError) as raised:
            query({'kinds': ['messier'], 'limit': 20001})
        self.assertEqual(raised.exception.code, 'invalid_params')

    def test_direct_deep_sky_and_star_lists_are_number_ordered(self):
        deepsky = query({'q': '', 'kinds': ['deep-sky'], 'limit': 20000})
        self.assertEqual(deepsky['count'], 13262)
        deep_ids = [target['id'] for target in deepsky['targets']]
        self.assertEqual(deep_ids[:4], ['NGC1', 'NGC2', 'NGC3', 'NGC4'])
        self.assertLess(deep_ids.index('NGC9'), deep_ids.index('NGC10'))
        self.assertLess(deep_ids.index('NGC10'), deep_ids.index('NGC100'))
        last_ngc = max(index for index, ident in enumerate(deep_ids)
                       if ident.startswith('NGC'))
        first_ic = min(index for index, ident in enumerate(deep_ids)
                       if ident.startswith('IC'))
        self.assertLess(last_ngc, first_ic)
        self.assertLess(deep_ids.index('IC9'), deep_ids.index('IC10'))
        self.assertLess(deep_ids.index('IC10'), deep_ids.index('IC100'))
        self.assertEqual(deepsky['targets'][0]['designation'], 'NGC1')

        stars = query({'kinds': ['star'], 'limit': 20000})
        self.assertEqual(stars['count'], 9096)
        hr_numbers = [int(target['designation'].split()[1])
                      for target in stars['targets']]
        self.assertEqual(hr_numbers, sorted(hr_numbers))
        self.assertEqual(len(set(hr_numbers)), 9096)
        self.assertEqual(hr_numbers[0], 1)
        self.assertEqual(hr_numbers[-1], 9110)
        unnamed = stars['targets'][0]
        self.assertEqual(unnamed['id'], 'HR1')
        self.assertEqual(unnamed['name'], 'HR 1')
        vega = next(target for target in stars['targets'] if target['id'] == 'Vega')
        self.assertEqual(vega['name'], 'Vega')
        self.assertEqual(vega['designation'], 'HR 7001')

    def test_text_search_names_and_kind_filters(self):
        result = query({'q': 'orion', 'kinds': ['messier'], 'limit': 20})
        names = ' '.join(target['name'] for target in result['targets'])
        self.assertIn('M42', names)
        stars = query({'q': 'Vega', 'kinds': ['star'], 'limit': 10})
        self.assertEqual([target['id'] for target in stars['targets']], ['Vega'])
        vega = stars['targets'][0]
        self.assertEqual(vega['source'], 'Bright Star Catalog (HR)')
        self.assertIn('HR 7001', vega['aliases'])
        self.assertIn('HR7001', vega['aliases'])
        self.assertAlmostEqual(vega['ra_deg'], 279.2346, places=2)
        self.assertAlmostEqual(vega['dec_deg'], 38.7836, places=2)
        hr = query({'q': 'HR 1895', 'kinds': ['star'], 'limit': 10})
        self.assertIn('Theta1OriC', [target['id'] for target in hr['targets']])
        unnamed = query({'q': 'HR 1', 'kinds': ['star'], 'limit': 10})
        self.assertIn('HR1', [target['id'] for target in unnamed['targets']])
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
        stars = query({'q': '7001', 'kinds': ['star'], 'limit': 5})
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
