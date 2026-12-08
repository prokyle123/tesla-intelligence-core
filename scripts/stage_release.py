#!/usr/bin/env python3
"""Install, update or roll back source inside an isolated preview directory."""
import argparse
import os
from pathlib import Path
import re
import shutil
import tempfile

PRODUCT = Path(__file__).resolve().parent.parent
PARTS = ('genesis', 'ghost_tesla_ai', 'optional-intelligence', 'research-worker', 'release-sidecars',
         'web', 'systemd', 'scripts', 'requirements.txt', 'VERSION', 'LICENSE', 'README.md')


def switch(root, target):
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        link = Path(temporary) / 'link'
        link.symlink_to(target)
        link.replace(root / 'current')


def stage(root, source):
    if root in source.parents or source in root.parents or root == source:
        raise ValueError('Source and target must be separate')
    version = (source/'VERSION').read_text().strip()
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z]+\.[0-9]+)?',version):
        raise ValueError('Invalid release version')
    releases = root/'releases'
    releases.mkdir(parents=True,exist_ok=True)
    (root/'state').mkdir(exist_ok=True,mode=0o700)
    destination = releases/version
    if destination.exists():
        raise ValueError(f'Release {version} already staged')
    with tempfile.TemporaryDirectory(dir=releases) as temporary:
        stage_root = Path(temporary)/'files'
        stage_root.mkdir()
        for name in PARTS:
            path = source/name
            if path.is_dir():
                shutil.copytree(path,stage_root/name,
                                ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            elif path.is_file():
                shutil.copy2(path,stage_root/name)
        stage_root.rename(destination)
    if (root/'current').is_symlink():
        previous = root/'previous'
        with tempfile.TemporaryDirectory(dir=root) as temporary:
            link = Path(temporary)/'link'
            link.symlink_to(os.readlink(root/'current'))
            link.replace(previous)
    switch(root,destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('stage','rollback'))
    parser.add_argument('directory',type=Path)
    parser.add_argument('--source',type=Path,default=PRODUCT)
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.action=='stage':
        stage(root,args.source.resolve())
    else:
        target=(root/'previous').resolve(strict=True)
        if target.parent!=root/'releases' or not (target/'VERSION').is_file():
            raise ValueError('Invalid rollback target')
        switch(root,target)
    print((root/'current').resolve())


if __name__=='__main__':
    main()
