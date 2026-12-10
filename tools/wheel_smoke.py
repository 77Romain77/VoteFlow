"""Install the built wheel into a clean environment on Windows or POSIX."""

import os
import subprocess
import tempfile
import tomllib
from pathlib import Path


def main() -> None:
    """Verify console entry points and packaged migrations/resources."""
    project = tomllib.loads(
        Path("pyproject.toml").read_text(encoding="utf-8")
    )["project"]
    name = project["name"].replace("-", "_")
    version = project["version"]
    wheels = list(Path("dist").glob(f"{name}-{version}-*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(f"expected one wheel for {name} {version}")
    wheel = wheels[0].resolve()
    with tempfile.TemporaryDirectory() as temporary:
        # Exercise literal '%' in both installation and database paths.
        root = Path(temporary) / "auto-vote 100%"
        root.mkdir()
        environment = root / "venv"
        subprocess.run(
            ["uv", "venv", str(environment), "--python", "3.14"], check=True
        )
        python = environment / (
            "Scripts/python.exe" if os.name == "nt" else "bin/python"
        )
        subprocess.run(
            ["uv", "pip", "install", "--python", str(python), str(wheel)],
            check=True,
        )
        env = {
            **os.environ,
            "AVR_DATABASE_PATH": str(root / "data.sqlite"),
            "AVR_CONFIG": str(root / "config.toml"),
        }
        for args in (
            ["--version"],
            ["--help"],
            ["init"],
            ["--json", "sites", "catalog"],
            ["pools", "list"],
            ["--json", "executions"],
        ):
            subprocess.run(
                [str(python), "-m", "avr", *args],
                check=True,
                cwd=root,
                env=env,
            )


if __name__ == "__main__":
    main()
