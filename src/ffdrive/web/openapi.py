"""Print the API's OpenAPI schema, from which the React app's TypeScript types are generated:

    uv run python -m ffdrive.web.openapi > ui/openapi.json
    npm --prefix ui run types

It builds the app once, so the database must be running, as it is for the app itself.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from ffdrive.web.app import create_app


def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        app = create_app(data_dir=Path(folder), out_dir=Path(folder) / "out")
        rendered = json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n"
        if len(sys.argv) > 1:
            Path(sys.argv[1]).write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)


if __name__ == "__main__":
    main()
