#!/usr/bin/env python3
"""Copy the prepared static reader into the sibling Hugo blog without private work files."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]


def sync(blog):
    if not (blog / "config.yaml").is_file():
        raise ValueError(f"Not the expected Hugo repository: {blog}")
    public = ROOT / "public"
    manifest = json.loads((public / "data/manifest.json").read_text())
    names = ["reader.css", "reader.mjs", "reader-book.mjs", "reader-state.mjs",
             "les_trois_mousquetaires.html", "data/manifest.json"]
    names.extend(f"data/{chapter['url']}" for chapter in manifest["chapters"])
    source = (public / "index.html").read_text()
    digest = hashlib.sha256(source.encode())
    for name in names:
        digest.update(name.encode())
        digest.update((public / name).read_bytes())
    build = digest.hexdigest()[:20]
    namespace = f"/french-reader/{build}/"
    destination = blog / "static" / namespace.lstrip("/")
    for name in names:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(public / name, target)
    substitutions = {
        "<title>Les Trois Mousquetaires · Lire en français</title>":
            '<title>{{ .Title }} | {{ .Site.Title }}</title>\n'
            '    <meta name="description" content="{{ .Description }}">\n'
            '    <link rel="canonical" href="{{ .Permalink }}">',
        'href="./reader.css"': f'href="{{{{ "{namespace}reader.css" | relURL }}}}"',
        'src="./reader.mjs"': f'src="{{{{ "{namespace}reader.mjs" | relURL }}}}"',
        'href="./"': 'href="{{ .RelPermalink }}"',
        'href="https://jongarrison.github.io/"': 'href="{{ "/" | relURL }}"',
        'src="https://jongarrison.github.io/images/led_jg.svg"':
            'src="{{ .Site.Params.favicon | relURL }}"',
        'href="./les_trois_mousquetaires.html"':
            f'href="{{{{ "{namespace}les_trois_mousquetaires.html" | relURL }}}}"',
        '<footer class="site-footer">':
            '<footer class="site-footer">\n'
            '      <p><a href="{{ "/blogs/" | relURL }}">Back to the blog</a></p>',
    }
    for before, after in substitutions.items():
        if before not in source:
            raise ValueError(f"Reader template changed; expected {before}")
        source = source.replace(before, after)
    layout = blog / "layouts/_default/french-reader.html"
    layout.parent.mkdir(parents=True, exist_ok=True)
    layout.write_text(source)
    print(f"Generated {layout}; copied {len(names)} public files to {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blog", type=Path, default=ROOT.parent / "jongarrison.github.io")
    args = parser.parse_args()
    sync(args.blog.resolve())
