#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""tools/fetch-inputs.py runs techo5's, and keeps the files in this repository's inputs/."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class FetchInputs(unittest.TestCase):
    def run_it(self, *argv, exit_code=0):
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(os.path.join(t, 'tools', 'linux'))
            open(os.path.join(t, 'tools', 'linux', 'techo5-lib.sh'), 'w').close()
            with open(os.path.join(t, 'tools', 'fetch-inputs.py'), 'w') as f:
                f.write('import json, sys\nprint(json.dumps(sys.argv[1:]))\nsys.exit(%d)\n' % exit_code)
            r = subprocess.run([sys.executable, os.path.join(HERE, 'fetch-inputs.py')] + list(argv),
                               env=dict(os.environ, TECHO5_TREE=t), stdout=subprocess.PIPE, text=True)
            self.assertEqual(r.returncode, exit_code)
            return json.loads(r.stdout)

    def test_into_this_repository(self):
        inputs = os.path.join(os.path.dirname(HERE), 'inputs')
        self.assertEqual(self.run_it('--device', 'show'), ['--device', 'show', '--out', inputs])

    def test_a_folder_of_your_own(self):
        self.assertEqual(self.run_it('--out', 'x'), ['--out', 'x'])
        self.assertEqual(self.run_it('--out=x'), ['--out=x'])

    def test_its_failure_is_ours(self):
        self.run_it('--device', 'show', exit_code=3)


if __name__ == '__main__':
    unittest.main()
