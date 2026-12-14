#!/usr/bin/env python3
"""Render the optional macOS job templates for the current account and checkout."""

from __future__ import annotations

import argparse
import os
import plistlib
from glob import escape as escape_glob
from pathlib import Path
from pwd import getpwuid
from string import Template
from xml.sax.saxutils import escape as escape_xml


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path, help="New directory for the rendered files")
    args = parser.parse_args()

    template_dir = Path(__file__).resolve().parent
    home = Path.home()
    output_dir = args.output_dir.expanduser().resolve()
    logrotate_dir = output_dir / "logrotate"

    plist_values = {
        "HOME": escape_xml(str(home)),
        "CHECKOUT": escape_xml(str(template_dir.parent)),
        "LOGROTATE_CONFIG_DIR": escape_xml(str(logrotate_dir)),
    }
    quoted_log_home = escape_glob(str(home)).replace("\\", "\\\\").replace('"', '\\"')
    logrotate_values = {"HOME": quoted_log_home, "OPERATOR": getpwuid(os.getuid()).pw_name}

    files = {}
    for template in sorted(template_dir.glob("net.alkahomelab.*.plist")):
        rendered = Template(template.read_text(encoding="utf-8")).substitute(plist_values)
        plistlib.loads(rendered.encode("utf-8"))
        files[output_dir / template.name] = rendered
    for template in sorted((template_dir / "logrotate").glob("*.logrotate")):
        rendered = Template(template.read_text(encoding="utf-8")).substitute(logrotate_values)
        files[logrotate_dir / template.name] = rendered

    try:
        output_dir.mkdir(parents=True, mode=0o700)
    except FileExistsError:
        parser.error(f"output directory already exists: {output_dir}")
    logrotate_dir.mkdir()
    for path, content in files.items():
        path.write_text(content, encoding="utf-8")
    print(f"Rendered macOS configuration in {output_dir}")


if __name__ == "__main__":
    main()
