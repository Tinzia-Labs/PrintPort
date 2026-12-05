"""Color search ranks a filament by every color its membership lookup accepted (legacy rows can carry both a
primary color and a multi-color list)."""
import types
import unittest

from services.printport_inventory.core.database import search


class ColorRankTests(unittest.TestCase):
    def test_multi_colors_count_even_with_a_primary_color(self):
        query = search.rgb_to_lab(search.hex_to_rgb('0000ff'))
        both = types.SimpleNamespace(color_hex='ff0000', multi_color_hexes='ff0000,0000ff')     # exact blue inside
        near = types.SimpleNamespace(color_hex='0000f0', multi_color_hexes=None)
        self.assertEqual(search._filament_color_distance(both, query), 0)
        self.assertLess(search._filament_color_distance(both, query), search._filament_color_distance(near, query))
        none = types.SimpleNamespace(color_hex=None, multi_color_hexes=None)
        self.assertEqual(search._filament_color_distance(none, query), float('inf'))


if __name__ == '__main__':
    unittest.main()
