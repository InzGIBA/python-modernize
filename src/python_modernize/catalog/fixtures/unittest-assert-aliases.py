#//@ python: 3.12
import unittest

class MyTest(unittest.TestCase):
    def test_x(self):
        self.assertEquals(1, 1)  #~ unittest-assert-aliases
        self.failUnlessRaises(ValueError, int, "x")  #~ unittest-assert-aliases
        self.assertRaisesRegexp(ValueError, "x", int, "?")  #~ unittest-assert-aliases
        self.assertEqual(1, 1)
