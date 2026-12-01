#//@ python: 3.14
import unittest

class MyTest(unittest.TestCase):
    def test_x(self):
        self.assertTrue("abc".startswith("a"))  #~ unittest-assert-startswith
        self.assertFalse("abc".endswith("z"))  #~ unittest-assert-startswith
        self.assertTrue(other.startswith("a", 1))
        self.assertTrue(ok)
