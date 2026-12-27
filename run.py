"""Local development entry point. Use a production WSGI server for deployment."""
from __future__ import annotations

import os

from bankpropensity.web import create_app

app = create_app()

if __name__ == "__main__":
    # Local-only by default. Set BANKPROPENSITY_HOST explicitly for a trusted deployment.
    host = os.environ.get("BANKPROPENSITY_HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    app.run(host=host, port=port, debug=False)
