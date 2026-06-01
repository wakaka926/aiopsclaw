"""Allow ``python -m sagentclaw`` to invoke the CLI."""

from sagentclaw.cli.commands import app


def main() -> None:
    app()


if __name__ == "__main__":
    main()
