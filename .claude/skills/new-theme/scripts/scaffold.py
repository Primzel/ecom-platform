#!/usr/bin/env python3
"""Create a new storefront theme folder under themes/.

    python3 .claude/skills/new-theme/scripts/scaffold.py NAME --display-name "Name" [--from THEME] [--tier platform]

Without --from: a minimal theme that keeps Oscar's stock pages and adds its own stylesheet, the preview banner and a
correct theme.json. With --from: a copy of an existing theme (templates and static files) under the new name, at
version 1.0.0. Standard library only; run it from the repository root on the host. It never overwrites anything.
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

# Mirrors apps/themes/manifest.py; the real check runs in `manage.py theme build`.
NAME_RE = re.compile(r'^[a-z][a-z0-9_-]{1,49}$')
STORE_NAME_RE = re.compile(r'^s\d+-')

LAYOUT = '''{% extends "oscar/layout.html" %}
{% load static theme_tags %}

{% block extrastyles %}{{ block.super }}
    <link rel="stylesheet" href="{% theme_static 'css/theme.css' %}">
{% endblock %}

{% block layout %}{% include "themes/preview_banner.html" %}{{ block.super }}{% endblock %}
'''

CSS = '''/* {display_name} theme styles. Served with {{% theme_static 'css/theme.css' %}}. */
:root {{
    --theme-accent: #2f6f8f;
}}

a {{
    color: var(--theme-accent);
}}
'''


def manifest(name, display_name, tier, template_tags):
    return {
        'schema': 1,
        'name': name,
        'version': '1.0.0',
        'display_name': display_name,
        'author': 'Platform Team',
        'tier': tier,
        'platform': '>=0.1,<1',
        'parent': None,
        'template_tags': sorted(set(template_tags)),
        'preview': None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('name')
    parser.add_argument('--display-name', required=True)
    parser.add_argument('--from', dest='source', help='Existing theme in themes/ to copy.')
    parser.add_argument('--tier', default='platform', choices=('platform', 'partner'))
    parser.add_argument('--root', default='.', help='Repository root (default: current directory).')
    args = parser.parse_args()

    themes = Path(args.root).resolve() / 'themes'
    if not themes.is_dir():
        sys.exit(f'No themes/ folder under {themes.parent}; run from the repository root or pass --root.')
    if not NAME_RE.match(args.name):
        sys.exit('Name must be 2-50 lowercase letters, digits, "-" or "_", starting with a letter.')
    if STORE_NAME_RE.match(args.name):
        sys.exit('Names starting with s<number>- are reserved for store-uploaded themes.')
    if not 1 <= len(args.display_name) <= 100:
        sys.exit('Display name must be 1 to 100 characters.')
    target = themes / args.name
    if target.exists():
        sys.exit(f'{target} already exists; refusing to overwrite it.')

    if args.source:
        source = themes / args.source
        if not (source / 'theme.json').is_file():
            sys.exit(f'No theme at {source}.')
        shutil.copytree(source, target, symlinks=False)
        old = json.loads((source / 'theme.json').read_text())
        data = manifest(args.name, args.display_name, args.tier, old.get('template_tags', []))
    else:
        (target / 'templates' / 'oscar').mkdir(parents=True)
        (target / 'static' / 'css').mkdir(parents=True)
        (target / 'templates' / 'oscar' / 'layout.html').write_text(LAYOUT)
        (target / 'static' / 'css' / 'theme.css').write_text(CSS.format(display_name=args.display_name))
        data = manifest(args.name, args.display_name, args.tier, ['i18n', 'static', 'theme_tags'])

    (target / 'theme.json').write_text(json.dumps(data, indent=2) + '\n')
    files = sorted(str(p.relative_to(target)) for p in target.rglob('*') if p.is_file())
    print(f'Created {target.relative_to(themes.parent)} ({len(files)} files)')
    for path in files[:20]:
        print('  ' + path)
    if len(files) > 20:
        print(f'  ... and {len(files) - 20} more')


if __name__ == '__main__':
    main()
