#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""tools/techo5lib.py here is techo5's own, from the release TECHO5_VERSION names, byte for byte."""
import os
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class Copy(unittest.TestCase):
    def test_same_file(self):
        tree = subprocess.run(['bash', os.path.join(HERE, 'techo5-tree.sh')], check=True,
                              stdout=subprocess.PIPE, text=True).stdout.strip()
        with open(os.path.join(tree, 'tools', 'techo5lib.py'), 'rb') as a, \
                open(os.path.join(HERE, 'techo5lib.py'), 'rb') as b:
            self.assertEqual(a.read(), b.read(), 'copy tools/techo5lib.py from ' + tree)


if __name__ == '__main__':
    unittest.main()
