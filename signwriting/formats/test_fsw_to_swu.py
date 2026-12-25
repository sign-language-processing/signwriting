import unittest

from signwriting.formats.fsw_to_swu import fsw2swu
from signwriting.formats.swu_to_fsw import swu2fsw


class FswToSwuCase(unittest.TestCase):

    def test_converts_every_part(self):
        fsw = 'AS10000S38b07M518x529S14c20481x471S27106503x489 B500x500 L250x749S38800464x496 R499x501'
        swu = fsw2swu(fsw)
        self.assertNotRegex(swu, r'[A-Za-z0-9]')
        self.assertEqual(fsw, swu2fsw(swu))

    def test_keeps_other_text(self):
        self.assertEqual('', fsw2swu(''))
        self.assertEqual('no sign, 12x34', fsw2swu('no sign, 12x34'))


if __name__ == '__main__':
    unittest.main()
