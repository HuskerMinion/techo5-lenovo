#!/usr/bin/env python3
"""Download the public build inputs into inputs/, for building an image yourself. This runs techo5's own
fetch-inputs.py, from the techo5 release TECHO5_VERSION names (tools/techo5-tree.sh). What it fetches and its
other options are in there.

    python3 tools/fetch-inputs.py --device show
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main(argv):
    tree = subprocess.run(['bash', os.path.join(HERE, 'techo5-tree.sh')], stdout=subprocess.PIPE, text=True)
    if tree.returncode != 0:
        return tree.returncode
    if not any(a == '--out' or a.startswith('--out=') for a in argv):
        argv = argv + ['--out', os.path.join(os.path.dirname(HERE), 'inputs')]
    script = os.path.join(tree.stdout.strip(), 'tools', 'fetch-inputs.py')
    return subprocess.run([sys.executable, script] + argv).returncode


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
