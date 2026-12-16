"""SharpCap Solar System dynamic catalog adapter tests (CPython)."""
import unittest
from unittest.mock import patch

from bridge import solar
from bridge.core import BridgeError


class FakePosition(object):
    def __init__(self, ra_hours, dec_deg):
        self.RightAscension = ra_hours
        self.Declination = dec_deg


class FakeEntry(object):
    def __init__(self, name, ra_hours, dec_deg, *, type_text='SolarSystem',
                 catalog_name='Solar System', magnitude=None, aliases=(),
                 kind_name='DynamicCatalogEntry'):
        self.Name = name
        self.AlternativeNames = list(aliases)
        self.Position = FakePosition(ra_hours, dec_deg)
        self.Type = type_text
        self.CatalogName = catalog_name
        self.Magnitude = magnitude
        self._kind_name = kind_name

    def GetType(self):
        owner = self

        class FakeType(object):
            Name = owner._kind_name
        return FakeType()


class StaticEntry(object):
    def __init__(self):
        self.Name = 'M42'
        self.AlternativeNames = []
        self.Position = FakePosition(5.5, -5.4)
        self.Type = 'Nebula'
        self.CatalogName = 'Messier'
        self.Magnitude = 4.0

    def GetType(self):
        class FakeType(object):
            Name = 'CatalogEntry'
        return FakeType()


class FakeApplication(object):
    def __init__(self, entries=None, catalog_present=True):
        if catalog_present:
            self.Catalog = list(entries or [])
        else:
            self._entries = entries

    @property
    def Catalog(self):
        if '_entries' in self.__dict__:
            raise AttributeError('Catalog')
        return self.__dict__['Catalog']

    @Catalog.setter
    def Catalog(self, value):
        self.__dict__['Catalog'] = value


class FakeMissingCatalog(object):
    pass


class SolarCatalogTests(unittest.TestCase):
    def setUp(self):
        self.entries = [
            FakeEntry('Mars', 12.0, -5.0, type_text='Planet', magnitude=1.2,
                      aliases=['Red Planet']),
            FakeEntry('Jupiter', 3.0, 20.0, type_text='Planet', magnitude=-2.1),
            FakeEntry('Moon', 6.0, 10.0, type_text='Moon', magnitude=-12.0,
                      aliases=['Luna']),
            StaticEntry(),
        ]
        self.app = FakeApplication(self.entries)

    def query(self, params):
        with patch('bridge.solar._utc_now', return_value='2026-12-15T12:00:00Z'):
            return solar.query_solar(self.app, params)

    def test_query_solar_returns_only_dynamic_entries_with_j2000_coordinates(self):
        result = self.query({'q': 'planet'})
        self.assertEqual(result['dynamic'], True)
        self.assertEqual(result['position_time_utc'], '2026-12-15T12:00:00Z')
        self.assertEqual([item['id'] for item in result['targets']], ['Jupiter', 'Mars'])
        mars = next(item for item in result['targets'] if item['id'] == 'Mars')
        self.assertEqual(mars['kind'], 'solar-system')
        self.assertEqual(mars['source'], 'SharpCap Solar System')
        self.assertEqual(mars['epoch'], 'J2000')
        self.assertEqual(mars['dynamic'], True)
        self.assertEqual(mars['position_time_utc'], '2026-12-15T12:00:00Z')
        self.assertEqual(mars['ra_deg'], 180.0)
        self.assertEqual(mars['dec_deg'], -5.0)
        self.assertEqual(mars['ra_hours'], 12.0)
        self.assertEqual(mars['type'], 'Planet')
        self.assertEqual(mars['mag'], 1.2)
        self.assertNotIn('M42', [item['id'] for item in result['targets']])

    def test_alias_search_and_exact_id_resolution(self):
        self.assertEqual([item['id'] for item in self.query({'q': 'red planet'})['targets']],
                         ['Mars'])
        self.assertEqual([item['id'] for item in self.query({'q': 'luna'})['targets']],
                         ['Moon'])
        exact = self.query({'id': 'Mars'})
        self.assertEqual([item['id'] for item in exact['targets']], ['Mars'])
        self.assertEqual(exact['targets'][0]['ra_deg'], 180.0)
        with_kind = solar.query_solar(self.app, {'id': 'Mars', 'kinds': ['solar-system']})
        self.assertEqual([item['id'] for item in with_kind['targets']], ['Mars'])

    def test_limit_and_missing_id(self):
        result = self.query({'q': 'planet', 'limit': 1})
        self.assertEqual(len(result['targets']), 1)
        self.assertEqual([item['id'] for item in self.query({'id': 'Ceres'})['targets']], [])

    def test_all_solar_targets_can_be_listed_without_search_text(self):
        for params in ({'q': '', 'kinds': ['solar-system'], 'limit': 100},
                       {'kinds': ['solar-system'], 'limit': 100}):
            result = self.query(params)
            self.assertEqual([item['id'] for item in result['targets']],
                             ['Moon', 'Mars', 'Jupiter'])
            self.assertTrue(all(item['dynamic'] for item in result['targets']))

    def test_direct_solar_list_uses_canonical_body_order(self):
        entries = []
        for name, ra in (('Pluto', 20.0), ('Saturn', 19.0), ('Moon', 6.0),
                         ('Sun', 17.0), ('Venus', 18.0), ('Jupiter', 3.0),
                         ('Mars', 12.0), ('Mercury', 13.0), ('Neptune', 21.0),
                         ('Uranus', 2.0)):
            entries.append(FakeEntry(name, ra, 0.0, type_text='Planet'))
        entries.append(FakeEntry('Moon', 22.0, -10.0, type_text='Solar System',
                                 aliases='Center of illuminated area',
                                 kind_name='MoonIlluminatedCatalogEntry'))
        app = FakeApplication(entries)
        with patch('bridge.solar._utc_now', return_value='2026-12-15T12:00:00Z'):
            result = solar.query_solar(app, {'q': '', 'kinds': ['solar-system'],
                                             'limit': 100})
        self.assertEqual([item['id'] for item in result['targets']], [
            'Sun', 'Mercury', 'Venus', 'Moon', 'Moon (Center of illuminated area)',
            'Mars', 'Jupiter', 'Saturn', 'Uranus', 'Neptune', 'Pluto'])

    def test_missing_catalog_api_is_reported(self):
        with self.assertRaises(BridgeError) as raised:
            solar.query_solar(FakeMissingCatalog(), {'q': 'mars'})
        self.assertEqual(raised.exception.code, 'unsupported')

    def test_invalid_parameters_are_rejected(self):
        for params, code in (
                ({}, 'invalid_params'),
                ({'q': ''}, 'invalid_params'),
                ({'q': 'mars', 'limit': 0}, 'invalid_params'),
                ({'q': 'mars', 'limit': 101}, 'invalid_params'),
                ({'q': 'mars', 'kinds': ['star']}, 'invalid_params'),
                ({'id': '', 'limit': 1}, 'invalid_params'),
                ({'id': 'Mars', 'q': 'mars'}, 'invalid_params')):
            with self.assertRaises(BridgeError) as raised:
                self.query(params)
            self.assertEqual(raised.exception.code, code, params)

    def test_moon_illuminated_entry_and_string_alternative_names_are_handled(self):
        illuminated = FakeEntry('Moon', 22.0, -10.0, type_text='Solar System',
                                aliases='Center of illuminated area',
                                kind_name='MoonIlluminatedCatalogEntry')
        disc = FakeEntry('Moon', 22.1, -10.1, type_text='Solar System')
        sun = FakeEntry('Sun', 17.0, -23.0, type_text='Solar System',
                        aliases='WARNING! Use suitable filters.')
        app = FakeApplication([illuminated, disc, sun])
        with patch('bridge.solar._utc_now', return_value='2026-12-15T12:00:00Z'):
            moons = solar.query_solar(app, {'q': 'moon'})
        ids = sorted(item['id'] for item in moons['targets'])
        self.assertEqual(ids, ['Moon', 'Moon (Center of illuminated area)'])
        lit = next(item for item in moons['targets']
                   if item['id'] == 'Moon (Center of illuminated area)')
        self.assertIn('Center of illuminated area', lit['aliases'])
        with patch('bridge.solar._utc_now', return_value='2026-12-15T12:00:00Z'):
            exact = solar.query_solar(
                app, {'id': 'Moon (Center of illuminated area)',
                      'kinds': ['solar-system']})
        self.assertEqual([item['id'] for item in exact['targets']],
                         ['Moon (Center of illuminated area)'])
        self.assertEqual(exact['targets'][0]['ra_deg'], 330.0)
        with patch('bridge.solar._utc_now', return_value='2026-12-15T12:00:00Z'):
            sun_result = solar.query_solar(app, {'q': 'sun'})
        self.assertEqual(sun_result['targets'][0]['aliases'], [])
        self.assertEqual(sun_result['targets'][0]['id'], 'Sun')

    def test_bad_entry_is_skipped_without_hiding_other_targets(self):
        bad = FakeEntry('Broken', 1.0, 0.0)
        bad.Position = None
        app = FakeApplication([bad, FakeEntry('Venus', 1.0, 0.0, type_text='Planet')])
        with patch('bridge.solar._utc_now', return_value='2026-12-15T12:00:00Z'):
            result = solar.query_solar(app, {'q': 'venus'})
        self.assertEqual([item['id'] for item in result['targets']], ['Venus'])
        self.assertEqual(result.get('skipped'), 1)
        with patch('bridge.solar._utc_now', return_value='2026-12-15T12:00:00Z'):
            all_result = solar.query_solar(app, {'q': 'broken'})
        self.assertEqual(all_result['targets'], [])
        self.assertEqual(all_result.get('skipped'), 1)


class SolarCommandRegistrationTests(unittest.TestCase):
    def test_solar_query_reuses_catalog_query_allowlist(self):
        from bridge.control_api import CONTROL_ADAPTER_COMMANDS, CONTROL_ALLOWED_COMMANDS
        self.assertIn('catalog.query', CONTROL_ADAPTER_COMMANDS)
        self.assertIn('catalog.query', CONTROL_ALLOWED_COMMANDS)
        self.assertNotIn('catalog.solar.query', CONTROL_ADAPTER_COMMANDS)


if __name__ == '__main__':
    unittest.main()
