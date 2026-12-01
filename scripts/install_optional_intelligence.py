#!/usr/bin/env python3
"""Enable optional evidence services on an already installed preview system."""
import argparse
from pathlib import Path
import subprocess


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--command',choices=('enable','disable'),default='enable')
    args=parser.parse_args()
    units=('ghost-optional-intelligence.service','ghost-optional-memory.timer','ghost-optional-briefing.timer',
           'ghost-optional-patterns.timer')
    for unit in units:
        if not (Path('/etc/systemd/system')/unit).is_file():
            parser.error(f'Missing installed unit {unit}')
    subprocess.run(['systemctl',args.command,'--now',*units],check=True)


if __name__=='__main__':
    main()
