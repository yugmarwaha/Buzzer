"""Overlap ASGI imports with schema creation on a disposable GitHub runner."""

import os
import subprocess


def main():
    if os.getenv("RUNNER_ENVIRONMENT") != "github-hosted":
        raise SystemExit("Requires the isolated CI runner")

    with subprocess.Popen(["alembic", "upgrade", "head"]) as migration:
        import uvicorn
        from app.main import asgi_app

        # Do not start the lifespan or bootstrap admin against a partial schema.
        if migration.wait():
            raise SystemExit(migration.returncode)
    uvicorn.run(asgi_app, host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
